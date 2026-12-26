// One paging model for every large collection. Persist display choices only.
let activeList = null;
const queries = new Map();

function options(entries, value) {
  return entries.map(([id, label]) =>
    `<option value="${escapeText(id)}" ${String(id) === String(value) ? "selected" : ""}>${escapeText(label)}</option>`
  ).join("");
}

function heading(title, subtitle, actions = "") {
  return `<header class="heading"><div><h2>${title}</h2><p>${subtitle}</p></div>
    <div class="actions">${actions}</div></header>`;
}

function openPanel(title, body, drawer = false) {
  const panel = document.createElement("dialog");
  if (drawer) panel.className = "drawer";
  panel.setAttribute("aria-label", title);
  panel.innerHTML = `<header><h2>${escapeText(title)}</h2><button class="icon-close" aria-label="Close">×</button></header>
    <div class="panel-body">${body}<div class="form-error" role="alert"></div></div>`;
  panel.querySelector(".icon-close").onclick = () => panel.requestClose ? panel.requestClose() : panel.close();
  panel.onclose = () => panel.remove();
  content.append(panel);
  panel.showModal();
  return panel;
}

function formError(panel, err) {
  const note = panel.querySelector(".form-error");
  note.className = "form-error error";
  note.textContent = err.message;
  note.scrollIntoView({block: "nearest"});
}

