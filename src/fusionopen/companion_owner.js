"use strict";
// This script is loaded only by the local owner dashboard.
let cpTab = "access", cpPending = 0, cpProfiles = [], cpRequest;
const cpSelector = $("#cp-project");
const cpDate = value => new Date(value*1000).toLocaleString();
const cpNum = n => n == null ? "—" : n.toLocaleString();
const cpCall = (path,body={}) => api("companion/"+path,{project:cpSelector.value,...body});

function cpWorkers() {
  const form = $("#cp-add").elements, p = data?.projects.find(v=>v.name===cpSelector.value);
  const choices = data?.workers.filter(w=>p?.workers.includes(w.name) &&
    (form.kind.value==="ask" ? w.director : w.type==="cli" && p.isolation==="worktree")) || [];
  options(form.worker,choices.map(w=>[w.name,[w.name,w.detail,w.pool].filter(Boolean).join(" · ")]),"Choose worker");
}

function syncCompanion() {
  if (!data) return;
  const old=cpSelector.value;
  options(cpSelector,data.projects.map(p=>[p.name,p.name]),"Choose project");
  if (!cpSelector.value && data.projects.length===1) cpSelector.value=data.projects[0].name;
  cpWorkers();
  return old!==cpSelector.value;
}

function cpAccess(info) {
  const now=Date.now()/1000, buttons=(verb,id,title)=>'<button class="small" data-'+verb+'="'+esc(id)+'">'+title+'</button>';
  $("#cp-keys").innerHTML=info.keys.map(g=>{
    const state=g.revoked?"Revoked":g.expires<=now?"Expired":"Active";
    return '<article><div class="between"><strong>'+esc(g.label)+'</strong>'+
      badge(state,state==="Active"?"ok":"")+'</div><p>'+esc(g.client==="mcp"?"MCP":"Browser")+
      ' · Progress'+g.scopes.map(x=>" · "+esc(x)).join("")+'</p><small>'+esc(cpDate(g.expires))+
      ' expiry · '+esc(g.id.slice(-8))+'</small>'+(state==="Active"?'<div class="actions">'+buttons("revoke",g.id,"Revoke")+'</div>':'')+'</article>';
  }).join("") || '<p>No keys issued yet.</p>';
  options($("#cp-issue").elements.board,info.rounds.map(b=>[b.board,b.board+" · "+b.worker+" · "+b.state]),"Select a prepared board");
  options($("#cp-issue").elements.profile,info.advisors.map(s=>[s.id,s.name+" · "+s.worker]),"Select a local API specialist");
  cpTargets();
  const shared=new Set(info.media.map(m=>m.artifact));
  const files=data.artifacts.filter(a=>a.project===cpSelector.value && a.kind==="evidence" && !shared.has(a.id));
  options($("#cp-publish").elements.artifact,files.map(a=>[a.id,a.name+" · "+a.id.slice(-6)]),"Choose a capture");
  $("#cp-library").innerHTML=info.media.map(m=>'<article><div class="between"><strong>'+esc(m.title)+'</strong>'+
    buttons("withdraw",m.id,"Withdraw")+'</div><small>'+esc(m.mime)+' · '+esc(cpDate(m.created))+'</small></article>').join("");
  $("#cp-log").innerHTML=table(info.events,[["When",r=>esc(cpDate(r.created))],["Device or capture",r=>esc(
    info.keys.find(g=>g.id===r.subject)?.label || r.subject.slice(-8))],["Action",r=>esc(r.action)],["Result",r=>esc(r.target || "—")]]);
}

