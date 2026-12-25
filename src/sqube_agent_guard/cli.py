"""Sqube Agent Control CLI (v1)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqube_agent_guard.execution.engine import ExecutionEngine, _new_execution_id, context_from_wrap
from sqube_agent_guard.guard import _as_policy
from sqube_agent_guard.approval.models import ApprovalRequestStatus
from sqube_agent_guard.ledger.store import SQLiteExecutionStore
from sqube_agent_guard.policy.bundle import load_policy_bundle, validate_policy_bundle
from sqube_agent_guard.policy.testing import run_policy_cases


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _policy_test(args: argparse.Namespace) -> None:
    policy = load_policy_bundle(args.path)
    baseline = load_policy_bundle(args.baseline) if args.baseline else None
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    results = run_policy_cases(policy, cases, baseline=baseline)
    failed = sum(not row["passed"] for row in results)
    if args.json:
        print(json.dumps({"total": len(results), "failed": failed, "results": results}, indent=2))
    else:
        for row in results:
            status = "PASS" if row["passed"] else "FAIL"
            rules = ", ".join(row["matched_rules"]) or "default_decision"
            detail = f"{row['actual']} ({rules})"
            if not row["passed"]:
                detail += f" expected {row['expected']}"
            if baseline and row["baseline"] != row["actual"]:
                detail += f" [was {row['baseline']}]"
            print(f"{status}  {row['name']}: {detail}")
        print(f"{len(results) - failed}/{len(results)} passed")
    if failed:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="sqube-agent-guard", description="Sqube Agent Control CLI")
    parser.add_argument(
        "--ledger",
        default="sqube_ledger.sqlite3",
        help="SQLite execution store path",
    )
    sub = parser.add_subparsers(dest="command")

    execs = sub.add_parser("executions", help="List recent executions")
    execs.add_argument("--limit", type=int, default=10)

    show = sub.add_parser("execution", help="Show one execution")
    show.add_argument("execution_id")

    cancel = sub.add_parser("cancel", help="Cancel a waiting or approved execution")
    cancel.add_argument("execution_id")
    cancel.add_argument("--reason", default="cancelled")

    verify = sub.add_parser("ledger", help="Ledger operations")
    verify_sub = verify.add_subparsers(dest="ledger_cmd")
    verify_sub.add_parser("verify", help="Verify event hash chains")

    sim = sub.add_parser("simulate", help="Dry-run policy evaluation")
    sim.add_argument("--agent", default="default")
    sim.add_argument("--action", required=True)
    sim.add_argument("--resource", default=None)
    sim.add_argument("--environment", default=None)

    expl = sub.add_parser("explain", help="Explain policy decision")
    expl.add_argument("--agent", default="default")
    expl.add_argument("--action", required=True)
    expl.add_argument("--resource", default=None)
    expl.add_argument("--environment", default=None)

    pol = sub.add_parser("policy", help="Declarative policy bundles")
    pol_sub = pol.add_subparsers(dest="policy_cmd")
    pol_validate = pol_sub.add_parser("validate", help="Validate a JSON/YAML bundle")
    pol_validate.add_argument("path")
    pol_sim = pol_sub.add_parser("simulate", help="Evaluate a bundle against a context")
    pol_sim.add_argument("path")
    pol_sim.add_argument("--agent", default="default")
    pol_sim.add_argument("--action", required=True)
    pol_sim.add_argument("--resource", default=None)
    pol_sim.add_argument("--environment", default=None)

    pol_test = pol_sub.add_parser("test", help="Check a bundle against expected decisions")
    pol_test.add_argument("path", help="Policy bundle to test")
    pol_test.add_argument("cases", help="JSON array of cases with action and expect")
    pol_test.add_argument("--baseline", help="Also report decisions from a previous bundle")
    pol_test.add_argument("--json", action="store_true", help="Print machine-readable results")

    appr = sub.add_parser("approvals", help="Approval queue inspection")
    appr_sub = appr.add_subparsers(dest="approvals_cmd")
    appr_pending = appr_sub.add_parser("pending", help="List pending approval requests")
    appr_pending.add_argument("--limit", type=int, default=20)
    appr_grant = appr_sub.add_parser("grant", help="Grant a deferred approval")
    appr_grant.add_argument("approval_id")
    appr_grant.add_argument("--by", default="cli_operator")
    appr_deny = appr_sub.add_parser("deny", help="Deny a deferred approval")
    appr_deny.add_argument("approval_id")
    appr_deny.add_argument("--by", default="cli_operator")
    appr_deny.add_argument("--reason", default="denied_by_operator")

    serve = sub.add_parser("serve", help="Run local control plane API and dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument(
        "--data-dir",
        default=".sqube",
        help="Directory for control_plane.sqlite3 and sqube_ledger.sqlite3",
    )

    authz = sub.add_parser("authorize", help="Evaluate policy from JSON on stdin (no ledger)")
    authz.add_argument(
        "--policy-bundle",
        default=None,
        help="Optional policy bundle path (default callable policy)",
    )

    parser.add_argument("--last", type=int, default=10, help="Limit for default list view")

    args = parser.parse_args()

    if args.command is None:
        _legacy_list(args)
        return

    if args.command in {"executions", "execution", "ledger", "cancel", "approvals"}:
        store = SQLiteExecutionStore(args.ledger)

    if args.command == "executions":
        rows = store.list_executions(args.limit)
        for row in rows:
            print(
                f"{row['created_at']}  {row['execution_id']}  {row['action']}  "
                f"{row['decision']}  {row['status']}"
            )
        return

    if args.command == "cancel":
        ExecutionEngine(store=store).cancel_execution(
            args.execution_id, reason=args.reason
        )
        print("CANCELLED")
        return

    if args.command == "execution":
        row = store.get_execution(args.execution_id)
        if not row:
            print("Not found.", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(row, indent=2, default=str))
        events = store.get_events(args.execution_id)
        print("\nEvents:")
        for event in events:
            print(f"  {event.timestamp}  {event.event_type.value}  {event.actor}")
        return

    if args.command == "ledger" and args.ledger_cmd == "verify":
        ok = store.verify_chain()
        print("OK" if ok else "INTEGRITY_FAILURE")
        sys.exit(0 if ok else 2)

    if args.command == "approvals" and args.approvals_cmd == "pending":
        pending = store.list_approval_requests(
            status=ApprovalRequestStatus.PENDING.value, limit=args.limit
        )
        if not pending:
            print("No pending approvals.")
            return
        for item in pending:
            row = store.get_execution(item.execution_id) or {}
            print(
                f"{item.requested_at}  {item.approval_id}  {item.execution_id}  "
                f"{row.get('agent_id', '-')}  {row.get('action', '-')}  "
                f"expires={item.expires_at or '-'}"
            )
        return

    if args.command == "approvals" and args.approvals_cmd == "grant":
        execution_id = store.grant_approval(args.approval_id, args.by, _utc_now_iso())
        print(f"GRANTED  execution_id={execution_id}")
        return

    if args.command == "approvals" and args.approvals_cmd == "deny":
        execution_id = store.deny_approval(
            args.approval_id, args.by, args.reason, _utc_now_iso()
        )
        print(f"DENIED  execution_id={execution_id}")
        return

    if args.command == "policy" and args.policy_cmd == "validate":
        errors = validate_policy_bundle(args.path)
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            sys.exit(1)
        print("OK")
        return

    if args.command == "policy" and args.policy_cmd == "test":
        try:
            _policy_test(args)
        except (OSError, ValueError, ImportError) as exc:
            parser.error(str(exc))
        return

    if args.command == "authorize":
        from sqube_agent_guard.http.authorize import authorize_request

        try:
            body = json.load(sys.stdin)
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object on stdin")
            policy = load_policy_bundle(args.policy_bundle) if args.policy_bundle else _as_policy(None)
            out = authorize_request(policy, body)
        except (OSError, ValueError, ImportError) as exc:
            parser.error(str(exc))
        print(json.dumps(out, indent=2))
        return

    if args.command == "serve":
        try:
            import uvicorn
        except ImportError:
            print(
                "Control plane requires: pip install 'sqube-agent-guard[control-plane]'",
                file=sys.stderr,
            )
            sys.exit(1)
        from sqube_agent_guard.control_plane.api import create_app, default_store

        store = default_store(args.data_dir)
        app = create_app(store)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return

    if args.command in ("simulate", "explain") or (
        args.command == "policy" and args.policy_cmd == "simulate"
    ):
        try:
            policy = load_policy_bundle(args.path) if args.command == "policy" else _as_policy(None)
        except (OSError, ValueError, ImportError) as exc:
            parser.error(str(exc))
        ctx = context_from_wrap(
            execution_id=_new_execution_id(),
            agent_id=args.agent,
            action=args.action,
            resource=args.resource,
            parameters={},
            environment=args.environment,
        )
        result = policy.explain(ctx) if args.command == "explain" else policy.evaluate(ctx)
        print(f"Decision: {result.decision.value}")
        print(f"Policy: {result.policy_id} (v{result.policy_version})")
        print(f"Reason: {result.reason}")
        if result.matched_rules:
            print("Matched:", ", ".join(result.matched_rules))
        if result.failed_rules:
            print("Failed:", ", ".join(result.failed_rules))
        return

    parser.print_help()


def _legacy_list(args) -> None:
    store = SQLiteExecutionStore(args.ledger)
    rows = store.list_executions(args.last)
    if not rows:
        print("No records.")
        return
    for row in rows:
        print(
            f"{row['created_at']}  {row['execution_id']}  {row['action']}  "
            f"{row['decision']}  {row['status']}"
        )


if __name__ == "__main__":
    main()
