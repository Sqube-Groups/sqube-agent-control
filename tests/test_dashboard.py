"""The dashboard queries the whole fleet without changing legacy list responses."""

from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from sqube_agent_guard.control_plane.api import create_app, default_store
from tests.control_plane_helpers import setup_and_login


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("SQUBE_MCP_UPSTREAM_URL", raising=False)
    monkeypatch.delenv("SQUBE_MCP_DEMO", raising=False)
    store = default_store(str(tmp_path))
    with TestClient(create_app(store)) as c:
        c.headers["X-Sqube-CSRF-Token"] = setup_and_login(c)
        yield c


def test_agent_search_across_pages_and_stable_order(client):
    db = client.app.state.control_plane_store._conn
    with db:
        db.executemany(
            """INSERT INTO agents(agent_id,name,environment,status,created_at,updated_at)
               VALUES (?, 'Same name', ?, 'active', 'now', 'now')""",
            [(f"a_{i:03d}", "demo" if i % 2 else "test") for i in range(117)],
        )
    url = "/api/v1/dashboard/agents"
    assert len(client.get("/api/v1/agents").json()) == 100
    page = client.get(url, params=dict(page=5, page_size=25)).json()
    assert page["total"] == 117 and len(page["items"]) == 17
    assert page["items"][0]["agent_id"] == "a_100"
    assert page["environments"] == ["demo", "test"]
    assert client.get(url + "?page=999&page_size=25").json() == page
    assert client.get(url + "?sort=reverse").json()["items"][0]["agent_id"] == "a_116"
    assert client.get(url + "?q=A_11&environment=test").json()["total"] == 4
    assert client.get(url, params={"q": "%"}).json()["total"] == 0
    for bad in ("page=0", "page_size=101", "page_size=-1", "sort=unknown"):
        assert client.get(f"{url}?{bad}").status_code == 422
    assert (
        client.post(
            "/api/v1/agents?create_only=true", json={"agent_id": "a_001", "name": "Overwrite"}
        ).status_code
        == 409
    )
    assert client.get("/api/v1/agents/a_001").json()["name"] == "Same name"


def test_dashboard_filters_after_deduplicating_executions(client):
    store = client.app.state.control_plane_store
    with store.ledger._conn as ledger:
        ledger.execute("""INSERT INTO execution_records(execution_id,created_at,agent_id,action,
            parameters_hash,decision,policy_id,status)
            VALUES('dup','2025','support','mcp.tool.read','hash','ALLOW','policy','EXECUTING')""")
    with store._conn as db:
        db.executemany(
            """INSERT INTO cp_executions(execution_id,agent_id,action,status,created_at,updated_at)
               VALUES(?, 'support', 'mcp.tool.read', 'SUCCEEDED', '2025', '2026')""",
            [("dup",), ("other",)],
        )
    url = "/api/v1/dashboard/executions"
    page = client.get(url + "?page_size=1&page=2&status=SUCCEEDED&q=support").json()
    assert page["total"] == 2 and page["items"][0]["execution_id"] == "other"
    assert client.get(url + "?status=EXECUTING").json()["total"] == 0


def test_dashboard_authorization_and_columns(client):
    team = client.get("/api/v1/admin/teams").json()[0]["team_id"]
    members = f"/api/v1/dashboard/teams/{team}/members"
    assert client.get(members + "?status=administrator").json()["items"][0]["username"] == "admin"
    assert client.get("/api/v1/dashboard/approvals").json()["items"] == []
    assert client.post("/api/v1/policies", json={"policy_id": "demo", "bundle": {}}).is_success
    policies = client.get("/api/v1/dashboard/policies?status=active").json()
    assert policies["total"] == 1
    assert "bundle_json" not in policies["items"][0]
    assert "details_json" not in client.get("/api/v1/dashboard/audit").json()["items"][0]
    assert client.post(
        f"/api/v1/admin/teams/{team}/members",
        json={"username": "new", "role": "viewer", "password": "new-password"},
    ).is_success
    assert client.post(
        "/api/v1/auth/login", json={"username": "new", "password": "new-password"}
    ).is_success
    for path in (members, "/api/v1/dashboard/audit", "/api/v1/gateway"):
        assert client.get(path).status_code == 403
    assert client.get("/api/v1/dashboard/agents").is_success


def test_parallel_dashboard_refresh_keeps_session(client):
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(
            pool.map(
                client.get,
                [
                    "/api/v1/dashboard/agents",
                    "/api/v1/dashboard/policies",
                    "/api/v1/auth/me",
                ]
                * 12,
            )
        )
    assert all(response.is_success for response in responses)
