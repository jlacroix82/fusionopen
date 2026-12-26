"use strict";
const $ = s => document.querySelector(s);
const all = s => [...document.querySelectorAll(s)];
const esc = v => String(v ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const setup = $("#setup"), f = setup.elements;
let data, step = 0, notice, initialized = false, pendingRefresh = 0;
const newKey = () => crypto.randomUUID();
let setupKey = newKey(), taskKey = newKey();

function flash(message, bad=false) {
  clearTimeout(notice);
  $("#notice").textContent = message;
  $("#notice").classList.toggle("bad", bad);
  $("#notice").hidden = false;
  notice = setTimeout(() => $("#notice").hidden = true, bad ? 15000 : 6000);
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
  } catch (error) { flash(error.message, true); }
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
  if (id==="evidence") loadEvidence();
  if (id==="briefing") showBrief();
  all(".page").forEach(x => x.hidden = x.id !== id);
  if (id==="studio") loadBoard();
  if (id==="network") loadRegistry();
  if (id==="companion") loadCompanion();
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
const directed = () => f.mode.value === "director";
function route() {
  const p = selectedProject();
  const eligible = data.workers.filter(w => p?.workers.includes(w.name) && w.installed !== false);
  const item = w => [w.name, w.name+(w.detail?" · "+w.detail:"")+(w.cooling?" (cooldown)":"")];
  const writers = eligible.filter(w=>w.type==="cli");
  options(f.lead, writers.map(item), "Choose an editor");
  options(f.partner, writers.filter(w=>w.name!==f.lead.value).map(item), "Stop and ask me");
  options(f.reviewer, eligible.filter(w=>![f.lead.value, f.partner.value].includes(w.name)).map(item), "Project checks only");
  const planners = eligible.filter(w=> directed() ?
    w.director && ![f.lead.value,f.partner.value,f.reviewer.value].includes(w.name) : w.type==="api");
  options(f.planner, planners.map(item), directed()?"Choose a director":"Stop and wait for a proposal");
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
  const trace = $("#tr-project"), before = trace.value;
  options(trace, optionsList, "Choose a registered project");
  if (before !== trace.value) trace.dispatchEvent(new Event("change"));
  const selector = $("#rd-project"), previous = selector.value;
  options(selector, optionsList, "Choose a registered project");
  if (previous !== selector.value) selector.dispatchEvent(new Event("change"));
  if (!optionsList.length) $("#rd-help").textContent = "Register a repository with fo project add <folder> to get started.";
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
      directed()?["Technical director",f.planner.value]:["After the last merge",f.planner.value ? "Request one suggestion from "+f.planner.value : "Wait"],
      ["Steps before review",f.mode.value==="supervised"?"1":f.budget.value]];
    $("#summary").innerHTML = values.map(([k,v])=>"<h3>"+k+"</h3><p>"+esc(v)+"</p>").join("")+
      (directed()?"<p>Review the director’s file and time limits before you start.</p>":
        "<h3>Milestones</h3><ol>"+tasks().map(t=>"<li>"+esc(t)+"</li>").join("")+"</ol>");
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
for (const sel of [f.project, f.lead, f.partner, f.reviewer]) sel.onchange = route;
f.mode.onchange = () => {
  f.budget.disabled = f.mode.value === "supervised";
  f.budget.max = directed()?10:50;
  f.budget.value = f.budget.disabled ? 1 : directed()?3:Math.min(3,Math.max(2,tasks().length));
  $("#fixed-steps").hidden = directed();
  f.tasks.required = !directed();
  f.planner.required = directed();
  $("#planner-label").textContent = directed()?"Technical director":"Optional planner";
  $("#planner-help").hidden = directed();
  $("#director-help").hidden = $("#director-route").hidden = !directed();
  route();
};
setup.onsubmit = async e => {
  e.preventDefault();
  if (!selectedProject()?.test || selectedProject().isolation!=="worktree") {
    showStep(0); return flash("Choose a Git project with a configured test command.");
  }
  if (step < 3) return showStep(step+1);
  const result = await action("objective", {
    goal:f.goal.value, criteria:f.criteria.value, project:f.project.value, steps:directed()?[]:tasks(), mode:f.mode.value,
    lead:f.lead.value, partner:f.partner.value, reviewer:f.reviewer.value, planner:f.planner.value, priority:Number(f.priority.value),
    budget:Number(f.budget.value), request_key:setupKey
  }, "Draft saved. Start it when the route looks right.");
  if (result) { setupKey = newKey(); setup.reset(); f.mode.onchange(); route(); wizard(false); }
};

function goals() {
  const html = data.objectives.map(o=>{
    const latest = data.queue.jobs.find(j=>j.objective===o.id);
    const current = o.state==="review" ? data.queue.jobs.find(j=>j.objective===o.id && j.status==="ready") : latest;
    const start = o.state==="draft" && !o.paused;
    const director = o.mode==="director";
    const next = o.steps[o.cursor];
    let actions = button("handoff",o.id,"Handoff");
    if (start) actions += director ? button("direct",o.id,"Set limits & start","primary") :
      button("start",o.id,"Start "+(o.mode==="batch"?"batch":"step"),"primary");
    if (start && !o.cursor && o.mode==="batch" && o.planner && o.budget>o.steps.length)
      actions += button("continue-window",o.id,"Allow continuation");
    if (["active","draft","planning"].includes(o.state) || o.paused) actions += button("pause",o.id,o.paused?"Resume":"Pause");
    if (current?.status) actions += button("run",current.id,o.state==="review"?"Inspect & decide":"Inspect run","link");
    if (o.state==="review" && !o.paused && current?.revision) actions += button("correct",o.id,"Verify correction");
    if (latest?.status && current && latest.id!==current.id) actions += button("run",latest.id,"Inspect stopped step","link");
    return '<section><div class="line">'+badge(o.paused?"paused":o.state)+'<strong>'+esc(o.project)+'</strong> · '+
      esc(director?"Director · "+o.planner:o.mode==="batch"?"Up to "+o.budget+" steps per review":"Review every step")+'</div><h2 style="margin-top:12px">'+
      esc(o.goal)+'</h2><p>'+esc(o.criteria)+'</p>'+
      (o.state==="observed"?"<small>Advisory only · no edits assigned</small>":
      '<progress value="'+o.cursor+'" max="'+(director?o.budget:o.steps.length)+'"></progress>'+
      '<small>'+o.cursor+' of '+(director?o.budget:o.steps.length)+' steps verified · '+esc(o.lead)+(o.partner?" → "+esc(o.partner):"")+
      (o.reviewer?" · Review by "+esc(o.reviewer):"")+(o.planner&&!director?" · Suggestion by "+esc(o.planner):"")+'</small>')+
      (o.direction?'<h3>Assessment · '+esc(o.direction.disposition)+'</h3><p>'+esc(o.direction.assessment)+'</p>'+
        (o.direction.priorities.length?'<details data-group="rank-'+esc(o.id)+'"><summary>Ranked options</summary><ol>'+
          o.direction.priorities.map(x=>'<li>'+esc(x.step)+'<small>'+esc(x.verify)+' · '+esc(x.files.join(", "))+'</small></li>').join("")+
          '</ol></details>':""):"")+
      (o.state==="review"?'<p>Review the tested changes before continuing.</p>':
       o.state==="attention"?'<p class="warn">'+esc(current?.note || "Inspect the previous assignment.")+'</p>':
       next?'<p>Next · '+esc(next)+'</p>':'')+
      (o.continuation?'<p class="hint">'+(o.continuation.state==="active"?
        'Up to '+o.continuation.maximum+' total steps · Dispatch until '+esc(stamp(o.continuation.deadline)):
        (director?"":"Follow-ups stopped · "+esc(o.continuation.reason||"finished")))+
        (o.continuation.files?.length?'<small>'+(director?"Scope":"Follow-up files")+' · '+esc(o.continuation.files.join(", "))+'</small>':"")+'</p>':"")+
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
    return node("bot",w.name,[w.type==="api"?"Inference":"CLI",w.detail,active?.project,w.requires && describe(w.requires),w.hardware_issue].filter(Boolean).join(" · "),
      active?(active.state==="uncertain"?"Uncertain":"Reserved"):w.cooling?"Cooldown":w.hardware_issue?"Incompatible":w.installed===false?"Missing":"Configured",
      active?"warn":w.installed===false||w.hardware_issue?"bad":"");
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
  const devices = data.team.devices.filter(d=>d.state==="approved" && matches([d.name,d.project,...d.capabilities,describe(d.spec)].join(" "))).map(d=>
    node("pc",d.name,[d.project,...d.capabilities,describe(d.spec),d.verified?"Probe verified":"Awaiting probe"].filter(Boolean).join(" · "),
         workerState(d),!d.online?"":d.active?"live":"ok")).join("");
  const stations=data.desktops.filter(d=>matches(d.name+" "+d.project+" NOCA desktop")).map(d=>desktopCard(d,full)).join("");
  const gpus=data.gpus.filter(d=>matches([d.name,d.source,"GPU",d.benchmark?.device,d.replay].join(" "))).map(d=>gpuCard(d,full)).join("");
  const content = workers+projects+(devices?'<h3>Paired devices</h3>'+devices:"")+
    (gpus?'<h3>GPU workstations</h3>'+gpus:"")+
    (stations?'<h3>NOCA desktops</h3>'+stations:"");
  html += '<div class="tree">'+(full || data.workers.length+data.projects.length<=7 ? content :
    '<details data-group="configured"><summary>Configured workers and projects</summary>'+content+'</details>')+'</div>';
  if (list.length) html += '<h3>Mapped resources</h3>'+list.map(resource).join("");
  if (query && !list.length && !content) html += '<p>No matching resources.</p>';
  if (!full) html += '<small>Mapped resources are for planning. Adding one grants no access.</small>';
  return html;
}
function machineCards() {
  const query=$("#filter").value.trim().toLowerCase();
  const cards=paired().map(d=>{
    const s=d.spec, h=s.hardware, g=data.gpus.find(x=>x.name===s.station);
    if(![d.name,d.project,...d.capabilities,describe(s),g?.project,g?.source,g?.benchmark?.device].join(" ").toLowerCase().includes(query)) return "";
    const row=(title,body)=>'<div class="machine-row"><small>'+esc(title)+'</small><span>'+esc(body)+'</span></div>';
    const hardware=h?row("System",hardwareLabel(h))+
      ((h.accelerators||[]).map(c=>row(c.kind.toUpperCase(),c.name+" · driver "+c.driver)).join("")||row("GPU","Unknown"))+
      row("On PATH",h.tools.join(", ")||"None detected"):"<p>Hardware unknown. Ask the owner for a snapshot.</p>";
    const replay=g?row("Replay",[g.project,g.source==="noca"?"NOCA":"Engine",g.state,
      g.benchmark?"p95 "+(g.benchmark.p95/1000).toFixed(2)+" ms":"Unmeasured"].join(" · ")):"";
    return '<article><div class="between"><strong>'+esc(d.name)+'</strong>'+
      badge(workerState(d),d.online?"ok":"")+'</div>'+
      hardware+row("Approved",d.project+" · "+d.capabilities.join(", "))+replay+
      (h?'<small>Observed '+esc(new Date(h.observed*1000).toLocaleString())+'</small>':"")+'</article>';
  }).join("");
  render("#hardware-list",cards||"<p>"+(query?"No matching devices.":"Pair a device to compare its hardware and tools.")+"</p>");
}
$("#filter").oninput = () => {render("#fullmap",map(true));machineCards();};
const deviceForm=$("#device-form"), df=deviceForm.elements;
const deviceKinds={sbc:"Single-board computer",accelerator:"AI accelerator",storage:"Storage / NAS",
                   phone:"Phone",tablet:"Tablet",appliance:"Smart appliance"};
const catalogLabel=key=>deviceKinds[key]||key.charAt(0).toUpperCase()+key.slice(1);
const deviceRoleHints={compute:"Run work",sense:"Read sensors",act:"Control equipment",store:"Hold data",interface:"Interact with people"};
let devicePage, deviceOffset=0, deviceRequest=0, deviceTimer, editingDevice;
function reading(values, rule=false) {
  const tags=[];
  if(values.power) tags.push(values.power==="plugged"?"Plugged in":"On battery");
  if(values.battery!=null) tags.push("Battery "+(rule?"≥ ":"")+values.battery+"%");
  if(values.cpu!=null) tags.push("CPU "+(rule?"≤ ":"")+values.cpu+"%");
  if(values.temperature!=null) tags.push((rule?"≤ ":"")+values.temperature+"°C");
  if(values.network) tags.push(values.network==="wifi"?"Wi-Fi":catalogLabel(values.network));
  return tags.join(" · ");
}
const edgeDialog=$("#edge-editor"), edgeForm=$("#edge-options");
let invitation=null, inviteTimer, inviteSerial=0;
function workerState(d) {
  if(d.edge?.sleeping||d.spec?.edge?.sleeping) return "Sleeping";
  return d.online?(d.active?"Working":"Online"):"Offline";
}
function edgeMetrics(edge) {
  if(!edge) return "";
  const us=edge.microseconds, next=edge.next_wake;
  const wake=next?(next*1000<Date.now()?"Wake overdue":"Next wake · "+new Date(next*1000).toLocaleString()):
             edge.sleeping?"Waiting for next wake":"";
  return '<div class="edge-metrics"><b>Lightweight worker</b>'+
    '<small>'+esc(us?"Text "+us["edge-text"]+" μs · Frames "+us["edge-frames"]+" μs":"Benchmark not shared")+'</small>'+
    (us?'<small>Self-reported · '+esc(new Date(edge.measured*1000).toLocaleDateString())+'</small>':"")+
    (wake?'<small>'+esc(wake)+'</small>':"")+'</div>';
}
function saveLocal(file,blob) {
  const url=URL.createObjectURL(blob), link=document.createElement("a");
  link.href=url; link.download=file; link.click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
}
$("#edge-download").onclick=async ()=>{
  try {
    const res=await fetch("/api/edge/worker",{method:"POST",headers:{"x-fusionopen-token":TOKEN,"content-type":"application/json"},body:"{}"});
    if(!res.ok) throw new Error("Worker download failed. Refresh and try again.");
    saveLocal("fo-edge.py",await res.blob());
  } catch(e) { $("#edge-message").textContent=e.message; }
};
function clearInvitation() {
  ++inviteSerial;
  clearTimeout(inviteTimer);
  const prior=invitation;
  invitation=null;
  $("#edge-qr").removeAttribute("src");
  $("#edge-issued").hidden=true;
  edgeForm.hidden=false;
  return prior;
}
async function cancelInvitation() {
  const prev=clearInvitation();
  if(!prev) return;
  try {
    const result=await api("edge/cancel",{id:prev.id});
    if(edgeDialog.open && !invitation) $("#edge-message").textContent=result.cancelled?"Invitation cancelled.":"Invitation used or expired. Check Inbox.";
  } catch {
    flash("Cancellation could not be confirmed. Check pending devices before approving.");
  }
}
async function watchInvite(item) {
  if(invitation!==item) return;
  try {
    const {remaining}=await api("edge/status",{id:item.id});
    if(invitation!==item) return;
    if(!remaining) {
      clearInvitation();
      edgeDialog.close();
      page("team");
      flash("Invitation used or expired. Check the device ID before approving.");
      await refresh();
      return;
    }
    $("#edge-remaining").textContent="Valid for "+Math.floor(remaining/60)+"m "+remaining%60+"s · Single use";
  } catch {
    if(invitation!==item) return;
    $("#edge-remaining").textContent="Checking invitation status…";
  }
  inviteTimer=setTimeout(()=>watchInvite(item),3000);
}
$("#edge-open").onclick=()=>{
  edgeForm.reset();
  firstProject($("#edge-project"));
  $("#edge-create").disabled=!data.endpoint||!data.projects.length;
  $("#edge-message").textContent=!data.endpoint?"Start the private relay to pair a device.":!data.projects.length?"Register a project to issue invitations.":"";
  edgeDialog.showModal();
};
edgeDialog.onclose=cancelInvitation;
$("#edge-cancel").onclick=cancelInvitation;
$("#edge-file").onclick=()=>{if(invitation) saveLocal("invite.txt",new Blob([invitation.code],{type:"text/plain"}));};
$("#edge-copy").onclick=async ()=>{
  if(!invitation) return;
  try {await navigator.clipboard.writeText(invitation.code);$("#edge-message").textContent="Copied. Keep the invitation private.";}
  catch {$("#edge-message").textContent="Clipboard unavailable. Save the text file instead.";}
};
edgeForm.onsubmit=async e=>{
  e.preventDefault();
  const project=$("#edge-project").value, capabilities=["probe",...new FormData(edgeForm).getAll("capability")];
  const ticket=++inviteSerial;
  $("#edge-create").disabled=true;
  $("#edge-message").textContent="";
  try {
    const item=await api("edge/invite",{project,capabilities});
    if(ticket!==inviteSerial||!edgeDialog.open) {await api("edge/cancel",{id:item.id});return;}
    invitation=item;
    edgeForm.hidden=true;
    $("#edge-qr").src="data:image/png;base64,"+item.qr;
    $("#edge-scope").textContent=[project,...capabilities].join(" · ");
    $("#edge-issued").hidden=false;
    $("#edge-qr").scrollIntoView({block:"nearest"});
    watchInvite(item);
  } catch(error) {$("#edge-message").textContent=error.message;}
  finally {$("#edge-create").disabled=false;}
};

function deviceCard(d) {
  const s=d.signal, rule=reading(d.limits,true);
  const access=d.access==="probe"?"Probe only":"Existing grants";
  const status=d.paired?workerState(d):"Map only";
  const details=[catalogLabel(d.kind),d.location,d.project,d.station?"GPU · "+d.station:""].filter(Boolean);
  const tags=d.roles.map(r=>badge(catalogLabel(r),"live")).join("");
  const sample=s?'<small>'+esc([s.fresh?"Latest":"Stale",s.source,new Date(s.received*1000).toLocaleTimeString(),
    reading(s.sample)||"No readings"].join(" · "))+'</small>':"";
  return '<article><div class="device-top"><div class="between"><strong>'+esc(d.name)+'</strong>'+
    badge(status,d.online?"ok":"")+'</div><small>'+esc(details.join(" · "))+'</small></div>'+
    '<div class="line">'+tags+'</div>'+
    (d.features.length?'<small>'+esc(d.features.join(" · "))+'</small>':"")+
    (d.paired?'<small>Approved · '+esc(d.capabilities.join(", "))+(d.hardware_shared?" · Hardware saved":"")+'</small>':"")+
    edgeMetrics(d.edge)+(rule?'<small>Limits · '+esc(rule)+'</small>':"")+sample+
    '<div class="between device-bottom"><small class="'+(d.paired&&d.restriction?"warn":"")+'">'+
    esc(d.paired?(d.restriction||access):"No access")+'</small><button class="small" data-device="'+esc(d.id)+'">Edit device</button></div></article>';
}
async function loadRegistry() {
  const request=++deviceRequest;
  try {
    const page=await api("registry/list",{offset:deviceOffset,query:$("#device-search").value,
      kind:$("#device-kind").value,role:$("#device-role").value});
    if(request!==deviceRequest) return;
    if(page.offset && !page.devices.length) {deviceOffset=0; return loadRegistry();}
    devicePage=page;
    const choices=keys=>keys.map(key=>[key,catalogLabel(key)]);
    options($("#device-kind"),choices(page.kinds),"All types");
    options($("#device-role"),choices(page.roles),"All roles");
    $("#device-add").disabled=false;
    $("#device-count").textContent=page.total?(page.offset+1)+"–"+(page.offset+page.devices.length)+" of "+page.total+
      (page.total===1?" device":" devices"):"No devices found";
    $("#device-pages").hidden=!page.offset && page.next==null;
    $("#device-next").disabled=page.next==null;
    $("#device-prev").disabled=!page.offset;
    render("#device-list",page.devices.map(deviceCard).join("")||
      "<p>Map a device or adjust the filters.</p>");
  } catch(error) {
    if(request===deviceRequest) {
      $("#device-count").textContent=error.message;
      render("#device-list","");
      $("#device-pages").hidden=true;
    }
  }
}
function filterDevices() {
  ++deviceRequest;
  clearTimeout(deviceTimer);
  deviceOffset=0;
  deviceTimer=setTimeout(loadRegistry,180);
}
$("#device-search").oninput=$("#device-kind").onchange=$("#device-role").onchange=filterDevices;
$("#device-prev").onclick=()=>{deviceOffset=Math.max(0,devicePage.offset-12);loadRegistry();};
$("#device-next").onclick=()=>{deviceOffset=devicePage.next;loadRegistry();};
function editDevice(d) {
  editingDevice=d;
  deviceForm.reset();
  $("#device-title").textContent=d?"Edit device":"Map a device";
  $("#device-identity").textContent=d?.id||"Add a physical device to your local map.";
  $("#device-error").textContent="";
  $("#device-remove").hidden=!d || d.paired;
  $("#device-map-only").hidden=!!d?.paired;
  $("#device-access").hidden=$("#device-access").disabled=!d?.paired;
  $("#device-grants").textContent=d?.paired?[d.project,...d.capabilities,d.station].filter(Boolean).join(" · "):"";
  df.name.readOnly=!!d?.paired;
  for(const key of ["name","location","notes"]) df[key].value=d?.[key]||"";
  df.features.value=d?.features.join(", ")||"";
  options(df.kind,devicePage.kinds.map(k=>[k,catalogLabel(k)]),"Choose a type");
  df.kind.value=d?.kind||"";
  $("#device-roles").innerHTML=devicePage.roles.map(r=>'<label title="'+esc(deviceRoleHints[r])+'"><input type="checkbox" name="roles" value="'+
    esc(r)+'" '+(d?.roles.includes(r)?"checked":"")+'> '+esc(catalogLabel(r))+'</label>').join("");
  df.access.value=d?.paired?d.access:"approved";
  df.power.checked=!!d?.limits.power;
  for(const key of ["battery","temperature","cpu","network"]) df[key].value=d?.limits[key]??"";
  $("#device-limits").open=!!d && Object.keys(d.limits).length>0;
  $("#device-editor").showModal();
}
$("#device-add").onclick=()=>editDevice(null);
$("#device-list").onclick=e=>{
  const d=devicePage.devices.find(d=>d.id===e.target.dataset.device);
  if(d) editDevice(d);
};
async function changeRegistry(op, body) {
  const submit=deviceForm.querySelector(".primary");
  if(submit.disabled) return;
  submit.disabled=true;
  try {
    await api("registry/"+op,body);
    $("#device-editor").close();
    if(!body.id) {
      $("#device-role").value=$("#device-kind").value="";
      $("#device-search").value=body.name;
      deviceOffset=0;
    }
    await loadRegistry();
    flash(op==="save"?"Device saved":"Device removed");
    await refresh();
  } catch(error) { $("#device-error").textContent=error.message; }
  finally { submit.disabled=false; }
}
deviceForm.onsubmit=e=>{
  e.preventDefault();
  const d=editingDevice, form=new FormData(deviceForm), limits={};
  if(d?.paired) {
    if(df.power.checked) limits.power="plugged";
    if(df.network.value) limits.network=df.network.value;
    for(const key of ["battery","cpu","temperature"]) if(df[key].value!=="") limits[key]=Number(df[key].value);
  }
  changeRegistry("save",{id:d?.id,revision:d?.revision||0,name:df.name.value,kind:df.kind.value,
    location:df.location.value,notes:df.notes.value,roles:form.getAll("roles"),limits,
    features:df.features.value.split(",").map(t=>t.trim()).filter(Boolean),access:d?.paired?df.access.value:"mapped"});
};
$("#device-remove").onclick=()=>{
  if(confirm("Remove this map entry and its latest reading?"))
    changeRegistry("remove",{id:editingDevice.id,revision:editingDevice.revision});
};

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
function clusterView() {
  const pools = data.team.pools.filter(p=>p.limit != null);
  $("#capacity").hidden = !pools.length;
  if (!pools.length) return;
  render("#cluster-load",pools.map(p=>{
    const time=h=>String(h).padStart(2,"0")+":00";
    const signal=p.signal==="manual"?"Manual limits":p.signal==="online"?"Online":p.signal==="waiting"?"Awaiting signal":p.signal==="stale"?"Signal expired":"Draining";
    const workers=data.workers.filter(w=>w.pool===p.name).map(w=>esc(w.name)).join(", ");
    return '<div class="load-card"><div><div class="line"><strong>'+esc(p.name)+'</strong>'+
      badge(signal,["manual","online"].includes(p.signal)?"ok":"warn")+'</div>'+
      '<small>'+esc(p.period)+' · '+p.day+' by day · '+p.night+' from '+time(p.night_start)+' to '+time(p.night_end)+'</small>'+
      '<small>'+(workers || "No local workers assigned")+'</small></div>'+
      '<div><strong>'+(p.limit ? p.used+' of '+p.limit+' slots in use' : p.used+' active · admissions paused')+'</strong>'+
      '<progress aria-label="Allocated cluster slots" max="'+Math.max(p.limit,p.used,1)+'" value="'+p.used+'"></progress>'+
      '<small>'+p.free+' free · '+p.batch_free+' open for batch · '+p.interactive+' protected</small></div></div>';
  }).join(""));
  const stats=data.queue.last_hour;
  $("#throughput").textContent="Last hour across projects · "+stats.verified+" verified · "+stats.answered+
    " answered · "+stats.failed+" failed or held · "+(stats.tokens==null?"No token counts reported":
    stats.tokens.toLocaleString()+" tokens reported in "+stats.measured_calls+" calls");
}

$("#cluster-editor").onchange=e=>{
  const form=$("#cluster-form");
  const p=data.team.pools.find(pool=>pool.name===e.target.value);
  form.reset();
  if (p) for (const field of form.elements) {
    if (field.name && p[field.name] != null) field.value=p[field.name];
  }
};
$("#cluster-form").onsubmit=async e=>{
  e.preventDefault();
  const form=e.target, policy=Object.fromEntries(new FormData(form));
  for (const field in policy) if (field!=="name") policy[field]=Number(policy[field]);
  const prior=data.team.pools.find(p=>p.name===policy.name);
  if (prior && !confirm("Replace limits for "+policy.name+"? Check the external reservation and signal timeout before continuing.")) return;
  if (await action("cluster",policy,"Limits saved")) $("#cluster-settings").open=false;
};

function tables() {
  clusterView();
  const queued = data.queue.jobs.filter(j=>!["done","cancelled","retired"].includes(j.state));
  $("#count").textContent = queued.length || "";
  $("#dispatch").textContent = data.queue.paused ? "Resume dispatch" : "Pause dispatch";
  render("#jobs",table(data.queue.jobs,[
    ["Assignment",j=>(j.status?runLink(j.id):esc(j.id))+"<small>"+esc(j.task)+"</small>"],
    ["Project",j=>esc(j.project || "—")],["Route",j=>esc(j.plan.workers.join(" → "))+(j.waiting_for?"<small>"+esc(j.waiting_for)+"</small>":"")],
    ["Status",j=>badge(j.state==="done"?j.status:j.state)+(j.state==="uncertain"?
      "<small>Confirm worker exit before retiring this assignment with fo queue --confirm-stopped.</small>":"")],
    ["Lane",j=>esc(j.lane)+"<small>Priority "+j.priority+"</small>"],["",j=>j.state==="queued"?button("cancel",j.id,"Cancel"):""]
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
  if (r.rule) html += '<div class="hint"><strong>'+esc(r.rule.kind==="correction"?"Owner correction":"Generated step")+
    '</strong><p>Allowed · '+esc(r.rule.files.join(", "))+'</p><p>Changed · '+
    esc(r.rule.changed?.join(", ")||"No recorded diff")+'</p>Previous run · '+esc(r.rule.predecessor)+'</div>';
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
    if (kind.startsWith("desk-")) await desktopAction(kind.slice(5),id);
    if (kind.startsWith("gpu-")) await gpuAction(kind.slice(4),id);
    if (kind==="run") await inspect(id);
    if (kind.startsWith("sw-") && currentBoard && boardSelect.value===currentBoard.id)
      await studioAction(kind.slice(3),id,currentBoard);
    if (kind==="item" && currentBoard?.id===id) boardItem(currentBoard);
    if (kind==="studio-pause") await action("studio/pause",{board:id},"Dispatch paused. Claimed jobs can finish.");
    if (kind==="studio-start" && currentBoard?.id===id && confirm("Start work on "+currentBoard.project+
        " with the displayed workers and file limits? Configured routes may send code to their providers.")) {
      await action("studio/start",{board:id},"Studio enabled");
    }
    if (kind==="handoff") modal("Project handoff",Object.entries(await api("handoff/"+id)).map(
      ([name,body])=>"<h3>"+esc(name)+"</h3><pre>"+esc(body)+"</pre>").join(""));
    if (kind==="pause") await action("objective/pause",{id,paused:!o.paused});
    if (kind==="start") await action("objective/start",{id},"Authorized and queued");
    if (kind==="continue-window") continuation(o);
    if (kind==="direct") directorWindow(o);
    if (kind==="correct") correction(o);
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
function enabled(name) { return data?.features?.[name]?.enabled === true; }
function featureSettings() {
  const flags=Object.entries(data.features);
  $("#feature-count").textContent=flags.filter(([,v])=>v.enabled).length+" of "+flags.length+" on";
  render("#feature-options",flags.map(([id,v])=>
    '<div class="between feature"><div><strong id="flag-'+esc(id)+'">'+esc(v.title)+'</strong>'+
    '<small>'+esc(v.description)+'</small></div><button type="button" role="switch" data-toggle="'+esc(id)+
    '" aria-labelledby="flag-'+esc(id)+'" aria-checked="'+v.enabled+'">'+(v.enabled?"On":"Off")+'</button></div>').join(""));
  all("[data-feature]").forEach(el=>{
    el.hidden=!enabled(el.dataset.feature);
    if(el.hidden) el.querySelectorAll('input[type="checkbox"]').forEach(box=>box.checked=false);
  });
  if(!enabled("home_devices")) {
    if(["sense","act"].includes($("#device-role").value)) $("#device-role").value="";
    if(["appliance","sensor","microcontroller","wearable"].includes($("#device-kind").value)) $("#device-kind").value="";
  }
}
$("#feature-options").onclick=async e=>{
  const toggle=e.target.closest("[data-toggle]");
  if(!toggle || toggle.disabled) return;
  const name=toggle.dataset.toggle, next=!enabled(name);
  if(next && !confirm("Enable "+data.features[name].title+" on this coordinator? Existing permissions may resume.")) return;
  if(!next && ["gpu_replay","desktop_control"].includes(name) && !confirm("Turn off and cancel affected queued replays?")) return;
  toggle.disabled=true;
  await action("features",{name,enabled:next},"Settings updated");
  toggle.disabled=false;
  $("#feature-options [data-toggle='"+name+"']")?.focus();
};
async function refresh() {
  const token = ++pendingRefresh;
  try {
    const state = await api("state");
    if (token!==pendingRefresh) return;
    data = state;
    featureSettings();
    $("#service").textContent = data.queue.paused ? "Dispatch paused" : "Coordinator online";
    $("#service").className = "pill "+(data.queue.paused?"warn":"ok");
    syncOptions();
    if (!$("#companion").hidden && syncCompanion()) loadCompanion();
    if (!initialized) { wizard(!data.objectives.length); initialized = true; }
    goals(); tables(); teamView();
    loadBoard();
    render("#map",map(false)); render("#fullmap",map(true)); machineCards();
    if (!$("#network").hidden) loadRegistry();
  } catch (error) {
    $("#service").textContent = "Disconnected";
    $("#service").className = "pill bad";
    flash(error.message);
  }
}

const hf = $("#handoff-form").elements;
const paired = () => data.team.devices.filter(d=>d.state==="approved");
const deviceLabel = id => {
  const d = paired().find(d=>d.id===id);
  return d ? d.name+" · "+id.slice(-6) : id ? "Unavailable · "+id : "Any approved match";
};
function firstProject(select) {
  options(select,data.projects.map(p=>[p.name,p.name]),"Select project");
  if (!select.value && data.projects.length===1) select.value=data.projects[0].name;
}
function pairPrompt() {
  const project = $("#pair-project").value;
  const tags = $("#pair-offer").value.split(",").map(s=>s.trim());
  const endpoint = data.endpoint;
  let help = "";
  if (!endpoint) help = "Start fo relay on the coordinator to generate an invitation.";
  else if (!project) help = "Select a registered project.";
  else if (!/^[a-zA-Z0-9][a-zA-Z0-9 _.-]*$/.test(project)) help = "Use fo join manually with the quoted project name.";
  else if (tags.length>16 || !tags.every(tag=>/^[a-z][a-z0-9_-]{0,39}$/.test(tag))) help = "Enter up to 16 lowercase capabilities.";
  const model=$("#pair-model").value.trim(), pool=$("#pair-pool").value;
  const gpus=Number($("#pair-gpus").value), ram=Number($("#pair-ram").value);
  if (tags.includes("hermes") && !model) help="Choose the worker’s model under Model and capacity.";
  if (model && !/^[a-zA-Z0-9][a-zA-Z0-9_.:+/-]{0,119}$/.test(model)) help="Enter a valid model ID.";
  if (![gpus,ram].every(n=>Number.isInteger(n)&&n>=0&&n<=65536)) help="Check the GPU and memory values.";
  $("#pair-command").textContent = help || 'fo join --url '+endpoint.url+' --pin '+endpoint.pin+' --project "'+project+'" --offer '+tags.join(",")+
    (model?" --model "+model:"")+(pool?" --pool "+pool:"")+(gpus?" --gpus "+gpus:"")+(ram?" --ram-gb "+ram:"")+
    ($("#pair-hardware").checked?" --share-hardware":"")+($("#pair-vitals").checked?" --share-vitals":"");
  $("#copy-pair").disabled = !!help;
}
$("#pair-project").onchange = $("#pair-offer").oninput = pairPrompt;
$("#pair-hardware").onchange=$("#pair-vitals").onchange=pairPrompt;
for (const s of ["#pair-model","#pair-ram","#pair-gpus","#pair-pool"]) $(s).oninput=pairPrompt;
$("#copy-pair").onclick = async () => {
  try { await navigator.clipboard.writeText($("#pair-command").textContent); flash("Pairing command copied"); }
  catch { flash("Select the command above to copy it."); }
};
$("#pair-first").onclick = $("#team-network").onclick = () => {
  page("network"); $("#pairing").scrollIntoView({block:"center"}); $("#pair-project").focus();
};
function targets() {
  const peers = paired().filter(d=>d.project===hf.project.value);
  $("#edge-format").textContent=hf.capability.value==="edge-frames"?
    "Paste a JSON list of up to 256 frame times in milliseconds in the request, e.g. [12, 14, 21].":
    hf.capability.value==="edge-text"?"Paste up to 2,000 characters. The worker returns line, word and byte counts and a checksum.":"";
  const offers = [...new Set(["probe","check","sync-check","hermes",...peers.flatMap(d=>d.capabilities)])];
  $("#sync-options").hidden=hf.capability.value!=="sync-check";
  options(hf.run_id,data.runs.filter(r=>r.project===hf.project.value && r.branch && ["ready","checkpoint"].includes(r.status))
    .map(r=>[r.id,r.id+" · "+r.task.slice(0,48)]),"Current committed HEAD");
  options(hf.asset,data.artifacts.filter(a=>a.project===hf.project.value).map(a=>[a.id,a.name+" · "+a.digest.slice(0,8)]),"No input file");
  options(hf.pool,data.team.pools.map(p=>[p.name,p.name+" · "+p.free+" free"]),"Unpooled");
  render("#offers",offers.map(c=>'<option value="'+esc(c)+'"></option>').join(""));
  options(hf.target,peers.filter(d=>d.capabilities.includes(hf.capability.value)).map(
    d=>[d.id,deviceLabel(d.id)+(d.online?"":" · "+workerState(d).toLowerCase())+(d.spec.pool?" · "+d.spec.pool:"")]),"Any approved match");
}
hf.project.onchange = hf.capability.oninput = targets;
hf.target.onchange=()=>{
  const peer=paired().find(d=>d.id===hf.target.value);
  if (peer?.spec.pool && hf.capability.value!=="probe") {
    hf.pool.value=peer.spec.pool; hf.units.value=1; $("#constraints").open=true;
  }
};
hf.pool.onchange=()=>hf.units.value=hf.pool.value?1:0;
let handoffKey;
function fitRequirements() {
  return {model:hf.model.value.trim(),pool:hf.pool.value,units:Number(hf.units.value),gpus:Number(hf.gpus.value),
    ram_gb:Number(hf.ram_gb.value),threads:Number(hf.threads.value),system:hf.system.value,
    arch:hf.arch.value,tool:hf.tool.value};
}
let fitRequest=0;
function clearFit() { fitRequest++; $("#hardware-fit").textContent=""; }
$("#handoff-form").addEventListener("input",e=>{
  if(!["need","criteria"].includes(e.target.name)) clearFit();
});
$("#check-fit").onclick=async ()=>{
  const seq=++fitRequest, out=$("#hardware-fit");
  out.textContent="Checking…";
  try {
    const result=await api("hardware/plan",{project:hf.project.value,capability:hf.capability.value,...fitRequirements()});
    if(seq!==fitRequest) return;
    out.innerHTML='<small>All approved devices in this project. Choose a target above to pin it.</small>'+
      (result.capability==="hermes"?"<small>Hermes reviews text only. A detected tool does not grant command access.</small>":"")+
      (result.devices.map(d=>'<div class="between"><span>'+esc(d.name)+'</span>'+
        badge(d.id===result.recommended?"Recommended":d.id===result.on_wake?"On next wake":d.reason,d.reason==="eligible"?"ok":"warn")+'</div>').join("")||
        "<p>No devices approved.</p>");
  } catch(error) { if(seq===fitRequest) out.textContent=error.message; }
};
function compose(d) {
  $("#handoff-form").reset();
  clearFit();
  for(const [field,key] of [["system","systems"],["arch","arches"],["tool","tools"]])
    options(hf[field],data.hardware[key].map(n=>[n,n]),"Any");
  handoffKey = newKey();
  firstProject(hf.project);
  if (d) {
    hf.project.value = d.project;
    hf.need.value = "Verify connectivity to "+d.name;
    hf.criteria.value = "A matching round-trip receipt";
  }
  targets();
  if (d) hf.target.value = d.id;
  $("#handoff-error").textContent = "";
  $("#handoff-editor").showModal();
}
$("#new-request").onclick = () => compose();
$("#handoff-form").onsubmit = async e=>{
  e.preventDefault();
  try {
    const sync=hf.capability.value==="sync-check";
    await api("team/draft",{project:hf.project.value,capability:hf.capability.value,need:hf.need.value,criteria:hf.criteria.value,
      run_id:hf.run_id.value||null,target:hf.target.value||null,request_key:handoffKey,
      requirements:{...fitRequirements(),
        asset:sync?hf.asset.value||null:null,return_mb:sync?Number(hf.return_mb.value):0}});
    $("#handoff-editor").close();
    page("team");
    await refresh();
    flash("Handoff saved for approval");
  } catch(error) { $("#handoff-error").textContent = error.message; }
};
function card(header, title, details, buttons) {
  return '<article class="decision"><div class="line">'+header+'</div><h3>'+esc(title)+'</h3>'+details+
    '<div class="actions">'+buttons+'</div></article>';
}
function pairing(d) {
  return card(badge("Pairing","warn")+esc(d.project),d.name,'<p>'+esc(d.capabilities.join(" · "))+
    '</p><small>'+esc(describe(d.spec))+'</small>'+edgeMetrics(d.spec.edge)+'<small>'+esc(d.id)+'</small>',button("pair",d.id,"Enter code","primary")+button("revoke",d.id,"Dismiss"));
}
const requestLink = id => button("request",id,"Details","link");
function decision(r) {
  let actions = requestLink(r.id);
  if (r.state==="draft") actions += button("release",r.id,"Review & release","primary");
  if (r.state==="needs_input") actions += button("answer",r.id,"Answer","primary");
  if (r.state==="review") actions += button("accept-result",r.id,"Accept result","primary");
  if (["held","uncertain"].includes(r.state)) actions += button("confirm-retry",r.id,"Confirm stopped & retry");
  if (["held","uncertain","needs_input"].includes(r.state)) actions += button("confirm-reroute",r.id,"Reassign");
  actions += button("decline",r.id,"Decline");
  const detail = '<p>'+esc(r.criteria)+'</p><small>'+esc(deviceLabel(r.resume_device||r.target))+
    (r.revision?' · '+esc(r.revision.slice(0,10)):"")+(r.parent?" · For "+esc(r.parent):"")+'</small>'+
    (r.state==="needs_input"?'<p class="warn">'+esc(r.question)+'</p>':"")+
    (r.evidence?'<pre>'+esc(r.evidence)+'</pre>':"");
  return card(badge(r.state)+esc(r.project)+" · "+esc(r.capability),r.need,detail,actions);
}
function requestTable(rows) {
  return table(rows,[["Request",r=>esc(r.need)+"<small>"+esc(r.project)+" · "+esc(r.capability)+"</small>"],
    ["Status",r=>badge(r.state)+(r.waiting_for?"<small>Waiting for "+esc(r.waiting_for)+"</small>":"")],["",r=>requestLink(r.id)+(r.state==="queued"?button("decline",r.id,"Cancel")+
      (r.target||r.resume_device?button("confirm-reroute",r.id,"Reassign"):""):"")]],
    "No handoffs here.");
}
let noteKey, noteSerial=0;
async function loadNotes() {
  const project=$("#memory-project").value, query=$("#memory-filter").value;
  const key=JSON.stringify([project,query,data.team.cursor]);
  if (key===noteKey) return;
  const serial=++noteSerial;
  if (!project) { noteKey=key; render("#notes","<p>Select a project to view shared notes.</p>"); return; }
  try {
    const {notes}=await api("team/brief",{project,query,limit:20});
    if (serial!==noteSerial) return;
    noteKey=key;
    render("#notes",notes.map(n=>'<details data-group="'+esc(n.id)+'"><summary>'+esc(n.summary)+
      '</summary><small>'+esc(n.author)+" · "+esc(n.source)+'</small><pre>'+esc(n.technical||n.summary)+'</pre></details>').join("")||
      '<p>No published notes match.</p>');
  } catch(error) { flash(error.message); }
}
$("#memory-project").onchange=$("#memory-filter").oninput=loadNotes;
$("#memory").onsubmit=async e=>{
  e.preventDefault();
  if (await action("team/remember",{...Object.fromEntries(new FormData(e.target)),project:$("#memory-project").value},
    "Published to project memory")) e.target.reset();
};
function teamView() {
  operationsView();
  $("#edge-open").disabled=false;
  firstProject($("#pair-project")); firstProject($("#memory-project"));
  pairPrompt(); loadNotes();
  const pending=data.team.devices.filter(d=>d.state==="pending").map(pairing);
  render("#pending-devices",pending.join(""));
  render("#paired",table(paired(),[
    ["Device",d=>esc(d.name)+"<small>"+esc(d.project)+" · "+esc(d.id.slice(-6))+"</small>"],
    ["Connection",d=>badge(workerState(d),d.online?"ok":"")+"<small>"+(d.verified?"Probe verified":"No probe yet")+"</small>"],
    ["Offers",d=>esc(d.capabilities.join(", "))+"<small>"+esc(describe(d.spec))+"</small>"],["Work",d=>esc(d.active||"—")+"<small>"+d.turns+" turns · "+Math.round(d.seconds||0)+" s</small>"],
    ["",d=>(d.capabilities.includes("probe")?button("test-peer",d.id,"Test"):"")+button("revoke",d.id,"Revoke")]
  ],"Pair a device to see its heartbeat and capabilities."));
  const busy=["reserved","running","queued","waiting"];
  const decisions=[...pending,
    ...data.team.requests.filter(r=>!busy.includes(r.state)).map(decision),
    ...data.team.proposals.map(n=>card(badge("Memory","warn")+esc(n.project),n.summary,
      '<p>'+esc(n.technical)+'</p><small>'+esc(n.source)+'</small>',
      button("publish",n.id,"Publish","primary")+button("dismiss",n.id,"Decline"))),
    ...data.inbox.map(r=>card(badge(r.status)+esc(r.project),r.task,"",button("run",r.id,"Review diff","primary")))];
  $("#team-count").textContent=decisions.length||"";
  $("#pending-count").textContent=decisions.length;
  render("#decisions",decisions.join("")||'<p>All caught up. New drafts, questions and reviews will appear here.</p>');
  render("#in-flight",requestTable(data.team.requests.filter(r=>busy.includes(r.state))));
  render("#recent-requests",requestTable(data.team.recent));
  render("#team-summary",paired().map(d=>'<div class="line">'+badge(workerState(d),d.online?"ok":"")+
    esc(d.name)+'</div><small>'+esc([d.project,...d.capabilities].join(" · "))+'</small>').join("")||"<p>No paired devices.</p>");
}
async function reviewRelease(id) {
  const r=await api("team/request/"+id);
  const {notes}=await api("team/brief",{project:r.project,limit:40});
  modal("Release handoff",'<p>'+esc(r.project)+' · '+esc(r.capability)+' · '+esc(deviceLabel(r.target))+'</p>'+
    '<h3>'+esc(r.need)+'</h3><p>'+esc(r.criteria)+'</p><small>'+esc(r.revision||"No Git revision")+'</small>'+
    '<small>'+esc(describe(r.requirements))+'</small>'+
    (r.capability==="sync-check"?'<p class="warn">Release the full tracked source snapshot to '+esc(deviceLabel(r.target))+
      '? Only use a trusted worker. Check the commit for credentials before sharing.</p>'+
      '<p>Input · '+esc(r.requirements.asset||"none")+' · Result budget '+r.requirements.return_mb+' MiB</p>':"")+
    '<label>Share one project note<select id="share-note"></select></label><div id="note-preview"></div>'+
    '<p>Lightweight workers receive only the input and task identifiers. Other workers receive the request and any attached note. Their adapters may contact a provider.</p>'+
    '<div class="actions">'+button("send-request",id,"Release to queue","primary")+'</div>');
  const select=$("#share-note");
  if(["edge-frames","edge-text"].includes(r.capability)||paired().find(d=>d.id===r.target)?.spec.edge) {
    select.closest("label").hidden=true;
    return;
  }
  options(select,notes.map(n=>[n.id,n.summary]),"Share no notes");
  select.onchange=()=>{
    const n=notes.find(n=>n.id===select.value);
    $("#note-preview").innerHTML=n?'<pre>'+esc([n.summary,n.technical,n.source].join("\n"))+'</pre>':"";
  };
}
document.addEventListener("click",async e=>{
  const b=e.target.closest("[data-action]");
  if (!b) return;
  const {action:kind,id}=b.dataset;
  try {
    if (kind==="test-peer") compose(paired().find(d=>d.id===id));
    if (kind==="pair") {
      const code=prompt("Enter the code displayed on the other device. Confirm only the intended device and capabilities.");
      if (code) await action("team/approve",{did:id,code},"Paired");
    }
    if (kind==="revoke" && confirm("Deny further access? A running local command may still finish.")) await action("team/revoke",{did:id});
    if (kind==="request") {
      const r=await api("team/request/"+id);
      modal("Handoff history","<h3>"+esc(r.need)+"</h3><pre>"+esc(JSON.stringify(r,null,2))+"</pre>");
    }
    if (kind==="publish" || kind==="dismiss") await action("team/note",{nid:id,publish:kind==="publish"});
    if (kind==="release") await reviewRelease(id);
    if (kind==="send-request") {
      const note_id=$("#share-note").value||null;
      $("#details").close();
      await action("team/decide",{rid:id,action:"release",note_id},"Released");
    }
    if (kind==="answer") {
      const answer=prompt("Your answer will be sent to the original worker to resume this request.");
      if (answer) await action("team/decide",{rid:id,action:"answer",answer});
    }
    if (kind==="confirm-retry" && confirm("Have you checked the prior result and confirmed the original worker has stopped? This authorizes a new attempt."))
      await action("team/decide",{rid:id,action:kind});
    if (kind==="confirm-reroute" && confirm("Confirm the previous worker has stopped. Return this request to draft for any eligible worker? Previous answers and shared notes stay private."))
      await action("team/decide",{rid:id,action:kind});
    if (kind==="decline" && confirm("Close this handoff?")) await action("team/decide",{rid:id,action:kind});
    if (kind==="accept-result") await action("team/decide",{rid:id,action:"accept"},"Result accepted");
  } catch(error) { flash(error.message); }
});

const stamp = ts=>new Date(ts*1000).toLocaleString();
const bytes = n => n>=1073741824 ? (n/1073741824).toFixed(1)+" GiB" :
  n>=1048576 ? (n/1048576).toFixed(1)+" MiB" : n>=1024 ? (n/1024).toFixed(1)+" KiB" : n+" B";
function hardwareLabel(h) {
  return [h.system,h.arch,h.threads?h.threads+" threads":"CPU count unknown",
    h.ram_mib?(h.ram_mib/1024).toFixed(1)+" GiB RAM":"RAM unknown"].join(" · ");
}
function describe(s) {
  const h=s.hardware;
  return [s.pool && (s.pool+(s.units?" × "+s.units:"")),s.gpus && s.gpus+" GPU",s.ram_gb && s.ram_gb+" GiB",
          s.system,s.arch,s.threads && s.threads+" threads",s.tool,h && hardwareLabel(h),
          ...(h?.accelerators||[]).map(c=>c.name),...(h?.tools||[]),s.station,
          s.model,...(s.models||[])].filter(Boolean).join(" · ");
}
function fileInput(label) {
  return '<label>'+label+'<textarea name="paths" rows="3" required placeholder="tests/smoke.gd"></textarea></label>'+
    '<small>One exact path per line, relative to the project. Use forward slashes. No patterns, deletions or renames.</small>'+
    '<p class="warn" role="alert" id="scope-error"></p>';
}
async function authorizeFiles(url, fields, body, message) {
  const files=fields.paths.value.split("\n").map(value=>value.trim()).filter(Boolean);
  const submit=fields.paths.form.querySelector("button");
  submit.disabled=true;
  try {
    if (!files.length) throw new Error("Enter at least one file.");
    await api(url,{...body,[url==="objective/start"?"followup_files":"files"]:files});
    $("#details").close();
    flash(message);
    await refresh();
  } catch(error) {
    $("#scope-error").textContent=error.message;
    submit.disabled=false;
  }
}
function correction(o) {
  const run=data.queue.jobs.find(j=>j.objective===o.id && j.status==="ready");
  modal("Verify correction",'<h3>'+esc(o.goal)+'</h3><p>Choose a single local Git commit directly on this reviewed version.</p>'+
    '<code>'+esc(run.revision)+'</code><p>Inspect the commit first. The project test and any configured reviewer run again. '+
    'A passing correction returns for your decision. The original stays available if verification fails.</p>'+
    '<form id="verify-correction"><label>Full correction commit ID<input name="revision" required pattern="[0-9a-f]{40}([0-9a-f]{24})?"></label>'+
    fileInput("Files allowed in this correction")+'<button class="primary">Queue verification</button></form>');
  $("#verify-correction").onsubmit=e=>{
    e.preventDefault();
    const fields=e.target.elements;
    authorizeFiles("objective/correct",fields,{id:o.id,run_id:run.id,revision:fields.revision.value},"Correction queued for checks");
  };
}
function directorWindow(o) {
  const local=data.workers.find(w=>w.name===o.planner)?.vision;
  modal("Authorize technical director",'<h3>'+esc(o.goal)+'</h3><p>'+esc(o.planner)+' can select up to '+o.budget+
    ' changes for '+esc(o.lead)+'. Decisions use passing checks and any FO_EVIDENCE measurements printed by the project. Provider charges may apply.</p>'+
    '<form id="direct-window"><label>Dispatch window in minutes<input required type="number" name="minutes" value="60" min="1" max="1440"></label>'+
    fileInput("Files allowed for every change")+
    (local?'<label><input type="checkbox" name="visual"> Require visual review</label><small>The check must write a PNG to FUSIONOPEN_FRAME. The selected loopback model receives the image and must support vision.</small>':"")+
    '<p>These limits apply to Git changes. Active work can finish after the deadline. Each merge needs your decision.</p>'+
    '<div class="actions"><button class="primary">Authorize & start</button></div></form>');
  $("#direct-window").onsubmit=async e=>{
    e.preventDefault();
    const fields=e.target.elements;
    await authorizeFiles("objective/start",fields,{id:o.id,minutes:Number(fields.minutes.value),
      visual:!!fields.visual?.checked},"Director started");
  };
}
function continuation(o) {
  const max=Math.min(10,o.budget-o.steps.length);
  modal("Allow continuation",'<h3>'+esc(o.goal)+'</h3><p>Once all '+o.steps.length+' listed steps pass, '+esc(o.planner)+
    ' may generate additional steps for '+esc(o.lead)+' to implement in this batch. Each step requires a passing check. Provider charges may apply.</p>'+
    '<form id="allow-window"><div class="pair"><label>Additional steps<input required type="number" name="extra" min="1" max="'+max+'" value="1"></label>'+
    '<label>Dispatch window in minutes<input required type="number" name="minutes" value="60" min="1" max="1440"></label></div>'+
    fileInput("Files the planner may change after the listed steps")+
    '<p>The planner receives these paths. An out-of-scope follow-up stops the batch and keeps the previous candidate for review. '+
    'These limits apply to Git changes. Active work may finish after the deadline.</p>'+
    '<div class="actions"><button class="primary">Authorize and start batch</button></div></form>');
  $("#allow-window").onsubmit=async e=>{
    e.preventDefault();
    const fields=e.target.elements;
    await authorizeFiles("objective/start",fields,{id:o.id,extra_steps:Number(fields.extra.value),
      minutes:Number(fields.minutes.value)},"Batch started");
  };
}
$("#pool-form").onsubmit=async e=>{
  e.preventDefault();
  const fields=e.target.elements;
  if (await action("team/pool",{name:fields.name.value,capacity:Number(fields.capacity.value),
    reserved:Number(fields.reserved.value)},"Pool capacity updated")) e.target.reset();
};
function operationsView() {
  const pools=data.team.pools;
  options($("#cluster-editor"),pools.map(p=>[p.name,p.name]),"New cluster");
  options($("#pair-pool"),pools.map(p=>[p.name,p.name]),"Unpooled");
  render("#pool-table",table(pools,[["Pool",p=>esc(p.name)],["Total",p=>p.capacity],["External",p=>p.reserved],
    ["In use",p=>p.used],["Free",p=>badge(p.free,p.free?"ok":"warn")],["Batch",p=>p.batch_free??p.free]],"No shared capacity limits yet."));
  const store=data.storage;
  render("#storage-state",store.online?badge(bytes(store.free)+" free","ok"):badge("Offline","bad"));
  $("#storage-path").textContent=store.online?store.path+" · "+store.count+" objects including Git snapshots":"Check the configured volume.";
  render("#file-table",table(data.artifacts,[
    ["File",a=>esc(a.name)+"<small>"+esc(a.project)+" · "+esc(a.kind)+"</small>"],
    ["Size",a=>bytes(a.size)],["Revision",a=>esc(a.revision?.slice(0,10)||"—")],
    ["SHA-256",a=>'<details data-group="'+esc(a.id)+'"><summary>'+esc(a.digest.slice(0,12))+'…</summary><code>'+esc(a.digest)+'</code></details>'],
    ["Stored",a=>esc(stamp(a.created))],
    ["",a=>'<form method="post" action="/api/export"><input type="hidden" name="token" value="'+esc(TOKEN)+'">'+
      '<input type="hidden" name="id" value="'+esc(a.id)+'"><button>Download</button></form>']
  ],"Add a file with fo artifact add or request a result from a sync-check worker."));
}
async function showBrief() {
  try {
    const result=await api("briefing");
    const r=$("#brief-mode").value==="live"?result.live:result.daily.report;
    if (!r) {
      $("#brief-range").textContent="A daily snapshot is saved at 07:00 on the coordinator.";
      render("#brief-body","<section>No saved morning yet. Choose Last 24 hours for a live report.</section>");
      return;
    }
    $("#brief-range").textContent=stamp(r.from)+" – "+stamp(r.through)+" · Saved daily at 07:00 coordinator time";
    const count=r.attention.length+r.review.length;
    const metrics=[[count,"Need a decision"],[r.queued,"Queued"],[r.workers.reduce((n,w)=>n+w.attempts,0),"Worker attempts"],
      ...(r.last_hour ? [[r.last_hour.verified,"Verified in the last hour"]] : []),
      [r.estimated_usd===null?"Unknown":"$"+r.estimated_usd.toFixed(2),"Estimated local spend"]];
    const section=(name,content)=>"<section><h2>"+name+"</h2>"+content+"</section>";
    const jobs=[...r.review,...r.attention];
    render("#brief-body",'<div class="metrics">'+metrics.map(([v,l])=>'<section><b>'+esc(v)+'</b><small>'+l+'</small></section>').join("")+
      '</div><div class="columns"><div>'+section("Open decisions",table(jobs,[
        ["Project",j=>esc(j.project)],["Status",j=>badge(j.state||j.status)],["Item",j=>esc(j.question||j.id)]
      ],"No pending decisions.")+'<div class="actions"><button id="brief-inbox">Open inbox</button><button id="brief-goals">View objectives</button></div>')+
      section("Local work",table(r.local_results,[["Run",j=>runLink(j.id)],["Task",j=>esc(j.task)],["Result",j=>badge(j.status)]],"No finished runs in this period."))+
      section("Director decisions",table(r.directors||[],[["Run",j=>runLink(j.job)],["Assessment",j=>esc(j.assessment)],
        ["Outcome",j=>esc(j.disposition)+(j.graded?"<small>"+j.matched+"/"+j.graded+" claims matched</small>":"")]],"No director reviews in this period."))+
      section("Remote work",table(r.remote_results,[["Project",j=>esc(j.project)+"<small>"+esc(j.capability)+"</small>"],
        ["Status",j=>badge(j.state)],["",j=>requestLink(j.id)]],"No remote updates in this period."))+
      '</div><aside>'+section("Worker usage",table(r.workers,[["Worker",w=>esc(w.worker)],["Attempts",w=>w.attempts],
        ["Errors",w=>w.errors],["Time",w=>w.seconds+" s"]],"No completed calls.")+
        "<p>"+esc(r.cost_basis)+"</p><small>"+r.unpriced_attempts+" unpriced attempts</small>")+
      section("Device time",table(r.peers,[["Device",p=>esc(p.device)],["Turns",p=>p.turns],["Time",p=>p.seconds+" s"]],"No completed turns."))+
      section("Studio boards",table(r.studios||[],[
        ["Goal",b=>esc(b.goal)],["State",b=>badge(b.state)],["Integrated",b=>b.integrated+" / "+b.items],
        ["Held",b=>b.held],["Git tip",b=>esc(b.head.slice(0,10))]],"No recent boards."))+
      section("Follow-up limits",table(r.continuations||[],[
        ["Objective",c=>esc(c.objective)],["Files",c=>esc(c.files?.join(", ")||"Unrecorded")],
        ["Status",c=>esc(c.reason||c.state)]],"No generated steps authorized."))+
      '</aside></div>');
    $("#brief-inbox").onclick=()=>page("team");
    $("#brief-goals").onclick=()=>page("goals");
  } catch(e) { flash(e.message); }
}
$("#brief-refresh").onclick=$("#brief-mode").onchange=showBrief;
// Evidence reads are explicit so idle dashboards never hash artifacts in the background.
let evEpoch=0, photoURL, photoEpoch=0, evStatus;
function clearPhoto() {
  photoEpoch++;
  if (photoURL) URL.revokeObjectURL(photoURL);
  photoURL=null;
}
const plainMetric = s=>esc(s.replaceAll("_"," "));
const displayNumber = n=>n.toLocaleString(undefined,{maximumFractionDigits:8});
function evMessage(message) { $("#ev-result").innerHTML="<section>"+esc(message)+"</section>"; }
function evOptions(select, builds) {
  select.replaceChildren(...builds.map(n=>new Option(n?"Build "+n:"None",String(n))));
}
function evBaselines() {
  const n=Number($("#ev-build").value);
  evOptions($("#ev-base"),[...evStatus.builds.filter(b=>b<n).reverse(),0]);
}
async function loadEvidence() {
  const epoch=++evEpoch;
  ++qcEpoch;
  evStatus=null;
  $("#quality").hidden=true;
  $("#qc-limits").replaceChildren();
  $("#qc-add").disabled=true;
  clearPhoto();
  $("#ev-reviews").replaceChildren();
  $("#ev-controls").hidden=true;
  evMessage("Reading experiment status…");
  try {
    const names=await api("evidence/status",{});
    if (epoch!==evEpoch) return;
    if (!names.length) return evMessage("Register a local experiment with fo evidence register NAME FOLDER to inspect builds here.");
    const select=$("#ev-name"), current=select.value;
    select.replaceChildren(...names.map(n=>new Option(n,n)));
    if (names.includes(current)) select.value=current;
    qcLoad();
    const status=await api("evidence/status",{name:select.value});
    if (epoch!==evEpoch) return;
    evStatus=status;
    evOptions($("#ev-build"),[...status.builds].reverse());
    evBaselines();
    $("#ev-controls").hidden=false;
    const t=status.telemetry;
    $("#ev-live").textContent=[status.round?"Round "+status.round:null,status.phase,
      t?(t.stale?"Telemetry stale":t.jobs+" jobs · "+t.requests+" requests · "+t.waiting+" waiting"):null,
      status.updated, status.without_race_reports?.length?"No detailed report for builds "+status.without_race_reports.join(", "):null
    ].filter(Boolean).join(" · ");
    $("#ev-reviews").innerHTML="<section><h2>Director evaluations</h2>"+
      (status.evaluations.length?status.evaluations.map(r=>"<article><div class='between'><strong>"+
        esc(r.model||r.planner)+" · "+r.baseline+" → "+r.candidate+"</strong>"+
        (r.total?badge(r.matched+"/"+r.total+" claims matched",r.matched===r.total?"ok":"warn"):badge(r.state))+
        "</div><p>"+esc(r.assessment||"Awaiting review")+"</p><small>"+esc(r.objective)+
        (r.challenged?" · Challenges "+esc(r.challenged):"")+"</small></article>").join(""):
        "<p>No evaluated observations yet. Use fo evidence evaluate with a director draft to score its claims.</p>")+"</section>";
    if (status.builds.length) await evCompare();
    else evMessage("Waiting for the first completed build with a detailed report.");
  } catch (e) {
    if (epoch===evEpoch) {
      $("#ev-controls").hidden=!$("#ev-name").options.length;
      $("#ev-build").replaceChildren();
      $("#ev-base").replaceChildren();
      $("#ev-live").textContent="";
      evMessage(e.message);
    }
  }
}
async function evCompare() {
  const epoch=++evEpoch;
  const name=$("#ev-name").value,baseline=Number($("#ev-base").value),candidate=Number($("#ev-build").value);
  clearPhoto();
  evMessage("Checking saved evidence…");
  try {
    const pair=baseline?await api("evidence/compare",{name,baseline,candidate}):
      {candidate:await api("evidence/verify",{name,build:candidate}),deltas:{},incomparable:[]};
    if (epoch!==evEpoch) return;
    const a=pair.baseline, b=pair.candidate;
    qcMetrics=Object.keys(b.metrics);
    $("#qc-add").disabled=!qcMetrics.length;
    const columns=[["Measurement",k=>{
      const m=Object.hasOwn(b.metrics,k)?b.metrics[k]:a.metrics[k];
      return "<strong>"+plainMetric(k)+"</strong><small>"+plainMetric(m.protocol)+" · "+m.samples+
        " × "+plainMetric(m.unit)+" · "+plainMetric(m.aggregation)+"</small>";
    }]];
    const value=(record,k)=>Object.hasOwn(record.metrics,k)?displayNumber(record.metrics[k].value):"—";
    if (a) columns.push(["#"+baseline,k=>value(a,k)]);
    columns.push(["#"+candidate,k=>value(b,k)]);
    if (a) columns.push(["Change",k=>Object.hasOwn(pair.deltas,k)?
      (pair.deltas[k]>0?"+":"")+displayNumber(pair.deltas[k]):"—"]);
    const keys=[...new Set([...Object.keys(b.metrics),...Object.keys(a?.metrics||{})])];
    const provenance = rec=>"<h3>Build "+rec.build+"</h3><code>"+esc(rec.sha256)+"</code><p>"+
      rec.checks.map(esc).join(" · ")+"</p>";
    const images=b.frame_digests.length && evStatus.local_frames;
    $("#ev-result").innerHTML='<div class="columns"><div><section><div class="between"><h2>Build measurements</h2>'+
      badge("Cross-checked","ok")+"</div><p>Saved records checked without rerunning the project.</p>"+
      table(keys,columns)+(pair.incomparable.length?'<p class="warn">No comparable change for '+
      pair.incomparable.map(plainMetric).join(", ")+". Check units, protocol, aggregation and sample count.</p>":"")+
      '</section></div><aside>'+(images?'<section><div class="between"><h2>Candidate frames</h2>'+
      '<select id="ev-index" aria-label="Frame"></select></div><img id="ev-photo" alt="Selected candidate capture" hidden>'+
      '<small id="ev-caption"></small></section>':"")+
      "<section><h2>Source checks</h2>"+(a?provenance(a):"")+provenance(b)+
      (b.producer_frame_checks?"<p>Producer frame checks passed: "+b.producer_frame_checks.passed+
        "/"+b.producer_frame_checks.examined+"</p>":"")+
      "<p>Pixel scores are automated measurements. Visual quality needs a separate review.</p></section>"+
      (b.previews?'<section><h2>Candidate previews</h2><p>Short trials are separate from the full race.</p>'+
        table(b.previews,[["Trial",p=>esc(p.trial)],["Score",p=>displayNumber(p.score)],
          ["P99 · ms",p=>displayNumber(p.p99_ms)],["Frames",p=>p.samples]])+"</section>":"")+
      "</aside></div>";
    if (images) {
      const idx=$("#ev-index"), image=$("#ev-photo"), caption=$("#ev-caption");
      idx.replaceChildren(...b.frame_digests.map((_,i)=>new Option("Frame "+(i+1),String(i))));
      idx.onchange=async()=>{
        clearPhoto();
        const turn=photoEpoch,index=Number(idx.value);
        image.hidden=true;
        caption.textContent="Reading local frame…";
        try {
          const res=await fetch("/api/evidence/frame",{method:"POST",
            headers:{"content-type":"application/json","x-fusionopen-token":TOKEN},
            body:JSON.stringify({name,build:candidate,index,sha256:b.frame_digests[index]})});
          if (!res.ok) throw new Error("Frame unavailable or changed. Refresh evidence.");
          const blob=await res.blob();
          if (epoch!==evEpoch || turn!==photoEpoch) return;
          image.src=photoURL=URL.createObjectURL(blob);
          image.hidden=false;
          caption.textContent="Build "+candidate+" · SHA-256 "+b.frame_digests[index].slice(0,16)+"…";
        } catch(e) {if(turn===photoEpoch) caption.textContent=e.message;}
      };
      await idx.onchange();
    }
  } catch(e) {if (epoch===evEpoch) evMessage("Verification stopped. "+e.message);}
}
$("#ev-build").onchange=()=>{evBaselines();evCompare();};
$("#ev-base").onchange=evCompare;
let qcEpoch=0, qcReport=null, qcMetrics=[];
function describeRules(rules) {
  return Object.entries(rules).map(([key,r])=>{
    const m=r.match;
    return '<small>'+plainMetric(key)+(r.min!==undefined?" ≥ "+esc(r.min):" ≤ "+esc(r.max))+" "+esc(m.unit)+
      " · "+plainMetric(m.protocol)+" · "+m.samples+" samples · "+plainMetric(m.aggregation)+"</small>";
  }).join("");
}
function addLimit() {
  const box=$("#qc-limits");
  if(box.children.length>=8) return flash("Use up to eight limits.");
  const line=document.createElement("div");
  line.className="qc-limit";
  line.innerHTML='<select aria-label="Metric">'+qcMetrics.map(k=>'<option value="'+esc(k)+'">'+plainMetric(k)+'</option>').join("")+
    '</select><select aria-label="Bound"><option value="min">Minimum</option><option value="max">Maximum</option></select>'+
    '<input type="number" step="any" required aria-label="Limit"><button>Remove</button>';
  line.querySelector("button").onclick=()=>line.remove();
  box.append(line);
}
function qcTrend(q,key) {
  const box=$("#qc-chart"), rule=Object.hasOwn(q.rules,key)?q.rules[key]:null;
  const metric=r=>r.metrics&&Object.hasOwn(r.metrics,key)?r.metrics[key]:null;
  for(const r of q.builds) {
    $("#qc-value-"+r.build).textContent=metric(r)?displayNumber(metric(r).value):"—";
  }
  const match=rule?.match||q.builds.map(metric).find(Boolean);
  if(!match) {box.replaceChildren();return;}
  const points=q.builds.map(r=>{
    const m=metric(r);
    return m && ["unit","samples","aggregation","protocol"].every(k=>m[k]===match[k])?
      {n:r.build,v:m.value,failed:Object.hasOwn(r.failures,key)}:null;
  });
  const seen=points.filter(Boolean);
  if(!seen.length) {box.textContent="No matching measurements in this report.";return;}
  const target=rule?.min??rule?.max, values=seen.map(d=>d.v);
  if(target!==undefined) values.push(target);
  const lo=Math.min(...values), hi=Math.max(...values);
  const y=v=>hi===lo?47:86-78*(v-lo)/(hi-lo);
  const x=i=>points.length===1?320:6+628*i/(points.length-1);
  const desc=d=>"#"+d.n+" · "+displayNumber(d.v)+" "+match.unit;
  const caption=desc(seen[0])+(seen.length>1?" → "+desc(seen.at(-1)):"");
  let line="",dots="";
  points.forEach((d,i)=>{
    if(!d) return;
    line+=(points[i-1]?.n===d.n-1?"L":"M")+x(i)+" "+y(d.v)+" ";
    dots+='<circle cx="'+x(i)+'" cy="'+y(d.v)+'" r="3.5" fill="var('+(d.failed?"--warn":"--accent")+')"><title>'+
      esc(desc(d))+'</title></circle>';
  });
  box.innerHTML='<div class="between"><strong>'+esc(caption)+'</strong><small>'+seen.length+' matching · '+
    (points.length-seen.length)+' omitted</small></div><svg viewBox="0 0 640 94" width="100%" role="img" aria-label="'+
    esc(caption)+'">'+(rule?'<line x1="0" x2="640" y1="'+y(target)+'" y2="'+y(target)+'" stroke="var(--muted)" stroke-dasharray="5 4"/>':"")+
    '<path d="'+line+'" stroke="var(--accent)" fill="none" stroke-width="2"/>'+dots+'</svg>'+
    '<small>Range '+displayNumber(lo)+'–'+displayNumber(hi)+' '+esc(match.unit)+(rule?" · Dashed line at "+esc(target):"")+
    ' · '+plainMetric(match.protocol)+' · '+match.samples+' samples · '+plainMetric(match.aggregation)+'</small>';
}
function qcRender(q) {
  qcReport=q;
  const box=$("#qc-result"), rules=Object.keys(q.rules).length;
  $("#qc-repeat").hidden=!rules;
  const stat=(k,v)=>'<div><small>'+esc(k)+'</small><strong>'+esc(v)+'</strong></div>';
  const metrics=[...new Set([...Object.keys(q.rules),...q.builds.flatMap(r=>Object.keys(r.metrics||{}))])];
  box.innerHTML='<div class="studio-stats">'+stat("Indexed",q.total)+stat("Cross-checked",q.checked)+
    stat("Evidence gaps",q.total-q.checked)+stat("Outside limits",rules?q.held-q.total+q.checked:"—")+'</div>'+
    '<small>Builds '+q.builds[0].build+'–'+q.builds.at(-1).build+(q.earlier?' · '+q.earlier+' earlier entries outside this report':'')+
    ' · Saved '+esc(new Date(q.created*1000).toLocaleString())+'</small>'+
    '<p>These checks cover recorded measurements. Judge appearance from matched gameplay.</p>'+describeRules(q.rules)+
    (metrics.length?'<div class="qc-trend"><div class="between"><h3>Build trend</h3><select id="qc-metric" aria-label="Trend measurement"></select></div><div id="qc-chart"></div></div>':"")+
    '<h3>Findings</h3>'+(q.findings.map(f=>'<details class="qc-finding"><summary><span>'+plainMetric(f.key)+
      '</span>'+badge(f.count+" affected",f.category==="Limit"?"warn":"")+'</summary><p>'+esc(f.action)+'</p>'+
      f.builds.map(n=>'<button class="small" data-build="'+n+'">#'+n+'</button>').join("")+'</details>').join("")||
      "<p>No flags in this window.</p>")+
    '<details><summary>Build record</summary>'+table([...q.builds].reverse(),[
      ["Build",r=>"#"+r.build],["Result",r=>badge(r.state.replaceAll("_"," "),r.state==="held"?"warn":"")],
      ["Selected value",r=>'<span id="qc-value-'+r.build+'">—</span>'],
      ["Claims",r=>r.claims?r.claims.matched+"/"+r.claims.total:"—"],
      ["Evidence",r=>r.sha256?'<code>'+esc(r.sha256.slice(0,12))+'</code>':"Unavailable"],
      ["Findings",r=>[...r.flags.map(plainMetric),...Object.entries(r.failures||{}).map(([k,v])=>plainMetric(k)+" "+esc(v))].join(" · ")||"—"]
    ])+'<small>Report ID</small><code>'+esc(q.id)+'</code></details>'+
    (rules?'<div class="actions"><button id="qc-check">Recheck selected candidate</button><span id="qc-verdict"></span></div>':"")+
    (q.findings.length?'<details><summary>Propose a lesson</summary><p>Send a cited finding to the project inbox. Publication needs a separate review.</p>'+
      '<div class="pair"><label>Finding<select id="qc-key">'+q.findings.map(f=>'<option value="'+esc(f.key)+'">'+plainMetric(f.key)+'</option>').join("")+
      '</select></label><label>Project<select id="qc-project"><option value="">Choose project</option>'+
      (data?.projects||[]).map(p=>'<option>'+esc(p.name)+'</option>').join("")+'</select></label></div>'+
      '<button id="qc-note">Propose for review</button></details>':"");
  if(metrics.length) {
    const select=$("#qc-metric");
    select.replaceChildren(...metrics.map(m=>new Option(m.replaceAll("_"," "),m)));
    select.onchange=()=>qcTrend(q,select.value);
    select.onchange();
  }
  for(const button of box.querySelectorAll("[data-build]")) button.onclick=()=>{
    const n=Number(button.dataset.build),row=q.builds.find(r=>r.build===n);
    if(!evStatus?.builds.includes(n)) return flash("No indexed report for this build in the current experiment.");
    $("#ev-build").value=n;
    evBaselines();
    $("#ev-base").value=String(row.baseline||0);
    evCompare();
    $("#ev-result").scrollIntoView({block:"start"});
  };
  if(rules) $("#qc-check").onclick=async()=>{
    const build=Number($("#ev-build").value), verdict=$("#qc-verdict");
    verdict.textContent="Checking…";
    try {
      const r=await api("quality/check",{name:q.experiment,rid:q.id,build});
      verdict.textContent="Build "+build+" · "+(r.state==="held"?Object.entries(r.failures).map(([k,v])=>k+" "+v).join(", "):"Within limits");
    } catch(e) {verdict.textContent=e.message;}
  };
  if(q.findings.length) $("#qc-note").onclick=async e=>{
    const project=$("#qc-project").value;
    if(!project) return flash("Select a project.");
    const btn=e.currentTarget;
    btn.disabled=true;
    try {
      await api("quality/propose",{name:q.experiment,rid:q.id,key:$("#qc-key").value,project});
      flash("Lesson proposed. Review it in Inbox.");
      await refresh();
    } catch(err) {flash(err.message);}
    finally {btn.disabled=false;}
  };
}
async function qcLoad(request={}) {
  const epoch=++qcEpoch, name=$("#ev-name").value, history=$("#qc-history");
  qcReport=null;
  $("#quality").hidden=false;
  $("#qc-repeat").hidden=true;
  $("#qc-scan").disabled=history.disabled=true;
  $("#qc-result").textContent=request.scan?"Cross-checking saved builds…":"Loading reports…";
  try {
    const saved=request.scan?await api("quality/scan",{name,...request.scan}):null;
    const rows=await api("quality/history",{name});
    if(epoch!==qcEpoch) return;
    history.replaceChildren(...rows.map(r=>new Option("#"+r.first+"–"+r.last+" · "+new Date(r.created*1000).toLocaleString()+" · "+r.id.slice(3,9),r.id)));
    history.hidden=!rows.length;
    if(!rows.length) {$("#qc-result").textContent="No saved reports yet.";return;}
    const rid=saved?.id||request.rid||rows[0].id;
    if(!rows.some(r=>r.id===rid)) history.add(new Option("Saved report · "+rid.slice(3,9),rid));
    history.value=rid;
    const q=saved||await api("quality/report",{name,rid});
    if(epoch===qcEpoch) qcRender(q);
  } catch(e) {if(epoch===qcEpoch) $("#qc-result").textContent=e.message;}
  finally {if(epoch===qcEpoch) $("#qc-scan").disabled=history.disabled=false;}
}
$("#qc-history").onchange=e=>qcLoad({rid:e.target.value});
$("#qc-add").onclick=addLimit;
$("#qc-repeat").onclick=()=>qcReport && qcLoad({scan:{reuse:qcReport.id}});
$("#qc-scan").onclick=()=>{
  const limits={};
  for(const line of all(".qc-limit")) {
    const [name,op,value]=line.children;
    if(!value.reportValidity()) return;
    if(Object.hasOwn(limits,name.value)) return flash("Choose a different metric for each limit.");
    limits[name.value]={[op.value]:value.valueAsNumber};
  }
  qcLoad({scan:{limits}});
};
$("#ev-name").onchange=$("#ev-refresh").onclick=loadEvidence;
$("#ev-pair").onsubmit=e=>{e.preventDefault();evCompare();};

let boardRequest=0, currentBoard;
const boardSelect=$("#board"), boardForm=$("#board-form"), itemForm=$("#item-form");
const fields=boardForm.elements;
function choices(name, items) {
  return items.map(([id,label])=>'<label><input type="checkbox" name="'+name+'" value="'+esc(id)+'"> '+esc(label)+'</label>').join("");
}
function boardRoutes() {
  const p=data.projects.find(p=>p.name===fields.project.value);
  const workers=data.workers.filter(w=>p?.workers.includes(w.name) && w.installed!==false);
  const describe=w=>[w.name,w.name+(w.detail?" · "+w.detail:"")];
  render("#studio-editors",choices("editor",workers.filter(w=>w.type==="cli").map(describe))||
    "<p>Choose a project with at least one installed CLI editor.</p>");
  const editors=new FormData(boardForm).getAll("editor");
  const read=workers.filter(w=>w.director && !editors.includes(w.name));
  options(fields.reviewer,read.map(describe),"Choose a reviewer");
  options(fields.scout,read.filter(w=>w.name!==fields.reviewer.value).map(describe),"Manual backlog");
}
let boardGates=[], lessonEpoch=0;
fields.project.addEventListener("change",async()=>{
  const request=++lessonEpoch, project=fields.project.value;
  const box=$("#board-lessons");
  box.replaceChildren();
  fields.quality_report.value="";
  $("#board-rules").replaceChildren();
  if(!project) return;
  try {
    const {notes}=await api("team/brief",{project,limit:40});
    if(request===lessonEpoch) box.innerHTML=notes.length?"<p>Select up to eight published lessons for this board’s workers.</p>"+
      choices("memory",notes.map(n=>[n.id,n.summary])):"<small>No published project lessons.</small>";
  } catch(e) {flash(e.message);}
});
fields.quality_report.addEventListener("change",()=>{
  const gate=boardGates.find(q=>q.id===fields.quality_report.value);
  $("#board-rules").innerHTML=gate?describeRules(gate.rules)+
    '<small>Workers will receive these limits. The project test must write a fresh quality receipt for each revision or integration will stop.</small>':"";
});
$("#new-board").onclick=async()=>{
  if(!data) return;
  boardForm.reset();
  ++lessonEpoch;
  $("#board-learning").open=false;
  $("#board-lessons").replaceChildren();
  $("#board-rules").replaceChildren();
  fields.quality_report.value="";
  options(fields.project,data.projects.filter(p=>p.isolation==="worktree" && p.test).map(p=>[p.name,p.name]),"Choose a project");
  boardRoutes();
  $("#board-setup").showModal();
  try {
    boardGates=await api("quality/available",{});
    options(fields.quality_report,boardGates.map(q=>[q.id,q.experiment+" · "+q.id.slice(3,15)]),"Use standard tests and review");
  } catch(e) {flash(e.message);}
};
boardForm.onchange=boardRoutes;
boardForm.onsubmit=async e=>{
  e.preventDefault();
  const d=new FormData(boardForm);
  const result=await action("studio/create",{
    project:d.get("project"), goal:d.get("goal"), criteria:d.get("criteria"),
    files:d.get("files").split(/\r?\n/).filter(Boolean), editors:d.getAll("editor"),
    reviewer:d.get("reviewer"), scout:d.get("scout")||null,
    memory:d.getAll("memory"),quality_report:d.get("quality_report")||null,
    budget:Number(d.get("budget")), parallel:Number(d.get("parallel")), minutes:Number(d.get("minutes"))
  });
  if(result){
    $("#board-setup").close();
    boardSelect.value=result.id;
    loadBoard();
  }
};
itemForm.onsubmit=async e=>{
  e.preventDefault();
  const d=new FormData(itemForm);
  const result=await action("studio/add",{bid:itemForm.dataset.bid, task:d.get("task"),files:d.getAll("file"),
    after:d.getAll("after"),contest:d.get("contest")||null,test_author:d.get("test_author")||null});
  if(result) $("#item-setup").close();
};
function boardItem(b) {
  itemForm.reset();
  itemForm.dataset.bid=b.id;
  $("#test-owner").hidden=b.editors.length<2 || !!b.deadline;
  options($("#test-author"),b.editors.map(w=>[w,w]),"Regular edit");
  $("#test-author").value="";
  render("#item-files",choices("file",b.files.map(p=>[p,p])));
  render("#item-after",b.items.length?"<h3>Wait for</h3>"+choices("after",b.items.map(i=>[i.id,i.task])):"");
  $("#item-setup").showModal();
}
function qualityPanel(b) {
  const q=b.quality;
  if(!b.gate && !q.findings.length) return "";
  return '<section><h2>Studio quality</h2>'+
    (b.gate?'<small>Pinned report · '+esc(b.gate.report)+'</small>'+describeRules(b.gate.rules):"")+
    q.findings.map(f=>'<p><strong>'+plainMetric(f.key)+' · '+f.count+'</strong> '+esc(f.action)+
      '<small>'+f.examples.map(esc).join(", ")+'</small></p>').join("")+
    q.receipts.map(r=>'<div class="line">'+badge(Object.keys(r.failures).length?"held":"Within limits")+
      button("run",r.job,"Inspect "+r.revision.slice(0,10),"link")+'</div>').join("")+'</section>';
}
function proposalView(b,stat) {
  const s=b.swarm;
  if(!s) {
    const project=data.projects.find(p=>p.name===b.project);
    const routes=data.workers.filter(w=>w.proposals && project?.workers.includes(w.name));
    if(b.state!=="draft" || !b.items.length || !routes.length) return "";
    return '<section><h2>Explore alternatives</h2><p>Draft four read-only briefs per item on a local model. No jobs start during preparation.</p>'+
      '<div class="line"><select id="sw-worker" aria-label="Local worker">'+routes.map(w=>'<option>'+esc(w.name)+'</option>').join("")+
      '</select>'+button("sw-prepare",b.id,"Prepare fixed round")+'</div>'+
      '<details class="adaptive-form" data-group="adaptive"><summary>Adaptive collaboration</summary>'+
      '<p>Start with a solution and a blind test design. Then challenge and refine using shared findings. Choose a separate model for stronger independence.</p>'+
      '<div class="studio-limits"><label>Tester and challenger<select id="sw-tester"><option value="">Same route, fresh calls</option>'+
      routes.map(w=>'<option>'+esc(w.name)+'</option>').join("")+'</select></label>'+
      '<label>Maximum parallel calls<input type="number" min="1" max="128" value="4" id="sw-parallel"></label>'+
      '<label>Reported token threshold<input type="number" min="1" max="1000000000" value="32000" id="sw-max"></label></div>'+
      '<small>New calls stop at the threshold. Calls already in flight can exceed it. Unreported usage stops further work.</small>'+
      button("sw-adaptive",b.id,"Prepare adaptive round","primary")+'</details></section>';
  }
  const c=s.collaboration;
  const rows=s.briefs, draft=b.state==="draft", review=s.state==="review", paused=s.state==="paused";
  const count=state=>rows.filter(r=>r.state===state).length;
  const controls=(s.state==="running"?button("sw-hold",b.id,"Pause proposals"):"")+
    (draft && (s.state==="draft"||paused)?button("sw-close",b.id,"Close round")+
      (s.deadline===0?"":button("sw-launch",b.id,paused?"Resume proposals":"Launch proposals","primary")):"");
  const show=k=>s[k]==null?"—":s[k].toLocaleString();
  const meter=k=>show(k)+(s[k+"_reports"]<s.answers?"*":"");
  const groups=b.items.map(i=>{
    const members=rows.filter(r=>r.item===i.id);
    if(!members.length) return "";
    const kept=members.filter(r=>r.selected).length;
    return '<details class="brief-group" data-group="'+esc(i.id)+'"><summary><strong>'+esc(i.files.join(" · "))+
      '</strong><small>'+members.filter(r=>r.answer).length+' / '+members.length+' returned · '+kept+' selected</small></summary>'+
      members.map(r=>'<article class="studio-task"><div class="between"><strong>№ '+r.slot+' · '+esc(r.subject)+'</strong>'+
      badge(r.selected?"selected":r.answer?"returned":r.state,r.selected?"ok":"")+'</div><small>'+esc(r.role)+(c?" · "+esc(r.worker)+" · "+esc(r.phase)+(r.wave?" · wave "+r.wave:"")+
      (r.outcome?" · "+esc(r.outcome):""):"")+'</small>'+
      (r.answer?'<p>'+esc(r.answer)+'</p>':'<small>'+esc(briefText(r.task))+'</small>')+
      '<div class="line">'+(draft && review && r.answer?button(r.selected?"sw-drop":"sw-keep",String(r.slot),r.selected?"Remove":"Select for editor"):"")+
      (r.job && r.state==="done"?button("run",r.job,"Inspect","link")+button("sw-lesson",r.job,"Propose lesson","link"):"")+
      '</div></article>').join("")+'</details>';
  }).join("");
  return '<section><div class="between"><h2>Read-only proposals</h2><div class="actions">'+controls+'</div></div>'+
    '<div class="line">'+badge(s.state)+'<strong>'+esc(s.worker)+'</strong> · '+rows.length+' briefs · '+s.groups+
    (s.groups===1?' shared prefix · ':' shared prefixes · ')+s.minutes+' min limit</div><p>'+
    (s.state==="draft"?"No jobs queued. The pool controls concurrency. Starting this round only requests suggestions.":
      review?(draft?"Choose up to four suggestions per item. Starting edits is a separate decision.":"Selections are locked for integration."):
      count("running")+' running · '+count("queued")+' queued · '+count("uncertain")+' uncertain')+'</p>'+
    (c?'<div class="adaptive-progress"><strong>Adaptive · wave '+c.wave+' · tester '+esc(c.tester)+'</strong>'+
      '<progress value="'+Math.min(c.spent,c.max_tokens)+'" max="'+c.max_tokens+'" aria-label="Reported proposal tokens"></progress>'+
      '<small>'+c.spent.toLocaleString()+' / '+c.max_tokens.toLocaleString()+' tokens · parallel calls '+c.width+' / '+c.parallel+
      ' · '+c.ready+' ready · '+c.duplicates+' repeated · '+c.skipped+' skipped · '+c.unmetered+' unmetered</small>'+
      (c.stop?'<p>'+esc(c.stop)+'</p>':"")+'</div>':"")+
    '<div class="slot-grid" aria-label="Brief progress">'+rows.map(r=>'<i title="'+esc(r.subject+" · "+r.role)+'" class="'+
      (r.selected?"kept":r.answer?"returned":r.state==="running"?"busy":r.state==="done"?"miss":"")+'"></i>').join("")+'</div>'+
    '<small>'+s.answers+' returned · '+s.selected+' selected · '+show("median_ms")+' ms median request time</small>'+
    '<div class="studio-stats">'+stat("Input tokens",meter("input_tokens"))+stat("Cached input",meter("cached_tokens"))+
    stat("Generated",meter("output_tokens"))+stat("Selected",s.selected+" / "+rows.length)+'</div>'+
    '<small>Provider counts only. A dash means unreported. An asterisk marks partial totals.</small>'+groups+'</section>';
}
function briefText(task) {
  try {
    const t=JSON.parse(task);
    if(t.assignment) return [t.design_question,t.assignment,t.cue_in_clip_seconds && t.cue_in_clip_seconds+" s"].filter(Boolean).join(" · ");
  } catch {}
  return task;
}
$("#register-desktop").onsubmit=async e=>{
  e.preventDefault();
  const form=e.currentTarget, name=form.elements.profile.value.trim();
  if(await action("desktop/register",{name},"Registered "+name)) form.reset();
};
function gpuCard(d,full) {
  const m=d.benchmark, ready=d.state==="ready", busy=["queued","running","uncertain"].includes(d.state);
  const seen=d.last_seen?new Date(d.last_seen*1000).toLocaleString():"Never";
  const state=d.state==="running"?"Rendering":d.state;
  const method=d.source==="noca"?"NOCA":"Engine";
  const stats=m?esc(m.device)+" · p95 "+(m.p95/1000).toFixed(2)+" ms":"No measurement";
  const measured=m?new Date(d.measured*1000).toLocaleString():"";
  return '<div class="qa-desk">'+node("pc",d.name,method+" · "+d.width+"×"+d.height+" · "+d.replay,
    state,ready?"ok":d.state==="uncertain"?"bad":"")+
    '<small>'+stats+(m?" · "+esc(measured):"")+'</small>'+
    (full?'<div class="between"><small>Last contact · '+esc(seen)+'</small><div class="actions">'+
      (ready||d.state==="needs benchmark"?button("gpu-benchmark",d.name,"Benchmark"):"")+
      (!busy?button("gpu-manage",d.name,d.enabled?"Disable":"Enable"):"")+'</div></div>':"")+'</div>';
}
async function gpuAction(kind,id) {
  const d=data.gpus.find(x=>x.name===id);
  if(kind==="benchmark" && confirm("Measure one approved replay on "+id+" without recording?"))
    await action("gpu/benchmark",{name:id},"Benchmark queued");
  if(kind==="manage" && d) await action("gpu/manage",{name:id,action:d.enabled?"disable":"enable"});
  if(kind==="cancel") {
    const run=currentBoard?.gpu_runs.find(x=>x.id===id);
    if(run) await action("gpu/manage",{name:run.station,run_id:id,action:"cancel"},"Assignment cancelled");
  }
}
function gpuPanel(b) {
  if(!enabled("gpu_replay")) return "";
  const stations=data.gpus.filter(x=>x.board===b.id);
  if(!stations.length) return "";
  const rows=stations.map(d=>{
    const m=d.benchmark;
    const line=d.source==="noca"?"NOCA":"Engine";
    return '<article><div class="between"><strong>'+esc(d.name)+'</strong>'+badge(d.state,d.state==="ready"?"ok":"")+
      '</div><small>'+line+' · '+d.width+'×'+d.height+' · '+esc(d.replay)+'</small>'+
      (m?'<p>'+esc(m.device)+'</p><div class="gpu-stats">'+["p50","p95","p99"].map(key=>
        '<div><small>'+key+'</small><strong>'+(m[key]/1000).toFixed(2)+' ms</strong></div>').join("")+
        '</div><small>Measured '+esc(new Date(d.measured*1000).toLocaleString())+'</small>':"<p>Awaiting benchmark</p>")+
      (["ready","needs benchmark"].includes(d.state)?'<div class="actions">'+button("gpu-benchmark",d.name,"Benchmark")+'</div>':"")+'</article>';
  }).join("");
  const history=b.gpu_runs.map(r=>'<div class="between"><span>'+esc(r.station)+' · '+esc(r.kind)+
    (r.target?" · "+r.target+" fps":"")+' · '+esc(new Date(r.created*1000).toLocaleString())+'</span>'+
    '<div class="actions">'+(r.kind==="capture"&&r.result?'<code>'+esc(r.result)+'</code>':"")+
    (r.detail?'<small>'+esc(r.detail)+'</small>':"")+badge(r.state,r.state==="completed"?"ok":"")+
    (r.state==="queued"?button("gpu-cancel",r.id,"Cancel"):"")+'</div></div>').join("");
  return '<section class="gpu-panel"><div class="between"><h2>GPU workstations</h2>'+
    button("sw-gpu",b.id,"Plan replay","primary")+'</div><p>Choose a frame budget and preview eligible machines. A capture adds a take to Visual QA.</p>'+
    '<div class="gpu-grid">'+rows+'</div>'+(history?'<details data-group="gpu-runs" open><summary>Recent GPU runs</summary>'+
    history+'</details>':"")+'</section>';
}
function gpuForm(b) {
  const stations=data.gpus.filter(x=>x.board===b.id);
  const seen=new Set(), presets=[];
  for(const d of stations) {
    const desc=d.replay+" · "+d.camera+" · "+d.width+"×"+d.height+" · "+d.cues.join(", ")+" ms";
    if(!seen.has(desc)) presets.push([d.name,desc]);
    seen.add(desc);
  }
  let choice,version=0;
  studioForm("Plan GPU replay",field("Approved replay","preset",presets)+
    '<label>Target fps<input type="number" min="1" max="240" value="60" name="fps" required></label>'+
    field("Capture method","source",[["any","Fastest eligible"],...(enabled("desktop_control")?[["noca","NOCA only"]]:[]),["engine","Engine only"]])+
    '<div id="gpu-preview" aria-live="polite"></div><small>One pinned replay on the selected machine. No model or coding work will start.</small>',
    async values=>{
      if(!choice) throw Error("Preview the selection first");
      const result=await api("gpu/assign",{board:b.id,...values,fps:Number(values.fps),expected:choice});
      flash("Queued "+result.id+" on "+result.station);
    },"Queue capture");
  const form=$("#studio-form"), button=form.querySelector(".primary"), out=$("#gpu-preview");
  const preview=async()=>{
    const key=++version;
    choice=null;
    button.disabled=true;
    out.textContent="Checking availability…";
    const args=Object.fromEntries(new FormData(form));
    try{
      const r=await api("gpu/plan",{board:b.id,...args,fps:Number(args.fps)});
      if(key!==version)return;
      choice=r.selected;
      out.innerHTML='<p><strong>'+esc(choice?"Selected "+choice:"No eligible workstation")+'</strong> · '+r.budget_ms+' ms budget</p>'+
        r.stations.map(s=>'<div class="between"><span>'+esc(s.name)+
          (s.benchmark?' · '+(s.benchmark.p95/1000).toFixed(2)+' ms p95':'')+'</span>'+
          badge(s.reason,s.name===choice?"ok":"")+'</div>').join("");
      button.disabled=!choice;
    }catch(error){ if(key===version)out.textContent=error.message; }
  };
  form.addEventListener("input",preview);
  preview();
}
function desktopCard(d, full) {
  const held = d.state==="reserved", off = d.state==="disabled", ready = d.state==="available";
  const state = d.state==="available"?"Available":d.state;
  const expires = d.expires?" · until "+new Date(d.expires*1000).toLocaleTimeString():"";
  const mode = d.trigger?"Pinned replay button":"Observe only";
  const seen = d.last_seen?"Last capture "+new Date(d.last_seen*1000).toLocaleString():"No completed captures";
  return '<div class="qa-desk">'+node("pc",d.name,[d.project,mode].join(" · ")+expires,state,ready?"ok":"")+
    (full?'<div class="between"><small>'+esc(seen)+'</small><div class="actions">'+
      (ready?button("desk-reserve",d.name,"Reserve"):"")+(held?button("desk-release",d.name,"Release"):"")+
      (off||ready?button("desk-manage",d.name,off?"Enable":"Disable"):"")+'</div></div>':"")+'</div>';
}
async function desktopAction(kind,name) {
  const d=data.desktops.find(x=>x.name===name);
  if(kind==="reserve") {
    const boards=data.studios.filter(b=>b.project===d.project).map(b=>[b.id,b.goal+" · "+b.id]);
    if(!boards.length) return flash("Create a Studio board for "+d.project+" first.");
    studioForm("Reserve "+name,field("Studio board","board",boards)+
      '<label>Minutes<input type="number" name="minutes" min="1" max="60" value="10" required></label>'+
      '<small>Exclusive use for this board. Reservation makes no connection.</small>',
      v=>api("desktop/reserve",{name,board:v.board,minutes:Number(v.minutes)}),"Reserve");
  }
  if(kind==="release" && confirm("Release "+name+" from "+d.board+"?"))
    await action("desktop/release",{name,lease:d.lease},"Reservation released");
  if(kind==="manage") await action("desktop/manage",{name,action:d.state==="disabled"?"enable":"disable"});
}
function qaDetails(q) {
  const m=q.metrics;
  return '<div class="qa-measures">'+badge(m.identical?"Identical":m.flagged?"Over limit":"Within limit",m.flagged?"warn":"")+
    '<span>'+esc(m.changed_pct)+'% changed</span><small>Limit '+esc(m.limit)+'% · Mean error '+esc(m.mean_error)+
    ' / 255 · Luma '+esc(m.luminance.join(" → "))+(m.region?" · Region "+esc(m.region.join(", ")):" · Full frame")+
    (m.late_ms?" · "+esc(m.late_ms)+" ms late":"")+'</small></div>';
}
function qaWorkers(b) {
  const allowed=data.projects.find(p=>p.name===b.project)?.workers||[];
  return data.workers.filter(w=>w.proposals&&allowed.includes(w.name));
}
function qaPanel(b) {
  const v=b.visual;
  if(!v) return "";
  const profiles=data.desktops.filter(d=>d.project===b.project);
  const held=profiles.filter(d=>d.board===b.id && d.state==="reserved");
  const files=qaSources(b);
  const choices=qaWorkers(b);
  const takes=v.takes.slice().reverse().map(t=>{
    const f=t.frames[0];
    return '<article class="qa-take"><div class="between"><strong>'+esc(t.replay)+'</strong>'+badge(t.revision.slice(0,8))+
      '</div><small>'+esc(t.camera+" · "+f.size.join("×")+" · "+t.origin+" · "+t.id)+'</small>'+
      '<div class="qa-cues">'+t.frames.map(x=>button("sw-frame",t.id+"@"+x.cue,(x.cue/1000).toFixed(3)+" s")).join("")+'</div></article>';
  }).join("");
  const checks=v.checks.map(q=>{
    const p=b.library.pairs.find(p=>p.id===q.pair);
    const r=v.reviews.find(r=>r.pair===q.pair);
    const waiting=r&&["running","uncertain","queued"].includes(r.state);
    return '<article class="qa-check"><div class="between"><strong>'+esc((q.cue/1000).toFixed(3))+' s</strong>'+
      badge(p?.decision||"Awaiting owner")+'</div><p>'+esc(q.question)+'</p>'+qaDetails(q)+
      (r?'<p class="qa-advice"><small>Advisory · '+esc(r.worker)+" · "+esc(r.status||r.state)+
        (r.tokens!=null?" · "+esc(r.tokens)+" tokens":"")+'</small>'+esc(r.answer||"")+'</p>':"")+
      '<div class="actions">'+button("sw-view",q.pair,"View A/B")+
      (choices.length&&!waiting?button("sw-vision",q.pair,"Ask local vision"):"")+'</div></article>';
  }).join("");
  return '<section class="qa"><div class="between"><h2>Visual QA</h2><div class="actions">'+
    (files.length&&data.visual_enabled?button("sw-sample",b.id,"Sample file"):"")+
    (held.length&&data.visual_enabled?button("sw-capture",b.id,"Capture desktop"):"")+
    (v.takes.length>1?button("sw-measure",b.id,"Compare takes","primary"):"")+
    '</div></div><p>Match the replay, camera and cue times. Pixel changes highlight where to look. You decide which build works better.</p>'+
    (!data.visual_enabled?'<small>Install fusionopen[visual] to process frames.</small>':"")+
    '<div class="qa-grid"><div><h3>Capture sources</h3>'+
    (profiles.length?profiles.map(d=>'<div class="between"><span>'+esc(d.name)+' · '+esc(d.state)+'</span>'+
      (d.state==="available"?button("desk-reserve",d.name,"Reserve"):held.includes(d)?button("desk-release",d.name,"Release"):"")+'</div>').join("") :
      '<small>'+(enabled("desktop_control")?"Register a NOCA desktop in Network or use a saved clip.":"Use a saved image or clip.")+'</small>')+
    '<small>'+esc(data.video_sampling?"PNG and MP4":"PNG only · FFmpeg unavailable")+' · '+files.length+' source files linked</small>'+
    (data.artifacts.some(f=>f.kind==="evidence"&&f.project===b.project&&!b.library.files.some(x=>x.id===f.id))?
      button("sw-link",b.id,"Attach evidence"):"")+
    '<h3>Replay takes · '+v.takes.length+'</h3>'+(takes||'<small>Capture the same cues on each build.</small>')+
    '</div><div><h3>Frame checks · '+v.checks.length+'</h3>'+(checks||'<small>After two takes, compare the full frame or focus on a region. No model runs automatically.</small>')+
    '</div></div></section>';
}
function qaSources(b) {
  const frames=new Set(b.visual.takes.flatMap(t=>t.frames.map(f=>f.id)));
  return b.library.files.filter(f=>f.kind==="evidence"&&!frames.has(f.id));
}
function qaForm(b,desktop) {
  const held=data.desktops.filter(d=>d.board===b.id&&d.state==="reserved");
  const revisions=[...new Set([b.head,b.base,...b.items.map(i=>i.integrated).filter(Boolean)])].map(v=>[v,v]);
  const latest=b.visual.takes.at(-1);
  const source=desktop?field("Reserved desktop","name",held.map(d=>[d.name,d.name]))+
    field("Displayed revision","revision",revisions)+
    '<small>Use only a dedicated desktop. A full display screenshot can include other windows.</small>'+
    (held.some(d=>d.trigger)?'<label><input type="checkbox" name="trigger"> Click the pinned replay button once</label>':""):
    field("Linked evidence","aid",qaSources(b).map(f=>[f.id,f.label+" · "+f.revision.slice(0,8)]))+
    '<label>Clip start in milliseconds<input type="number" name="start_ms" min="0" max="3600000" required value="0"></label>';
  studioForm(desktop?"Capture from NOCA":"Sample linked evidence",source+
    field("Replay ID or input hash","replay")+field("Camera","camera")+
    '<label>Cues in milliseconds<input required name="cues" maxlength="100" placeholder="0, 1200, 2500"></label>'+
    '<small>Up to 12 increasing times through 120000 ms. Use one cue for a PNG. '+
    (desktop?"Time starts after the optional trigger. Inspect the desktop before retrying.":"MP4 sampling requires FFmpeg.")+'</small>',
    async values=>{
      if(!/^\s*\d+(\s*,\s*\d+)*\s*$/.test(values.cues)) throw Error("Enter comma-separated times in milliseconds.");
      const args={...values,board:b.id,cues:values.cues.split(",").map(Number)};
      if(desktop) {
        const d=held.find(d=>d.name===args.name);
        args.lease=d.lease;
        args.trigger=Boolean(values.trigger);
        if(!confirm((args.trigger?"Click the approved replay button once and capture ":"Capture ")+d.name+" now?")) throw Error("Cancelled");
      } else args.start_ms=Number(values.start_ms);
      await api(desktop?"qa/capture":"qa/sample",args);
    },desktop?"Capture":"Sample");
  if(latest) {
    const fields=$("#studio-form").elements;
    fields.replay.value=latest.replay;
    fields.camera.value=latest.camera;
    fields.cues.value=latest.frames.map(f=>f.cue).join(", ");
  }
}

function qaMeasure(b) {
  const choices=b.visual.takes.map(t=>[t.id,t.replay+" · "+t.revision.slice(0,8)+" · "+t.id]);
  studioForm("Compare takes",field("Baseline","baseline",choices)+field("Candidate","candidate",choices.slice().reverse())+
    field("What should a reviewer check?","question")+
    '<label>Flag above this percentage of changed pixels<input name="limit" type="number" min="0" max="100" required value="10" step="any"></label>'+
    '<small>A change of at least 16 levels in any RGB channel counts. A flag requests inspection.</small>'+
    '<label>Optional region in pixels<input name="region" placeholder="x, y, width, height" maxlength="60"></label>',
    values=>api("qa/compare",{...values,board:b.id,limit:Number(values.limit),
      region:values.region.trim()?values.region.split(",").map(Number):null}),"Measure frames");
}
async function qaFrame(b,id) {
  const [take,ms]=id.split("@"), cue=Number(ms);
  const row=b.visual.takes.find(x=>x.id===take);
  const frame=row.frames.find(x=>x.cue===cue);
  const source=row.origin.startsWith("NOCA · ")?"Held NOCA frame":
    row.origin.startsWith("ENGINE · ")?"Engine snapshot":"File sample";
  const response=await fetch("/api/qa/frame",{method:"POST",headers:{"content-type":"application/json","x-fusionopen-token":TOKEN},
    body:JSON.stringify({board:b.id,take,cue})});
  if(!response.ok) throw Error((await response.json()).error);
  const url=URL.createObjectURL(await response.blob());
  modal(row.replay+" · "+ms+" ms",'<img class="qa-shot" alt="Captured frame" src="'+url+'"><p>'+
    esc(row.camera+" · "+row.revision.slice(0,8)+" · "+frame.size.join("×"))+'</p><small>'+
    esc((frame.latency==null?source:"Request at "+frame.at+" ms · round trip "+frame.latency+" ms")+
    " · SHA-256 "+frame.digest)+'</small>');
  $("#details").addEventListener("close",()=>URL.revokeObjectURL(url),{once:true});
}
function askVision(b,id) {
  studioForm("Request local vision review",field("Vision-capable worker","worker",qaWorkers(b).map(w=>[w.name,w.name+" · "+w.detail]))+
    '<small>Queues one advisory image request through the selected loopback provider. Check that the worker supports images. You retain the decision.</small>',
    values=>api("qa/review",{board:b.id,pair:id,...values}),"Queue review");
}
function attachWipe() {
  const frames=$(".capture-pair").querySelectorAll("img");
  if(frames.length!==2) return;
  const a=$("#wipe-a"), b=$("#wipe-b");
  a.src=frames[0].src;
  b.src=frames[1].src;
  $("#split").oninput=e=>b.style.clipPath="inset(0 0 0 "+e.target.value+"%)";
  $("#toggle-wipe").onclick=()=>{
    const section=$("#wipe");
    section.hidden=!section.hidden;
    $(".capture-pair").hidden=!section.hidden;
    $("#toggle-wipe").textContent=section.hidden?"Slide to compare":"Show side by side";
  };
}

function libraryView(b) {
  const l=b.library;
  if(!l) return "";
  const files=l.files.map(f=>'<p>'+esc(f.label)+'<small>'+esc(f.kind+" · "+f.name+" · "+f.revision.slice(0,8)+" · SHA-256 "+f.digest.slice(0,12))+'</small></p>').join("");
  const pairs=l.pairs.filter(p=>!b.visual.checks.some(q=>q.pair===p.id)).map(p=>'<article class="studio-task"><div class="between">'+badge(p.decision||"awaiting review")+
    button("sw-view",p.id,"View A/B")+'</div><p>'+esc(p.protocol)+'</p></article>').join("");
  const saves=l.saves.map(s=>'<p>'+esc(s.id)+'<small>'+esc(s.revision.slice(0,8)+" · "+new Date(s.created*1000).toLocaleString())+'</small></p>').join("");
  const linkable=data.artifacts.some(f=>f.project===b.project&&!l.files.some(x=>x.id===f.id));
  return '<section><h2>Project handoff</h2><div class="line">'+button("sw-save",b.id,"Save checkpoint")+
    (linkable?button("sw-link",b.id,"Attach file"):"")+
    (enabled("visual_qa") && l.files.filter(f=>f.kind==="evidence").length>1?button("sw-pair",b.id,"Compare captures"):"")+
    '</div>'+pairs+'<h3>Files</h3>'+(files||'<small>Register builds and captures with fo artifact add.</small>')+
    '<h3>Private snapshots</h3>'+(saves||'<small>No checkpoint yet. Saving captures the accepted Git tip and current board.</small>')+'</section>';
}
function studioForm(title, fields, submit, label="Save") {
  modal(title,'<form id="studio-form">'+fields+'<div class="actions"><button class="primary">'+esc(label)+'</button></div><p id="studio-error" role="alert"></p></form>');
  $("#studio-form").onsubmit=async e=>{
    e.preventDefault();
    const target=e.currentTarget;
    const save=target.querySelector("button.primary");
    if(save.disabled||save.hidden) return;
    save.disabled=true;
    $("#studio-error").textContent="Working…";
    try {
      await submit(Object.fromEntries(new FormData(target)));
      if(target.isConnected) $("#details").close();
      await refresh();
    } catch(error) {
      save.disabled=false;
      target.querySelector("#studio-error").textContent=error.message;
    }
  };
}
const field=(label,name,choices)=>'<label>'+esc(label)+(choices?'<select required name="'+name+'">'+
  choices.map(([v,k])=>'<option value="'+esc(v)+'">'+esc(k)+'</option>').join("")+'</select>':
  '<input required name="'+name+'" maxlength="600">')+'</label>';
async function viewPair(b,p) {
  const urls=[];
  try {
    const clips=[];
    for(const side of ["before","after"]) {
      const response=await fetch("/api/studio/preview",{method:"POST",headers:{"content-type":"application/json","x-fusionopen-token":TOKEN},
        body:JSON.stringify({pid:p.id,side})});
      if(!response.ok) throw Error((await response.json()).error);
      const media=await response.blob();
      const url=URL.createObjectURL(media);
      urls.push(url);
      const file=b.library.files.find(f=>f.id===p[side+"_id"]);
      clips.push('<div><strong>'+esc(side+" · "+file.label)+'</strong>'+
        (media.type==="image/png"?'<img alt="'+side+'" src="'+url+'">':'<video playsinline muted controls src="'+url+'"></video>')+
        '<small>'+esc(file.revision.slice(0,8)+" · "+file.digest.slice(0,12))+'</small></div>');
    }
    const q=b.visual.checks.find(x=>x.pair===p.id);
    const wipe=q?qaDetails(q)+'<button id="toggle-wipe" type="button">Slide to compare</button>'+
      '<div id="wipe" hidden><div class="wipe-frames"><img id="wipe-a" alt="Baseline"><img id="wipe-b" alt="Candidate"></div>'+
      '<label>Before on the left · After on the right<input type="range" min="0" max="100" value="50" id="split"></label></div>':"";
    studioForm("Compare captures",'<p>'+esc(p.protocol)+'</p>'+wipe+'<div class="capture-pair">'+clips.join("")+'</div>'+
      '<button type="button" id="play-both" hidden>Replay together</button><p>Hashes checked. Confirm the framing and timing match before judging.</p>'+
      (p.decision?'<p>Recorded preference · '+esc(p.decision)+'</p>':field("Preference","decision",
        [["inconclusive","Inconclusive"],["before","Before"],["after","After"],["tie","Tie"]])+field("Observation for project memory","reason")),
      values=>api("studio/judge",{pid:p.id,...values}));
    $("#studio-form button.primary").hidden=Boolean(p.decision);
    if(q) attachWipe();
    const videos=[...document.querySelectorAll(".capture-pair video")];
    if(videos.length) {
      $("#play-both").hidden=false;
      $("#play-both").onclick=()=>videos.forEach(v=>{ v.currentTime=0; v.play().catch(()=>flash("Use the playback controls.")); });
    }
    $("#details").addEventListener("close",()=>urls.forEach(u=>URL.revokeObjectURL(u)),{once:true});
  } catch(e) { urls.forEach(u=>URL.revokeObjectURL(u)); throw e; }
}
async function studioAction(kind,id,b) {
  const board=b.id, s=b.swarm, l=b.library;
  const submit=path=>values=>api("studio/"+path,{board,...values});
  if(kind==="gpu") gpuForm(b);
  if(kind==="sample"||kind==="capture") qaForm(b,kind==="capture");
  if(kind==="measure") qaMeasure(b);
  if(kind==="frame") await qaFrame(b,id);
  if(kind==="vision") askVision(b,id);
  if(kind==="adaptive") await action("studio/prepare",{board,worker:$("#sw-worker").value,adaptive:true,
    tester:$("#sw-tester").value||null,parallel:Number($("#sw-parallel").value),max_tokens:Number($("#sw-max").value)},"Adaptive draft prepared");
  if(kind==="prepare") await action("studio/prepare",{board,worker:$("#sw-worker").value},"Draft prepared");
  if(kind==="launch" && confirm("Send up to "+s.briefs.length+" planned briefs (including assigned source) to "+s.worker+
    (s.collaboration?" and "+s.collaboration.tester+" with peer feedback":"")+
    " under current pool limits? Completed work will not be repeated. No edits will start.")) await action("studio/launch",{board});
  if(kind==="hold") await action("studio/hold",{board});
  if(kind==="close" && confirm("Close the proposal round and cancel any remaining queued briefs?")) await action("studio/close",{board});
  if(kind==="keep"||kind==="drop") await action("studio/select",{board,slot:Number(id),keep:kind==="keep"});
  if(kind==="save") studioForm("Save a private checkpoint",field("Next action","next_step"),submit("checkpoint"));
  if(kind==="lesson") studioForm("Propose a lesson",field("What should future workers know?","summary"),v=>submit("lesson")({job:id,...v}));
  if(kind==="link") {
    const options=data.artifacts.filter(f=>f.project===b.project&&!l.files.some(x=>x.id===f.id)).map(f=>[f.id,f.name+" · "+f.digest.slice(0,10)]);
    const revisions=[...new Set([b.head,b.base,...b.items.map(i=>i.integrated).filter(Boolean)])].map(v=>[v,v]);
    studioForm("Attach registered file",field("Object","aid",options)+field("Git revision","revision",revisions)+field("Capture or build label","label"),submit("link"));
  }
  if(kind==="pair") {
    const options=l.files.filter(f=>f.kind==="evidence").map(f=>[f.id,f.label+" · "+f.digest.slice(0,8)]);
    studioForm("Pair matching captures",field("Before","before",options)+field("After","after",options.slice().reverse())+
      field("Replay, camera, resolution and capture window","protocol"),submit("compare"));
  }
  if(kind==="view") await viewPair(b,l.pairs.find(p=>p.id===id));
}

function studioView(b) {
  const running=b.state==="running", writable=["draft","paused","idle"].includes(b.state);
  const n=b.items.filter(i=>i.state==="integrated").length;
  const active=b.jobs.filter(j=>["queued","running","uncertain"].includes(j.state));
  const name=id=>b.items.find(i=>i.id===id)?.task||"Discover work";
  const limit=b.deadline?new Date(b.deadline*1000).toLocaleString():b.minutes+" min from start";
  const stat=(key,value)=>'<div><small>'+esc(key)+'</small><strong>'+esc(value)+'</strong></div>';
  const commands=(writable && !["paused","running"].includes(b.swarm?.state)?button("item",b.id,"Add item"):"")+
    (running?button("studio-pause",b.id,"Pause"):writable && (!b.swarm || b.swarm.state==="review")?button("studio-start",b.id,b.state==="draft"?"Start":"Resume","primary"):"");
  const head='<section><div class="between"><div class="line">'+badge(b.state)+" "+esc(b.project)+
    '</div><div class="actions">'+commands+'</div></div><h2>'+esc(b.goal)+'</h2><p>'+esc(b.criteria)+'</p>'+
    '<div class="studio-stats">'+stat("Integrated",n+" / "+b.items.length)+stat("Edit attempts",b.attempts+" / "+b.budget)+
    stat("Parallel limit",b.width+" / "+b.capacity)+stat("Reported tokens",b.tokens?.toLocaleString()??"—")+'</div>'+
    '<small>'+esc(b.reason)+(b.unmetered?" · "+b.unmetered+" jobs without token counts":"")+'</small>'+
    '<p>Time limit · '+esc(limit)+'</p><p>Approved files · '+esc(b.files.join(", "))+'</p>'+
    b.memory.map(m=>'<p>Project note · '+esc(m.summary)+' · '+esc(m.source)+'</p>').join("")+
    '<small>Private Git tip · <code>'+esc(b.head)+'</code></small></section>';
  const v=b.evaluation;
  const evaluation=v.reported_tokens || v.incomplete_jobs || v.integrations?
    '<section><h2>Team evaluation</h2><div class="studio-stats">'+stat("Verified integrations",v.integrations)+
    stat("Per million tokens",v.integrations_per_million??"—")+stat("Reported total",v.reported_tokens.toLocaleString())+
    stat("Coordination",v.coordination_tokens.toLocaleString())+'</div><small>'+
    (v.first_verified_seconds!=null?"First verified integration after "+v.first_verified_seconds+" s. ":"")+
    (v.incomplete_jobs?v.incomplete_jobs+" jobs have incomplete usage. Rate withheld. ":"")+
    'Coordination includes proposals, scouting and review. Only integrated edits with passing project checks count.</small></section>':"";
  const roster=[...b.editors.map(n=>[n,"Editor"]),[b.reviewer,"Reviewer"],...(b.scout?[[b.scout,"Scout"]]:[])];
  const people='<section><div class="between"><h2>Workers</h2>'+badge(active.length+" assigned")+'</div>'+
    roster.map(([w,role])=>{
      const j=active.find(j=>j.worker===w);
      const waiting=j && data.queue.jobs.find(q=>q.id===j.job)?.waiting_for;
      return '<article class="studio-person"><div class="between"><strong>'+esc(w)+'</strong>'+
        badge(j?.state||"idle")+'</div><small>'+role+ (j?" · "+esc(name(j.item)):"")+
        (waiting?" · "+esc(waiting):"")+'</small></article>';
    }).join("")+'</section>';
  const jobs=new Map(b.jobs.filter(j=>j.item && j.finished).map(j=>[j.item,j]));
  const items='<section><h2>Work board</h2>'+ (b.items.map((i,k)=>{
    const j=jobs.get(i.id);
    const deps=i.requires.map(id=>"№ "+(b.items.findIndex(a=>a.id===id)+1));
    return '<article class="studio-task"><div class="between"><small>№ '+(k+1)+(i.author?" · "+esc(i.author):"")+
      '</small>'+badge(i.state,i.state==="integrated"?"ok":"")+'</div><strong>'+esc(i.task)+'</strong>'+
      '<small>'+esc(i.files.join(", "))+'</small>'+
      (deps.length?'<small>After '+deps.join(", ")+'</small>':"")+
      (i.test_author?'<small>Test author · '+esc(i.test_author)+'</small>':"")+
      (i.contest?'<small>Alternatives · '+esc(i.contest)+'</small>':"")+
      (i.reason?'<p>'+esc(i.reason)+'</p>':"")+
      (j?button("run",j.job,j.verified?"Inspect tests & changes":"Inspect last attempt","link"):"")+'</article>';
  }).join("")||'<p>'+(b.scout?"The scout can propose the first task when you start.":"Add a task before starting.")+'</p>')+'</section>';
  const events='<section><h2>Activity</h2>'+b.events.map(e=>
    '<article class="studio-event"><div><small>'+esc(new Date(e.at*1000).toLocaleTimeString())+'</small></div>'+
    '<div><strong>'+esc(e.kind)+(e.target?" → "+esc(e.target):"")+'</strong>'+
    (e.item?" · № "+(b.items.findIndex(i=>i.id===e.item)+1):"")+
    '<small>'+esc(e.detail)+'</small></div></article>').join("")+'</section>';
  render("#board-view",head+proposalView(b,stat)+evaluation+qualityPanel(b)+gpuPanel(b)+(enabled("visual_qa")?qaPanel(b):"")+'<div class="columns"><div>'+items+'</div><div>'+libraryView(b)+people+events+'</div></div>');
}
async function loadBoard() {
  if(!data || $("#studio").hidden) return;
  const request=++boardRequest;
  const list=data.studios;
  options(boardSelect,list.map(b=>[b.id,b.project+" · "+b.goal.slice(0,60)]),"Choose a board");
  boardSelect.hidden=!list.length;
  if(!list.length) return render("#board-view",'<section><h2>Coordinate your first parallel change</h2>'+
    '<p>Choose a project, set file and time limits, then assign editors and a separate reviewer. Add your own tasks or let a scout propose work.</p></section>');
  if(!boardSelect.value) boardSelect.value=list[0].id;
  try {
    const b=await api("studio/"+encodeURIComponent(boardSelect.value));
    if(request===boardRequest) { currentBoard=b; studioView(b); }
  } catch(error) {flash(error.message);}
}
boardSelect.onchange=loadBoard;

page("goals");
refresh();
setInterval(refresh,4000);
