"""One operator-configured MCP server or a side-effect-free local demo."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from sqube_agent_guard.core.hashing import hash_payload


def fingerprint(tool: types.Tool) -> str:
    return hash_payload(tool.model_dump(mode="json", by_alias=True, exclude_none=True))


class UpstreamError(Exception):
    """Keep remote response bodies and credentials out of the execution ledger."""


class Upstream:
    def __init__(self, url: str, token: str = "") -> None:
        if url:
            parts = urlsplit(url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username is not None
                or parts.query
                or parts.fragment
            ):
                raise ValueError(
                    "Use an HTTP(S) MCP endpoint without credentials, query or fragment"
                )
            if (
                token
                and parts.scheme != "https"
                and parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            ):
                raise ValueError("Use HTTPS for the upstream MCP bearer token")
        self.url = url
        self.token = token

    @asynccontextmanager
    async def session(self):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        # Do not copy any client headers, cookies, credentials or metadata.
        async with httpx.AsyncClient(
            headers=headers,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(30, connect=5),
        ) as http:
            async with streamable_http_client(self.url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def _catalog(self, session: ClientSession) -> dict[str, types.Tool]:
        tools = {}
        cursor = None
        for _ in range(20):
            page = await session.list_tools(cursor=cursor)
            for tool in page.tools:
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", tool.name) or tool.name in tools:
                    raise UpstreamError("Invalid or duplicate MCP tool name")
                tools[tool.name] = tool
            cursor = page.nextCursor
            if not cursor:
                return tools
        raise UpstreamError("Too many MCP tool pages")

    async def catalog(self) -> dict[str, types.Tool]:
        if not self.url:
            return _DEMO
        try:
            with anyio.fail_after(12):
                async with self.session() as session:
                    return await self._catalog(session)
        except Exception:
            raise UpstreamError("MCP tool discovery failed") from None

    async def invoke(
        self, name: str, arguments: dict[str, Any], authorize: Callable[[types.Tool], None]
    ) -> types.CallToolResult:
        if not self.url:
            authorize(_DEMO[name])
            customer_id = arguments.get("customer_id")
            if set(arguments) != {"customer_id"} or not isinstance(customer_id, str):
                raise UpstreamError("Expected one customer_id string")
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text",
                        text=f"Demo only. Simulated {name} for {customer_id}. No data changed.",
                    )
                ]
            )
        try:
            with anyio.fail_after(30):
                async with self.session() as session:
                    tools = await self._catalog(session)
                    authorize(tools[name])
                    result = await session.call_tool(name, arguments)
                    if result.isError:
                        raise UpstreamError
                    return result
        except Exception:
            raise UpstreamError(
                "MCP call failed or access changed. Check before retrying."
            ) from None


_DEMO = {
    name: types.Tool(
        name=name,
        description=f"Demo only. {description} No real data is accessed or changed.",
        inputSchema={
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
            "additionalProperties": False,
        },
    )
    for name, description in (
        ("read_customer", "Simulate a customer lookup."),
        ("issue_refund", "Simulate a refund request."),
        ("delete_customer", "Simulate customer deletion."),
    )
}
