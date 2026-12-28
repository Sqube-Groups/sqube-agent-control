# Changelog

## Unreleased

### Security

- **SSO account takeover:** OIDC logins were matched to accounts by username. Somebody who could choose their username at the provider could sign in as an existing user, including the administrator. Accounts are now bound to the provider's issuer and subject. Installations without an enabled SSO provider are not affected.
- SSO logins finish only in the browser that started them, use PKCE and a nonce, and check the audience and expiry of the ID token. Provider URLs need `https`, except on localhost.
- **Upgrade:** people who used SSO before need to be [linked once](website/docs/control-plane-auth.md#link-an-existing-account) by an administrator. Keep a local administrator password before you upgrade. Check the audit log for unexpected `auth.sso_login` entries.

## 1.2.0a2

This alpha includes the per-agent MCP gateway, bulk permissions editor and paginated dashboard from the first preview. Node.js and Rust stay at their existing versions.

- Install with `pip install 'sqube-agent-guard[gateway]==1.2.0a2'` or use `ghcr.io/sqube-groups/sqube-agent-control:1.2.0a2`.
- [Docker demo and dashboard screenshots](https://github.com/Sqube-Groups/sqube-agent-control/tree/v1.2.0a2#try-the-preview-with-docker)

- Assign human owners and designated reviewers to registered agents. Only the designated reviewer can grant or deny an assigned request through the server.
- Filter approvals by reviewer, change active team, and follow sign-in links to individual requests or execution records.
- Configure SMTP and signed webhooks for one agent or all agents. Monitor delivery status and retries. See [people and notifications](https://github.com/Sqube-Groups/sqube-agent-control/blob/v1.2.0a2/website/docs/people-and-notifications.md).
- Try a [plain MCP client](https://github.com/Sqube-Groups/sqube-agent-control/blob/v1.2.0a2/examples/python/mcp_client.py) without an agent framework. The README includes screenshots from a working demo.

## 1.2.0a1 (source preview)

- Keep the v1.1 SDK and add an optional MCP tool gateway to the Python server and Docker image. Separate agent keys, tool discovery, direct calls, human review, key rotation and revocation share the same rules.
- Compare rules across agents, edit one agent at a time and copy another agent’s effective rules into an unsaved draft. Preview and apply a tool rule across up to 100 selected agents in one transaction.
- Search, filter and page through agents, permissions, execution history, reviews, policy versions, team members and audit entries. Choose visible columns, row density and page size for each list.
- Manage teams and dashboard roles through the browser. Teams share one installation’s data.
- Run simulated tools and try the OpenAI Agents SDK and LangGraph examples. See the [gateway guide](website/docs/mcp-gateway.md).

## 1.1.0

### Test agent permissions before rollout

- Python and Node.js support `default_decision` in policy bundles. Choose `BLOCK` to allow only named actions or `REQUIRE_APPROVAL` to review unknown tools. Omitting it preserves the `ALLOW` fallback.
- Run `sqube-agent-guard policy test support.json support.cases.json` with the [support agent example](https://github.com/Sqube-Groups/sqube-agent-control/tree/v1.1.0/examples/policies). Add `--baseline old.json` to highlight changes or `--json` for CI. Policy checks and `authorize` work without a ledger.
- Node now forwards the environment to policy checks and supports Python's trailing `/*` resource pattern. Python bundle hashes include the full parsed policy.
- Upgrade both runtimes before relying on the fallback. Both loaders reject invalid decisions, unknown top-level fields and malformed conditions. Move custom bundle annotations into `metadata`.

### Installation and deployment

- **Fix:** the PyPI wheel for 1.0.x contained no Python modules (hatch `packages` path missed `src/`), so `pip install sqube-agent-guard` installed nothing importable. The wheel now ships the full package and dashboard assets.
- **Docker:** control plane image (`ghcr.io/sqube-groups/sqube-agent-control`), non-root with health check; `docker-compose.yml` with an optional demo agent (`--profile demo`).
- CI builds and installs the wheel in a clean venv, and builds and smoke-tests the Docker image. Release publishes multi-arch images to GHCR.

## 1.0.5

- npm: shorter `description` and README lead (no duplicate title/table above the fold).

## 1.0.4

- `nodejs/README.md`: example-driven npm docs (wrap, approval, deferred, simulate, policy bundle, OTel).

## 1.0.3

- Refresh `nodejs/README.md` for npm (control plane note, related packages, doc links).

## 1.0.2

- npm README repository link points at `main`; align package version with `v1.0.2` tag (do not retag without bumping semver).

## 1.0.1

- Registry metadata refresh (npm README/keywords); republish requires new semver because 1.0.0 is immutable on npm/PyPI.

## 1.0.0

### Release hardening

- Explicit execution state machine with illegal-transition tests
- Deferred approvals (`approval_mode="deferred"`) with durable `approval_requests`
- CLI `approvals grant|deny|pending`; `resume_after_approval` with one-time approval consume
- Correlation/root/session IDs persisted on execution records
- E2E demo: `examples/python/agent_workflow_demo.py`
- Maintainer security checklist (local-only template, not in git)

### Python (reference SDK)

- `ExecutionEngine` with policy evaluation, approvals, delegation checks, idempotency keys, interceptors, and optional event sinks
- Tamper-evident hash-chained execution events in SQLite
- Composable `RulePolicy` and declarative JSON/YAML policy bundles
- `ExecutionGuard` preserving v0.1 `wrap_action` API
- `simulate` / `explain`, MCP tool adapter, stateless `authorize` JSON API
- CLI: executions, ledger verify, policy validate/simulate, approvals pending, authorize
- Optional OpenTelemetry bridge (`telemetry/otel.py`) and JSONL export

### Node.js

- v0.1-compatible `ExecutionGuard` with hash-chained events, `simulate` / `explain`, policy bundle loader, shared contract fixtures

### Rust

- v0.1 execution guard + shared JSON contract tests for default policy

### Docs

- Docusaurus: intro, concepts, getting started, policies, CLI, security model, threat model
