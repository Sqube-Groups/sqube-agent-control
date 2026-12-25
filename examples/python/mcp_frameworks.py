"""Run either framework's MCP client against the Sqube demo without a model key.

Use a separate SQUBE_AGENT_KEY for each agent. Point only at the demo gateway:
    python examples/python/mcp_frameworks.py openai read_customer
    python examples/python/mcp_frameworks.py langgraph issue_refund
"""

from __future__ import annotations

import argparse
import asyncio
import os
from typing import TypedDict


class Request(TypedDict):
    customer_id: str
    result: str


async def run_openai(url: str, headers: dict[str, str], action: str) -> None:
    from agents.mcp import MCPServerStreamableHttp

    async with MCPServerStreamableHttp(
        name="Sqube",
        params={"url": url, "headers": headers, "timeout": 90},
        client_session_timeout_seconds=90,
    ) as server:
        print("Visible tools", [t.name for t in await server.list_tools()])
        result = await server.call_tool(action, {"customer_id": "sample-42"})
        print(result.content[0].text)
        if result.isError:
            raise SystemExit(1)


async def run_langgraph(url: str, headers: dict[str, str], action: str) -> None:
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langgraph.graph import END, START, StateGraph

    client = MultiServerMCPClient(
        {
            "sqube": {
                "transport": "streamable_http",
                "url": url,
                "headers": headers,
                "timeout": 90,
            },
        },
        handle_tool_errors=False,
    )
    tools = {t.name: t for t in await client.get_tools()}
    print("Visible tools", list(tools))
    if action not in tools:
        raise SystemExit("This agent cannot see the requested tool.")

    async def execute(state: Request) -> dict:
        result = await tools[action].ainvoke({"customer_id": state["customer_id"]})
        return {"result": result}

    graph = StateGraph(Request)
    graph.add_node("run_tool", execute)
    graph.add_edge(START, "run_tool")
    graph.add_edge("run_tool", END)
    state = await graph.compile().ainvoke({"customer_id": "sample-42"})
    print(state["result"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("framework", choices=["openai", "langgraph"])
    parser.add_argument("action", choices=["read_customer", "issue_refund", "delete_customer"])
    args = parser.parse_args()
    run = run_openai if args.framework == "openai" else run_langgraph
    asyncio.run(
        run(
            os.getenv("SQUBE_MCP_URL", "http://127.0.0.1:8080/mcp"),
            {"Authorization": "Bearer " + os.environ["SQUBE_AGENT_KEY"]},
            args.action,
        )
    )
