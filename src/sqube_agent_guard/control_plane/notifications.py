"""Deliver approval notices independently of tool execution and HTTP requests."""

from __future__ import annotations

import json
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import quote, urlsplit

from sqube_agent_guard.control_plane.assignments import DIRECTORY
from sqube_agent_guard.control_plane.webhooks import WebhookStore, validate_endpoint

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_cursor (
  id INTEGER PRIMARY KEY, last_row INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS review_watch (
  approval_id TEXT PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS review_deliveries (
  id INTEGER PRIMARY KEY, approval_id TEXT NOT NULL, agent_id TEXT NOT NULL,
  event TEXT NOT NULL, channel TEXT NOT NULL, target_id TEXT NOT NULL, destination TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_error TEXT,
  UNIQUE(approval_id, event, channel, target_id)
);
CREATE INDEX IF NOT EXISTS review_ready ON review_deliveries(status, next_attempt);
"""

# Keep delivery state in the control plane. The ledger may be written by the gateway
# or independently by a local SDK using the same ledger file.
_REQUEST = """
SELECT a.rowid AS seq, a.approval_id, a.execution_id, a.status, a.expires_at, a.decided_by, a.decided_at,
       e.agent_id, e.action, p.owner_id, p.owner, p.reviewer_id, p.reviewer,
       p.email_owner, p.email_reviewer, coalesce(p.revision,0) AS revision
FROM ledger.approval_requests a JOIN ledger.execution_records e USING(execution_id)
LEFT JOIN agent_people p ON p.agent_id=e.agent_id
"""

_EVENTS = {
    "PENDING": "approval.required",
    "GRANTED": "approval.granted",
    "CONSUMED": "approval.granted",
    "DENIED": "approval.denied",
    "EXPIRED": "approval.expired",
}


def validate_email(address: str) -> str:
    if address and (
        len(address) > 254 or not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+", address)
    ):
        raise ValueError("Provide one email address.")
    return address


class Mail:
    def __init__(self):
        self.base = os.getenv("SQUBE_PUBLIC_URL", "").strip().rstrip("/")
        if self.base:
            validate_endpoint(self.base)
            if urlsplit(self.base).path or urlsplit(self.base).query:
                raise ValueError("SQUBE_PUBLIC_URL must contain only the dashboard origin")
        self.host = os.getenv("SQUBE_SMTP_HOST", "").strip()
        self.sender = validate_email(os.getenv("SQUBE_SMTP_FROM", "").strip())
        self.username = os.getenv("SQUBE_SMTP_USERNAME", "")
        self.password = os.getenv("SQUBE_SMTP_PASSWORD", "")
        self.mode = os.getenv("SQUBE_SMTP_SECURITY", "starttls").lower()
        if self.mode not in {"starttls", "ssl"}:
            raise ValueError("Choose starttls or ssl for SQUBE_SMTP_SECURITY")
        self.port = int(os.getenv("SQUBE_SMTP_PORT") or (465 if self.mode == "ssl" else 587))
        self.ready = bool(
            self.host and self.sender and self.base and bool(self.username) == bool(self.password)
        )

    def link(self, row, event):
        if event == "approval.required":
            return f"{self.base}/#approval=" + quote(row["approval_id"], safe="")
        return f"{self.base}/#execution=" + quote(row["execution_id"], safe="")

    def send(self, address, row, event):
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = validate_email(address)
        msg["Subject"] = f"Sqube | {event.replace('.', ' ').capitalize()}"
        title = (
            "Sign in to review the request"
            if event == "approval.required"
            else "Open the execution record"
        )
        lines = [msg["Subject"], "", "Agent · " + row["agent_id"], "Action · " + row["action"]]
        if event == "approval.required" and row["expires_at"]:
            lines.append("Review deadline · " + row["expires_at"])
        if row["decided_by"]:
            lines.append("Decision by · " + row["decided_by"])
        msg.set_content(
            "\n".join(
                [" ".join(line.split()) for line in lines] + ["", title, self.link(row, event)]
            )
        )
        context = ssl.create_default_context()
        if self.mode == "ssl":
            client = smtplib.SMTP_SSL(self.host, self.port, timeout=5, context=context)
        else:
            client = smtplib.SMTP(self.host, self.port, timeout=5)
        with client:
            if self.mode == "starttls":
                client.starttls(context=context)
            if self.username:
                client.login(self.username, self.password)
            client.send_message(msg)


def _event(row):
    # The gateway closes a timed-out review via deny_approval.
    if (
        row["status"] in {"PENDING", "DENIED"}
        and row["expires_at"]
        and (row["status"] == "PENDING" or row["decided_by"] == "gateway")
    ):
        moment = row["decided_at"] or datetime.now(timezone.utc).isoformat()
        if row["expires_at"] <= moment:
            return "approval.expired"
    return _EVENTS.get(row["status"])


class Notifications:
    """One local worker with a durable queue and per-recipient retry accounting."""

    def __init__(self, store):
        self.store = store
        self.mail = Mail()
        self.stop = threading.Event()
        self.enabled = ":memory:" not in (store.plane_db_path, store.ledger_path)
        store._conn.executescript(_SCHEMA)
        if self.enabled:
            with closing(self.connect()) as db, db:
                # Don't send historical decisions on the first install.
                db.execute("""INSERT OR IGNORE INTO review_cursor
                       SELECT 1, coalesce(max(rowid),0) FROM ledger.approval_requests""")

    def connect(self):
        db = sqlite3.connect(self.store.plane_db_path)
        db.row_factory = sqlite3.Row
        db.execute("ATTACH DATABASE ? AS ledger", (self.store.ledger_path,))
        return db

    @contextmanager
    def running(self):
        if not self.enabled:
            yield
            return
        self.stop.clear()
        thread = threading.Thread(target=self.run, name="sqube-notifications", daemon=True)
        thread.start()
        try:
            yield
        finally:
            self.stop.set()
            thread.join(timeout=6)

    def run(self):
        with closing(self.connect()) as db:
            hooks = WebhookStore(db)
            while not self.stop.is_set():
                try:
                    self.collect(db)
                    jobs = db.execute(
                        """SELECT * FROM review_deliveries WHERE status='queued'
                           AND next_attempt<=? ORDER BY id LIMIT 20""",
                        (time.time(),),
                    ).fetchall()
                    for job in jobs:
                        if self.stop.is_set():
                            break
                        self.deliver(db, hooks, job)
                except sqlite3.Error as exc:
                    db.rollback()
                    log.warning("Review notification storage unavailable (%s)", type(exc).__name__)
                self.stop.wait(0.35)

    def collect(self, db):
        cursor = db.execute("SELECT last_row FROM review_cursor WHERE id=1").fetchone()[0]
        # New rows include requests already resolved between polls. Existing pending
        # requests are rechecked so reassignment reaches the new reviewer.
        rows = db.execute(
            _REQUEST + """
             WHERE a.rowid IN (
                SELECT rowid FROM ledger.approval_requests WHERE rowid>?
                UNION SELECT rowid FROM ledger.approval_requests WHERE status='PENDING'
                UNION SELECT rowid FROM ledger.approval_requests
                      WHERE approval_id IN (SELECT approval_id FROM review_watch))
             ORDER BY a.rowid""",
            (cursor,),
        ).fetchall()
        for row in rows:
            approval = row["approval_id"]
            event = _event(row)
            if not event:
                continue
            old = db.execute(
                "SELECT revision FROM review_watch WHERE approval_id=?", (approval,)
            ).fetchone()
            pending = event == "approval.required"
            expired = event == "approval.expired" and row["status"] == "PENDING"
            revision = -1 if expired else row["revision"]
            if (pending or expired) and old and old[0] == revision:
                continue
            with db:
                if pending or expired:
                    db.execute(
                        "INSERT OR REPLACE INTO review_watch VALUES(?,?)", (approval, revision)
                    )
                else:
                    db.execute("DELETE FROM review_watch WHERE approval_id=?", (approval,))
                if row["seq"] > cursor:
                    db.execute("UPDATE review_cursor SET last_row=? WHERE id=1", (row["seq"],))
                self.enqueue(db, row, event)
            self.store.bus.publish_sync(event, {"execution_id": row["execution_id"]})

    def enqueue(self, db, row, event):
        targets = []
        person = "reviewer" if event == "approval.required" else "owner"
        if row["email_" + person] and row[person]:
            targets.append(("email", row[person + "_id"], row[person]))
        hooks = db.execute(
            """SELECT destination_id,url,event_types FROM webhook_destinations
            WHERE enabled=1 AND (agent_id IS NULL OR agent_id=?)""",
            (row["agent_id"],),
        )
        for hook in hooks:
            if event in json.loads(hook["event_types"]):
                targets.append(
                    ("webhook", hook["destination_id"], urlsplit(hook["url"]).hostname or "Webhook")
                )
        db.executemany(
            """INSERT OR IGNORE INTO review_deliveries
           (approval_id,agent_id,event,channel,target_id,destination,created_at)
           VALUES (?,?,?,?,?,?,?)""",
            [
                (
                    row["approval_id"],
                    row["agent_id"],
                    event,
                    *t,
                    datetime.now(timezone.utc).isoformat(),
                )
                for t in targets
            ],
        )

    def deliver(self, db, hooks, job):
        row = db.execute(_REQUEST + " WHERE a.approval_id=?", (job["approval_id"],)).fetchone()
        attempts = job["attempts"] + 1
        status, error = "delivered", None
        try:
            if not row or _event(row) != job["event"]:
                status, error = "skipped", "Request changed or expired"
            elif job["channel"] == "email":
                who = "reviewer" if job["event"] == "approval.required" else "owner"
                user = db.execute(DIRECTORY + " WHERE u.user_id=?", (job["target_id"],)).fetchone()
                if (
                    row[who + "_id"] != job["target_id"]
                    or not row["email_" + who]
                    or not user
                    or not user["email"]
                    or (who == "reviewer" and not user["eligible"])
                ):
                    status, error = "skipped", "Recipient unavailable or assignment changed"
                elif not self.mail.ready:
                    status, error = "skipped", "Configure SMTP and dashboard URL"
                else:
                    self.mail.send(user["email"], row, job["event"])
            else:
                active = db.execute(
                    "SELECT enabled FROM webhook_destinations WHERE destination_id=?",
                    (job["target_id"],),
                ).fetchone()
                if not active or not active[0]:
                    status, error = "skipped", "Destination disabled"
                else:
                    data = {
                        k: row[k]
                        for k in (
                            "approval_id",
                            "execution_id",
                            "agent_id",
                            "action",
                            "expires_at",
                            "owner",
                            "reviewer",
                            "decided_by",
                        )
                    }
                    data.update(
                        event_id=job["event"] + ":" + row["approval_id"],
                        dashboard_url=self.mail.link(row, job["event"]),
                    )
                    if not hooks.deliver(job["event"], data, destination_id=job["target_id"]):
                        raise OSError("webhook delivery failed")
        except Exception as exc:
            # Never record SMTP replies, recipient addresses, webhook URLs or credentials.
            status, error = ("queued" if attempts < 3 else "failed"), type(exc).__name__
        with db:
            db.execute(
                """UPDATE review_deliveries SET attempts=?,status=?,last_error=?,next_attempt=?
                       WHERE id=?""",
                (attempts, status, error, time.time() + 2**attempts, job["id"]),
            )
