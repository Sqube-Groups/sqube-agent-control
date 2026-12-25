"""Agent keys and per-upstream permissions for the optional MCP gateway."""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from sqube_agent_guard.control_plane.access import Principal
from sqube_agent_guard.control_plane.dashboard import PageQuery
from sqube_agent_guard.core.hashing import hash_payload, sha256_hex
from sqube_agent_guard.models import Decision
from sqube_agent_guard.policy.bundle import policy_from_dict
from sqube_agent_guard.policy.testing import context_for

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_access (
    scope TEXT NOT NULL,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    key_digest TEXT UNIQUE,
    paused INTEGER NOT NULL DEFAULT 0,
    permissions TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, agent_id)
);
"""

_SELECT = """
SELECT a.agent_id, a.name, a.environment, a.status, a.policy_id, a.policy_version,
       p.bundle_json, g.key_digest, g.paused, g.permissions, g.revision
FROM agents a
LEFT JOIN mcp_access g ON g.agent_id=a.agent_id AND g.scope=?
LEFT JOIN policies p ON p.policy_id=a.policy_id AND p.version=a.policy_version
"""


class StaleRevision(Exception):
    pass


@dataclass
class AgentAccess:
    agent_id: str
    name: str
    environment: str | None
    status: str
    policy_id: str | None
    policy_version: str | None
    bundle_json: str | None
    key_digest: str | None
    paused: int | None
    permissions: str | None
    revision: int | None

    @property
    def active(self) -> bool:
        return self.status == "active" and not self.paused and bool(self.key_digest)

    @property
    def version(self) -> str:
        # Any change to the authority behind an outstanding review invalidates it.
        return hash_payload(
            [self.revision, self.environment, self.policy_id, self.policy_version, self.bundle_json]
        )

    @property
    def snapshot(self) -> str:
        return hash_payload([self.agent_id, self.name, self.status, self.version])

    def configured(self, tool: str, fingerprint: str) -> Decision:
        grant = json.loads(self.permissions or "{}").get(tool)
        if grant and grant["fingerprint"] == fingerprint:
            return Decision(grant["decision"])
        return Decision.BLOCK

    def effective(self, tool: str, fingerprint: str) -> Decision:
        decision = self.configured(tool, fingerprint)
        if not self.policy_id or decision == Decision.BLOCK:
            return decision
        if not self.bundle_json:
            return Decision.BLOCK
        try:
            policy = policy_from_dict(json.loads(self.bundle_json))
            ctx = context_for(
                agent=self.agent_id,
                environment=self.environment,
                action=f"mcp.tool.{tool}",
                resource=f"mcp:tool/{tool}",
            )
            limit = policy.evaluate(ctx).decision
        except (ValueError, TypeError, AttributeError, RecursionError):
            return Decision.BLOCK
        if limit == Decision.BLOCK:
            return Decision.BLOCK
        if Decision.REQUIRE_APPROVAL in (limit, decision):
            return Decision.REQUIRE_APPROVAL
        return Decision.ALLOW


class GatewayAccess:
    """Use separate connections so a dashboard request cannot commit another edit."""

    def __init__(self, path: str, upstream: str) -> None:
        self.path = path
        self.scope = sha256_hex(upstream)
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def agents(self, query: PageQuery, agent_id: str | None = None) -> dict:
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            return query.select(
                db,
                _SELECT + (" WHERE a.agent_id=?" if agent_id is not None else ""),
                params=(self.scope, agent_id) if agent_id is not None else (self.scope,),
                search=("agent_id", "name", "environment", "policy_id"),
                order=("name COLLATE NOCASE, agent_id", "name COLLATE NOCASE DESC, agent_id DESC"),
                environment="environment",
                status="""CASE WHEN status <> 'active' THEN 'inactive'
                               WHEN paused THEN 'paused'
                               WHEN key_digest IS NULL THEN 'unissued' ELSE 'active' END""",
            )

    def agent(self, agent_id: str) -> AgentAccess:
        with closing(self._connect()) as db:
            row = db.execute(_SELECT + " WHERE a.agent_id=?", (self.scope, agent_id)).fetchone()
            return AgentAccess(**row)

    def authenticate(self, digest: str) -> AgentAccess | None:
        with closing(self._connect()) as db:
            row = db.execute(_SELECT + " WHERE g.key_digest=?", (self.scope, digest)).fetchone()
        agent = AgentAccess(**row) if row else None
        return agent if agent and agent.active else None

    def update(
        self,
        agent_id: str,
        revision: int,
        actor: Principal,
        operation: str,
        grants: dict[str, Any] | None = None,
    ) -> str | None:
        key = None
        if operation == "issue":
            key = "sq_mcp_" + secrets.token_urlsafe(32)
            field, value = "key_digest", sha256_hex(key)
        elif operation == "revoke":
            field, value = "key_digest", None
        elif operation in ("pause", "resume"):
            field, value = "paused", int(operation == "pause")
        elif operation == "permissions" and grants is not None:
            field, value = "permissions", json.dumps(grants, sort_keys=True)
        else:
            raise ValueError("unsupported gateway operation")

        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._write(db, agent_id, revision, actor, operation, field, value, grants)
        return key

    def _write(self, db, agent_id, revision, actor, operation, field, value, grants):
        if not db.execute("SELECT 1 FROM agents WHERE agent_id=?", (agent_id,)).fetchone():
            raise LookupError("agent not found")
        db.execute(
            "INSERT OR IGNORE INTO mcp_access(scope,agent_id) VALUES (?,?)",
            (self.scope, agent_id),
        )
        changed = db.execute(
            f"UPDATE mcp_access SET {field}=?, revision=revision+1 "
            "WHERE scope=? AND agent_id=? AND revision=?",
            (value, self.scope, agent_id, revision),
        )
        if changed.rowcount != 1:
            raise StaleRevision
        db.execute(
            "INSERT INTO audit_log (team_id,actor_user_id,actor_username,action,"
            "resource_type,resource_id,details_json,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                actor.team_id,
                actor.user_id,
                actor.username,
                f"mcp.{operation}",
                "agent",
                agent_id,
                json.dumps({"revision": revision + 1, "grants": grants}),
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    def batch_rule(
        self,
        actor: Principal,
        snapshots: dict[str, str],
        tool: str,
        signature: str,
        decision: Decision,
        commit: bool,
    ) -> list[dict]:
        """Preview or atomically change one tool, preserving all other stored grants."""
        changes = []
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if commit else "BEGIN")
            for agent_id, snapshot in snapshots.items():
                row = db.execute(_SELECT + " WHERE a.agent_id=?", (self.scope, agent_id)).fetchone()
                if not row:
                    raise StaleRevision
                agent = AgentAccess(**row)
                if agent.snapshot != snapshot:
                    raise StaleRevision
                grants = json.loads(agent.permissions or "{}")
                if decision == Decision.BLOCK:
                    grants.pop(tool, None)
                else:
                    grants[tool] = {"decision": decision.value, "fingerprint": signature}
                proposed = replace(agent, permissions=json.dumps(grants, sort_keys=True))
                changed = agent.configured(tool, signature) != decision
                changes.append(
                    {
                        "agent_id": agent_id,
                        "name": agent.name,
                        "environment": agent.environment,
                        "before": agent.configured(tool, signature),
                        "after": decision,
                        "effective": proposed.effective(tool, signature),
                        "changed": changed,
                    }
                )
                if commit and changed:
                    self._write(
                        db,
                        agent_id,
                        agent.revision or 0,
                        actor,
                        "permissions",
                        "permissions",
                        proposed.permissions,
                        grants,
                    )
        return changes