async function mountList(config) {
  const {id, title, subtitle, actions, columns, status, agents, empty} = config;
  const viewKey = `sqube.view.${currentUser?.username}.${id}`;
  const prefs = JSON.parse(localStorage.getItem(viewKey) || "{}");
  const queryKey = config.endpoint || id;
  const query = queries.get(queryKey) || {page:1, page_size:prefs.size || 10, q:config.initialSearch || "", sort:"default", status:"", environment:""};
  queries.set(queryKey, query);
  const save = () => localStorage.setItem(viewKey, JSON.stringify(prefs));
  const root = document.createElement("section");
  root.innerHTML = `${config.target ? "" : heading(title, subtitle, actions || "")}
    <div class="notice" role="status"></div>
    <div class="extra"></div>
    <div class="collection">
      <div class="toolbar">
        <label class="search"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m16 16 5 5"/></svg>
          <input type="search" maxlength="150" aria-label="Search ${title}" placeholder="${config.placeholder || "Search"}" value="${escapeText(query.q)}"></label>
        ${agents ? '<select name="environment" aria-label="Environment"><option>All environments</option></select>' : ""}
        ${status ? `<select name="status" aria-label="${config.statusLabel || "Status"}">${options([["",config.allStatuses || "All statuses"],...status],query.status)}</select>` : ""}
        <select name="sort" aria-label="Sort order">${options([["default",agents || config.alphabetical ? "Name A–Z" : "Newest first"],["reverse",agents || config.alphabetical ? "Name Z–A" : "Oldest first"]],query.sort)}</select>
        <button class="btn" data-views><svg viewBox="0 0 24 24"><path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2"/><circle cx="15" cy="17" r="2"/></svg>View</button>
        <button class="btn" aria-label="Refresh" title="Refresh" data-refresh><svg viewBox="0 0 24 24"><path d="M20 4v6h-6M20 10a8.5 8.5 0 1 0 0 6"/></svg></button>
      </div>
      <div class="results" aria-live="polite"></div>
      <div class="pager"></div>
    </div>`;
  (config.target || content).replaceChildren(root);
  const find = s => root.querySelector(s);
  let serial = 0, timer, data;
  const list = { root, find, query, reload, redraw:draw, notice(message, error = false) {
    find(".notice").textContent = message;
    find(".notice").classList.toggle("error", error);
  }};
  activeList = list;
  function draw() {
    const {items, total, page, page_size: size} = data;
    const visible = columns.filter(([key,,required]) => required || !prefs.hidden?.includes(key));
    const rows = items.map((item, i) => visible.map(([,read]) => read(item, i, data)));
    const filtered = query.status || query.q || query.environment;
    const result = find(".results");
    result.classList.toggle("compact", !!prefs.compact);
    result.innerHTML = rows.length ? table(visible.map(([key]) => escapeText(key)), rows) :
      `<div class="empty"><strong>${filtered ? "No matches" : empty}</strong>
        ${filtered ? '<button class="btn" data-clear>Clear filters</button>' : config.emptyBody || ""}</div>`;
    if (find("[data-clear]")) find("[data-clear]").onclick = () => reset();
    const last = Math.max(1, Math.ceil(total/size));
    find(".pager").innerHTML = `<span>${total ? (page-1)*size+1 : 0}–${Math.min(page*size,total)} of ${total}</span>
      <label>Rows <select aria-label="Rows per page">${options([10,25,50,100].map(n => [n,n]),size)}</select></label>
      <button class="btn" aria-label="Previous page" ${page <= 1 ? "disabled" : ""}>‹</button>
      <span>Page ${page} of ${last}</span>
      <button class="btn" aria-label="Next page" ${page >= last ? "disabled" : ""}>›</button>`;
    find(".pager select").onchange = e => {
      query.page_size = prefs.size = Number(e.target.value);
      save();
      change();
    };
    find('[aria-label="Next page"]').onclick = () => turn(1);
    find('[aria-label="Previous page"]').onclick = () => turn(-1);
    config.onDraw?.(list, data);
  }
  async function reload() {
    const request = ++serial;
    root.setAttribute("aria-busy", "true");
    try {
      const response = await api(`${config.endpoint || "/api/v1/dashboard/" + id}?${new URLSearchParams(query)}`);
      if (!root.isConnected || request !== serial) return;
      data = response;
      if (config.prepare?.(list, data) === false) return;
      query.page = data.page;
      if (agents) {
        const envs = new Set(data.environments);
        if (query.environment) envs.add(query.environment);
        find("[name=environment]").innerHTML = options([["","All environments"], ...[...envs].map(n=>[n,n])],query.environment);
      }
      draw();
    } catch (err) {
      if (request === serial) list.notice(err.message, true);
    } finally {
      if (request === serial) root.removeAttribute("aria-busy");
    }
  }
  function change() {
    query.page = 1;
    reload();
  }
  function turn(delta) {
    query.page += delta;
    reload();
    find(".toolbar").scrollIntoView({block:"nearest"});
  }
  function reset(term = "") {
    query.environment = query.status = "";
    find("input[type=search]").value = query.q = term;
    root.querySelectorAll("[name=status],[name=environment]").forEach(s => s.value = "");
    query.page = 1;
    return reload();
  }
  list.reset = reset;
  find("input[type=search]").oninput = e => {
    query.q = e.target.value;
    clearTimeout(timer);
    serial++;
    timer = setTimeout(() => { if (root.isConnected) change(); }, 220);
  };
  root.querySelectorAll(".toolbar select").forEach(s => s.onchange = () => { query[s.name] = s.value; change(); });
  find("[data-refresh]").onclick = () => { list.notice(""); reload(); };
  find("[data-views]").onclick = () => {
    const panel = openPanel("Customize view", `<form><h3>Visible columns</h3>
      ${columns.map(([key,,required],i)=>`<label class="check"><input value="${i}" type="checkbox" name="column"
        ${required || !prefs.hidden?.includes(key) ? "checked" : ""} ${required ? "disabled" : ""}>${escapeText(key || "Actions")}</label>`).join("")}
      <hr><label class="check"><input type="checkbox" name="compact" ${prefs.compact ? "checked" : ""}>Compact rows</label>
      <p>Saved on this browser for your account.</p><button class="btn btn-primary">Apply view</button></form>`);
    panel.querySelector("form").onsubmit = e => {
      e.preventDefault();
      prefs.hidden = Array.from(panel.querySelectorAll('[name=column]:not(:checked)'), i => columns[i.value][0]);
      prefs.compact = e.target.elements.compact.checked;
      save();
      panel.close();
      if (data) draw();
    };
  };
  await reload();
}
