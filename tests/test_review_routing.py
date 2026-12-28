"""Human routing applies to server decisions, independently of the calling framework."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from sqube_agent_guard.control_plane.api import create_app, default_store
from sqube_agent_guard.control_plane.webhooks import WebhookStore, sign_webhook_payload
from tests.control_plane_helpers import setup_and_login

ASSIGN = "/api/v1/agents/support/assignment"
HEAD = "X-Sqube-CSRF-Token"
DEST = "/api/v1/webhooks/destinations"


def wait_for(fn):
    for _ in range(150):
        result = fn()
        if result:
            return result
        time.sleep(0.04)
    raise AssertionError("Expected state was never observed")


def login(c, username):
    r = c.post("/api/v1/auth/login", json={"username": username, "password": "secret-pass"})
    assert r.is_success, r.text
    c.headers[HEAD] = r.json()["csrf_token"]


def member(c, name, role, email=None):
    return c.post(
        "/api/v1/admin/teams/sq_team_default/members",
        json={"username": name, "role": role, "email": email, "password": "secret-pass"},
    )


def register(c):
    c.headers[HEAD] = setup_and_login(c, password="secret-pass")
    for user, role in (("owner", "viewer"), ("sam", "operator"), ("rea", "operator")):
        assert member(c, user, role, user + "@example.test").is_success
    assert c.post(
        "/api/v1/agents", json={"agent_id": "support", "name": "Customer care", "runtime": "custom"}
    ).is_success


def route(c, **kwargs):
    return c.put(
        ASSIGN,
        json={
            "owner": "owner",
            "reviewer": "sam",
            "email_owner": True,
            "email_reviewer": True,
            "revision": 0,
            **kwargs,
        },
    )


@pytest.fixture
def store(tmp_path, monkeypatch):
    for key in (
        "SQUBE_ADMIN_PASSWORD",
        "SQUBE_MCP_DEMO",
        "SQUBE_MCP_UPSTREAM_URL",
        "SQUBE_SMTP_HOST",
        "SQUBE_SMTP_USERNAME",
        "SQUBE_SMTP_PASSWORD",
        "SQUBE_SMTP_PORT",
        "SQUBE_SMTP_FROM",
        "SQUBE_SMTP_SECURITY",
        "SQUBE_PUBLIC_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    return default_store(str(tmp_path))


def test_people_and_privileges(store):
    with TestClient(create_app(store)) as c:
        register(c)
        assert route(c, reviewer="owner").status_code == 400
        assert route(c, owner="unknown").status_code == 400
        assert route(c, reviewer="admin").status_code == 400
        assert c.put(ASSIGN, json={"revision": 0}, headers={HEAD: "no"}).status_code == 403
        assert route(c).is_success
        assert route(c).status_code == 409
        assert member(c, "sam", "viewer").status_code == 400
        assert member(c, "owner", "viewer", "invalid\naddress@example.test").status_code == 400
        assert c.get("/api/v1/dashboard/agents?q=sam").json()["total"] == 1
        assert c.get("/api/v1/dashboard/audit?q=agent.assigned").json()["total"] == 1
        assert (
            c.post(
                DEST,
                json={
                    "secret": "s",
                    "url": "http://example.test/x",
                    "event_types": ["approval.required"],
                },
            ).status_code
            == 400
        )
        login(c, "sam")
        assert route(c, revision=1).status_code == 403
        for path in (
            ASSIGN,
            "/api/v1/admin/people",
            "/api/v1/dashboard/deliveries",
            "/api/v1/admin/notifications",
            DEST,
        ):
            assert c.get(path).status_code == 403
        assert "@example.test" not in c.get("/api/v1/dashboard/agents").text


def pending(store, approval):
    from sqube_agent_guard.execution.context import ExecutionContext
    from sqube_agent_guard.execution.engine import ExecutionEngine
    from sqube_agent_guard.exceptions import SqubeApprovalPendingError
    from sqube_agent_guard.identity.models import AgentIdentity
    from sqube_agent_guard.models import Decision
    from sqube_agent_guard.policy.engine import CallablePolicy

    engine = ExecutionEngine(
        policy=CallablePolicy(lambda *args, **kwargs: Decision.REQUIRE_APPROVAL),
        store=store.ledger,
        approval_mode="deferred",
        approval_timeout_seconds=90,
    )
    ctx = ExecutionContext(
        execution_id=approval,
        agent=AgentIdentity(agent_id="support"),
        action="custom.send",
        resource="test",
        parameters={"secret": "never-send"},
    )
    with pytest.raises(SqubeApprovalPendingError) as exc:
        engine.run_controlled(ctx, lambda: 1)
    return exc.value.approval_id


def test_shared_ledger_reassignment_and_retry(store, monkeypatch):
    # No gateway or framework installed in the request path.
    app = create_app(store)
    c = TestClient(app)
    register(c)
    assert route(c).is_success
    notices = app.state.notifications
    approval = pending(store, "sdk-request")
    with closing(notices.connect()) as db:
        hooks = WebhookStore(db)
        notices.collect(db)
        queued = db.execute("SELECT * FROM review_deliveries").fetchone()
        assert queued["destination"] == "sam"
        assert route(c, revision=1, reviewer="rea").is_success
        notices.collect(db)
        notices.deliver(db, hooks, queued)
        assert (
            db.execute(
                "SELECT status FROM review_deliveries WHERE id=?", (queued["id"],)
            ).fetchone()[0]
            == "skipped"
        )
        job = db.execute("SELECT * FROM review_deliveries WHERE destination='rea'").fetchone()
        notices.mail.ready = True

        def fail(*args):
            raise OSError("never-send")

        monkeypatch.setattr(notices.mail, "send", fail)
        for _ in range(3):
            job = db.execute("SELECT * FROM review_deliveries WHERE id=?", (job["id"],)).fetchone()
            notices.deliver(db, hooks, job)
        logged = c.get("/api/v1/dashboard/deliveries?status=failed")
        assert logged.json()["items"][0]["attempts"] == 3 and "never-send" not in logged.text
        login(c, "sam")
        assert c.post(f"/api/v1/approvals/{approval}/grant", json={}).status_code == 403
        login(c, "rea")
        assert c.post(f"/api/v1/approvals/{approval}/deny", json={}).is_success
        notices.collect(db)
        owner = db.execute("SELECT * FROM review_deliveries WHERE destination='owner'").fetchone()
        assert owner["event"] == "approval.denied"
        notices.collect(db)
        assert db.execute("SELECT count(*) FROM review_deliveries").fetchone()[0] == 3


def test_mcp_route_signed_webhooks_and_smtp(store, monkeypatch):
    pytest.importorskip("mcp")
    from tests.test_mcp_gateway import edit, rpc

    monkeypatch.setenv("SQUBE_MCP_DEMO", "1")
    monkeypatch.setenv("SQUBE_PUBLIC_URL", "https://dashboard.example.test")
    monkeypatch.setenv("SQUBE_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SQUBE_SMTP_FROM", "alerts@example.test")
    emails, posts = [], []

    class SMTP:
        def __init__(self, host, port, timeout):
            assert host == "smtp.example.test" and port == 587
            self.secure = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def starttls(self, context):
            self.secure = context.check_hostname

        def send_message(self, msg):
            assert self.secure
            emails.append(msg)

    monkeypatch.setattr("smtplib.SMTP", SMTP)

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            posts.append((self.path, self.headers["Sqube-Signature"], body))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Receiver) as server, TestClient(create_app(store)) as c:
        Thread(target=server.serve_forever, daemon=True).start()
        register(c)
        assert route(c).is_success
        c.post("/api/v1/agents", json={"agent_id": "other", "name": "Other"})
        for agent_id in ("support", "other", "paused"):
            r = c.post(
                DEST,
                json={
                    "secret": "never-send-signature",
                    "url": f"http://127.0.0.1:{server.server_port}/{agent_id}",
                    "agent_id": agent_id if agent_id != "paused" else None,
                    "event_types": ["approval.required", "approval.granted"],
                },
            )
            assert r.is_success and "secret" not in r.text
            if agent_id == "paused":
                assert c.patch(
                    DEST + "/" + r.json()["destination_id"], json={"enabled": False}
                ).is_success
        key = edit(c, "support", "issue").json()["key"]
        assert edit(
            c, "support", "permissions", permissions={"issue_refund": "REQUIRE_APPROVAL"}
        ).is_success
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(rpc, c, key, "issue_refund")
            try:
                wait_for(lambda: len(emails) == len(posts) == 1)
                item = c.get("/api/v1/approvals/pending").json()[0]
                assert item["review"] is None and not item["can_decide"]
                approval = item["approval_id"]
                url = f"https://dashboard.example.test/#approval={approval}"
                assert emails[0]["To"] == "sam@example.test" and url in emails[0].get_content()
                assert json.loads(posts[0][2])["data"]["dashboard_url"] == url
                path = f"/api/v1/approvals/{approval}"
                for name in ("admin", "rea", "owner"):
                    login(c, name)
                    item = c.get("/api/v1/dashboard/approvals").json()["items"][0]
                    assert not item["can_decide"] and not item["review"]
                    for choice in ("grant", "deny"):
                        assert c.post(path + "/" + choice, json={}).status_code == 403
                login(c, "sam")
                assert c.get("/api/v1/dashboard/approvals?status=mine").json()["total"] == 1
                assert c.get("/api/v1/dashboard/approvals?status=shared").json()["total"] == 0
                allowed = c.get("/api/v1/dashboard/approvals").json()["items"][0]
                assert allowed["can_decide"] and "C-42" in allowed["review"]
                assert c.post(path + "/grant", json={}).is_success
                assert not call.result(timeout=4).json()["result"]["isError"]
            finally:
                if not call.done():
                    login(c, "admin")
                    edit(c, "support", "pause")
        wait_for(lambda: len(emails) == len(posts) == 2)
        assert emails[1]["To"] == "owner@example.test" and "#execution=" in emails[1].get_content()
        assert json.loads(posts[1][2])["data"]["decided_by"] == "sam"
        for path, sig, body in posts:
            ts, mac = sig.split(",")
            assert path == "/support" and mac == "v1=" + sign_webhook_payload(
                "never-send-signature", ts[2:], body
            )
            assert b"C-42" not in body and key.encode() not in body and b"@example.test" not in body
        assert all("C-42" not in m.get_content() for m in emails)
        server.shutdown()


def test_reviewer_membership_and_team_selection(store):
    with TestClient(create_app(store)) as c:
        register(c)
        other = c.post("/api/v1/admin/teams", json={"name": "Ops"}).json()["team_id"]
        assert c.post(
            f"/api/v1/admin/teams/{other}/members", json={"username": "owner", "role": "operator"}
        ).is_success
        assert route(c, reviewer="owner").is_success
        store.identity.upsert_sso_provider(
            {"provider_id": "idp", "protocol": "oidc", "display_name": "IdP"}, {}
        )
        store.identity.link_sso_identity("idp", "https://idp.test", "owner-1", "owner", {})
        store.identity.provision_sso_user(
            "idp", "https://idp.test", "owner-1", "owner", None, other, "viewer"
        )
        login(c, "owner")
        assert c.post("/api/v1/auth/team", json={"team_id": "not-a-member"}).status_code == 403
        assert (
            c.post(
                "/api/v1/auth/team", json={"team_id": other}, headers={HEAD: "wrong"}
            ).status_code
            == 403
        )
        assert c.post("/api/v1/auth/team", json={"team_id": other}).is_success
        assert c.get("/api/v1/auth/me").json()["role"] == "operator"


def test_no_smtp_and_restart(store):
    app = create_app(store)
    c = TestClient(app)
    register(c)
    assert route(c).is_success
    assert not c.get("/api/v1/admin/notifications").json()["smtp_ready"]
    pending(store, "sdk-pending")
    with closing(app.state.notifications.connect()) as db:
        app.state.notifications.collect(db)
    with TestClient(create_app(store)) as reopened:
        login(reopened, "admin")
        deliveries = wait_for(
            lambda: reopened.get("/api/v1/dashboard/deliveries?status=skipped").json()["items"]
        )
        assert len(deliveries) == 1
        assert deliveries[0]["last_error"] == "Configure SMTP and dashboard URL"
        assert reopened.get("/api/v1/dashboard/approvals").json()["total"] == 1
