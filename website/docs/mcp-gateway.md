---
title: MCP permissions preview
---

# Give each agent different permissions

In the **v1.2.0a2 source preview**, one self-hosted server checks calls from multiple agents. An administrator can pause one agent or change its permissions while the other agents keep working.

| Feature | v1.1.0 stable | v1.2.0a2 preview |
| --- | --- | --- |
| Local Python and Node.js policies, CLI checks, approvals and ledger | Supported | Supported |
| Docker dashboard and exported events | Supported | Supported |
| Per-agent MCP keys and checks at the server | Unavailable | Optional |
| Search, paginated lists, saved table views and role editor | Unavailable | Included |

Local SDKs can still run independently. Sending events to the dashboard alone does not enable enforcement on an existing agent. The gateway applies only to tool calls routed through its `/mcp` endpoint.

## Try it without writing code

From the preview source directory, start a new instance with a dedicated volume.

```bash
docker build -t sqube-agent-control:1.2.0a2 .
docker run -d --name sqube-mcp-preview \
  -p 127.0.0.1:8080:8080 -v sqube-mcp-preview-data:/data \
  -e SQUBE_MCP_DEMO=1 sqube-agent-control:1.2.0a2
```

For a Python-only installation, run `python -m pip install -e ".[gateway]"` from the preview checkout, then `SQUBE_MCP_DEMO=1 sqube-agent-guard serve --data-dir .sqube-preview --port 8080`.

