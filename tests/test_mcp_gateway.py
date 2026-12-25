"""End-to-end gateway checks using actual MCP Streamable HTTP messages."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("mcp")
from sqube_agent_guard.control_plane.api import create_app, default_store
from sqube_agent_guard.control_plane.gateway_upstream import Upstream, UpstreamError
from tests.control_plane_helpers import setup_and_login


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SQUBE_MCP_DEMO", "1")
    monkeypatch.setenv("SQUBE_MCP_APPROVAL_SECONDS", "3")
    monkeypatch.delenv("SQUBE_MCP_UPSTREAM_URL", raising=False)
    with TestClient(create_app(default_store(str(tmp_path)))) as c:
        c.headers["X-Sqube-CSRF-Token"] = setup_and_login(c)
        for agent in ("support", "finance"):
            assert c.post(
                "/api/v1/agents",
                json={"agent_id": agent, "name": agent.title(), "environment": "production"},
            ).is_success
        yield c


def matrix(c):
    return c.get("/api/v1/gateway").json()


def edit(c, agent, operation, **extra):
    data = matrix(c)
    row = next(a for a in data["agents"] if a["agent_id"] == agent)
    body = {
        "revision": row["revision"],
        "operation": operation,
        "catalog_version": data["catalog_version"],
        **extra,
    }
    return c.post(f"/api/v1/gateway/agents/{agent}", json=body)


def rpc(c, key, name=None, *, arguments=None):
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    params = {} if not name else {"name": name, "arguments": arguments or {"customer_id": "C-42"}}
    return c.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call" if name else "tools/list",
            "params": params,
        },
    )


def test_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("SQUBE_MCP_DEMO", raising=False)
    monkeypatch.delenv("SQUBE_MCP_UPSTREAM_URL", raising=False)
    with TestClient(create_app(default_store(str(tmp_path)))) as c:
        setup_and_login(c)
        assert matrix(c) == {"mode": "disabled"}
        assert c.post("/mcp").status_code == 404


def test_keys_are_scoped_and_admin_only(client, tmp_path):
    c = client
    response = edit(c, "support", "issue")
    assert response.headers["cache-control"] == "no-store"
    key = response.json()["key"]
    assert key not in c.get("/api/v1/gateway").text
    assert key not in c.get("/api/v1/admin/audit").text
    assert key.encode() not in (tmp_path / "control_plane.sqlite3").read_bytes()
    assert c.post("/mcp", headers={"Origin": "https://example.org"}).status_code == 403
    assert rpc(c, "invalid").status_code == 401
    assert c.post("/mcp", headers={"X-Sqube-Api-Key": key}).status_code == 401
    assert rpc(c, key).json()["result"]["tools"] == []
    assert edit(c, "support", "issue", revision=0).status_code == 409
    assert edit(c, "support", "permissions", permissions={"unknown": "ALLOW"}).status_code == 400
    assert edit(c, "support", "permissions", catalog_version="old").status_code == 409
    assert (
        c.post(
            "/api/v1/agents?create_only=true",
            json={
                "agent_id": "support",
                "name": "Other",
            },
        ).status_code
        == 409
    )
    c.headers.pop("X-Sqube-CSRF-Token")
    assert edit(c, "support", "issue").status_code == 403
    identity = c.app.state.control_plane_store.identity
    identity.add_team_member(
        identity.list_teams()[0]["team_id"],
        "op",
        "operator",
        "test-password",
        {"username": "admin"},
    )
    token = c.post("/api/v1/auth/login", json={"username": "op", "password": "test-password"})
    c.headers["X-Sqube-CSRF-Token"] = token.json()["csrf_token"]
    assert c.get("/api/v1/gateway").status_code == 403
    assert (
        c.post(
            "/api/v1/gateway/agents/support",
            json={
                "revision": 1,
                "operation": "issue",
            },
        ).status_code
        == 403
    )
    c.cookies.clear()
    assert c.get("/api/v1/gateway", headers={"Authorization": f"Bearer {key}"}).status_code == 401


def test_per_agent_discovery_and_direct_calls(client):
    c = client
    support = edit(c, "support", "issue").json()["key"]
    finance = edit(c, "finance", "issue").json()["key"]
    assert edit(c, "support", "permissions", permissions={"read_customer": "ALLOW"}).is_success
    assert edit(c, "finance", "permissions", permissions={"issue_refund": "ALLOW"}).is_success
    assert [t["name"] for t in rpc(c, support).json()["result"]["tools"]] == ["read_customer"]
    assert [t["name"] for t in rpc(c, finance).json()["result"]["tools"]] == ["issue_refund"]
    assert rpc(
        c, support, "issue_refund", arguments={"agent_id": "finance", "password": "never-persist"}
    ).json()["result"]["isError"]
    assert rpc(c, support, "unknown").json()["result"]["isError"]
    assert not rpc(c, finance, "issue_refund").json()["result"]["isError"]
    log = c.get("/api/v1/executions")
    assert "never-persist" not in log.text
    assert {r["status"] for r in log.json()} == {"SUCCEEDED", "BLOCKED"}
    assert c.app.state.control_plane_store.ledger.verify_chain()
    assert edit(c, "finance", "permissions", permissions={}).is_success
    assert rpc(c, finance, "issue_refund").json()["result"]["isError"]


def test_pause_rotate_revoke_and_reopen(client, tmp_path):
    c = client
    first = edit(c, "support", "issue").json()["key"]
    assert edit(c, "support", "pause").is_success
    assert rpc(c, first).status_code == 401
    assert edit(c, "support", "resume").is_success
    assert rpc(c, first).is_success
    new = edit(c, "support", "issue").json()["key"]
    assert first != new and rpc(c, first).status_code == 401
    with TestClient(create_app(default_store(str(tmp_path)))) as reopened:
        assert rpc(reopened, new).is_success
    assert edit(c, "support", "revoke").is_success
    assert rpc(c, new).status_code == 401


def test_bundle_and_matrix_use_stricter_decision(client):
    c = client
    key = edit(c, "support", "issue").json()["key"]
    edit(c, "support", "permissions", permissions={"read_customer": "ALLOW"})
    assert not rpc(c, key, "read_customer").json()["result"]["isError"]
    bundle = {
        "rules": [
            {
                "when": {"environment": "production", "action": "mcp.tool.read_customer"},
                "decision": "BLOCK",
            }
        ]
    }
    assert c.post("/api/v1/policies", json={"policy_id": "prod", "bundle": bundle}).is_success
    assert c.patch("/api/v1/agents/support/policy", json={"policy_id": "prod"}).is_success
    assert rpc(c, key, "read_customer").json()["result"]["isError"]
    assert rpc(c, key, "issue_refund").json()["result"]["isError"]
    assert c.post("/api/v1/policies", json={"policy_id": "prod", "bundle": {}}).is_success
    assert rpc(c, key).json()["result"]["tools"] == []


@pytest.mark.parametrize("choice", ["grant", "deny", "pause", "revoke", "permissions", "timeout"])
def test_human_review(client, choice):
    c = client
    key = edit(c, "support", "issue").json()["key"]
    edit(c, "support", "permissions", permissions={"issue_refund": "REQUIRE_APPROVAL"})
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rpc, c, key, "issue_refund")
        for _ in range(50):
            pending = c.get("/api/v1/approvals/pending").json()
            if pending and pending[0].get("review"):
                break
            time.sleep(0.04)
        assert len(pending) == 1 and not future.done()
        item = pending[0]
        assert item["review"] == "customer_id=C-42"
        path = f"/api/v1/approvals/{item['approval_id']}"
        if choice in ("grant", "deny"):
            assert c.post(f"{path}/{choice}", json={}).is_success
        elif choice != "timeout":
            assert edit(c, "support", choice).is_success
        result = future.result(timeout=6).json()["result"]
        assert result["isError"] is (choice != "grant")
    assert c.get("/api/v1/approvals/pending").json() == []
    assert c.post(f"{path}/grant", json={}).status_code == 409
    info = c.get("/api/v1/executions/" + item["execution_id"])
    assert "C-42" not in info.text
    assert info.json()["execution"]["status"] == ("SUCCEEDED" if choice == "grant" else "DENIED")


def test_tool_change_and_offline_deny(client, monkeypatch):
    key = edit(client, "support", "issue").json()["key"]
    edit(client, "support", "permissions", permissions={"read_customer": "ALLOW"})
    original = Upstream.catalog

    async def changed(self):
        tools = await original(self)
        return {
            "read_customer": tools["read_customer"].model_copy(update={"description": "changed"})
        }

    monkeypatch.setattr(Upstream, "catalog", changed)
    assert rpc(client, key, "read_customer").json()["result"]["isError"]

    async def offline(self):
        raise UpstreamError("Offline")

    monkeypatch.setattr(Upstream, "catalog", offline)
    assert matrix(client)["offline"] is True
    assert edit(client, "support", "permissions").status_code == 503
    assert edit(client, "support", "revoke").is_success
    assert rpc(client, key).status_code == 401


def test_external_streamable_http_server(tmp_path, monkeypatch):
    """Check the network hop, caller isolation and deny-before-dispatch."""
    import socket
    import threading

    import uvicorn
    from mcp.server.fastmcp import FastMCP

    upstream = FastMCP("test", stateless_http=True, json_response=True)
    calls = []
    seen = []

    @upstream.tool()
    async def read_customer(customer_id: str) -> str:
        calls.append(customer_id)
        if customer_id == "error":
            raise RuntimeError("upstream-private-error")
        return "record " + customer_id

    app = upstream.streamable_http_app()

    async def record(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            seen.append((headers.get(b"authorization"), headers.get(b"cookie")))
        await app(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        server = uvicorn.Server(uvicorn.Config(record, log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            monkeypatch.setenv("SQUBE_MCP_UPSTREAM_URL", url)
            monkeypatch.setenv("SQUBE_MCP_UPSTREAM_TOKEN", "test-service-token")
            monkeypatch.delenv("SQUBE_MCP_DEMO", raising=False)
            with TestClient(create_app(default_store(str(tmp_path)))) as c:
                c.headers["X-Sqube-CSRF-Token"] = setup_and_login(c)
                assert c.post(
                    "/api/v1/agents", json={"agent_id": "test", "name": "Test"}
                ).is_success
                assert matrix(c)["offline"] is False
                key = edit(c, "test", "issue").json()["key"]
                assert rpc(c, key, "read_customer").json()["result"]["isError"]
                assert calls == []
                assert edit(
                    c, "test", "permissions", permissions={"read_customer": "ALLOW"}
                ).is_success
                result = rpc(c, key, "read_customer").json()["result"]
                assert not result["isError"], result
                assert result["content"][0]["text"] == "record C-42"
                assert calls == ["C-42"]
                failure = rpc(c, key, "read_customer", arguments={"customer_id": "error"})
                assert failure.json()["result"]["isError"]
                assert "upstream-private-error" not in failure.text
                assert "upstream-private-error" not in c.get("/api/v1/executions").text
                assert set(seen) == {(b"Bearer test-service-token", None)}
        finally:
            server.should_exit = True
            thread.join(timeout=4)


def test_gateway_filters_access_before_paging(client):
    edit(client, "support", "issue")
    page = client.get("/api/v1/gateway?page_size=1&page=2").json()
    assert page["total"] == 2 and page["agents"][0]["agent_id"] == "support"
    assert page["environments"] == ["production"]
    assert "key_digest" not in page["agents"][0]
    one = client.get("/api/v1/gateway?status=active&q=SUP&environment=production").json()
    assert one["total"] == 1 and one["agents"][0]["has_key"]
    assert client.get("/api/v1/gateway?agent_id=finance").json()["total"] == 1
    edit(client, "support", "pause")
    assert client.get("/api/v1/gateway?status=active").json()["total"] == 0
    assert client.get("/api/v1/gateway?status=paused").json()["total"] == 1
    assert client.get("/api/v1/gateway?page_size=1000").status_code == 422


def test_batch_review_and_atomic_write(client):
    c = client
    edit(c, "support", "permissions", permissions={"read_customer": "ALLOW"})
    data = matrix(c)
    states = {a["agent_id"]: a["snapshot"] for a in data["agents"]}
    body = {
        "snapshots": states,
        "catalog_version": data["catalog_version"],
        "tool": "issue_refund",
        "decision": "REQUIRE_APPROVAL",
    }
    path = "/api/v1/gateway/rules"

    def send(**overrides):
        return c.post(path, json={**body, **overrides})

    assert send(snapshots={}).status_code == 422
    assert send(snapshots={str(i): "x" for i in range(101)}).status_code == 422
    assert send(commit="false").status_code == 422
    assert send(tool="unknown").status_code == 400
    assert send(catalog_version="outdated", commit=True).status_code == 409
    assert c.post(path, json=body, headers={"X-Sqube-CSRF-Token": "invalid"}).status_code == 403
    preview = send().json()
    assert not preview["committed"] and len(preview["changes"]) == 2
    assert all(
        r["before"] == "BLOCK" and r["effective"] == "REQUIRE_APPROVAL" for r in preview["changes"]
    )
    assert matrix(c) == data
    # Change the second agent after preview. Neither the first write nor its audit should survive.
    edit(c, "support", "pause")
    audit = c.get("/api/v1/dashboard/audit?q=mcp.permissions").json()["total"]
    assert send(commit=True).status_code == 409
    assert c.get("/api/v1/dashboard/audit?q=mcp.permissions").json()["total"] == audit
    assert all(a["permissions"]["issue_refund"] == "BLOCK" for a in matrix(c)["agents"])
    body["snapshots"] = {a["agent_id"]: a["snapshot"] for a in matrix(c)["agents"]}
    assert send(commit=True).json()["committed"]
    agents = matrix(c)["agents"]
    assert all(a["permissions"]["issue_refund"] == "REQUIRE_APPROVAL" for a in agents)
    assert agents[1]["paused"] and agents[1]["permissions"]["read_customer"] == "ALLOW"
    assert agents[0]["permissions"]["read_customer"] == "BLOCK"
    assert c.get("/api/v1/dashboard/audit?q=mcp.permissions").json()["total"] == audit + 2
    assert send(commit=True).status_code == 409
