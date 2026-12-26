const content = document.getElementById("content");
const buttons = document.querySelectorAll("nav button");
const liveStatus = document.getElementById("live-status");
const themeToggle = document.getElementById("theme-toggle");
const userChip = document.getElementById("user-chip");
const logoutBtn = document.getElementById("logout-btn");
let currentView = "overview";
let eventSource = null;
let currentUser = null;

function getCsrf() {
  return sessionStorage.getItem("sqube_csrf") || "";
}

function getTheme() {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("sqube_theme", theme);
  if (themeToggle) {
    themeToggle.setAttribute(
      "aria-label",
      theme === "light" ? "Switch to dark mode" : "Switch to light mode"
    );
  }
}

if (themeToggle) {
  themeToggle.addEventListener("click", () => {
    setTheme(getTheme() === "light" ? "dark" : "light");
  });
  setTheme(getTheme());
}

function setLiveState(state) {
  if (!liveStatus) return;
  liveStatus.className = `live-pill live-${state}`;
  liveStatus.textContent =
    state === "live" ? "Live" : state === "reconnecting" ? "Reconnecting" : "Offline";
}

function escapeText(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}

function badge(text) {
  if (!text) return "";
  const key = String(text).toLowerCase().replace(/[^a-z0-9_-]/g, "_");
  return `<span class="badge badge-${key}">${escapeText(String(text).slice(0,1).toUpperCase() + String(text).slice(1).toLowerCase().replaceAll("_"," "))}</span>`;
}

// A reconnect can replay many events. Coalesce them into one dashboard request.
let refreshTimer;
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(async () => {
    refreshTimer = null;
    if (eventSource) await refreshCurrentView();
  }, 200);
}

function startEventStream() {
  if (eventSource) eventSource.close();
  eventSource = new EventSource("/api/v1/events/stream", { withCredentials: true });
  eventSource.onopen = () => setLiveState("live");
  eventSource.onerror = () => {
    setLiveState("reconnecting");
    if (!eventSource) return;
    eventSource.close();
    setTimeout(() => { if (eventSource) startEventStream(); }, 3000);
  };
  eventSource.onmessage = scheduleRefresh;
  [
    "execution.created",
    "execution.updated",
    "execution.succeeded",
    "execution.failed",
    "execution.blocked",
    "approval.required",
    "approval.granted",
    "approval.denied",
    "agent.registered",
    "agent.assigned",
    "approval.expired",
    "policy.changed",
  ].forEach((t) => eventSource.addEventListener(t, scheduleRefresh));
}

async function refreshCurrentView() {
  // Live execution events must never replace a key or an unsaved permission edit.
  if (currentView === "gateway" || currentView === "admin" || document.querySelector("dialog[open]")) return;
  try {
    if (activeList) await activeList.reload(); else await views[currentView]();
  } catch {
    /* ignore */
  }
}

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (method !== "GET" && method !== "HEAD") {
    headers["X-Sqube-CSRF-Token"] = getCsrf();
  }
  const res = await fetch(path, { ...options, headers, credentials: "include" });
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("unauthorized");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${res.status})`);
  }
  if (res.status === 204) return null;
  return res.json();
}

function table(headers, rows) {
  const head = headers.map((h) => `<th>${h}</th>`).join("");
  const body = rows
    .map((r) => `<tr>${r.map((c,i) => `<td data-label="${headers[i]}">${c ?? ""}</td>`).join("")}</tr>`)
    .join("");
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function timestamp(value) {
  if (!value) return "—";
  const d = new Date(value);
  return isNaN(d) ? escapeText(value) : `<time title="${escapeText(value)}">${d.toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"})}</time>`;
}
const field = key => row => escapeText(row[key] || "—");
const statusColumn = ["Status", row => badge(row.status)];
const execLink = row => `<a href="#" title="${escapeText(row.execution_id)}" data-exec="${escapeText(row.execution_id)}">${escapeText(row.execution_id?.slice(0,16))}${row.execution_id?.length > 16 ? "…" : ""}</a>`;
const agentCell = row => `<div class="identity"><span class="avatar">${escapeText(row.name.slice(0,1).toUpperCase())}</span>
  <div><strong>${escapeText(row.name)}</strong><small>${escapeText(row.agent_id)}</small></div></div>`;
