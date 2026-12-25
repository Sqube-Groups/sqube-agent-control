# sqube-agent-guard

**Sqube Agent Control** — open-source execution authorization for AI agents.

Evaluate deterministic policy (`ALLOW` / `BLOCK` / `REQUIRE_APPROVAL`), optional human approval, and a tamper-evident execution ledger. The SDK is application-level; bypassing the guard is out of scope for v1.

## Gateway preview

Version 1.2.0a1 keeps local SDK checks and adds an optional MCP gateway for per-agent permissions. Install the preview wheel with its `[gateway]` extra or run the preview Docker build. Start the server with `SQUBE_MCP_DEMO=1` for simulated tools. Leaving gateway settings unset keeps the regular dashboard and SDK behavior.

## Install

```bash
pip install sqube-agent-guard
```

Optional extras:

```bash
pip install "sqube-agent-guard[control-plane]"   # local API + dashboard
pip install "sqube-agent-guard[otel]"            # OpenTelemetry bridge
```

Requires Python 3.10+.

## Quick start

```python
from sqube_agent_guard import Decision, ExecutionGuard

def policy(action, resource, agent_id, **ctx):
    if action == "email.send":
        return Decision.REQUIRE_APPROVAL
    return Decision.ALLOW

guard = ExecutionGuard(policy=policy)

@guard.wrap_action(action="email.send", resource="user@example.com")
def send_email():
    ...

send_email()
```

## Test a policy before rollout

Use `"default_decision": "BLOCK"` in a JSON bundle to deny actions that match no rule. Download the [support policy and its six scenarios](https://github.com/Sqube-Groups/sqube-agent-control/tree/v1.1.0/examples/policies) into one directory and run the following command there.

```bash
sqube-agent-guard policy test support.json support.cases.json
```

Add `--baseline previous.json` to compare decisions or `--json` for a CI report. The command runs offline and exits with code 1 if any expected decision differs.

## Control plane (optional)

```bash
sqube-agent-guard serve --data-dir .sqube
```

Open `http://127.0.0.1:8080/setup` on first run to create an administrator account.

## Documentation

https://sqube-groups.github.io/sqube-agent-control/docs/intro

## License

Apache-2.0 — Copyright © 2026 Sqube Groups