function cpModels(info) {
  const t=info.totals;
  const cards=[["Calls",cpNum(t.calls)],["Reported tokens",cpNum(t.total_tokens)],["Token reports",t.reports+" / "+t.calls],
    ["Verified / hour",cpNum(t.verified_per_hour)],["Merged winners",cpNum(t.merged)],["Integrations reviewed",cpNum(t.integrations_reviewed)]];
  const model=r=>'<strong>'+esc(r.model||"Unrecorded model")+'</strong><small>'+esc([r.worker,r.provider].filter(Boolean).join(" · "))+'</small>';
  $("#cp-metrics").innerHTML='<div class="cp-totals">'+cards.map(([label,v])=>'<div><strong>'+v+
    '</strong><small>'+label+'</small></div>').join("")+'</div>'+
    table(info.routes,[["Route",model],["Success",r=>r.successes+"/"+r.calls+'<progress value="'+r.successes+'" max="'+r.calls+'"></progress>'],
      ["First call",r=>r.first_calls?r.first_call_successes+"/"+r.first_calls:"—"],["Limited",r=>cpNum(r.limited)],
      ["p95 ms",r=>cpNum(r.p95_ms)],["Out tok/s",r=>cpNum(r.output_per_second)],["Tokens",r=>cpNum(r.total_tokens)],
      ["Cache",r=>r.cache_percent==null?"—":r.cache_percent+"%"]],"No worker calls during this period.")+
    '<details><summary>Token coverage and outcomes</summary>'+table(info.routes,[["Route",model],
      ["Reports",r=>r.reports+"/"+r.calls],["Input",r=>cpNum(r.input_tokens)],["Cached",r=>cpNum(r.cached_tokens)],
      ["Output",r=>cpNum(r.output_tokens)],["Verified",r=>cpNum(r.verified)],["Merged",r=>cpNum(r.merged)],["Reviewed integrations",r=>cpNum(r.integrations_reviewed)],
      ["Tokens / merge",r=>cpNum(r.tokens_per_merge)]])+'</details>';
}

function cpSpecialists(rows) {
  cpProfiles=rows;
  $("#cp-roster").innerHTML=rows.map(s=>'<article><div class="between"><strong>'+esc(s.name)+'</strong>'+
    badge(s.kind==="code"?"Edit":"Advice")+'</div><small>'+esc(s.worker)+(s.available?"":" · Unavailable or changed")+
    '</small><p>'+esc(s.instructions)+'</p><div class="actions"><button data-assign="'+esc(s.id)+'" '+
    (s.available?"":"disabled")+'>New task</button><button data-remove="'+esc(s.id)+'">Remove</button></div></article>').join("")||
    '<p>Save a profile to reuse instructions without an automatic model switch.</p>';
}

function cpInference(info) {
  const controls=$("#forecast-form").elements;
  for (const [key,value] of Object.entries({...info.workload,policy:info.policy})) controls.namedItem(key).value=value;
  $("#forecast-result").innerHTML=inferencePanel(info);
}
$("#forecast-form").onsubmit=async e=>{
  e.preventDefault();
  const seq=++cpPending, project=cpSelector.value;
  const params=Object.fromEntries(new FormData(e.target));
  for (const key of ["requests","input_tokens","output_tokens","deadline","prefix_tokens"]) params[key]=Number(params[key]);
  $("#forecast-result").textContent="Calculating…";
  try {
    const result=await cpCall("inference",params);
    if (seq===cpPending && project===cpSelector.value) cpInference(result);
  } catch(error) { if (seq===cpPending) $("#forecast-result").textContent=error.message; }
};

