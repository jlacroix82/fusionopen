"use strict";
const $ = s => document.querySelector(s);
const all = s => [...document.querySelectorAll(s)];
const esc = v => String(v ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const setup = $("#setup"), f = setup.elements;
let data, step = 0, notice, initialized = false, pendingRefresh = 0;
const newKey = () => crypto.randomUUID();
let setupKey = newKey(), taskKey = newKey();

function flash(message) {
  clearTimeout(notice);
  $("#notice").textContent = message;
  $("#notice").hidden = false;
  notice = setTimeout(() => $("#notice").hidden = true, 6000);
}
async function api(path, body) {
  const res = await fetch("/api/" + path, body === undefined ? {} : {
    method:"POST", headers:{"content-type":"application/json","x-fusionopen-token":TOKEN}, body:JSON.stringify(body)
  });
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || res.status);
  return result;
}
async function action(path, body, success) {
  try {
    const result = await api(path, body);
    if (success) flash(success);
    await refresh();
    return result;
  } catch (error) { flash(error.message); }
}
function render(selector, html) {
  const target = $(selector);
  if (target._html === html) return;
  const open = [...target.querySelectorAll("details[open]")].map(d => d.dataset.group);
  target.innerHTML = html;
  target._html = html;
  for (const d of target.querySelectorAll("details")) if (open.includes(d.dataset.group)) d.open = true;
}
function table(rows, columns, empty="Nothing here yet.") {
  if (!rows.length) return '<p>'+esc(empty)+'</p>';
  return '<div class="scroll"><table><thead><tr>'+columns.map(c=>'<th>'+c[0]+'</th>').join("")+
    '</tr></thead><tbody>'+rows.map(row=>'<tr>'+columns.map(c=>'<td>'+c[1](row)+'</td>').join("")+
    '</tr>').join("")+'</tbody></table></div>';
}
function button(action, id, label, style="") {
  return '<button class="'+style+'" data-action="'+action+'" data-id="'+esc(id)+'">'+esc(label)+'</button>';
}
function badge(text, style) {
  const tone = {active:"live",running:"live",queued:"live",merged:"ok",complete:"ok",answered:"ok",ready:"warn",
                review:"warn",paused:"warn",blocked:"bad",attention:"bad",held:"bad",failed:"bad",uncertain:"bad"};
  return '<span class="pill '+(style || tone[text] || "")+'">'+esc(text)+'</span>';
}
function page(id) {
  all(".page").forEach(x => x.hidden = x.id !== id);
  all("[data-page]").forEach(x => x.classList.toggle("selected", x.dataset.page === id));
  window.scrollTo(0, 0);
}
all("[data-page]").forEach(x => x.onclick = () => page(x.dataset.page));
$("#manage").onclick = $("#map-only").onclick = () => page("network");
all("[data-close]").forEach(x => x.onclick = () => x.closest("dialog").close());
function options(select, items, first) {
  const signature = JSON.stringify([items,first]);
  if (select.dataset.options === signature) return;
  const value = select.value;
  select.replaceChildren(new Option(first, ""), ...items.map(([id,label]) => new Option(label,id)));
  select.value = items.some(i=>i[0]===value) ? value : "";
  select.dataset.options = signature;
}

