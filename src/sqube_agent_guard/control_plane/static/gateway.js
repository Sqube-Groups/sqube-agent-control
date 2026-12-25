const decisionLabels = {BLOCK:"Block", REQUIRE_APPROVAL:"Ask for approval", ALLOW:"Allow"};
const agentPath = id => "/api/v1/gateway/agents/" + encodeURIComponent(id);
const register = body => api("/api/v1/agents?create_only=true",{method:"POST",body:JSON.stringify(body)});
const changeAccess = (id,body) => api(agentPath(id),{method:"POST",body:JSON.stringify(body)});
let comparedTool = "issue_refund";

function addAgent(list) {
  const dialog = openPanel("Add agent", `<form>
    <label>Display name<input name="name" placeholder="Customer support" required maxlength="100"></label>
    <label>Agent ID<input name="agent_id" placeholder="support" pattern="[A-Za-z0-9_][A-Za-z0-9_.\\-]{0,63}" maxlength="64" required></label>
    <label>Environment<input name="environment" placeholder="production" maxlength="64"></label>
    <label>Runtime<input name="runtime" placeholder="OpenAI Agents SDK" maxlength="64"></label>
    <p>New agents start with every MCP tool blocked.</p>
    <button class="btn btn-primary">Add agent</button></form>`);
  dialog.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    e.submitter.disabled = true;
    const body = Object.fromEntries(new FormData(e.target));
    try {
      await register(body);
      dialog.close();
      await list.reset(body.agent_id);
      list.notice(`Added ${body.name}.`);
    } catch(err) { formError(dialog,err); e.submitter.disabled=false; }
  };
}

function connection(a) {
  return a.status !== "active" ? badge("Inactive") : a.paused ? badge("Paused") : a.has_key ? badge("Active") : badge("No key");
}

async function renderGateway() {
  await mountList({
    id:"gateway", endpoint:"/api/v1/gateway", title:"MCP permissions", agents:true,
    subtitle:"Compare saved tool rules and manage access for each agent.",
    actions:'<button class="btn" id="connect">Connection</button><button class="btn btn-primary" id="add">+ Add agent</button>',
    placeholder:"Search agents or policies", empty:"No agents yet",
    status:[["active","Active key"],["unissued","No key"],["paused","Paused"],["inactive","Inactive"]],
    columns:[["Agent",agentCell,true],["Environment",field("environment")],["Access",connection],
      ["Saved rule", a => {
        const decision = a.effective[comparedTool];
        return decision ? `<span class="badge badge-${decision.toLowerCase()}">${decisionLabels[decision]}</span>` : "—";
      },true],["Policy",attached],["",(_,i)=>`<button class="btn" data-manage="${i}">Manage <span aria-hidden="true">›</span></button>`,true]],
    prepare(list,data) {
      const {tools,mode,offline} = data;
      if (mode === "disabled") {
        list.root.innerHTML = heading("MCP permissions","The optional gateway is off.") +
          '<div class="welcome"><p>Start the gateway image with <code>SQUBE_MCP_DEMO=1</code> for sample tools or configure <code>SQUBE_MCP_UPSTREAM_URL</code> to connect a server. Local SDK policies still work.</p></div>';
        return false;
      }
      data.items = data.agents;
      if (!tools.some(t => t.name === comparedTool)) comparedTool = tools[0]?.name;
      list.find(".extra").innerHTML = `<div class="comparison">
        <div class="actions">${tools.length ? `<label for="gw-compare">Compare tool</label>
          <select id="gw-compare">${options(tools.map(t => [t.name,t.name]),comparedTool)}</select>` : ""}
          <span class="badge">${mode==="demo"?"Demo":"Streamable HTTP"}</span></div>
        <small>${offline ? "Discovery failed. You can still pause or revoke access." :
          "Preview only. Live calls require an active key."}</small></div>`;
      const select = list.find("#gw-compare");
      if (select) select.onchange = () => { comparedTool = select.value; list.redraw(); };
      list.find("#add").onclick = () => addAgent(list);
      list.find("#connect").onclick = () => openPanel("Connect an agent",`
        <p>Use Streamable HTTP and send the agent’s key in the Authorization header.</p>
        <code>${escapeText(location.origin)}/mcp</code>
        <p>Open Manage to issue a separate key for each agent. Keep keys in your application’s secret store.</p>
        <p>${mode==="demo" ? "Demo tools only simulate actions. No customer data changes." : "Only calls routed through this gateway are checked."}</p>`);
    },
    onDraw(list,data) {
      if (data.mode==="demo" && !data.total && !list.find("[data-clear]")) {
        list.find(".empty").innerHTML = `<strong>Try two sample agents</strong>
          <p>Support asks for approval on refunds. Finance can issue them.<br>Both block deletion. No keys are issued.</p>
          <button id="gw-examples" class="btn btn-primary">Load sample agents</button>`;
        list.find("#gw-examples").onclick = async e => {
          e.target.disabled = true;
          try {
            for (const [agent_id,name,refund] of [["support","Support","REQUIRE_APPROVAL"],["finance","Finance","ALLOW"]]) {
              await register({agent_id,name,environment:"demo"});
              await changeAccess(agent_id,{operation:"permissions",revision:0,catalog_version:data.catalog_version,
                permissions:{read_customer:"ALLOW", issue_refund:refund}});
            }
          } catch (err) { list.notice(err.message,true); }
          await list.reload();
        };
      }
      list.root.querySelectorAll("[data-manage]").forEach(b => b.onclick = () =>
        editAgent(list,data,data.items[b.dataset.manage]));
    }
  });
}

