"""Bounded, searchable dashboard queries. Legacy list endpoints keep their response shape."""

from contextlib import closing
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import Query


class PageQuery:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1, le=1_000_000_000)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 10,
        q: Annotated[str, Query(max_length=150)] = "",
        status: Annotated[str, Query(max_length=100)] = "",
        environment: Annotated[str, Query(max_length=150)] = "",
        sort: Literal["default", "reverse"] = "default",
    ):
        self.page = page
        self.page_size = page_size
        self.q = q.strip()
        self.status = status
        self.environment = environment
        self.reverse = sort == "reverse"

    def select(self, db, source, *, search, order, params=(), status=None, environment=None):
        # All SQL fragments are fixed by the caller. Only bound parameters come from the UI.
        where, args = [], list(params)
        # Links to an individual review must never match a different row's action or name.
        if "approval_id" in search and re.fullmatch(r"sq_apr_[a-f0-9]{12}", self.q):
            where.append("approval_id=?")
            args.append(self.q)
        elif self.q:
            where.append(
                "(" + " OR ".join(f"instr(lower({col}), lower(?)) > 0" for col in search) + ")"
            )
            args.extend([self.q] * len(search))
        if status and self.status:
            where.append(f"{status} = ?")
            args.append(self.status)
        if environment and self.environment:
            where.append(f"{environment} = ?")
            args.append(self.environment)
        sql = f"FROM ({source})"
        if where:
            sql += " WHERE " + " AND ".join(where)
        total = db.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
        last = max(1, (total + self.page_size - 1) // self.page_size)
        page = min(last, self.page)
        rows = db.execute(
            f"SELECT * {sql} ORDER BY {order[int(self.reverse)]} LIMIT ? OFFSET ?",
            [*args, self.page_size, (page - 1) * self.page_size],
        )
        result = dict(
            items=[dict(row) for row in rows], total=total, page=page, page_size=self.page_size
        )
        if environment:
            result["environments"] = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT environment FROM agents WHERE environment <> '' ORDER BY environment COLLATE NOCASE"
                )
            ]
        return result


# Resolve duplicates between the ledger and exported events before filtering or paging.
_EXECUTIONS = """
SELECT execution_id, agent_id, action, resource, decision, status, created_at FROM (
    SELECT *, row_number() OVER (
        PARTITION BY execution_id ORDER BY changed DESC, remote DESC
    ) AS rank FROM (
        SELECT execution_id, agent_id, action, resource, decision, status, created_at,
               created_at AS changed, 0 AS remote FROM ledger.execution_records
        UNION ALL
        SELECT execution_id, agent_id, action, resource, decision, status, created_at,
               coalesce(updated_at, created_at), 1 FROM cp_executions
    )
) WHERE rank = 1
"""

_QUERIES = {
    "agents": dict(
        source="""SELECT a.agent_id, a.name, environment, status, runtime, policy_id, policy_version,
                         p.owner, p.reviewer FROM agents a LEFT JOIN agent_people p USING(agent_id)""",
        search=("agent_id", "name", "environment", "policy_id", "runtime", "owner", "reviewer"),
        order=("name COLLATE NOCASE, agent_id", "name COLLATE NOCASE DESC, agent_id DESC"),
        environment="environment",
        status="status",
    ),
    "policies": dict(
        source="""SELECT p.policy_id, p.name, p.version, p.created_at,
                   CASE WHEN a.active_version=p.version THEN 'active' ELSE 'inactive' END AS status
                   FROM policies p LEFT JOIN policy_active a ON a.policy_id=p.policy_id""",
        search=("policy_id", "name", "version"),
        order=("created_at DESC, policy_id, version", "created_at, policy_id, version"),
        status="status",
    ),
    "approvals": dict(
        source="""SELECT a.approval_id, a.execution_id, a.requested_at, a.expires_at, e.action, e.agent_id, e.resource, p.owner, p.reviewer,
                  CASE WHEN p.reviewer_id IS NULL THEN 'shared'
                       WHEN p.reviewer_id=? THEN 'mine' ELSE 'others' END AS queue
                  FROM ledger.approval_requests a LEFT JOIN ledger.execution_records e USING(execution_id)
                  LEFT JOIN agent_people p ON p.agent_id=e.agent_id WHERE a.status='PENDING'""",
        search=(
            "approval_id",
            "agent_id",
            "execution_id",
            "action",
            "resource",
            "reviewer",
            "owner",
        ),
        order=("requested_at DESC, approval_id", "requested_at, approval_id"),
        status="queue",
    ),
    "executions": dict(
        source=_EXECUTIONS,
        search=("execution_id", "agent_id", "action", "resource", "decision"),
        order=("created_at DESC, execution_id", "created_at, execution_id"),
        status="status",
    ),
    "members": dict(
        source="""SELECT u.username, u.email, m.role, m.created_at FROM team_members m
                  JOIN users u USING(user_id) WHERE m.team_id=?""",
        search=("username", "role"),
        order=("username COLLATE NOCASE, username", "username COLLATE NOCASE DESC, username DESC"),
        status="role",
    ),
    "deliveries": dict(
        source="""SELECT id,created_at,agent_id,event,channel,destination,status,attempts,last_error,
                  approval_id FROM review_deliveries""",
        search=("agent_id", "event", "channel", "destination", "approval_id"),
        order=("id DESC", "id"),
        status="status",
    ),
    "audit": dict(
        source="""SELECT audit_id, created_at, actor_username, action, resource_type,
                  CASE WHEN resource_type='session' THEN NULL ELSE resource_id END AS resource_id FROM audit_log""",
        search=("actor_username", "action", "resource_type", "resource_id"),
        order=("audit_id DESC", "audit_id"),
    ),
}


def dashboard_page(store, collection, query, params=()):
    with closing(sqlite3.connect(store.plane_db_path)) as db:
        db.row_factory = sqlite3.Row
        if collection in ("executions", "approvals"):
            db.execute("ATTACH DATABASE ? AS ledger", (store.ledger_path,))
        db.execute("BEGIN")
        return query.select(db, params=params, **_QUERIES[collection])