const attached = a => escapeText(a.policy_id ? [a.policy_id,a.policy_version].filter(Boolean).join("@") : "—");

async function renderOverview() {
  const data = await api("/api/v1/overview");
  if (currentView !== "overview") return;
  const c = data.counts;
  const stats = [["Agents", data.total_agents, "agents"],["Pending approvals",c.pending_approvals,"approvals"],
    ["Succeeded",c.succeeded,"executions"], ["Blocked",c.blocked_decisions,"executions"], ["Failed",c.failed,"executions"]];
  const gateway = currentUser?.role === "administrator" && !data.total_agents;
  content.innerHTML = heading("Overview", `Activity across your latest ${data.total_executions_sampled} executions.`) +
    `<div class="stat-grid">${stats.map(([label,n,dest]) =>
      `<button data-go="${dest}" class="stat-card">${label}<strong>${n}</strong></button>`).join("")}</div>
    ${gateway ? `<div class="welcome"><div><h3>Set up your first agent</h3>
      <p>Choose which tools it can use and which actions need approval.</p></div>
      <button class="btn btn-primary" data-go="gateway">Open MCP permissions →</button></div>` : ""}
    <div class="heading"><h3>Recent executions</h3><button class="btn" data-go="executions">View all</button></div>
    <div class="collection">${data.recent_executions.length ? table(
      ["Execution","Agent","Action","Decision","Status","Created"],
      data.recent_executions.slice(0,8).map(e => [
        execLink(e), escapeText(e.agent_id), escapeText(e.action), badge(e.decision), badge(e.status), timestamp(e.created_at)
      ])) : '<div class="empty"><strong>No executions yet</strong><p>Tool calls will appear here as agents run.</p></div>'}</div>`;
  content.querySelectorAll("[data-go]").forEach(b => b.onclick = () => load(b.dataset.go));
}

content.addEventListener("click", async e => {
  const link = e.target.closest("[data-exec]");
  if (!link) return;
  e.preventDefault();
  await showExecution(link.dataset.exec);
});

async function showExecution(id) {
  const panel = openPanel("Execution details", "<p>Loading events…</p>", true);
  try {
    const detail = await api(`/api/v1/executions/${encodeURIComponent(id)}`);
    const row = detail.execution;
    panel.querySelector("p").outerHTML = `
      <code>${escapeText(row.execution_id)}</code>
      <p>${escapeText(row.agent_id)} · ${escapeText(row.action)}</p>
      ${badge(row.decision)} ${badge(row.status)}
      <p>Correlation ID · ${escapeText(row.correlation_id || "—")}</p>
      <p>Root · ${escapeText(row.root_execution_id || "—")}</p><h3>Events</h3>
      ${table(["Time","Type","Actor"], detail.events.map(ev => [timestamp(ev.timestamp),escapeText(ev.event_type),escapeText(ev.actor)]))}`;
  } catch (err) { formError(panel,err); }
}

