from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_CLOCK_SKEW_SECONDS = 60


class PendingSsoLogins:
    """Logins waiting for their callback. Each works once and only in the browser that started it."""

    def __init__(self, ttl_seconds: int = 600, max_pending: int = 10_000) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_pending = max_pending
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(self, provider_id: str) -> dict[str, Any]:
        login = {
            "provider_id": provider_id,
            "state": secrets.token_urlsafe(32),
            "browser": secrets.token_urlsafe(32),
            "nonce": secrets.token_urlsafe(32),
            "code_verifier": secrets.token_urlsafe(48),
            "expires": time.monotonic() + self.ttl_seconds,
        }
        with self._lock:
            now = time.monotonic()
            # Insertion order is expiry order.
            while self._pending:
                oldest = next(iter(self._pending))
                if self._pending[oldest]["expires"] > now and len(self._pending) < self.max_pending:
                    break
                del self._pending[oldest]
            self._pending[login["state"]] = login
        return login

    def finish(
        self, provider_id: str, state: str | None, browser: str | None
    ) -> dict[str, Any] | None:
        with self._lock:
            login = self._pending.get(state or "")
            # A callback from another browser must not use up the login of the right one.
            if (
                not login
                or login["provider_id"] != provider_id
                or not secrets.compare_digest(login["browser"].encode(), (browser or "").encode())
            ):
                return None
            del self._pending[login["state"]]
        return login if login["expires"] > time.monotonic() else None


def _require_https(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and not (
        parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS
    ):
        # The ID token is trusted because it comes straight from the provider over TLS.
        raise ValueError("OIDC endpoints must use https")
    return url


def oidc_authorize_url(provider: dict[str, Any], redirect_uri: str, login: dict[str, Any]) -> str:
    cfg = provider["config"]
    issuer = cfg["issuer"].rstrip("/")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(login["code_verifier"].encode()).digest()
    ).rstrip(b"=")
    params = {
        "client_id": cfg["client_id"],
        "response_type": "code",
        "scope": cfg.get("scope") or "openid profile email",
        "redirect_uri": redirect_uri,
        "state": login["state"],
        "nonce": login["nonce"],
        "code_challenge": challenge.decode(),
        "code_challenge_method": "S256",
    }
    return f"{_require_https(issuer)}/authorize?{urllib.parse.urlencode(params)}"


def oidc_exchange_code(
    provider: dict[str, Any], code: str, redirect_uri: str, login: dict[str, Any]
) -> dict[str, Any]:
    cfg = provider["config"]
    issuer = cfg["issuer"].rstrip("/")
    token_url = _require_https(cfg.get("token_endpoint") or f"{issuer}/token")
    client_id = cfg["client_id"]
    client_secret = cfg.get("_client_secret") or cfg.get("client_secret")
    if not client_secret:
        raise ValueError("OIDC client secret not configured")

    body = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": login["code_verifier"],
        }
    ).encode()
    req = urllib.request.Request(
        token_url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode())
    id_token = payload.get("id_token")
    if not id_token:
        raise ValueError("missing id_token")
    claims = _read_claims(id_token)
    _check_claims(claims, client_id, login["nonce"])
    username = claims.get("preferred_username") or claims.get("email") or claims["sub"]
    return {
        "issuer": claims["iss"],
        "subject": claims["sub"],
        "username": str(username),
        "email": claims.get("email"),
        "claims": claims,
    }


def _read_claims(id_token: str) -> dict[str, Any]:
    """Payload only. OIDC Core 3.1.3.7 allows TLS to the token endpoint in place of the signature."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise ValueError("invalid id_token")
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError as exc:
        raise ValueError("invalid id_token") from exc
    if not isinstance(claims, dict):
        raise ValueError("invalid id_token")
    return claims


def _check_claims(claims: dict[str, Any], client_id: str, nonce: str) -> None:
    for name in ("iss", "sub"):
        if not isinstance(claims.get(name), str) or not claims[name]:
            raise ValueError(f"id_token has no {name}")
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if client_id not in audiences or claims.get("azp", client_id) != client_id:
        raise ValueError("id_token was issued for another client")
    if len(audiences) > 1 and "azp" not in claims:
        raise ValueError("id_token was issued for another client")
    expires = claims.get("exp")
    if (
        isinstance(expires, bool)
        or not isinstance(expires, (int, float))
        or expires + _CLOCK_SKEW_SECONDS < time.time()
    ):
        raise ValueError("id_token has expired")
    if not secrets.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
        raise ValueError("id_token belongs to another login")
