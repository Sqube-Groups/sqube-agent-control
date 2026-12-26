function adminForm(title, fields, submit, after) {
  const panel = openPanel(title,`<form>${fields}<button class="btn btn-primary">Save</button></form>`);
  panel.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    e.submitter.disabled = true;
    try {
      const result = await submit(Object.fromEntries(new FormData(e.target)));
      panel.close();
      if (currentView === "admin") await after(result);
    } catch(err) { formError(panel,err); e.submitter.disabled = false; }
  };
}

async function renderAdmin(selected) {
  const [teams,sso] = await Promise.all([api("/api/v1/admin/teams"),api("/api/v1/admin/sso/providers")]);
  if (currentView !== "admin") return;
  content.innerHTML = heading("Administration","Manage dashboard access and sign-in methods.") +
    `<div class="collection admin-section">
    <div class="heading"><h3>Team members</h3><div class="actions">
    <button class="btn" id="create-team">New team</button>
    <button class="btn btn-primary" id="add-member">+ Add member</button></div></div>
    <select aria-label="Team" id="team">${options(teams.map(t=>[t.team_id,t.name]),selected || currentUser.team_id)}</select>
    <p>Teams share the same agents and activity. Viewers can read, operators can also decide shared and assigned reviews, and administrators manage access across this server.</p>
    <div id="members"></div></div>
    <div class="collection admin-section"><div class="heading"><h3>Single sign-on</h3>
    <button class="btn" id="sso-add">Add OIDC provider</button></div>
    ${sso.length ? table(["Name","Protocol","Status"],sso.map(s=>[escapeText(s.display_name),escapeText(s.protocol),badge(s.enabled?"Active":"Disabled")])) :
      '<p>Connect an OpenID Connect provider to let your team sign in.</p>'}</div>`;
  const team = document.getElementById("team");
  const post = (path,body) => api("/api/v1/admin/"+path,{method:"POST",body:JSON.stringify(body)});
  function memberDialog(member) {
    const id = team.value;
    adminForm(member ? "Edit role" : "Add member",
      `<label>Username<input name="username" maxlength="100" required value="${escapeText(member?.username)}" ${member?"readonly":""}></label>
      <label>Account email<input type="email" name="email" placeholder="person@example.com" value="${escapeText(member?.email)}"></label>
      <label>Dashboard role<select name="role" required ${member?.username===currentUser.username?"disabled":""}>
        ${options([["viewer","Viewer"],["operator","Operator"],["administrator","Administrator"]],member?.role || "viewer")}</select></label>
      ${member ? "" : '<label>Initial password for a new account<input type="password" minlength="8" name="password" autocomplete="new-password"></label><p>Leave blank for an existing account.</p>'}
      <p>This role applies to the shared control plane.</p>`,
      body => {
        if (!member && !body.email) delete body.email;
        return post("teams/"+encodeURIComponent(id)+"/members",{...body,role:body.role || member.role});
      }, () => renderAdmin(id));
  }
  team.onchange = async () => {
    const id = team.value;
    await mountList({
      id:"members", title:"Team members", target:document.getElementById("members"),
      endpoint:"/api/v1/dashboard/teams/"+encodeURIComponent(id)+"/members",
      empty:"No members in this team.", placeholder:"Search members", alphabetical:true,
      allStatuses:"All roles", statusLabel:"Filter roles",
      status:[["viewer","Viewer"],["operator","Operator"],["administrator","Administrator"]],
      columns:[["Username",field("username"),true],["Role",m=>badge(m.role),true],["Email",field("email")],
        ["Added",m=>timestamp(m.created_at)],["",(m,i)=>`<button class="btn" data-member="${i}">${m.username===currentUser.username?"Edit email":"Edit role"}</button>`,true]],
      onDraw(list,data) {
        list.root.querySelectorAll("[data-member]").forEach(b=> b.onclick = () => memberDialog(data.items[b.dataset.member]));
      }
    });
  };
  document.getElementById("add-member").onclick = () => memberDialog();
  document.getElementById("create-team").onclick = () => adminForm("New team",'<label>Team name<input name="name" required maxlength="100"></label>',
    body=>post("teams",body), r=>renderAdmin(r.team_id));
  document.getElementById("sso-add").onclick = () => adminForm("Add OIDC provider",`
    <label>Display name<input name="display_name" required></label>
    <label>Issuer URL<input name="issuer" type="url" required></label>
    <label>Client ID<input name="client_id" required></label>
    <label>Client secret<input name="client_secret" type="password"></label>
    <label>Default role<select name="default_role"><option>viewer</option><option>operator</option><option>administrator</option></select></label>
    <label class="check"><input type="checkbox" name="enabled" checked>Enabled</label>`,
    f=>post("sso/providers",{protocol:"oidc",display_name:f.display_name,enabled:!!f.enabled,
      config:{issuer:f.issuer,client_id:f.client_id,client_secret:f.client_secret||undefined,default_role:f.default_role}}),()=>renderAdmin(team.value));
  await team.onchange();
}
