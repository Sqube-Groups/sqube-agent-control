# CLI reference

```bash
sqube-agent-guard --ledger ./sqube_ledger.sqlite3 <command>
```

## Executions

- `executions --limit 20` — list recent runs
- `execution <execution_id>` — record + event timeline
- `ledger verify` — verify tamper-evident event hash chains

## Policy

- `simulate --action file.read --agent bot`
- `explain --action admin_delete`
- `policy validate policies/org_default.json`
- `policy simulate policies/org_default.json --action send_email`

## Approvals

Deferred mode (`ExecutionGuard(approval_mode="deferred")`):

- `approvals pending` — durable approval requests (`sq_apr_*`)
- `approvals grant <approval_id> [--by name]`
- `approvals deny <approval_id> [--reason text]`

After grant, resume in Python via `guard.resume_after_approval(ctx, fn, approval_id=...)`.

Sync mode (default) keeps the interactive CLI prompt inside the process.

## Authorize (stateless)

Pipe JSON to evaluate policy without touching the ledger:

```bash
echo '{"agent_id":"bot","action":"send_email","resource":"a@b.com"}' | \
  sqube-agent-guard authorize
```

Optional bundle:

```bash
echo '{"action":"admin_delete"}' | \
  sqube-agent-guard authorize --policy-bundle policies/org_default.json
```

## Test a policy in CI

```bash
sqube-agent-guard policy test candidate.json cases.json --baseline current.json --json
```

Both flags are optional. The [case file](./policies) supplies the expected decisions. A baseline adds the previous decisions for review. Only a mismatch with an expectation fails a valid test run.

The JSON report contains `total`, `failed` and an ordered `results` array. Each result contains `name`, `expected`, `actual`, `passed`, `matched_rules` and, if requested, `baseline`. An empty list of matched rules indicates the fallback.

| Exit code | Meaning |
| --- | --- |
| 0 | All cases passed |
| 1 | One or more decisions differed from expectations |
| 2 | Invalid arguments, unreadable files or malformed inputs |
