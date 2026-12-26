// Human ownership, approval routing and delivery status are independent of the agent runtime.
async function assignPeople(list, id) {
  const endpoint = "/api/v1/agents/" + encodeURIComponent(id) + "/assignment";
  const panel = openPanel("Assign people", "<p>Looking up dashboard accounts…</p>", true);
  try {
    const [row, config] = await Promise.all([api(endpoint), api("/api/v1/admin/notifications")]);
    if (!panel.isConnected) return;
    panel.querySelector("p").outerHTML = `
      <div class="identity">${agentCell(row)}</div>
      <p>Choose existing accounts. Administrators can add people and set their email under Administration.</p>
      <form class="assignment">
        <hr>
        <h3>Owner</h3>
        <p>Responsible for this agent. Ownership alone grants no approval rights.</p>
        <label>Owner username<input name="owner" list="owners" autocomplete="off" placeholder="Unassigned" value="${escapeText(row.owner)}"></label>
        <datalist id="owners"></datalist>
        <label class="check"><input type="checkbox" name="email_owner" ${row.email_owner?"checked":""}>Email the owner when a review closes</label>
        <hr>
        <h3>Reviewer</h3>
        <p>Only this person can grant or deny requests. Leave blank for the shared queue of operators and administrators.</p>
        <label>Reviewer username<input name="reviewer" list="reviewers" autocomplete="off" placeholder="Shared queue" value="${escapeText(row.reviewer)}"></label>
        <datalist id="reviewers"></datalist>
        <label class="check"><input type="checkbox" name="email_reviewer" ${row.email_reviewer?"checked":""}>Email the reviewer a link when approval is needed</label>
        <div class="routing-note">${config.smtp_ready ? "Email configured. Review links require sign-in." :
          "Email delivery is off. Configure SMTP and the dashboard URL under Notifications. People can still use the Approvals queue."}</div>
        <button class="btn btn-primary">Save assignment</button>
      </form>`;
    const form = panel.querySelector("form");
    for (const field of ["owner","reviewer"]) {
      const input = form.elements[field];
      let timer;
      const fill = async term => {
        try {
          const people = await api("/api/v1/admin/people?" + new URLSearchParams({q:term, reviewers:field==="reviewer"}));
          if (term && term !== input.value) return;
          panel.querySelector("#"+field+"s").innerHTML = people.map(p=>
            `<option value="${escapeText(p.username)}">${p.has_email?"Email on file":"No email"}</option>`).join("");
        } catch(err) { formError(panel,err); }
      };
      input.oninput = () => {
        clearTimeout(timer);
        timer = setTimeout(()=>fill(input.value),180);
        if (!input.value) form.elements["email_"+field].checked = false;
      };
      fill("");
    }
    form.onsubmit = async e => {
      e.preventDefault();
      e.submitter.disabled = true;
      const f = form.elements;
      try {
        await api(endpoint,{method:"PUT",body:JSON.stringify({
          revision:row.revision,owner:f.owner.value.trim() || null,reviewer:f.reviewer.value.trim() || null,
          email_owner:f.email_owner.checked,email_reviewer:f.email_reviewer.checked
        })});
        panel.close();
        list.notice(`Assignments saved for ${row.name}.`);
        if (currentView==="agents") await list.reload();
      } catch(err) { formError(panel,err); e.submitter.disabled=false; }
    };
  } catch(err) { formError(panel,err); }
}

