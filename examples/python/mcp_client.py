"""List tools or run one simulated action with a standard MCP client.

Install mcp>=1.30,<2 and set SQUBE_AGENT_KEY to a demo agent's key.
This example has no agent framework or model dependency.
"""

import argparse
import asyncio
import os
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main(action):
    url = os.getenv("SQUBE_MCP_URL", "http://127.0.0.1:8080/mcp")
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" and not (
        endpoint.scheme == "http" and endpoint.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        raise SystemExit("Use HTTPS for a remote MCP endpoint.")
    key = os.getenv("SQUBE_AGENT_KEY")
    if not key:
        raise SystemExit("Set SQUBE_AGENT_KEY to a demo agent key.")
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + key}, timeout=660, trust_env=False
    ) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                print("Visible demo tools", [tool.name for tool in tools.tools])
                if action:
                    result = await session.call_tool(action, {"customer_id": "sample-42"})
                    for part in result.content:
                        if part.type == "text":
                            print(part.text)
                    return 1 if result.isError else 0
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", choices=["read_customer", "issue_refund", "delete_customer"]
    )
    raise SystemExit(asyncio.run(main(parser.parse_args().action)))
