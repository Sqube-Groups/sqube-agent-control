"""SSO against a pretend provider where people choose their own username, as at many real ones."""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from sqube_agent_guard.control_plane.api import create_app
from sqube_agent_guard.control_plane.sso_oidc import PendingSsoLogins, oidc_authorize_url
from sqube_agent_guard.control_plane.store import ControlPlaneStore

CSRF = "X-Sqube-CSRF-Token"
PASSWORD = "admin-secret"


def encode(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


@pytest.fixture
def idp():
    class Idp(BaseHTTPRequestHandler):
        claims: dict = {}
        requests: list = []

        def do_POST(self):
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            type(self).requests.append(form)
            token = f"{encode({'alg': 'RS256'})}.{encode(type(self).claims)}.signature"
            body = json.dumps({"id_token": token}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    Idp.requests = []
    server = HTTPServer(("127.0.0.1", 0), Idp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Idp.url = f"http://127.0.0.1:{server.server_port}"
    yield Idp
    server.shutdown()
    server.server_close()


@pytest.fixture
def app(tmp_path, monkeypatch, idp):
    monkeypatch.setenv("SQUBE_ADMIN_PASSWORD", PASSWORD)
    store = ControlPlaneStore(
        plane_db_path=str(tmp_path / "plane.sqlite3"), ledger_path=str(tmp_path / "ledger.sqlite3")
    )
    store.identity.upsert_sso_provider(
        {
            "provider_id": "idp",
            "protocol": "oidc",
            "display_name": "IdP",
            "enabled": True,
            "config": {"issuer": idp.url, "client_id": "sqube", "client_secret": "s"},
        },
        {},
    )
    return create_app(store)


def begin(client) -> dict[str, str]:
    res = client.get("/api/v1/auth/sso/idp/start", follow_redirects=False)
    assert res.status_code == 307
    return {k: v[0] for k, v in parse_qs(urlsplit(res.headers["location"]).query).items()}


def end(client, idp, asked, **changes):
    now = int(time.time())
    claims = {
        "iss": idp.url,
        "sub": "subject-1",
        "aud": "sqube",
        "exp": now + 300,
        "nonce": asked.get("nonce"),
        "preferred_username": "mallory",
    }
    claims.update(changes)
    idp.claims = {k: v for k, v in claims.items() if v is not None}
    return client.get(
        "/api/v1/auth/sso/idp/callback",
        params={"code": "c", "state": asked["state"]},
        follow_redirects=False,
    )


def sso(client, idp, **claims):
    return end(client, idp, begin(client), **claims)


def me(client):
    return client.get("/api/v1/auth/me")


def admin(app):
    client = TestClient(app)
    res = client.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD})
    client.headers[CSRF] = res.json()["csrf_token"]
    return client


@pytest.mark.parametrize(
    "claims", [{"preferred_username": "admin"}, {"preferred_username": None, "email": "admin"}]
)
def test_a_chosen_username_does_not_open_an_existing_account(app, idp, claims):
    client = TestClient(app)
    res = sso(client, idp, **claims)
    assert me(client).status_code == 401
    assert res.status_code == 409


def test_a_chosen_username_does_not_open_another_sso_account(app, idp):
    first, second = TestClient(app), TestClient(app)
    assert sso(first, idp, preferred_username="ana", sub="ana-1").status_code == 307
    assert sso(second, idp, preferred_username="ana", sub="other").status_code == 409
    assert me(second).status_code == 401


def test_same_subject_keeps_the_account_when_the_username_changes(app, idp):
    client = TestClient(app)
    assert sso(client, idp, preferred_username="ana").status_code == 307
    assert me(client).json()["role"] == "viewer"
    # Now called like the administrator, still the same person with the same rights.
    assert sso(client, idp, preferred_username="admin").status_code == 307
    assert (me(client).json()["username"], me(client).json()["role"]) == ("ana", "viewer")


def test_subjects_of_different_issuers_are_different_people(app, idp):
    assert sso(TestClient(app), idp, preferred_username="ana").status_code == 307
    other = TestClient(app)
    assert sso(other, idp, preferred_username="ben", iss="https://other.test").status_code == 307
    assert me(other).json()["username"] == "ben"


def test_administrator_links_an_account_from_before_the_upgrade(app, idp):
    boss = admin(app)
    identity = app.state.control_plane_store.identity
    identity.add_team_member("sq_team_default", "ana", "operator", "long-password", {})
    ana = TestClient(app)
    assert sso(ana, idp, preferred_username="ana").status_code == 409

    refused = next(e for e in boss.get("/api/v1/admin/audit").json() if e["action"] == "auth.sso_conflict")
    link = {**refused["details"], "provider_id": refused["resource_id"], "username": "ana"}
    path = "/api/v1/admin/sso/links"
    assert ana.post(path, json=link).status_code == 401
    assert boss.post(path, json=link, headers={CSRF: "wrong"}).status_code == 403
    assert boss.post(path, json={**link, "username": "nobody"}).status_code == 400
    assert boss.post(path, json={**link, "provider_id": "nothing"}).status_code == 400
    assert boss.post(path, json=link).status_code == 200
    assert boss.post(path, json={**link, "username": "admin"}).status_code == 400

    assert sso(ana, idp, preferred_username="ana").status_code == 307
    assert me(ana).json()["role"] == "operator"


def test_callback_works_once_and_only_in_the_browser_that_started(app, idp):
    attacker, victim = TestClient(app), TestClient(app)
    asked = begin(attacker)
    assert end(victim, idp, asked).status_code == 400
    begin(victim)
    assert end(victim, idp, asked).status_code == 400
    assert me(victim).status_code == 401
    assert end(attacker, idp, asked).status_code == 307
    assert end(attacker, idp, asked).status_code == 400


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-app"},
        {"aud": ["sqube", "another-app"]},
        {"azp": "another-app"},
        {"exp": 1},
        {"exp": None},
        {"nonce": "another-login"},
        {"nonce": None},
        {"sub": None},
        {"sub": ""},
        {"iss": None},
    ],
)
def test_wrong_id_tokens_are_refused(app, idp, claims):
    client = TestClient(app)
    assert sso(client, idp, **claims).status_code == 400
    assert me(client).status_code == 401


