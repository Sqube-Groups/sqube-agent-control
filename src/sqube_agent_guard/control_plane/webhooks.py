from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib import request as urlrequest
from urllib.parse import urlsplit


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sign_webhook_payload(secret: str, timestamp: str, body: bytes) -> str:
    msg = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_endpoint(url: str) -> None:
    parts = urlsplit(url)
    if (
        not parts.hostname
        or parts.username is not None
        or parts.fragment
        or any(c.isspace() or ord(c) < 32 for c in url)
        or (
            parts.scheme != "https"
            and not (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"})
        )
    ):
        raise ValueError(
            "Use HTTPS or an HTTP loopback address without embedded credentials or fragments."
        )
    if parts.port == 0:
        raise ValueError("Invalid port")


class WebhookStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS webhook_destinations (
              destination_id TEXT PRIMARY KEY,
              url TEXT NOT NULL,
              secret TEXT NOT NULL,
              event_types TEXT NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS webhook_deliveries (
              delivery_id TEXT PRIMARY KEY,
              destination_id TEXT NOT NULL,
              event_key TEXT NOT NULL,
              status TEXT NOT NULL,
              attempts INTEGER NOT NULL,
              last_error TEXT,
              created_at TEXT NOT NULL,
              UNIQUE(destination_id, event_key)
            );
            """)

        if "agent_id" not in {
            r[1] for r in conn.execute("PRAGMA table_info(webhook_destinations)")
        }:
            conn.execute("ALTER TABLE webhook_destinations ADD COLUMN agent_id TEXT")
            conn.commit()

    def set_enabled(self, destination_id: str, enabled: bool) -> bool:
        cursor = self._conn.execute(
            "UPDATE webhook_destinations SET enabled=? WHERE destination_id=?",
            (enabled, destination_id),
        )
        self._conn.commit()
        return bool(cursor.rowcount)

    def add_destination(
        self, url: str, secret: str, event_types: list[str], agent_id: str | None = None
    ) -> dict[str, Any]:
        validate_endpoint(url)
        if not secret.strip() or not event_types:
            raise ValueError("Provide a signing secret and at least one event.")
        if (
            agent_id is not None
            and not self._conn.execute(
                "SELECT 1 FROM agents WHERE agent_id=?", (agent_id,)
            ).fetchone()
        ):
            raise ValueError("Unknown agent ID")
        dest_id = f"sq_wh_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        self._conn.execute(
            "INSERT INTO webhook_destinations (destination_id, url, secret, event_types, created_at, agent_id) "
            "VALUES (?,?,?,?,?,?)",
            (dest_id, url, secret, json.dumps(event_types), now, agent_id),
        )
        self._conn.commit()
        return {
            "destination_id": dest_id,
            "url": url,
            "agent_id": agent_id,
            "event_types": event_types,
            "created_at": now,
        }

    def list_destinations(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT destination_id, url, event_types, enabled, created_at, agent_id FROM webhook_destinations"
        ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "destination_id": r[0],
                    "url": r[1],
                    "event_types": json.loads(r[2]),
                    "enabled": bool(r[3]),
                    "created_at": r[4],
                    "agent_id": r[5],
                }
            )
        return out

    def deliver(
        self, event_type: str, payload: dict[str, Any], *, destination_id: str | None = None
    ) -> bool:
        rows = self._conn.execute(
            "SELECT destination_id, url, secret, event_types FROM webhook_destinations WHERE enabled=1 "
            "AND (agent_id IS NULL OR agent_id=?) AND (? IS NULL OR destination_id=?)",
            (payload.get("agent_id"), destination_id, destination_id),
        ).fetchall()
        event_key = (
            f"{payload.get('event_id') or payload.get('id') or uuid.uuid4().hex}:{event_type}"
        )
        delivered = True
        body = json.dumps(
            {
                "id": payload.get("delivery_id") or f"sq_del_{uuid.uuid4().hex[:12]}",
                "type": event_type,
                "timestamp": _utc_now(),
                "data": payload,
            },
            sort_keys=True,
        ).encode()
        ts = str(int(datetime.now(timezone.utc).timestamp()))
        for dest_id, url, secret, types_json in rows:
            types = json.loads(types_json)
            if event_type not in types:
                continue
            signature = sign_webhook_payload(secret, ts, body)
            delivery_id = f"sq_del_{uuid.uuid4().hex[:12]}"
            if self._already_delivered(dest_id, event_key):
                continue
            ok, err = self._post(url, body, ts, signature)
            delivered = delivered and ok
            self._record_delivery(
                delivery_id, dest_id, event_key, "delivered" if ok else "failed", err
            )

        return delivered

    def _already_delivered(self, destination_id: str, event_key: str) -> bool:
        row = self._conn.execute(
            "SELECT status FROM webhook_deliveries WHERE destination_id=? AND event_key=?",
            (destination_id, event_key),
        ).fetchone()
        return row is not None and row[0] == "delivered"

    def _record_delivery(
        self,
        delivery_id: str,
        destination_id: str,
        event_key: str,
        status: str,
        error: str | None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO webhook_deliveries "
            "(delivery_id, destination_id, event_key, status, attempts, last_error, created_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(destination_id,event_key) DO UPDATE SET "
            "attempts=attempts+1,status=excluded.status,last_error=excluded.last_error",
            (delivery_id, destination_id, event_key, status, 1, error, _utc_now()),
        )
        self._conn.commit()

    def _post(self, url: str, body: bytes, ts: str, signature: str) -> tuple[bool, str | None]:
        try:
            req = urlrequest.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Sqube-Signature": f"t={ts},v1={signature}",
                },
                method="POST",
            )
            with urlrequest.build_opener(_NoRedirect).open(req, timeout=5) as resp:
                return 200 <= resp.status < 300, None
        except (OSError, ValueError) as exc:
            return False, type(exc).__name__
