# Policy bundles

Sqube supports declarative **policy bundles** (JSON; YAML with optional `PyYAML`) that compile to the same rule engine used in code.

## Example (`org_default.json`)

```json
{
  "policy_id": "org-default",
  "name": "Organization default",
  "version": "1",
  "rules": [
    {
      "name": "block admin prefix",
      "when": { "action_prefix": "admin_" },
      "decision": "BLOCK"
    },
    {
      "name": "high risk actions",
      "when": { "action_in": ["send_email", "db_mutation", "file_delete"] },
      "decision": "REQUIRE_APPROVAL"
    }
  ]
}
```

## CLI

```bash
sqube-agent-guard policy validate path/to/bundle.json
sqube-agent-guard policy simulate path/to/bundle.json --action send_email
```

## Python

```python
from sqube_agent_guard import load_policy_bundle, ExecutionEngine

policy = load_policy_bundle("policies/org_default.json")
engine = ExecutionEngine(policy=policy)
```

Node.js can load the same JSON via `loadPolicyBundle` from the `sqube-agent-guard` package.

## Block unknown tools

A support agent should read ordinary customer records, get approval before emailing customers, and have no access to restricted records. Use the [support bundle and cases](https://github.com/Sqube-Groups/sqube-agent-control/tree/v1.1.0/examples/policies) to try it from the repository root.

```bash
sqube-agent-guard policy test examples/policies/support.json examples/policies/support.cases.json
```

The runner evaluates six cases without calling a tool, requesting approval or opening SQLite. To review a change, compare those same cases with the older example policy.

```bash
sqube-agent-guard policy test examples/policies/support.json examples/policies/support.cases.json \
  --baseline tests/fixtures/policies/org_default.json
```

For example, the old policy allows an unfamiliar tool. The new policy blocks it even though neither policy has a delete rule.

```text
PASS  Unknown tools are blocked: BLOCK (default_decision) [was ALLOW]
```

## Write your own rules

```json
{
  "default_decision": "BLOCK",
  "rules": [
    { "name": "read tickets", "when": { "agent_id": "support", "action": "ticket.read" }, "decision": "ALLOW" },
    { "name": "review replies", "when": { "agent_id": "support", "action": "ticket.reply" }, "decision": "REQUIRE_APPROVAL" }
  ]
}
```

- With no match, Sqube uses `default_decision`. Choose `ALLOW`, `REQUIRE_APPROVAL` or `BLOCK`. It defaults to `ALLOW` for compatibility. Upgrade both SDKs to 1.1.0 or later before relying on it.
- With matches, `BLOCK` wins over `REQUIRE_APPROVAL`, which wins over `ALLOW`. Rule order has no effect.
- Conditions in the same object must all match. Use `agent_id`, `environment`, `action`, `action_prefix`, `action_in`, `resource` or `resource_prefix`. A resource ending in `/*` matches descendants. Matching uses string comparisons, so normalize resource names in your application.
- Use `all` or `any` as the only key in a condition for nested lists. Each list needs at least one item. Both SDKs reject unknown condition keys. Put custom top-level annotations under `metadata`.
- Supply the agent identity and environment from trusted application code. In Node.js, pass `environment` in the options for `wrapAction`. In Python, pass it to `wrap_action`.

## Write a case file

Save a non-empty JSON array. Each case needs `action` and `expect`. Add a descriptive `name`, `agent_id` (defaults to `default`), `resource` or `environment` when relevant.

```json
[
  { "name": "Support can reply after review", "agent_id": "support", "action": "ticket.reply", "expect": "REQUIRE_APPROVAL" },
  { "name": "No agent can delete", "action": "ticket.delete", "expect": "BLOCK" }
]
```

The [CLI reference](./cli) covers JSON output and exit codes.