def test_code_exchange_sends_the_pkce_verifier(app, idp):
    client = TestClient(app)
    asked = begin(client)
    assert asked["code_challenge_method"] == "S256"
    assert end(client, idp, asked).status_code == 307
    assert len(idp.requests[-1]["code_verifier"][0]) >= 43


def test_disabled_provider_and_plain_http_are_refused(app, idp):
    client = TestClient(app)
    asked = begin(client)
    identity = app.state.control_plane_store.identity
    provider = {"provider_id": "idp", "protocol": "oidc", "display_name": "IdP"}
    config = {"issuer": idp.url, "client_id": "sqube"}
    identity.upsert_sso_provider({**provider, "enabled": False, "config": config}, {})
    assert end(client, idp, asked).status_code == 404
    with pytest.raises(ValueError, match="https"):
        oidc_authorize_url(
            {"config": {**config, "issuer": "http://idp.test"}}, "x", PendingSsoLogins().start("idp")
        )


def test_pending_logins_expire_and_stay_bounded():
    logins = PendingSsoLogins(max_pending=2)
    old, *_, last = [logins.start("idp") for _ in range(3)]
    assert logins.finish("idp", old["state"], old["browser"]) is None
    assert logins.finish("other", last["state"], last["browser"]) is None
    assert logins.finish("idp", last["state"], None) is None
    assert logins.finish("idp", last["state"], last["browser"])
    late = PendingSsoLogins(ttl_seconds=0)
    login = late.start("idp")
    assert late.finish("idp", login["state"], login["browser"]) is None