function renderAgents() {
  const admin = currentUser?.role === "administrator";
  return mountList({
    id:"agents", agents:true, title:"Agents", subtitle:"Find the person responsible for each agent and who can approve its requests.",
    actions:currentUser?.role === "administrator" ? '<button class="btn btn-primary" id="add">+ Add agent</button>' : "",
    placeholder:"Search agents, people or policies", empty:"No agents registered",
    status:[["active","Active"],["inactive","Inactive"]],
    columns:[["Agent",agentCell,true],["Environment",field("environment")],["Owner",field("owner")],
      ["Reviewer",a=>escapeText(a.reviewer || "Shared queue")],["Runtime",field("runtime")],statusColumn,["Policy",attached],
      ...(admin ? [["",(_,i)=>`<button class="btn" data-people="${i}">Assign people</button>`,true]] : [])],
    onDraw(list,data) {
      if (admin) {
        list.find("#add").onclick = () => addAgent(list);
        list.root.querySelectorAll("[data-people]").forEach(b => b.onclick = () =>
          assignPeople(list,data.items[b.dataset.people].agent_id));
      }
    }
  });
}
function renderExecutions() {
  return mountList({
    id:"executions", title:"Executions", subtitle:"Inspect decisions, outcomes and execution events.",
    placeholder:"Search agents, actions or IDs", empty:"No executions recorded",
    status:["SUCCEEDED","FAILED","BLOCKED","WAITING_APPROVAL","DENIED","CANCELLED","EXECUTING","APPROVED","REQUESTED","EVALUATED","EXPIRED"].map(s => [s,s.toLowerCase().replaceAll("_"," ")]),
    columns:[["Execution",execLink,true],["Agent",field("agent_id")],["Action",field("action")],["Resource",field("resource")],
      ["Decision",row=>badge(row.decision)],statusColumn,["Created",row=>timestamp(row.created_at)]]
  });
}
function renderApprovals(initialSearch = "") {
  const operator = ["operator","administrator"].includes(currentUser?.role);
  return mountList({
    id:"approvals", title:"Approvals", subtitle:"Decide requests assigned to you or open to the shared queue.",
    placeholder:"Search agents, people or IDs", empty:"No requests waiting for approval",initialSearch,
    statusLabel:"Review queue",allStatuses:"All reviews",
    status:[["mine","My reviews"],["shared","Shared queue"],["others","Assigned to others"]],
    columns:[["Agent", field("agent_id"),true],["Action",field("action"),true],["Execution",execLink],
      ["Reviewer",r=>escapeText(r.reviewer || "Shared queue"),true],["Review fields",field("review"),true],["Expires",row=>timestamp(row.expires_at)],
      ...(operator ? [["Decision",(r,i)=>r.can_decide ? `<div class="actions"><button class="btn btn-primary" data-grant="${i}">Grant</button>
        <button class="btn danger" data-deny="${i}">Deny</button></div>` : badge("Assigned"),true]] : [])],
    onDraw(list,data) {
      list.root.querySelectorAll("[data-grant],[data-deny]").forEach(b => b.onclick = async () => {
        const op = b.hasAttribute("data-grant") ? "grant" : "deny";
        const id = data.items[b.dataset[op]].approval_id;
        b.disabled = true;
        try {
          await api(`/api/v1/approvals/${encodeURIComponent(id)}/${op}`, {method:"POST", body:JSON.stringify(op==="deny" ? {reason:"denied"} : {})});
          list.notice(op==="deny" ? "Request denied." : "Request approved.");
        } catch(err) { list.notice(err.message,true); }
        await list.reload();
      });
    }
  });
}
function renderPolicies() {
  return mountList({
    id:"policies", title:"Policies", subtitle:"Policy versions registered with this control plane.",
    placeholder:"Search policies", empty:"No policies registered",
    status:[["active","Active"],["inactive","Inactive"]],
    columns:[["Policy",field("policy_id"),true],["Version",field("version")],statusColumn,["Name",field("name")],["Created",row=>timestamp(row.created_at)]]
  });
}
function renderAudit() {
  return mountList({
    id:"audit",title:"Audit log",subtitle:"Account activity and changes to access, policies and credentials.",
    placeholder:"Search actors, actions or resources",empty:"No audit entries",
    columns:[["Time",row=>timestamp(row.created_at)],["Actor",field("actor_username")],["Action",field("action"),true],
      ["Type",field("resource_type")],["Resource",field("resource_id")]]
  });
}
const views = {overview:renderOverview, agents:renderAgents, gateway:renderGateway, executions:renderExecutions,
  notifications:renderNotifications, approvals:renderApprovals, policies:renderPolicies, audit:renderAudit, admin:renderAdmin};
const menu = document.getElementById("menu");
function toggleMenu(open) {
  document.body.classList.toggle("menu-open",open);
  menu.setAttribute("aria-expanded", String(open));
}
menu.onclick = () => toggleMenu(!document.body.classList.contains("menu-open"));
document.addEventListener("keydown", e => { if (e.key==="Escape") toggleMenu(false); });

