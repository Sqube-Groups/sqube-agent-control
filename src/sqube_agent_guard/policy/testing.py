"""Policy test helpers (v1)."""

from __future__ import annotations

from sqube_agent_guard.execution.context import ExecutionContext
from sqube_agent_guard.identity.models import AgentIdentity, Principal
from sqube_agent_guard.models import Decision
from sqube_agent_guard.policy.engine import Policy


def context_for(
    *,
    agent: str = "default",
    action: str,
    resource: str | None = None,
    environment: str | None = None,
    principal_type: str | None = None,
    principal_id: str | None = None,
    execution_id: str = "sq_exec_test",
) -> ExecutionContext:
    principal = None
    if principal_type and principal_id:
        principal = Principal(type=principal_type, id=principal_id)
    return ExecutionContext(
        execution_id=execution_id,
        agent=AgentIdentity(agent_id=agent, environment=environment),
        action=action,
        resource=resource,
        environment=environment,
        principal=principal,
    )


def assert_decision(policy: Policy, ctx: ExecutionContext, expected: Decision) -> None:
    actual = policy.evaluate(ctx).decision
    assert actual == expected, f"expected {expected}, got {actual}"


def run_policy_cases(
    policy: Policy, cases: object, *, baseline: Policy | None = None
) -> list[dict[str, object]]:
    """Check expected decisions without running handlers or opening a ledger."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("expected a non-empty JSON array of policy cases")

    results = []
    fields = ("action", "expect", "name", "agent_id", "resource", "environment")
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict):
            raise ValueError(f"case {index} must be an object")
        unknown = case.keys() - fields
        if unknown:
            raise ValueError(f"case {index}: unknown fields: {', '.join(sorted(unknown))}")
        for key in fields:
            if key not in case and key not in {"action", "expect"}:
                continue
            value = case.get(key)
            if value is None and key in {"resource", "environment"}:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"case {index}: '{key}' must be a non-empty string")
        try:
            expected = Decision(case["expect"])
        except ValueError as exc:
            raise ValueError(f"case {index}: unknown expected decision {case['expect']!r}") from exc
        ctx = context_for(
            agent=case.get("agent_id", "default"),
            action=case["action"],
            resource=case.get("resource"),
            environment=case.get("environment"),
        )
        evaluation = policy.evaluate(ctx)
        row = {
            "name": case.get("name", f"case {index} ({ctx.action})"),
            "expected": expected.value,
            "actual": evaluation.decision.value,
            "passed": evaluation.decision == expected,
            "matched_rules": evaluation.matched_rules,
        }
        if baseline is not None:
            row["baseline"] = baseline.evaluate(ctx).decision.value
        results.append(row)
    return results