function editAgent(list, data, agent) {
  const {tools,catalog_version} = data;
  const draft = {...agent.permissions};
  const dialog = openPanel(agent.name, `
    <div class="actions"><code>${escapeText(agent.agent_id)}</code> ${connection(agent)}
    <span>${escapeText(agent.environment || "No environment")}</span></div>
    <div class="section-head"><h3>Tool permissions</h3><span>${tools.length} tools</span></div>
    ${agent.policy_id ? `<p>Policy ${attached(agent)} can further restrict saved choices.</p>` : ""}
    ${tools.length ? `<div class="actions"><input type="search" aria-label="Search tools" placeholder="Search tools">
      <button class="btn" data-copy>Copy rules</button></div>
      <div id="tool-list"></div>
      <div class="actions"><button class="btn btn-primary" data-edit="permissions" disabled>Save changes</button>
      <span id="changes" role="status">New tools start blocked.</span></div>` : "<p>No tools available.</p>"}
    <hr><h3>Agent access</h3>
    <p>Pausing stops new calls and pending reviews. Already running actions may finish.</p>
    <div class="actions"><button class="btn" data-edit="issue">${agent.has_key ? "Rotate" : "Issue"} key</button>
      <button class="btn" data-edit="${agent.paused ? "resume" : "pause"}">${agent.paused ? "Resume" : "Pause"}</button>
      ${agent.has_key ? '<button class="btn danger" data-edit="revoke">Revoke key</button>' : ""}</div>`, true);
  const find = s => dialog.querySelector(s);
  const search = find("input[type=search]");
  let dirty = false, busy = false;
  const canDiscard = () => !dirty || confirm("Discard unsaved tool changes?");
  dialog.oncancel = e => { if (busy || !canDiscard()) e.preventDefault(); };
  function reflect() {
    const n = tools.filter(t => draft[t.name] !== agent.permissions[t.name]).length;
    dirty = n > 0;
    find("[data-edit=permissions]").disabled = !dirty;
    find("#changes").textContent = dirty ? `${n} unsaved change${n===1?"":"s"}` : "New tools start blocked.";
  }
  function drawTools() {
    const term = search.value.toLowerCase().trim();
    find("#tool-list").innerHTML = tools.map(({name, description},i) => {
      if (!name.toLowerCase().includes(term)) return "";
      const limit = agent.effective[name];
      return `<div class="tool"><div><code>${escapeText(name)}</code><small>${escapeText(description)}</small>
        ${limit !== agent.permissions[name] ? `<small>Saved policy limit · ${decisionLabels[limit]}</small>` : ""}</div>
        <select aria-label="${escapeText(name)}" data-tool="${i}" data-decision="${draft[name]}">
        ${options(Object.entries(decisionLabels),draft[name])}</select></div>`;
    }).join("") || "<p>No matching tools</p>";
    dialog.querySelectorAll("[data-tool]").forEach(s => s.onchange=()=>{
      draft[tools[s.dataset.tool].name] = s.dataset.decision = s.value;
      reflect();
    });
    reflect();
  }
  if (search) {
    drawTools();
    search.oninput = drawTools;
    find("[data-copy]").onclick = () => {
      const copy = openPanel("Copy tool rules",`<form><label>Source agent ID<input name="source" maxlength="150" required></label>
        <p>Replace the draft with this agent’s effective tool rules. Review changes before saving. Keys and policies stay separate.</p>
        <button class="btn btn-primary">Preview changes</button></form>`);
      copy.querySelector("form").onsubmit = async e => {
        e.preventDefault();
        const id = e.target.elements.source.value.trim();
        try {
          const result = await api("/api/v1/gateway?" + new URLSearchParams({agent_id:id}));
          const source = result.agents.find(a => a.agent_id === id);
          if (!source) throw new Error("Agent ID not found.");
          if (result.catalog_version !== catalog_version) throw new Error("Tool catalog changed. Refresh this page.");
          for (const tool of tools) draft[tool.name] = source.effective[tool.name];
          search.value = "";
          drawTools();
          copy.close();
        } catch(err) { formError(copy,err); }
      };
    };
  }
  dialog.querySelectorAll("[data-edit]").forEach(button => button.onclick = async () => {
    const op = button.dataset.edit;
    if (busy || (op !== "permissions" && !canDiscard())) return;
    if ((op==="revoke" || (op==="issue" && agent.has_key)) &&
        !confirm(`Invalidate the current key for ${agent.name} immediately?`)) return;
    const body = {operation:op,revision:agent.revision};
    if (op==="permissions") Object.assign(body,{catalog_version,permissions:draft});
    busy = true;
    dialog.querySelectorAll("button,select,input").forEach(b=>b.disabled=true);
    try {
      const result = await changeAccess(agent.agent_id,body);
      dialog.close();
      if (result.key) displayKey(result.key);
      list.notice(`Saved changes for ${agent.name}.`);
      await list.reload();
    } catch(err) {
      busy = false;
      dialog.querySelectorAll("button,select,input").forEach(b=>b.disabled=false);
      if (search) reflect();
      formError(dialog,err);
    }
  });
}

function displayKey(key) {
  const dialog = openPanel("Store this key now", `<p>This key appears only once. Use it for one agent.</p>
    <input readonly aria-label="Agent key" autocomplete="off">
    <div class="actions"><button class="btn btn-primary" id="gw-copy">Copy key</button><button class="btn" id="gw-close">Done</button></div>`);
  dialog.id = "gw-key";
  const secret = dialog.querySelector("input");
  secret.value = key;
  dialog.querySelector("#gw-close").onclick = () => dialog.close();
  dialog.querySelector("#gw-copy").onclick = async e => {
    try {
      await navigator.clipboard.writeText(secret.value);
      e.target.textContent = "Copied";
    } catch { secret.select(); e.target.textContent = "Press Ctrl/Cmd+C"; }
  };
  dialog.addEventListener("close",()=> { secret.value = ""; });
}
