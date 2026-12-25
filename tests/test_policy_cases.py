from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from sqube_agent_guard import Decision, ExecutionGuard, SqubeBlockedError, load_policy_bundle
from sqube_agent_guard.cli import main
from sqube_agent_guard.policy.bundle import policy_from_dict
from sqube_agent_guard.policy.testing import context_for, run_policy_cases

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "policies"
SUPPORT = EXAMPLES / "support.json"
CASES = EXAMPLES / "support.cases.json"
BASELINE = Path(__file__).parent / "fixtures" / "policies" / "org_default.json"
READ = {"when": {"action": "read"}, "decision": "ALLOW"}


def test_fallback_only_applies_without_matches():
    ctx = context_for(action="archive")
    original = policy_from_dict({"rules": [READ]})
    review = policy_from_dict({"rules": [READ], "default_decision": "REQUIRE_APPROVAL"})
    assert original.evaluate(ctx).decision == Decision.ALLOW
    assert review.evaluate(ctx).decision == Decision.REQUIRE_APPROVAL
    assert review.evaluate(context_for(action="read")).decision == Decision.ALLOW
    assert review.evaluate(ctx).matched_rules == []
    assert "default_decision=REQUIRE_APPROVAL" in review.evaluate(ctx).reason
    assert original.evaluate(ctx).policy_hash != review.evaluate(ctx).policy_hash
    changed = policy_from_dict({"rules": [{**READ, "when": {"action": "other"}}]})
    assert changed.evaluate(ctx).policy_hash != original.evaluate(ctx).policy_hash


def test_unknown_tool_cannot_run(tmp_path):
    guard = ExecutionGuard(policy=load_policy_bundle(SUPPORT), ledger_path=str(tmp_path / "ledger"))

    @guard.wrap_action(action="mcp.tool.delete_customer", agent_id="support")
    def delete():
        pytest.fail("blocked handler was called")

    with pytest.raises(SqubeBlockedError):
        delete()


@pytest.mark.parametrize("bad", [
    {"default_decison": "BLOCK"}, {"default_decision": "BLOK"}, {"default_decision": None},
    {"rules": [{**READ, "decision": "YES"}]},
    {"rules": [{**READ, "when": {"action": "read", "agnt_id": "support"}}]},
    {"rules": [{**READ, "when": {"any": [{"action": "read"}, {}]}}]},
    {"rules": [{**READ, "when": {"action_in": "read"}}]},
    {"rules": [{**READ, "when": {"all": []}}]},
    {"rules": [{**READ, "when": {"action_prefix": ""}}]},
    {"rules": [{**READ, "when": {"all": [{"action": "read"}], "agent_id": "support"}}]},
])
def test_invalid_bundle_rejected_before_evaluation(bad):
    with pytest.raises(ValueError):
        policy_from_dict({"rules": [READ], **bad})


def cli(monkeypatch, tmp_path, *args):
    # Even a ledger in a missing directory must be irrelevant to these commands.
    monkeypatch.setattr(sys, "argv", [
        "sqube-agent-guard", "--ledger", str(tmp_path / "missing" / "ledger.sqlite3"),
        *map(str, args),
    ])
    main()
    assert not (tmp_path / "missing").exists()


def test_review_example_against_baseline(tmp_path, monkeypatch, capsys):
    cli(monkeypatch, tmp_path, "policy", "test", SUPPORT, CASES, "--baseline", BASELINE, "--json")
    report = json.loads(capsys.readouterr().out)
    assert report["total"] == 6 and report["failed"] == 0
    assert report["results"][1]["matched_rules"] == ["read customer records", "restricted records"]
    assert report["results"][4]["actual"] == "BLOCK"
    assert report["results"][4]["baseline"] == "ALLOW"
    assert report["results"][4]["matched_rules"] == []


def test_reports_all_failures_and_exits_one(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli(monkeypatch, tmp_path, "policy", "test", BASELINE, CASES)
    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert out.count("FAIL") == 5
    assert "expected BLOCK" in out and "1/6 passed" in out


@pytest.mark.parametrize("cases", [
    [], {}, [False], [{"action": "read"}], [{"action": "", "expect": "BLOCK"}],
    [{"action": "read", "expect": "BLOK"}],
    [{"action": "read", "expect": "ALLOW", "agent": "support"}],
])
def test_bad_cases_fail_validation(cases):
    with pytest.raises(ValueError):
        run_policy_cases(load_policy_bundle(SUPPORT), cases)


def test_malformed_json_exits_two(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "cases.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        cli(monkeypatch, tmp_path, "policy", "test", SUPPORT, bad)
    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "error:" in output.err and "Traceback" not in output.err


def test_stateless_commands_respect_bundle(tmp_path, monkeypatch, capsys):
    cli(monkeypatch, tmp_path, "policy", "validate", SUPPORT)
    cli(monkeypatch, tmp_path, "policy", "simulate", SUPPORT, "--action", "unknown")
    assert "default_decision=BLOCK" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"action": "unknown"}'))
    cli(monkeypatch, tmp_path, "authorize", "--policy-bundle", SUPPORT)
    assert json.loads(capsys.readouterr().out)["decision"] == "BLOCK"