// Setup reflects the registered project and allowed workers. No probe or model request on page load.
const selectedProject = () => data.projects.find(p=>p.name===f.project.value);
function route() {
  const p = selectedProject();
  const eligible = data.workers.filter(w => p?.workers.includes(w.name) && w.installed !== false);
  const item = w => [w.name, w.name+(w.detail?" · "+w.detail:"")+(w.cooling?" (cooldown)":"")];
  const writers = eligible.filter(w=>w.type==="cli");
  options(f.lead, writers.map(item), "Choose an editor");
  options(f.partner, writers.filter(w=>w.name!==f.lead.value).map(item), "Stop and ask me");
  options(f.reviewer, eligible.filter(w=>![f.lead.value, f.partner.value].includes(w.name)).map(item), "Project checks only");
  options(f.planner, eligible.filter(w=>w.type==="api").map(item), "Stop and wait for a proposal");
  $("#route-help").textContent = writers.length ?
    "The selected route is reserved for one assignment at a time. Sign-in and model access depend on the provider." :
    "No installed CLI worker is enabled for this project. Check fo doctor and the project allow-list.";
  $("#project-help").textContent = !p ?
    "Register a project on the coordinator with fo project add ./my-app --name demo --test \"pytest -q\". Use your own check." :
    p.test && p.isolation==="worktree" ? "Git worktree · "+p.path+" · Check runs locally: "+p.test :
    "Objectives require a Git worktree and a project test command. Register both with fo project add.";
}
function syncOptions() {
  const optionsList = data.projects.map(p => [p.name,p.name]);
  options(f.project, optionsList, "Choose a registered project");
  options($("#task").elements.project, optionsList, "No project · ask only");
  options($("#sched").elements.project, optionsList, "Choose a project");
  route();
}
function showStep(n) {
  step = n;
  $("#steps").innerHTML = ["Goal","Queue","Team","Review"].map((t,i)=>
    '<div class="'+(i===step?"current":i<step?"past":"")+'">'+(i+1)+" · "+t+"</div>").join("");
  all("#setup fieldset").forEach((field,i) => { field.hidden = i!==step; field.disabled = i!==step; });
  $("#next").textContent = step===3 ? "Save draft" : "Continue →";
  $("#back").disabled = step===0;
  if (step===3) {
    const values = [["Goal",f.goal.value],["Success criteria",f.criteria.value],
      ["Project check",selectedProject()?.test],["Implementation lead",f.lead.value],
      ["Rescue",f.partner.value || "Stop on failure"],["Review",f.reviewer.value || "Project checks only"],
      ["After the last merge",f.planner.value ? "Request one suggestion from "+f.planner.value : "Wait"],
      ["Steps before review",f.mode.value==="batch"?f.budget.value:"1"]];
    $("#summary").innerHTML = values.map(([k,v])=>"<h3>"+k+"</h3><p>"+esc(v)+"</p>").join("")+
      "<h3>Milestones</h3><ol>"+tasks().map(t=>"<li>"+esc(t)+"</li>").join("")+"</ol>";
  }
}
function wizard(open) {
  $("#wizard").hidden = !open;
  $("#new").hidden = open;
  if (open) showStep(0);
}
const tasks = () => f.tasks.value.split("\n").map(t=>t.trim()).filter(Boolean);
$("#new").onclick = () => wizard(true);
$("#close-setup").onclick = () => wizard(false);
$("#back").onclick = () => showStep(step-1);
for (const sel of [f.project, f.lead, f.partner]) sel.onchange = route;
f.mode.onchange = () => {
  f.budget.disabled = f.mode.value !== "batch";
  f.budget.value = f.budget.disabled ? 1 : Math.min(3,Math.max(2,tasks().length));
};
setup.onsubmit = async e => {
  e.preventDefault();
  if (!selectedProject()?.test || selectedProject().isolation!=="worktree") {
    showStep(0); return flash("Choose a Git project with a configured test command.");
  }
  if (step < 3) return showStep(step+1);
  const result = await action("objective", {
    goal:f.goal.value, criteria:f.criteria.value, project:f.project.value, steps:tasks(), mode:f.mode.value,
    lead:f.lead.value, partner:f.partner.value, reviewer:f.reviewer.value, planner:f.planner.value, priority:Number(f.priority.value),
    budget:Number(f.budget.value), request_key:setupKey
  }, "Draft saved. Start it when the route looks right.");
  if (result) { setupKey = newKey(); setup.reset(); f.mode.onchange(); route(); wizard(false); }
};

function goals() {
  const html = data.objectives.map(o=>{
    const current = data.queue.jobs.find(j=>j.objective===o.id);
    const start = o.state==="draft" && !o.paused;
    const next = o.steps[o.cursor];
    let actions = button("handoff",o.id,"Handoff");
    if (start) actions += button("start",o.id,"Start "+(o.mode==="batch"?"batch":"step"),"primary");
    if (["active","draft","planning"].includes(o.state) || o.paused) actions += button("pause",o.id,o.paused?"Resume":"Pause");
    if (current?.status) actions += button("run",current.id,o.state==="review"?"Inspect & decide":"Inspect run","link");
    return '<section><div class="line">'+badge(o.paused?"paused":o.state)+'<strong>'+esc(o.project)+'</strong> · '+
      esc(o.mode==="batch"?"Up to "+o.budget+" steps per review":"Review every step")+'</div><h2 style="margin-top:12px">'+
      esc(o.goal)+'</h2><p>'+esc(o.criteria)+'</p><progress value="'+o.cursor+'" max="'+o.steps.length+'"></progress>'+
      '<small>'+o.cursor+' of '+o.steps.length+' steps verified · '+esc(o.lead)+(o.partner?" → "+esc(o.partner):"")+
      (o.reviewer?" · Review by "+esc(o.reviewer):"")+(o.planner?" · Suggestion by "+esc(o.planner):"")+'</small>'+
      (o.state==="review"?'<p>Review the tested changes before continuing.</p>':
       o.state==="attention"?'<p class="warn">'+esc(current?.note || "Inspect the previous assignment.")+'</p>':
       next?'<p>Next · '+esc(next)+'</p>':'')+
      '<details data-group="'+esc(o.id)+'"><summary>All milestones</summary><ol>'+
      o.steps.map((s,i)=>'<li>'+(i<o.cursor?"✓ ":"")+esc(s)+'</li>').join("")+'</ol></details>'+
      (o.proposal?'<div class="hint">Proposed next step<br>'+esc(o.proposal)+'<div class="actions">'+
       button("approve",o.id,"Add to draft")+button("reject",o.id,"Decline")+'</div></div>':'')+
      '<div class="actions">'+actions+'</div></section>';
  }).join("");
  render("#objective-list", html || ($("#wizard").hidden?'<section>Use New objective to save your first goal.</section>':""));
}