async function loadCompanion() {
  if (!data) return;
  syncCompanion();
  const seq=++cpPending, project=cpSelector.value;
  all("[data-cp]").forEach(button=>{
    button.setAttribute("aria-pressed",String(button.dataset.cp===cpTab));
    $("#cp-"+button.dataset.cp).hidden=true;
  });
  const ready=project||cpTab==="research";
  $("#cp-status").textContent=ready?"Loading…":"Choose a registered project first.";
  if (!ready) return;
  try {
    const result=await cpCall(cpTab,cpTab==="models"?{hours:Number($("#cp-period").value)}:{});
    if (seq!==cpPending || project!==cpSelector.value) return;
    ({access:cpAccess,models:cpModels,inference:cpInference,
      research:report=>{$("#cp-research").innerHTML=researchPanel(report);},activity:cpActivity,specialists:cpSpecialists})[cpTab](result);
    $("#cp-"+cpTab).hidden=false;
    $("#cp-status").textContent="";
  } catch(error) { $("#cp-status").textContent=error.message; }
}
all("[data-cp]").forEach(button=>button.onclick=()=>{cpTab=button.dataset.cp;loadCompanion();});
cpSelector.onchange=()=>{
  for (const id of ["#cp-issue","#cp-add","#cp-publish"]) $(id).reset();
  cpType();loadCompanion();
};
$("#cp-add").elements.kind.onchange=cpWorkers;
$("#cp-reload").onclick=$("#cp-period").onchange=loadCompanion;

function cpType() {
  const mcp=$("#cp-issue").elements.client.value==="mcp";
  $("#cp-extra").hidden=mcp;
  $("#cp-extra").disabled=mcp;
  for(const b of all("#cp-extra input")) b.checked=false;
  cpTargets();
  $("#cp-review").hidden=mcp;
  $("#cp-review input").checked=false;
  $("#cp-media-label").textContent=mcp?"List shared capture titles":"View shared captures";
}
function cpTargets(){
  for(const [scope,name] of [["chat","profile"],["control","board"]]){
    const on=$("#cp-extra input[value="+scope+"]").checked, field=$("#cp-issue").elements[name];
    field.disabled=!on;field.required=on;field.parentElement.hidden=!on;
  }
}
$("#cp-extra").onchange=cpTargets;
$("#cp-issue").elements.client.onchange=cpType;

for (const op of ["issue","publish","add"]) {
  $("#cp-"+op).onsubmit=async e=>{
    e.preventDefault();
    const form=e.target, fd=new FormData(form), body=Object.fromEntries(fd), project=cpSelector.value;
    if (op==="issue") {body.hours=Number(body.hours);body.scopes=fd.getAll("scopes");}
    const submit=form.querySelector("button");
    submit.disabled=true;
    try {
      const result=await cpCall(op,body);
      form.reset();
      if (op==="issue") cpType();
      if (op==="issue") {
        $("#cp-instructions").textContent=project+" · "+body.label+" · "+(body.client==="browser"?
          "Enter this key on the Companion sign-in page.":"In Cherry Studio, use the /mcp endpoint with the Authorization header and the value Bearer followed by a space and this key.");
        $("#cp-value").value=result.key;
        $("#cp-secret").showModal();
      }
      loadCompanion();
    } catch(error) {flash(error.message);}
    finally {submit.disabled=false;}
  };
}
$("#cp-secret").onclose=()=>{
  $("#cp-value").value="";$("#cp-value").type="password";$("#cp-copy").textContent="Copy key";$("#cp-reveal").textContent="Reveal";
};
$("#cp-copy").onclick=async()=>{
  try {await navigator.clipboard.writeText($("#cp-value").value);$("#cp-copy").textContent="Copied";}
  catch {$("#cp-copy").textContent="Reveal and copy manually";}
};
$("#cp-reveal").onclick=()=>{
  const input=$("#cp-value");input.type=input.type==="password"?"text":"password";
  $("#cp-reveal").textContent=input.type==="password"?"Reveal":"Hide";
};
$("#companion").addEventListener("click",async e=>{
  const a=e.target.dataset;
  if (a.assign) {
    const s=cpProfiles.find(row=>row.id===a.assign);
    cpRequest={profile:s.id,project:cpSelector.value,key:newKey()};
    $("#cp-queue").reset();$("#cp-failure").textContent="";
    $("#cp-heading").textContent=s.name;
    $("#cp-route").textContent=[s.project,s.worker,s.kind==="code"?"Edit in a worktree":"Advice"].join(" · ");
    $("#cp-ask").showModal();
    return;
  }
  for (const [op,id,message] of [["revoke","grant","End this client’s access?"],["withdraw","media","Stop sharing this capture?"],["remove","profile","Remove this profile? Existing jobs are unchanged."]]) {
    if (a[op] && confirm(message)) {
      try {await cpCall(op,{[id]:a[op]});loadCompanion();} catch(error) {flash(error.message);}
    }
  }
});
$("#cp-queue").onsubmit=async e=>{
  e.preventDefault();
  const form=e.target, submit=form.querySelector("button");
  submit.disabled=true;
  try {
    const result=await cpCall("queue",{...cpRequest,...Object.fromEntries(new FormData(form))});
    $("#cp-ask").close();flash("Queued "+result.id);refresh();
  } catch(error) {$("#cp-failure").textContent=error.message;}
  finally {submit.disabled=false;}
};