1. Open [the setup page](http://127.0.0.1:8080/setup) on the Docker host. Choose your administrator password and team name.
2. Select **MCP permissions → Load sample agents**. The button appears on an empty demo instance. It sets rules without issuing credentials.
3. Choose a tool under **Compare tool**. The saved rule includes any attached policy limit. Live access also requires an active agent and key.
4. Open **Manage** on Support. Change one rule or choose **Copy rules** and enter `finance` to preview Finance’s effective tool choices. Review the changes and select **Save changes**. Copying leaves credentials and policy assignments separate.

| Demo tool | Support | Finance |
| --- | --- | --- |
| `read_customer` | Allow | Allow |
| `issue_refund` | Ask for approval | Allow |
| `delete_customer` | Block | Block |

The comparison never executes a tool. The built-in tools simulate results without contacting a customer system. Stop the example with `docker stop sqube-mcp-preview`. Use `docker start sqube-mcp-preview` to reopen the same installation.

## Work with a larger organization

- Search the full list by agent name, ID or policy. Select an environment and access status, then sort the results. Filtering runs on the server before pagination.
- Choose 10, 25, 50 or 100 rows. Use **View** to hide optional columns and switch to compact rows. These preferences stay in the current browser for this username and list.
- **Administration** lets administrators create teams, add members, change dashboard roles and set up an OIDC provider. Viewers can read activity. Operators can decide shared reviews and reviews assigned to them. See [people and notifications](./people-and-notifications.md). Administrators control the whole installation.
- Teams share agents, policies and execution data. Use separate deployments for organizations that require isolation. Signing a user into a team does not bind an agent key to that team.
- Search **Audit log** for key and permission changes. Use **Executions** for individual tool outcomes. Opening a record keeps the current list and filters in place.

The dashboard reads `/api/v1/dashboard/agents`, `/api/v1/dashboard/executions`, `/api/v1/dashboard/approvals`, `/api/v1/dashboard/policies`, `/api/v1/dashboard/audit` and `/api/v1/dashboard/teams/{team_id}/members`. Audit and membership require an administrator. For example, `?page=2&page_size=25&q=support&sort=reverse` returns a page with `items`, `page`, `page_size` and `total`. The administrator-only `/api/v1/gateway` uses the same paging options and returns `agents` alongside the tool catalog. Legacy list endpoints keep their existing response format.

### Change one rule for multiple agents

For example, to require human approval for refunds across production, open **MCP permissions**, choose `issue_refund` and filter to the production environment. Select up to 100 agents, then choose **Change rule → Ask for approval → Review changes**.

The header checkbox selects only the current page. Individual selections carry across pages. Changing the search, environment, status or compared tool clears the selection. The review lists each agent’s current rule, proposed rule and effective decision after policy restrictions. Paused agents stay paused. Keys, other tool rules and attached policies stay untouched.

Select **Apply** to save all changes together. If permissions or the tool catalog changed during review, refresh and repeat the selection. A failed validation writes no rules or audit entries. A successful update records an audit entry and closes outstanding reviews for each changed agent. Unchanged agents keep their pending reviews.

## Connect any compatible MCP client

Any application that supports MCP Streamable HTTP, preconfigured bearer headers and tool calls can use the gateway. Each agent needs a separate key. Connect the client to `https://agents.example.com/mcp` and set `Authorization: Bearer <agent-key>` in application code or a secret store. The machine ingest key and browser login serve separate purposes.

The included `examples/python/mcp_client.py` uses a plain MCP client without a model or framework. For the built-in demo, issue a Support key under **MCP permissions → Manage**. In Bash, run the following commands on the Docker host. Keep the command running and decide the request under **Approvals**.

```bash
python -m pip install "mcp>=1.30,<2"
read -rsp "Demo agent key " SQUBE_AGENT_KEY
export SQUBE_AGENT_KEY
python examples/python/mcp_client.py
python examples/python/mcp_client.py issue_refund
unset SQUBE_AGENT_KEY
```

## Use two different frameworks

The [OpenAI Agents SDK supports MCP filters](https://openai.github.io/openai-agents-python/mcp/) and [LangGraph supports interrupting a workflow for review](https://docs.langchain.com/oss/python/langgraph/interrupts). Keep those application-specific checks. Sqube adds a shared decision point at the tool boundary for applications that use different frameworks.

The example calls tools directly through the OpenAI Agents SDK MCP client and a LangGraph workflow using [LangChain MCP adapters](https://docs.langchain.com/oss/python/langchain/mcp). No model key is needed. Use only the built-in demo for these commands.

```bash
python -m venv .venv-example
source .venv-example/bin/activate
python -m pip install openai-agents==0.30.0 langgraph==1.3.6 langchain-mcp-adapters==0.3.2
export SQUBE_MCP_URL=http://127.0.0.1:8080/mcp
```

Open **Support → Manage → Issue key**. Copy the key immediately. In Bash, read the key without adding its value to history.

```bash
read -rsp "Support agent key " SQUBE_AGENT_KEY
export SQUBE_AGENT_KEY
python examples/python/mcp_frameworks.py openai read_customer
python examples/python/mcp_frameworks.py openai issue_refund
```

With the original rules, go to **Approvals** and decide the refund while the command is waiting. Denying it returns an error to the client. To see a blocked direct call, try `python examples/python/mcp_frameworks.py openai delete_customer`. The gateway checks this request even though the tool was hidden during discovery.

Issue a separate Finance key, then run the following commands in the same shell.

```bash
read -rsp "Finance agent key " SQUBE_AGENT_KEY
export SQUBE_AGENT_KEY
python examples/python/mcp_frameworks.py langgraph issue_refund
unset SQUBE_AGENT_KEY
```

Finance receives a simulated result without a review. Change Finance’s refund rule and run the example again with its key to see the new decision.

## Connect a real MCP server

This preview supports one operator-configured Streamable HTTP backend per installation. It proxies tools only. Clients send `Authorization: Bearer <agent-key>` on each POST to `/mcp`. This is a pre-provisioned machine credential flow. OAuth discovery, browser-origin calls, stdio, prompts and resources are outside the preview.

| Setting | Behavior |
| --- | --- |
| `SQUBE_MCP_DEMO=1` | Simulated tools. Leave unset for a real backend. |
| `SQUBE_MCP_UPSTREAM_URL` | Fixed backend endpoint such as `https://tools.example.com/mcp`. Exclude embedded credentials, query strings and fragments. |
| `SQUBE_MCP_UPSTREAM_TOKEN` | Optional dedicated backend bearer secret. Requires HTTPS except for loopback. |
| `SQUBE_MCP_REVIEW_FIELDS` | Comma-separated top-level argument names for live operator review. Real backend arguments are hidden by default. Demo shows `customer_id`. |
| `SQUBE_MCP_APPROVAL_SECONDS` | Review deadline from 1 to 600 seconds. Defaults to 45. Set client and proxy timeouts long enough for review and execution. |

Keep the gateway on a trusted network with TLS outside localhost. Isolate the backend from agents and keep its secrets in the gateway. An agent with direct access to the service can bypass Sqube. Treat each key as a secret and keep it out of prompts and logs. Use a separate ingest key for event export.

New tools and changed tool definitions start blocked. Keys and rules are scoped to the configured endpoint. An attached policy can tighten a rule by evaluating `mcp.tool.<name>` on `mcp:tool/<name>` for the registered agent and environment. A missing assigned bundle blocks access. Recheck permissions when replacing a service at the same URL.

The request must stay connected during review. A pause, revocation, rotation or rule change invalidates a waiting request. A call that has already reached the backend may still complete. Verify the result before retrying. Run a single worker because pending review details are held in memory. Restarting the gateway interrupts waiting clients. There is no durable background dispatch queue.

Leave both demo and upstream settings unset to disable the gateway. The local SDK and standard dashboard remain available.
