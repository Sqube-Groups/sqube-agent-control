"""Stateless MCP tool gateway. Identity is resolved anew for each HTTP request."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from functools import partial
from typing import Annotated, Any, Literal

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse
from starlette.routing import Route

from sqube_agent_guard import __version__
from sqube_agent_guard.control_plane.access import RequireAdmin, require_csrf
from sqube_agent_guard.control_plane.dashboard import PageQuery
from sqube_agent_guard.control_plane.gateway_access import AgentAccess, GatewayAccess, StaleRevision
from sqube_agent_guard.control_plane.gateway_upstream import Upstream, UpstreamError, fingerprint
from sqube_agent_guard.control_plane.store import ControlPlaneStore
from sqube_agent_guard.core.hashing import hash_payload, sha256_hex
from sqube_agent_guard.exceptions import (
    SqubeApprovalError,
    SqubeApprovalPendingError,
    SqubeBlockedError,
    SqubeDeniedError,
)
from sqube_agent_guard.execution.engine import ExecutionEngine, _new_execution_id, context_from_wrap
from sqube_agent_guard.ledger.store import SQLiteExecutionStore
from sqube_agent_guard.models import Decision
from sqube_agent_guard.policy.engine import CallablePolicy, PolicyMetadata
from sqube_agent_guard.redaction import redact_value


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    operation: Literal["permissions", "issue", "revoke", "pause", "resume"]
    permissions: dict[str, Decision] = Field(default_factory=dict)
    catalog_version: str | None = None


class BatchRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshots: dict[str, str] = Field(min_length=1, max_length=100)
    tool: str
    decision: Decision
    catalog_version: str
    commit: bool = Field(default=False, strict=True)


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=text)])


class Gateway:
    def __init__(self, store: ControlPlaneStore, url: str) -> None:
        self.store = store
        self.upstream = Upstream(url, os.getenv("SQUBE_MCP_UPSTREAM_TOKEN", ""))
        self.access = GatewayAccess(store.plane_db_path, url or "demo")
        self.timeout = int(os.getenv("SQUBE_MCP_APPROVAL_SECONDS", "45"))
        if not 1 <= self.timeout <= 600:
            raise ValueError("SQUBE_MCP_APPROVAL_SECONDS must be between 1 and 600")
        self.review_fields = (
            {"customer_id"}
            if not url
            else {
                k.strip() for k in os.getenv("SQUBE_MCP_REVIEW_FIELDS", "").split(",") if k.strip()
            }
        )
        self.previews: dict[str, str] = {}
        self.server = Server("Sqube Agent Control", version=__version__)
        self.server.list_tools()(self.list_tools)
        self.server.call_tool(validate_input=False)(self.call_tool)

    @asynccontextmanager
    async def lifespan(self, app: FastAPI):
        self.manager = StreamableHTTPSessionManager(self.server, json_response=True, stateless=True)
        async with self.manager.run():
            yield

    async def __call__(self, scope, receive, send) -> None:
        request = Request(scope, receive)
        # Machine clients only. Reject browser origins before touching the upstream.
        if "origin" in request.headers:
            return await JSONResponse({"error": "browser origins disabled"}, 403)(
                scope, receive, send
            )
        auth = request.headers.getlist("authorization")
        scheme, _, key = auth[0].partition(" ") if len(auth) == 1 else ("", "", "")
        digest = sha256_hex(key)
        if (
            scheme.lower() != "bearer"
            or not key.startswith("sq_mcp_")
            or not self.access.authenticate(digest)
        ):
            return await JSONResponse(
                {"error": "active agent key required"}, 401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
        scope["sqube_digest"] = digest
        await self.manager.handle_request(scope, receive, send)

    def current(self) -> AgentAccess | None:
        return self.access.authenticate(self.server.request_context.request.scope["sqube_digest"])

    async def list_tools(self) -> list[types.Tool]:
        tools = await self.upstream.catalog()
        agent = self.current()
        if not agent:
            return []
        return [
            t for t in tools.values() if agent.effective(t.name, fingerprint(t)) != Decision.BLOCK
        ]

    def _unchanged(self, agent: AgentAccess) -> bool:
        current = self.access.authenticate(agent.key_digest or "")
        return bool(current and current.version == agent.version)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        try:
            tool = (await self.upstream.catalog()).get(name)
            agent = self.current()
            if not agent:
                return _error("Agent access revoked")
            signature = fingerprint(tool) if tool else ""
            decision = agent.effective(name, signature) if tool else Decision.BLOCK
            return await self._execute(agent, name, arguments, signature, decision)
        except SqubeBlockedError:
            return _error("Blocked by Sqube")
        except SqubeDeniedError:
            return _error("Approval denied, expired or invalidated")
        except UpstreamError as exc:
            return _error(str(exc))
        except Exception:
            return _error("Gateway unavailable. Check the execution log before retrying.")

    async def _execute(
        self,
        agent: AgentAccess,
        name: str,
        arguments: dict[str, Any],
        signature: str,
        decision: Decision,
    ) -> types.CallToolResult:
        policy = CallablePolicy(
            lambda *_args, **_kwargs: decision,
            PolicyMetadata("mcp_gateway", "MCP permissions", version=agent.version),
        )
        ctx = context_from_wrap(
            execution_id=_new_execution_id(),
            agent_id=agent.agent_id,
            action=f"mcp.tool.{name}",
            resource=f"mcp:tool/{name}",
            environment=agent.environment,
            parameters={"arguments_hash": hash_payload(arguments)},
        )

        def authorize(current: types.Tool) -> None:
            if fingerprint(current) != signature or not self._unchanged(agent):
                raise UpstreamError("Tool or agent permissions changed")

        def dispatch() -> types.CallToolResult:
            return anyio.from_thread.run(self.upstream.invoke, name, arguments, authorize)

        # The existing synchronous engine records the real tool outcome. Waiting for
        # an operator must leave both the event loop and worker pool available.
        with closing(SQLiteExecutionStore(self.store.ledger_path)) as ledger:
            engine = ExecutionEngine(
                policy=policy,
                store=ledger,
                approval_mode="deferred",
                approval_timeout_seconds=self.timeout,
            )
            try:
                return await anyio.to_thread.run_sync(engine.run_controlled, ctx, dispatch)
            except SqubeApprovalPendingError as pending:
                approval_id = pending.approval_id
                summary = {k: v for k, v in arguments.items() if k in self.review_fields}
                self.previews[approval_id] = redact_value(summary) or "Arguments hidden"
                self.store.bus.publish_sync("approval.required", {"execution_id": ctx.execution_id})
                try:
                    await self._wait(engine, agent, approval_id, ctx.execution_id)
                    resume = partial(
                        engine.resume_after_approval, ctx, dispatch, approval_id=approval_id
                    )
                    return await anyio.to_thread.run_sync(resume)
                finally:
                    self.previews.pop(approval_id, None)
                    self._stop_review(engine, ledger, approval_id, ctx.execution_id)
            finally:
                self.store.bus.publish_sync("execution.updated", {"execution_id": ctx.execution_id})

    async def _wait(self, engine, agent, approval_id, execution_id) -> None:
        deadline = anyio.current_time() + self.timeout
        while anyio.current_time() < deadline:
            if (
                not self._unchanged(agent)
                or await self.server.request_context.request.is_disconnected()
            ):
                break
            row = engine.store.get_approval(approval_id)
            if not row or row.status.value != "PENDING":
                if row and row.status.value == "GRANTED":
                    return
                break
            await anyio.sleep(0.2)
        raise SqubeDeniedError(execution_id, "review closed")

    @staticmethod
    def _stop_review(engine, ledger, approval_id, execution_id) -> None:
        # A disconnect, timeout or permission change must not leave a live grant.
        row = ledger.get_approval(approval_id)
        if not row or row.status.value not in {"PENDING", "GRANTED"}:
            return
        now = datetime.now(timezone.utc).isoformat()
        try:
            ledger.deny_approval(approval_id, "gateway", "review closed", now)
        except SqubeApprovalError:
            row = ledger.get_execution(execution_id)
            if row and row["status"] == "APPROVED":
                engine.cancel_execution(execution_id, reason="review closed")

    def install(self, app: FastAPI) -> None:
        app.router.routes.append(Route("/mcp", self, methods=["POST"]))

        @app.get("/api/v1/gateway")
        async def matrix(
            principal: RequireAdmin,
            query: Annotated[PageQuery, Depends()],
            agent_id: str | None = None,
        ) -> dict:
            offline = False
            try:
                tools = await self.upstream.catalog()
            except UpstreamError:
                tools, offline = {}, True
            signatures = {n: fingerprint(t) for n, t in tools.items()}
            page = await anyio.to_thread.run_sync(self.access.agents, query, agent_id)
            agents = [AgentAccess(**row) for row in page.pop("items")]
            return {
                **page,
                "mode": "upstream" if self.upstream.url else "demo",
                "offline": offline,
                "catalog_version": hash_payload(signatures),
                "tools": [{"name": t.name, "description": t.description} for t in tools.values()],
                "agents": [
                    {
                        "agent_id": a.agent_id,
                        "name": a.name,
                        "status": a.status,
                        "environment": a.environment,
                        "policy_id": a.policy_id,
                        "policy_version": a.policy_version,
                        "snapshot": a.snapshot,
                        "has_key": bool(a.key_digest),
                        "paused": bool(a.paused),
                        "revision": a.revision or 0,
                        "permissions": {n: a.configured(n, h) for n, h in signatures.items()},
                        "effective": {n: a.effective(n, h) for n, h in signatures.items()},
                    }
                    for a in agents
                ],
            }

        async def checked_catalog(version: str | None):
            try:
                tools = await self.upstream.catalog()
            except UpstreamError as exc:
                raise HTTPException(503, detail=str(exc)) from exc
            signatures = {n: fingerprint(t) for n, t in tools.items()}
            if version != hash_payload(signatures):
                raise HTTPException(409, detail="Tools changed. Reload permissions.")
            return signatures

        @app.post("/api/v1/gateway/rules")
        async def batch_rule(body: BatchRule, request: Request, principal: RequireAdmin) -> dict:
            require_csrf(request, principal)
            signatures = await checked_catalog(body.catalog_version)
            if body.tool not in signatures:
                raise HTTPException(400, detail="Unknown MCP tool")
            try:
                changes = await anyio.to_thread.run_sync(
                    self.access.batch_rule,
                    principal,
                    body.snapshots,
                    body.tool,
                    signatures[body.tool],
                    body.decision,
                    body.commit,
                )
            except StaleRevision as exc:
                raise HTTPException(
                    409, detail="Selection changed. Clear the selection and refresh."
                ) from exc
            return {"changes": changes, "committed": body.commit}

        @app.post("/api/v1/gateway/agents/{agent_id}")
        async def edit(
            agent_id: str,
            body: Edit,
            request: Request,
            response: Response,
            principal: RequireAdmin,
        ) -> dict:
            require_csrf(request, principal)
            response.headers["Cache-Control"] = "no-store"
            grants = None
            if body.operation == "permissions":
                signatures = await checked_catalog(body.catalog_version)
                if body.permissions.keys() - signatures.keys():
                    raise HTTPException(400, detail="Unknown MCP tool")
                grants = {
                    n: {"decision": d.value, "fingerprint": signatures[n]}
                    for n, d in body.permissions.items()
                    if d != Decision.BLOCK
                }
            try:
                key = self.access.update(agent_id, body.revision, principal, body.operation, grants)
            except LookupError as exc:
                raise HTTPException(404, detail=str(exc)) from exc
            except StaleRevision as exc:
                raise HTTPException(409, detail="Agent changed. Reload permissions.") from exc
            result = {"revision": body.revision + 1}
            if key:
                result["key"] = key
            if grants is not None:
                saved = self.access.agent(agent_id)
                result["effective"] = {n: saved.effective(n, h) for n, h in signatures.items()}
            return result