async function renderNotifications() {
  const [config,hooks] = await Promise.all([api("/api/v1/admin/notifications"),api("/api/v1/webhooks/destinations")]);
  if (currentView!=="notifications") return;
  content.innerHTML = heading("Notifications","Route review requests and outcomes to the right people and services.",
    '<button class="btn" id="people">Agent assignments</button><button class="btn btn-primary" id="new-hook">+ Add webhook</button>') +
    `<div class="collection admin-section">
      <div class="heading"><h3>Email delivery</h3>${badge(config.smtp_ready?"Configured":"Not configured")}</div>
      <p>Send a sign-in link to a named reviewer and an outcome to the owner. Enable each email under Agents → Assign people.</p>
      <div class="delivery-summary"><span>Dashboard <strong>${escapeText(config.public_url || "URL required for email")}</strong></span>
       ${config.timeout?`<span>MCP review window <strong>${config.timeout} seconds</strong></span>`:""}</div>
      <details><summary>Configure email on the server</summary>
        <p>Set these environment variables and recreate the container with the same data volume. Keep credentials in your deployment secrets.</p>
        <pre>SQUBE_PUBLIC_URL=https://agents.example.com
SQUBE_SMTP_HOST=smtp.example.com
SQUBE_SMTP_FROM=reviews@example.com
SQUBE_SMTP_SECURITY=starttls
SQUBE_SMTP_PORT=587</pre>
        <p>If the relay requires authentication, also set <code>SQUBE_SMTP_USERNAME</code> and <code>SQUBE_SMTP_PASSWORD</code>. For implicit TLS use <code>ssl</code> and port 465. Allow enough time for a human to respond with <code>SQUBE_MCP_APPROVAL_SECONDS</code> and matching client timeouts.</p>
      </details>
    </div>
    <div class="collection admin-section">
      <div class="heading"><h3>Signed webhooks</h3><small>${hooks.filter(h=>h.enabled).length} active</small></div>
      ${hooks.length ? table(["Destination","Agent","Events","Status",""],hooks.map((h,i)=>[
        escapeText(h.url.split("?")[0]),escapeText(h.agent_id || "All agents"),h.event_types.map(escapeText).join(", "),
        badge(h.enabled?"active":"paused"),`<button class="btn" data-hook="${i}">${h.enabled?"Pause":"Resume"}</button>`
      ])) : "<p>No destinations configured. Add a webhook for one agent or all agents.</p>"}
      <div id="hook-notice" role="alert"></div>
    </div>
    <div class="heading"><h3>Approval deliveries</h3><small>Requests and decisions in this server’s ledger</small></div>
    <div id="deliveries"></div>`;
  document.getElementById("people").onclick = () => load("agents");
  document.getElementById("new-hook").onclick = addWebhook;
  content.querySelectorAll("[data-hook]").forEach(b=> b.onclick = async () => {
    const h = hooks[b.dataset.hook];
    b.disabled = true;
    try {
      await api("/api/v1/webhooks/destinations/"+encodeURIComponent(h.destination_id),{
        method:"PATCH",body:JSON.stringify({enabled:!h.enabled})});
      if (currentView==="notifications") await renderNotifications();
    } catch(err) {
      b.disabled=false;
      if(b.isConnected) document.getElementById("hook-notice").textContent=err.message;
    }
  });
  await mountList({
    id:"deliveries",title:"Approval deliveries",target:document.getElementById("deliveries"),
    empty:"No delivery attempts yet",placeholder:"Search by agent, event or destination",
    status:["queued","delivered","failed","skipped"].map(s=>[s,s]),
    columns:[["Created",r=>timestamp(r.created_at)],["Agent",field("agent_id"),true],
      ["Event",field("event"),true],["Channel",field("channel")],["Destination",field("destination")],
      ["Attempts",r=>String(r.attempts)],["Status",r=>badge(r.status)+`<small>${escapeText(r.last_error)}</small>`,true]]
  });
}

function addWebhook() {
  const events = ["approval.required","approval.granted","approval.denied","approval.expired"];
  const panel = openPanel("Add signed webhook",`<form>
    <label>Destination URL<input type="url" name="url" placeholder="https://example.com/sqube" required></label>
    <label>Signing secret<input type="password" name="secret" autocomplete="new-password" required minlength="16"></label>
    <p>Use a separate secret shared with your receiver. Verify the Sqube-Signature header before accepting a delivery.</p>
    <label>Agent ID<input name="agent_id" placeholder="All agents"></label>
    <p>Leave blank to receive these events across the organization.</p>
    <h3>Approval events</h3>
    ${events.map(event=>`<label class="check"><input type="checkbox" name="events" value="${event}" checked>${event}</label>`).join("")}
    <button class="btn btn-primary">Save webhook</button></form>`,true);
  panel.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(e.target);
    e.submitter.disabled=true;
    try {
      await api("/api/v1/webhooks/destinations",{method:"POST",body:JSON.stringify({
        url:f.get("url").trim(),secret:f.get("secret"),agent_id:f.get("agent_id").trim() || null,event_types:f.getAll("events")
      })});
      panel.close();
      if (currentView==="notifications") await renderNotifications();
    } catch(err) { e.submitter.disabled=false; formError(panel,err); }
  };
}
