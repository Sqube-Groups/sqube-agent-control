# Sqube Agent Control

Give each AI agent its own tool permissions. For the same refund request, Support can ask for approval, Finance can proceed and a reporting agent can be blocked.

The Docker preview gives your organization one place to see who owns each agent, which tools it can use and who approves exceptions. Connect any MCP client that supports Streamable HTTP and bearer tokens. Sqube enforces the rules on calls routed through its gateway.

![Compare how each agent handles the same refund tool](docs/screenshots/permissions.png)

## What each version supports

| Capability | [v1.1.0 stable](https://github.com/Sqube-Groups/sqube-agent-control/releases/tag/v1.1.0) | v1.2.0a2 source preview |
|---|---|---|
| Local SDK checks, policy testing, approvals and ledger | Yes | Yes |
| Docker dashboard and event ingestion | Yes | Yes |
| Central MCP checks using a separate key per agent | No | Opt in |
| Compare rules, edit up to 100 agents at once, pause access and rotate keys | No | Yes |
| Search, pagination, saved table views and team role editor | No | Yes |
| Named reviewers, owner emails and signed approval webhooks | No | Yes |

The preview keeps existing SDK checks in place. The new Python server can enforce permissions on MCP calls from multiple frameworks. Node.js and Rust stay at their existing versions. Keep direct service credentials away from agents that must go through Sqube.

### Try the preview with Docker

From this preview source tree, run the demo with a separate volume.

```bash
docker build -t sqube-agent-control:1.2.0a2 .
docker run -d --name sqube-mcp-preview -p 127.0.0.1:8080:8080 \
  -v sqube-mcp-preview-data:/data -e SQUBE_MCP_DEMO=1 sqube-agent-control:1.2.0a2
```

Open [setup](http://127.0.0.1:8080/setup) and create an administrator. Choose **MCP permissions → Load sample agents**. Compare `issue_refund`, then open **Manage** to change a rule. The demo makes no real refunds.

See the [gateway guide](website/docs/mcp-gateway.md) for the OpenAI Agents SDK and LangGraph walkthrough, deployment limits and key management.

For a framework-independent integration, try the [plain Python MCP client](examples/python/mcp_client.py).

## Dashboard tour

These screenshots use sample agents, simulated refunds and local test receivers.

### Who owns each agent?

Add accounts in **Administration**, then open **Agents → Assign people**. An owner can receive the outcome by email. A named reviewer is the only person who can grant or deny the request. Leave the reviewer blank to share the queue with operators and administrators.

![Agent directory with owners, reviewers, runtimes and pagination](docs/screenshots/people.png)

| Choose which tools require approval | Assign people and email preferences |
| --- | --- |
| ![Support tool permissions](docs/screenshots/tools.png) | ![Support owner and reviewer](docs/screenshots/assignment.png) |

### What happens when Support asks for a refund?

The reviewer can follow an email link, sign in and decide the request in **Approvals → My reviews**. Opening the link leaves the request pending.

![Four pending refund requests with Grant and Deny controls](docs/screenshots/my-reviews.png)

Administrators can check email configuration, register signed webhooks for one agent or the organization, and track delivery attempts in **Notifications**. Follow the [email and webhook setup guide](website/docs/people-and-notifications.md) to connect your own receivers.

![Email settings, signed webhook and delivery history](docs/screenshots/notifications.png)

<details>
<summary>See the activity overview, bulk changes, custom columns and mobile view</summary>

![Recent executions and decisions in dark mode](docs/screenshots/overview.png)

| Preview a change across agents | Choose visible columns |
| --- | --- |
| ![Bulk rule preview](docs/screenshots/bulk-edit.png) | ![Table preferences](docs/screenshots/customize.png) |

![Support permissions on mobile](docs/screenshots/mobile.png)

</details>

## Try a support agent policy

The [example policy](examples/policies/support.json) lets a support agent read customer records, blocks restricted records and asks for approval before sending email in production. Unknown tools are blocked with `"default_decision": "BLOCK"`.

Run these commands from a clone of this repository. The six [test cases](examples/policies/support.cases.json) run offline without sending email or touching a database.

```bash
python -m pip install -U sqube-agent-guard
sqube-agent-guard policy test examples/policies/support.json examples/policies/support.cases.json
```

Use `--baseline old.json` to see which decisions changed and `--json` for CI. [Learn how to write and test a policy](website/docs/policies.md).

## Stable SDKs

Python is the reference SDK. Node and Rust implement the shared execution contract ([`tests/contract/`](tests/contract/)). See [CHANGELOG.md](CHANGELOG.md) and [V1_SYNC_SEMANTICS.md](tests/contract/V1_SYNC_SEMANTICS.md).

| Language | Package | Path |
|----------|---------|------|
| Python | [`sqube-agent-guard`](https://pypi.org/project/sqube-agent-guard/) **1.1.0** (PyPI) | `src/sqube_agent_guard/` |
| Node.js | [`sqube-agent-guard` **1.1.0**](https://github.com/Sqube-Groups/sqube-agent-control/releases/download/v1.1.0/sqube-agent-guard-1.1.0.tgz) (GitHub release) | [`nodejs/`](nodejs/) |
| Rust | build from repo (not on crates.io yet) | [`rust/`](rust/) |

**Docs:** [sqube-groups.github.io/sqube-agent-control/docs/intro](https://sqube-groups.github.io/sqube-agent-control/docs/intro)

**Control plane:** `pip install "sqube-agent-guard[control-plane]"` then `sqube-agent-guard serve`, or run it in Docker (below) — first visit `/setup` to create an admin account. See [control plane](website/docs/control-plane.md) and [event ingestion](website/docs/event-ingestion.md).

## Quick start (Python)

```python
from sqube_agent_guard import ExecutionGuard, Decision

def policy(action, resource, agent_id, **ctx):
    if action == "delete_file":
        return Decision.REQUIRE_APPROVAL
    return Decision.ALLOW

guard = ExecutionGuard(policy=policy)

@guard.wrap_action(action="delete_file", resource=lambda path: f"file:{path}")
def delete_file(path):
    ...

delete_file("/tmp/example.txt")
```

## Quick start (Node.js)

```typescript
import { Decision, ExecutionGuard } from "sqube-agent-guard";

const guard = new ExecutionGuard({
  policy: (action) =>
    action === "delete_file" ? Decision.REQUIRE_APPROVAL : Decision.ALLOW,
});

const deleteFile = guard.wrapAction(
  { action: "delete_file", resource: (path: string) => `file:${path}` },
  (path: string) => { /* ... */ }
);

await deleteFile("/tmp/example.txt");
```

## Quick start (Rust)

```rust
use sqube_agent_guard::{ExecutionGuard, WrapOptions};

let guard = ExecutionGuard::with_default_policy().with_ledger_path("sqube_ledger.sqlite3");

guard.wrap_action(
    WrapOptions {
        action: "delete_file".into(),
        resource: Some("file:/tmp/x".into()),
        agent_id: "default".into(),
    },
    || Ok(()),
    "path=/tmp/x",
    r#"{"path":"/tmp/x"}"#,
)?;
```

## Installation

```bash
pip install sqube-agent-guard
npm install https://github.com/Sqube-Groups/sqube-agent-control/releases/download/v1.1.0/sqube-agent-guard-1.1.0.tgz
```

Rust: clone and build from `rust/` ([rust/README.md](rust/README.md)).

Use the linked Node.js archive for v1.1.0. Older versions ignore `default_decision` and allow unmatched tools.

## Docker

Build from the repository root to run locally without a GitHub Container Registry login.

```bash
export SQUBE_API_KEY="$(openssl rand -hex 32)"
docker build -t sqube-agent-control:local .
docker run -d -p 127.0.0.1:8080:8080 -v sqube-data:/data \
  -e SQUBE_API_KEY sqube-agent-control:local

# or, from a clone: control plane + demo agent
docker compose --profile demo up --build
```

See [Docker](website/docs/docker.md).

## Development

```bash
pip install -e ".[dev]"
pytest

cd nodejs && npm ci && npm test

cd rust && cargo test
```

## Releasing

Maintainers can push a version tag on `main` or add a `Sqube-Release: vX.Y.Z` trailer to a merge commit on `main`. The trailer requests a release after Python, Node, Rust and Docker CI pass. Both paths check the package versions and changelog before publishing. Tags must be new for each version.

If only npm publishing failed, use a `Sqube-Npm-Retry: <sha256>` trailer on a main commit with the SHA-256 digest of the GitHub release tarball. This verifies and publishes the existing npm archive for the version in `nodejs/package.json` without moving its tag.

## Project layout

```text
src/sqube_agent_guard/   Python SDK + control plane
nodejs/                  TypeScript SDK
rust/                    Rust crate
tests/contract/          Cross-language semantics
website/                 Public documentation (GitHub Pages)
examples/                Python examples
```

## Contributing

Open an issue before large changes. Pull requests welcome.

## License

Apache-2.0 — Copyright © 2026 Sqube Groups · [Sqube](https://sqube.in)