async function load(view, initialSearch) {
  toggleMenu(false);
  activeList = null;
  currentView = view;
  buttons.forEach(b => {
    b.classList.toggle("active", b.dataset.view === view);
    if (b.dataset.view === view) document.getElementById("crumb").textContent = b.textContent;
  });
  try {
    await views[view](initialSearch);
  } catch (err) {
    if (view === currentView) content.innerHTML = `<p class="error">${escapeText(err.message)}</p>`;
  }
}
function saveNoticeLink() {
  const link = location.hash.match(/^#(approval|execution)=([A-Za-z0-9_.-]{1,150})$/);
  if (!link) return;
  sessionStorage.setItem("sqube_notice", link[0]);
  history.replaceState(null, "", location.pathname);
}

async function openNotice() {
  saveNoticeLink();
  const link = sessionStorage.getItem("sqube_notice");
  sessionStorage.removeItem("sqube_notice");
  if (!link) return false;
  const [kind,id] = link.split("=");
  if (kind==="#approval") {
    queries.delete("approvals");
    await load("approvals",id);
    if (currentView === "approvals" && activeList) {
      if (activeList?.find("[data-clear]")) activeList.notice("This request is no longer pending.");
    }
  } else {
    await load("executions");
    await showExecution(id);
  }
  return true;
}

async function bootstrap() {
  saveNoticeLink();
  const cfg = await fetch("/api/v1/auth/config").then((r) => r.json());
  if (cfg.setup_required) {
    window.location.href = "/setup";
    return;
  }
  if (cfg.auth_required) {
    const me = await fetch("/api/v1/auth/me", { credentials: "include" });
    if (!me.ok) {
      window.location.href = "/login";
      return;
    }
    currentUser = await me.json();
    if (currentUser.csrf_token) {
      sessionStorage.setItem("sqube_csrf", currentUser.csrf_token);
    }
    if (userChip) {
      userChip.textContent = `${currentUser.username} (${currentUser.role})`;
    }
    document.querySelector('[data-view="gateway"]').classList.toggle("hidden", currentUser.role !== "administrator");
    document.querySelector('[data-view="audit"]').classList.toggle("hidden", currentUser.role !== "administrator");
    document.querySelector('[data-view="notifications"]').classList.toggle("hidden", currentUser.role !== "administrator");
    const team = currentUser.teams?.find(t => t.team_id === currentUser.team_id);
    const workspace = document.getElementById("workspace-name");
    if (team) workspace.textContent = team.name;
    if (currentUser.teams?.length > 1) {
      const select = document.createElement("select");
      select.setAttribute("aria-label","Active team");
      select.innerHTML = options(currentUser.teams.map(t=>[t.team_id,t.name+" · "+t.role]),currentUser.team_id);
      workspace.replaceChildren(select);
      select.onchange = async () => {
        select.disabled=true;
        try {
          await api("/api/v1/auth/team",{method:"POST",body:JSON.stringify({team_id:select.value})});
          if (currentView==="approvals") {
            const id=activeList?.query.q;
            if (/^sq_apr_[a-f0-9]{12}$/.test(id)) sessionStorage.setItem("sqube_notice","#approval="+id);
          }
          location.reload();
        } catch(err) {
          select.disabled=false;
          select.value=currentUser.team_id;
          alert(err.message);
        }
      };
    }
    const adminBtn = document.querySelector('[data-view="admin"]');
    if (adminBtn) {
      adminBtn.classList.toggle("hidden", currentUser.role !== "administrator");
    }
  }
  buttons.forEach((b) => b.addEventListener("click", () => load(b.dataset.view)));
  if (logoutBtn) {
    logoutBtn.onclick = async () => {
      if (eventSource) {
        eventSource.close();
        eventSource = null;
      }
      await fetch("/api/v1/auth/logout", { method: "POST", credentials: "include" });
      sessionStorage.removeItem("sqube_csrf");
      window.location.replace("/login");
    };
  }
  if (!await openNotice()) await load("overview");
  window.addEventListener("hashchange", openNotice);
  startEventStream();
}

bootstrap();