const icons = {
  db:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  bot:'<rect x="3" y="7" width="18" height="13" rx="3"/><path d="M12 7V3m-2 0h4M8 12v3m8-3v3"/>',
  folder:'<path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10H3Z"/>',
  pc:'<rect x="3" y="3" width="18" height="14" rx="2"/><path d="M12 17v4m-5 0h10"/>',
  pool:'<path d="m2 7 10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5"/>'
};
const roles = {compute:"Execution", inference:"Inference", storage:"Storage", control:"Control",
               pool:"Resource pool", review:"Review", account:"Account"};
function node(icon, name, detail, state, tone, id) {
  const tag = id ? "button":"div";
  return '<'+tag+' class="node'+(icon==="db" && !id?" root":"")+'"'+
    (id?' data-action="edit" data-id="'+esc(id)+'"':'')+'><span class="icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'+icons[icon]+
    '</svg></span><span class="name"><strong>'+esc(name)+'</strong><small>'+esc(detail)+'</small></span>'+
    badge(state,tone)+'</'+tag+'>';
}
function map(full) {
  const query = full ? $("#filter").value.trim().toLowerCase() : "";
  const matches = text => !query || text.toLowerCase().includes(query);
  const workers = data.workers.filter(w=>w.enabled && matches(w.name+" "+w.type+" "+w.detail)).map(w=>{
    const active = data.queue.jobs.find(j=>["running","uncertain"].includes(j.state) && j.plan.workers.includes(w.name));
    return node("bot",w.name,[w.type==="api"?"Inference":"CLI",w.detail,active?.project].filter(Boolean).join(" · "),
      active?(active.state==="uncertain"?"Uncertain":"Reserved"):w.cooling?"Cooldown":w.installed===false?"Missing":"Configured",
      active?"warn":w.installed===false?"bad":"");
  }).join("");
  const projects = data.projects.filter(p=>matches(p.name+" project")).map(p=>
    node("folder",p.name,p.isolation==="worktree"?"Git worktree":"In-place edits",p.test?"Check set":"No check",p.test?"ok":"warn")).join("");
  const children = new Map();
  for (const r of data.resources) {
    const parent = r.parent || "";
    if (!children.has(parent)) children.set(parent,[]);
    children.get(parent).push(r);
  }
  function resource(r) {
    const detail = r.roles.map(k=>roles[k]).join(" · ")+(r.notes?" · "+r.notes:"");
    const card = node(r.roles.includes("pool")?"pool":r.roles.includes("storage")?"db":"pc",r.name,detail,"Mapped","",r.id);
    const sub = children.get(r.id);
    return card + (sub && !query?'<details data-group="'+r.id+'"><summary>'+sub.length+
      ' member'+(sub.length===1?"":"s")+'</summary><div class="tree">'+sub.map(resource).join("")+'</div></details>':"");
  }
  const list = query ? data.resources.filter(r=>matches([r.name,r.notes,...r.roles.map(k=>roles[k])].join(" "))) : (children.get("")||[]);
  let html = node("db","Coordinator · This computer","Local queue · "+(data.orchestrator.model || data.orchestrator.kind || "rules"),
                  data.queue.paused?"Paused":"Online",data.queue.paused?"warn":"ok");
  const content = workers+projects;
  html += '<div class="tree">'+(full || data.workers.length+data.projects.length<=7 ? content :
    '<details data-group="configured"><summary>Configured workers and projects</summary>'+content+'</details>')+'</div>';
  if (list.length) html += '<h3>Mapped resources</h3>'+list.map(resource).join("");
  if (query && !list.length && !content) html += '<p>No matching resources.</p>';
  if (!full) html += '<small>Mapped resources are for planning. Adding one grants no access.</small>';
  return html;
}
$("#filter").oninput = () => render("#fullmap",map(true));
const form = $("#resource"), rf = form.elements;
$("#roles").innerHTML = Object.entries(roles).map(([k,v])=>'<label><input name="roles" type="checkbox" value="'+k+'"> '+v+'</label>').join("");
function editor(r) {
  form.reset();
  $("#resource-heading").textContent = r ? "Edit resource" : "Add resource";
  $("#remove-resource").hidden = !r;
  $("#resource-error").textContent = "";
  rf.id.value = r?.id || "";
  rf.name.value = r?.name || "";
  rf.notes.value = r?.notes || "";
  options(rf.parent, data.resources.filter(e=>e.id!==r?.id).map(e=>[e.id,e.name]), "Top level");
  rf.parent.value = r?.parent || "";
  all("#roles input").forEach(el=>el.checked = !!r?.roles.includes(el.value));
  $("#editor").showModal();
}
all("[data-add]").forEach(b=>b.onclick = () => editor());
form.onsubmit = async e => {
  e.preventDefault();
  const body = new FormData(form);
  try {
    await api("resource",{...Object.fromEntries(body),roles:body.getAll("roles")});
    $("#editor").close();
    await refresh();
  } catch(error) { $("#resource-error").textContent = error.message; }
};
$("#remove-resource").onclick = async () => {
  if (confirm("Remove this map entry? Its children will move to the top level.")) {
    await api("resource/remove",{id:rf.id.value});
    $("#editor").close();
    await refresh();
  }
};
function runLink(id) { return button("run",id,id,"link"); }
function tables() {
  const queued = data.queue.jobs.filter(j=>!["done","cancelled","retired"].includes(j.state));
  $("#count").textContent = queued.length || "";
  $("#dispatch").textContent = data.queue.paused ? "Resume dispatch" : "Pause dispatch";
  render("#jobs",table(data.queue.jobs,[
    ["Assignment",j=>(j.status?runLink(j.id):esc(j.id))+"<small>"+esc(j.task)+"</small>"],
    ["Project",j=>esc(j.project || "—")],["Route",j=>esc(j.plan.workers.join(" → "))],
    ["Status",j=>badge(j.state==="done"?j.status:j.state)+(j.state==="uncertain"?
      "<small>Confirm worker exit before retiring this assignment with fo queue --confirm-stopped.</small>":"")],
    ["Priority",j=>j.priority],["",j=>j.state==="queued"?button("cancel",j.id,"Cancel"):""]
  ],"No tasks submitted yet."));
  render("#inbox",table(data.inbox,[
    ["Task",r=>esc(r.task)],["Project",r=>esc(r.project)],["Status",r=>badge(r.status)],
    ["Worker",r=>esc(r.winner)],["",r=>button("run",r.id,"Review diff","primary")]
  ],"No changes awaiting review."));
  render("#schedules",table(data.schedules,[
    ["Cron",i=>esc(i.cron)],["Project",i=>esc(i.project)],["Task",i=>esc(i.task)],["",i=>button("unschedule",i.id,"Remove")]
  ],"No schedules yet."));
  render("#workers",table(data.workers,[
    ["Worker",w=>esc(w.name)],["Type",w=>esc(w.type)+(w.transport==="acp"?" · ACP":"")],
    ["Tier",w=>esc(w.tier)],["Uses",w=>esc(w.detail)],["State",w=>badge(!w.enabled?"off":w.cooling?"cooldown":w.installed===false?"missing":"configured")]
  ]));
  render("#runs",table(data.runs,[
    ["Run",r=>runLink(r.id)],["Status",r=>badge(r.status)],["Project",r=>esc(r.project)],
    ["Pattern",r=>esc(r.pattern)],["By",r=>esc(r.winner)],["Task",r=>esc(r.task)]
  ]));
  render("#audit",table([...data.audit].reverse(),[
    ["Time",a=>esc(a.ts)],["Event",a=>esc(a.event)],
    ["Details",a=>esc(JSON.stringify(Object.fromEntries(Object.entries(a).filter(([k])=>!["ts","event"].includes(k)))).slice(0,200))]
  ]));
}
function modal(title, html) {
  $("#detail-title").textContent = title;
  $("#detail-body").innerHTML = html;
  $("#details").showModal();
  $("#details").scrollTop = 0;
}
async function inspect(id) {
  const r = await api("run/"+id);
  let html = "<p>"+badge(r.status)+" "+esc(r.pattern)+" · "+esc(r.task)+"</p>";
  html += table(r.attempts||[],[["Worker",a=>esc(a.worker)],["Role",a=>esc(a.role)],["Result",a=>a.ok?"Returned":"Failed"]]);
  if (r.checks?.length) html += "<h3>Project checks</h3>"+r.checks.map(c=>
    "<p>"+badge(c.passed?"Passed":"Failed",c.passed?"ok":"bad")+" "+esc(c.worker)+" · "+esc(c.revision)+"</p><pre>"+esc(c.detail)+"</pre>").join("");
  html += "<h3>Summary</h3><pre>"+esc(r.summary)+"</pre>";
  if (r.workdir && ["held","failed","interrupted"].includes(r.status)) html += "<p>Inspect "+esc(r.workdir)+"</p>";
  if (r.branch) {
    const d = await api("diff/"+id);
    html += "<h3>Changes · "+esc(r.branch)+"</h3><pre>"+esc(d.diff).split("\n").map(l=>
      l.startsWith("+")?'<span class="ok">'+l+'</span>':l.startsWith("-")?'<span class="bad">'+l+'</span>':l).join("\n")+"</pre>";
    if (data.inbox.some(a=>a.id===id)) html += '<div class="actions">'+button("merge",id,"Merge","primary")+button("discard",id,"Discard branch")+'</div>';
  }
  modal("Run "+id,html);
}
document.addEventListener("click",async e=>{
  const b = e.target.closest("[data-action]");
  if (!b) return;
  const {action:kind,id} = b.dataset;
  const o = data.objectives.find(o=>o.id===id);
  try {
    if (kind==="edit") editor(data.resources.find(r=>r.id===id));
    if (kind==="run") await inspect(id);
    if (kind==="handoff") modal("Project handoff",Object.entries(await api("handoff/"+id)).map(
      ([name,body])=>"<h3>"+esc(name)+"</h3><pre>"+esc(body)+"</pre>").join(""));
    if (kind==="pause") await action("objective/pause",{id,paused:!o.paused});
    if (kind==="start") await action("objective/start",{id},"Authorized and queued");
    if (["approve","reject"].includes(kind)) await action("objective/proposal",{id,task:o.proposal,approve:kind==="approve"});
    if (kind==="unschedule") await action("schedule/remove",{id});
    if (kind==="cancel" && confirm("Cancel this queued task?")) await action("queue/cancel",{id});
    if (kind==="merge" || kind==="discard") {
      const blocked = data.inbox.find(r=>r.id===id)?.status==="blocked";
      if (!confirm(kind==="discard"?"Delete this branch?":blocked?"This change is blocked. Force merge after review?":"Merge these changes into the project now?")) return;
      $("#details").close();
      await action(kind==="merge"?"accept":"discard",{run_id:id,force:blocked},"Decision recorded");
    }
  } catch (error) { flash(error.message); }
});
$("#dispatch").onclick = () => action("queue/pause",{paused:!data.queue.paused});
$("#task").onsubmit = async e => {
  e.preventDefault();
  const result = await action("task",{...Object.fromEntries(new FormData(e.target)),key:taskKey});
  if (result) { taskKey = newKey(); flash("Queued "+result.id); e.target.elements.task.value = ""; }
};
$("#sched").onsubmit = async e => {
  e.preventDefault();
  if (await action("schedule",Object.fromEntries(new FormData(e.target)))) e.target.reset();
};
async function refresh() {
  const token = ++pendingRefresh;
  try {
    const state = await api("state");
    if (token!==pendingRefresh) return;
    data = state;
    $("#service").textContent = data.queue.paused ? "Dispatch paused" : "Coordinator online";
    $("#service").className = "pill "+(data.queue.paused?"warn":"ok");
    syncOptions();
    if (!initialized) { wizard(!data.objectives.length); initialized = true; }
    goals(); tables();
    render("#map",map(false)); render("#fullmap",map(true));
  } catch (error) {
    $("#service").textContent = "Disconnected";
    $("#service").className = "pill bad";
    flash(error.message);
  }
}
page("goals");
refresh();
setInterval(refresh,4000);