function cpActivity(info) {
  const root=$("#cp-activity"), empty=text=>'<p class="desk-empty">'+text+'</p>';
  const fields=(name,label,max=400)=>'<label>'+label+'<input name="'+name+'" maxlength="'+max+'" required></label>';
  const gates=info.pending.map(q=>'<article><small>'+esc(q.board)+' · '+esc(q.item)+'</small><h3>'+esc(q.question)+'</h3><div class="line">'+
    q.options.map((a,i)=>'<button data-resolve="'+esc(q.id)+'" data-index="'+i+'">'+esc(a)+'</button>').join("")+'</div></article>').join("");
  const questions=info.backlog.length?'<details><summary>Ask for a decision</summary><form data-desk="ask">'+
    '<label>Hold this edit<select required name="target">'+info.backlog.map((s,i)=>'<option value="'+i+'">'+esc(s.board+" · "+s.task)+'</option>').join("")+
    '</select></label>'+fields("question","Question")+'<label>Choices, one per line<textarea name="choices" required rows="3" placeholder="Warm light&#10;Cool light"></textarea></label>'+
    '<button class="primary">Hold item for decision</button></form></details>':"";
  const specialist=s=>'<article><div class="between"><strong>'+esc(s.name)+'</strong><small>'+esc(s.worker)+' · '+
    (s.paused?"Sleeping":s.busy?"In progress":"Idle")+'</small></div><small>'+esc(s.kind==="code"?"Edit · project merge settings apply":"Advice")+' · Session '+s.epoch+'</small>'+
    s.turns.map(t=>'<details><summary>'+esc(t.prompt.slice(0,100))+' · '+esc(t.status||t.state)+'</summary><p>'+esc(t.prompt)+'</p><pre>'+esc(t.reply||t.job)+'</pre></details>').join("")+
    (s.busy?"":'<div class="line"><button data-profile="'+esc(s.id)+'" data-session="'+(s.paused?"wake":"sleep")+'">'+(s.paused?"Wake":"Sleep")+'</button>'+
    '<button data-profile="'+esc(s.id)+'" data-session="reset">New session</button></div>'+
    (s.paused?"":'<form data-desk="talk" data-profile="'+esc(s.id)+'"><textarea aria-label="Task for '+esc(s.name)+'" name="prompt" rows="2" maxlength="4000" required placeholder="Continue with this specialist"></textarea>'+
    '<button class="primary">Queue '+(s.kind==="code"?"edit":"question")+'</button></form>'))+'</article>';
  const messages=info.messages.map(m=>{
    const a=m.anchor, ref=a?'<small>'+esc(a.title)+' · '+(a.ms/1000).toFixed(3)+' s · '+esc(a.box?("Marked area · "+a.box.map(v=>(v/100).toFixed(1)+"%").join(", ")):"full frame")+
      ' · '+esc(a.builds.map(b=>b.revision.slice(0,10)).join(", ")||"revision unknown")+' · SHA-256 '+esc(a.digest.slice(0,12))+'</small><button data-cue="'+esc(m.id)+'">View marked frame</button>':"";
    return '<article><small>'+cpDate(m.created)+'</small>'+ref+'<p>'+esc(m.message)+'</p>'+
      (m.answered?'<small>Reply · '+esc(m.reply)+'</small>':'<form data-desk="reply" data-note="'+esc(m.id)+'">'+
       '<label>Response<textarea name="message" required maxlength="1200" rows="2"></textarea></label><label>Also send the reply to a waiting edit<select name="item">'+
       '<option value="">Reply only</option>'+info.backlog.map(t=>'<option value="'+esc(t.item)+'">'+esc(t.board+" · "+t.task)+'</option>').join("")+
       '</select></label><button class="primary">Send reply</button></form>')+'</article>';
  }).join("");
  root.innerHTML='<div class="columns"><div><section><h2>Needs your decision · '+info.pending.length+'</h2>'+
    (gates||empty("No open decisions."))+questions+'</section><section><h2>Phone directions</h2>'+
    (messages||empty("No directions yet."))+'</section><section><h2>Studio activity</h2>'+
    (info.events.map(e=>'<article><small>'+cpDate(e.at)+' · '+esc(e.studio)+'</small><strong>'+esc(e.kind)+'</strong><p>'+esc(e.detail)+'</p></article>').join("")||empty("No board events."))+
    '</section></div><aside><section><h2>Specialist conversations</h2><p>Four completed turns carry forward. No slot stays reserved between turns.</p>'+
    (info.sessions.map(specialist).join("")||empty("Add a profile under Specialists to begin."))+'</section><section><h2>Recent assignments</h2>'+
    (info.jobs.map(j=>'<article><small>'+cpDate(j.created)+' · '+esc(j.status||j.state)+(j.verified?" · verified":"")+'</small><p>'+esc(j.task)+'</p></article>').join("")||empty("No assignments."))+
    '</section></aside></div>';
  async function save(op,params,btn) {
    if(info.project!==cpSelector.value) return;
    btn.disabled=true;
    try {await cpCall(op,params); await loadCompanion();}
    catch(e){$("#cp-status").textContent=e.message;btn.disabled=false;}
  }
  root.onclick=e=>{
    const d=e.target.dataset;
    if (d.cue) {
      const btn=e.target;
      btn.disabled=true;
      fetch("/api/companion/mark",{method:"POST",headers:{"content-type":"application/json","x-fusionopen-token":TOKEN},
        body:JSON.stringify({project:info.project,note:d.cue})}).then(async r=>{
        if(!r.ok)throw Error("Capture unavailable. Verify publication, the cue and FFmpeg.");
        const url=URL.createObjectURL(await r.blob()),image=new Image();
        image.alt="Frame with feedback region";image.onload=image.onerror=()=>URL.revokeObjectURL(url);
        image.src=url;btn.replaceWith(image);
      }).catch(e=>{btn.disabled=false;$("#cp-status").textContent=e.message;});
    }
    if (d.resolve) {
      const q=info.pending.find(x=>x.id===d.resolve), answer=q.options[d.index];
      if(confirm("Record “"+answer+"”? An active board can continue.")) save("answer",{decision:q.id,answer},e.target);
    }
    if (d.session && (d.session!=="reset"||confirm("Start a new session? Earlier jobs remain in history.")))
      save("session",{profile:d.profile,action:d.session},e.target);
  };
  root.onsubmit=e=>{
    e.preventDefault();
    const f=e.target, d=f.dataset, values=Object.fromEntries(new FormData(f));
    if(d.desk==="ask"){
      const {board,item}=info.backlog[values.target];
      save("ask",{board,item,question:values.question,options:values.choices.trim().split("\n")},e.submitter);
    } else if(d.desk==="reply"){
      save("reply",{note:d.note,message:values.message,item:values.item},e.submitter);
    } else if(d.desk==="talk"){
      if(!confirm("Queue a new assignment with this specialist?"))return;
      d.nonce ||= crypto.randomUUID();
      save("talk",{profile:d.profile,nonce:d.nonce,prompt:values.prompt},e.submitter);
    }
  };
}
