---
title: People and notifications
---

# Give each agent a human owner and reviewer

In the v1.2.0a2 preview, an organization can register agents built with different tools. A support agent might belong to Marco, with Nisha responsible for approving refunds. The reporting agent could have the same owner and a rule blocking refunds altogether.

The server applies review assignments to pending approvals in its SQLite ledger. This includes the [MCP gateway](./mcp-gateway.md) and SDKs that use the same ledger. Exported events from an independent agent provide activity history. That agent must route its tools through the gateway for Sqube to enforce central permissions.

## Set up a review

1. Open **Administration → Add member**. Choose a username, an email address and a role. An existing account can join a team without a new password. To update the initial administrator’s email, choose **Edit email**.
2. In **Agents → Assign people**, search for accounts by username. Any member can own an agent. The reviewer must be an operator or administrator. Both assignments are optional.
3. Select **Email the reviewer** for a new request, **Email the owner** for an outcome, or both. Save the assignment. Configure email on the server before relying on delivery.
4. Open **MCP permissions → Manage** and set the appropriate tools to **Ask for approval**. Assignment by itself never changes which tools require review.
5. The reviewer opens **Approvals → My reviews** or follows the sign-in link. Check the action, review fields and deadline before selecting **Grant** or **Deny**. A grant authorizes one request. Open **Executions** to see whether it succeeded.

A named reviewer is the only account that can decide that agent’s requests through the dashboard or approval API, including when the owner is an administrator. An administrator can reassign a pending request. The previous reviewer loses access to the decision and the live review fields. The change appears in the audit log. When the reviewer field is blank, all operators and administrators can decide the request in the shared queue.

A member with several roles can change the active team in the top bar. Choose a team where you have operator or administrator access to make a decision. Teams share the installation’s agent and execution data. Use separate deployments when the data must be isolated. Anyone with direct write access to the SQLite files or the backend tools is outside this dashboard authorization boundary.

## Configure email in Docker

The dashboard always works without SMTP. **Notifications** shows whether email settings are present, which URL the links use and which deliveries succeeded, failed or were skipped. A configured status means settings are present. Check a delivery to verify that the relay accepts mail.

For an organization, provide a dashboard origin reachable by the reviewers. The default Docker port is bound to the local machine. Use an HTTPS reverse proxy for team access. The server builds links from the configured origin and never embeds an agent key or an approval token. No action happens on opening a link.

The preview Compose file reads these environment variables. Replace the sample values and provide the relay credentials through your deployment’s secret manager. Keep the same data volume when recreating the server.

```bash
export SQUBE_PUBLIC_URL=https://agents.example.com
export SQUBE_COOKIE_SECURE=1
export SQUBE_SMTP_HOST=smtp.example.com
export SQUBE_SMTP_PORT=587
export SQUBE_SMTP_SECURITY=starttls
export SQUBE_SMTP_FROM=reviews@example.com
export SQUBE_MCP_APPROVAL_SECONDS=300
docker compose up -d --build control-plane
```

Provide `SQUBE_SMTP_USERNAME` and `SQUBE_SMTP_PASSWORD` together for an authenticated relay. For implicit TLS, use `SQUBE_SMTP_SECURITY=ssl` with port 465. Configure either the simulated tools or a real upstream as described in the [gateway guide](./mcp-gateway.md).

- Reviewer email contains the agent ID, action, expiry and a link to the pending approval. Owner email contains the outcome and a link to the execution. Neither message contains tool arguments.
- The MCP client must remain connected. The server waits 45 seconds by default and accepts 1 to 600 seconds. Match client and proxy timeouts to the review window. If the request has already closed, a link cannot revive it.
- Use one server worker. A local background worker tracks live approvals and decisions separately from tool execution. It stores delivery attempts in the control plane and retries failed sends up to three attempts in total. Reassigned or expired requests can make queued alerts obsolete. Do not rely on email delivery to keep a tool blocked.

## Route signed webhooks

In **Notifications → Add webhook**, enter the receiver’s HTTPS URL and a separate signing secret. Choose a specific agent ID or leave it blank for all agents. Check the event types to deliver. Use **Pause** and **Resume** on this screen to control a destination.

| Event | When the server sends it |
| --- | --- |
| `approval.required` | A request is waiting for a reviewer |
| `approval.granted` | A reviewer granted permission |
| `approval.denied` | A reviewer denied the request or the gateway closed the review early |
| `approval.expired` | The review deadline passed |

The receiver gets an HTTP POST with `id`, `type`, `timestamp` and `data`. Server review events include the agent, execution and approval IDs, the action, owner, reviewer, deciding account, deadline and dashboard link. The URL is relative when the public origin is unset. Tool arguments, email addresses and agent keys are omitted. The existing event ingestion API can also send events to matching subscriptions. Exported activity has its own event payload and may have no local approval link.

Verify the `Sqube-Signature` header before processing the event. The header contains `t=<unix-seconds>,v1=<hex-digest>`. Compute HMAC-SHA256 with the signing secret over the timestamp, a dot and the exact HTTP body bytes. Compare using a constant-time comparison, enforce a timestamp window, and deduplicate by event type and `data.event_id`. A receiver can see a retry if a response was lost. Protect the volume containing destination secrets. A webhook is a notification channel. The approval API still requires a signed-in, eligible human and CSRF protection.

## Administrator API

| Operation | Endpoint |
| --- | --- |
| Read or update an assignment | `GET` or `PUT /api/v1/agents/{agent_id}/assignment` |
| Search the directory | `GET /api/v1/admin/people?q=nis&reviewers=true` |
| Check email configuration | `GET /api/v1/admin/notifications` |
| View approval deliveries | `GET /api/v1/dashboard/deliveries?status=failed` |
| List or add destinations | `GET` or `POST /api/v1/webhooks/destinations` |
| Enable or pause a destination | `PATCH /api/v1/webhooks/destinations/{destination_id}` |

Read the current assignment first and send its revision when saving. If the server returns 409, another administrator changed it. Review the latest assignment before trying again.

```json
{
  "owner": "marco",
  "reviewer": "nisha",
  "email_reviewer": true,
  "email_owner": true,
  "revision": 0
}
```
