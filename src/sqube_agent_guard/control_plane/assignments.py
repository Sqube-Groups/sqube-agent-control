"""Resolve owners, reviewers and notification preferences from the server directory."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from sqube_agent_guard.control_plane.access import RequireAdmin, require_csrf
from sqube_agent_guard.control_plane.rbac import Role

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_assignment (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    owner_id TEXT REFERENCES users(user_id),
    reviewer_id TEXT REFERENCES users(user_id),
    email_reviewer INTEGER NOT NULL DEFAULT 0,
    email_owner INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL
);
CREATE VIEW IF NOT EXISTS agent_people AS
    SELECT r.agent_id, r.revision, r.owner_id, r.reviewer_id, r.email_reviewer, r.email_owner,
           o.username AS owner, v.username AS reviewer
    FROM agent_assignment r
    LEFT JOIN users o ON o.user_id=r.owner_id
    LEFT JOIN users v ON v.user_id=r.reviewer_id;
"""
DIRECTORY = """
    SELECT u.user_id, u.username, u.email,
           (u.is_platform_admin OR EXISTS (
               SELECT 1 FROM team_members m WHERE m.user_id=u.user_id
               AND m.role IN ('administrator','operator'))) AS eligible
    FROM users u
"""


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: str | None = None
    reviewer: str | None = None
    email_reviewer: bool = False
    email_owner: bool = False
    revision: int = Field(ge=0)


def _lookup(db, agent_id):
    row = db.execute(
        """SELECT a.name, a.agent_id, p.owner, p.reviewer, p.email_owner, p.email_reviewer,
                  coalesce(p.revision,0) AS revision
           FROM agents a LEFT JOIN agent_people p USING(agent_id) WHERE a.agent_id=?""",
        (agent_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, detail="Agent not found")
    return dict(row)


def annotate_reviews(store, items, principal, gateway):
    if not items:
        return
    ids = {r["agent_id"] for r in items}
    rows = store._conn.execute(
        f"SELECT * FROM agent_people WHERE agent_id IN ({','.join('?' for _ in ids)})",
        tuple(ids),
    )
    routes = {row["agent_id"]: row for row in rows}
    for item in items:
        route = routes.get(item["agent_id"])
        reviewer_id = route["reviewer_id"] if route else None
        allowed = principal.has_role(Role.OPERATOR) and (
            reviewer_id is None or reviewer_id == principal.user_id
        )
        item.update(
            owner=route["owner"] if route else None,
            reviewer=route["reviewer"] if route else None,
            can_decide=allowed,
            review=gateway.previews.get(item["approval_id"]) if gateway and allowed else None,
        )


@contextmanager
def authorize_decision(store, approval_id, principal):
    # Serialize routing changes with the decision, including requests from stale tabs.
    with closing(sqlite3.connect(store.plane_db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        active = db.execute(
            """SELECT 1 FROM sessions s JOIN users u ON u.user_id=s.user_id
               LEFT JOIN team_members m ON m.user_id=s.user_id AND m.team_id=s.team_id
               WHERE s.session_id=? AND u.user_id=? AND s.expires_at>?
               AND (u.is_platform_admin OR m.role IN ('operator','administrator'))""",
            (principal.session_id, principal.user_id, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
        if not active:
            raise HTTPException(403, detail="An active operator session is required")
        approval = store.ledger.get_approval(approval_id)
        if not approval:
            raise HTTPException(404, detail="Approval not found")
        execution = store.ledger.get_execution(approval.execution_id)
        if not execution:
            raise HTTPException(409, detail="Execution unavailable")
        route = db.execute(
            "SELECT reviewer_id FROM agent_assignment WHERE agent_id=?", (execution["agent_id"],)
        ).fetchone()
        if route and route[0] is not None and route[0] != principal.user_id:
            raise HTTPException(403, detail="Only the assigned reviewer can decide this request")
        yield


def install_assignments(app: FastAPI, store) -> None:
    @app.get("/api/v1/admin/people")
    def people(principal: RequireAdmin, q: str = "", reviewers: bool = False):
        rows = store._conn.execute(
            f"""SELECT username, email IS NOT NULL AND email<>'' AS has_email, eligible
                FROM ({DIRECTORY}) WHERE instr(lower(username), lower(?)) > 0
                AND (?=0 OR eligible) ORDER BY username COLLATE NOCASE LIMIT 50""",
            (q.strip(), reviewers),
        )
        return [dict(row) for row in rows]

    @app.get("/api/v1/agents/{agent_id}/assignment")
    def assignment(agent_id: str, principal: RequireAdmin):
        return _lookup(store._conn, agent_id)

    @app.put("/api/v1/agents/{agent_id}/assignment")
    def assign(agent_id: str, body: Assignment, request: Request, principal: RequireAdmin):
        require_csrf(request, principal)
        with closing(sqlite3.connect(store.plane_db_path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            before = _lookup(db, agent_id)
            if before["revision"] != body.revision:
                raise HTTPException(
                    409, detail="Assignment changed. Reopen the agent to review it."
                )
            ids = []
            for field, name, notify in (
                ("owner", body.owner, body.email_owner),
                ("reviewer", body.reviewer, body.email_reviewer),
            ):
                if not name:
                    if notify:
                        raise HTTPException(
                            400, detail=f"Select the {field} before enabling email."
                        )
                    ids.append(None)
                    continue
                user = db.execute(DIRECTORY + " WHERE u.username=?", (name,)).fetchone()
                if not user:
                    raise HTTPException(400, detail=f"Unknown {field}. Choose a dashboard account.")
                if field == "reviewer" and not user["eligible"]:
                    raise HTTPException(
                        400, detail="Choose an operator or administrator to review."
                    )
                if notify and not user["email"]:
                    raise HTTPException(
                        400, detail=f"Add the {field}’s email in Administration first."
                    )
                ids.append(user["user_id"])
            db.execute(
                """INSERT INTO agent_assignment(agent_id,owner_id,reviewer_id,email_owner,email_reviewer,revision)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(agent_id) DO UPDATE SET
                   owner_id=excluded.owner_id, reviewer_id=excluded.reviewer_id,
                   email_owner=excluded.email_owner, email_reviewer=excluded.email_reviewer,
                   revision=excluded.revision""",
                (agent_id, *ids, body.email_owner, body.email_reviewer, body.revision + 1),
            )
            after = _lookup(db, agent_id)
            db.execute(
                """INSERT INTO audit_log(team_id,actor_user_id,actor_username,action,resource_type,
                   resource_id,details_json,created_at) VALUES(?,?,?,'agent.assigned','agent',?,?,?)""",
                (
                    principal.team_id,
                    principal.user_id,
                    principal.username,
                    agent_id,
                    json.dumps({"before": before, "after": after}),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        store.bus.publish_sync("agent.assigned", {"agent_id": agent_id})
        return after
