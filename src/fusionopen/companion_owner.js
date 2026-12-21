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
  $("#cp-status").textContent=project?"Loading…":"Choose a registered project first.";
  if (!project) return;
  try {
    const result=await cpCall(cpTab,cpTab==="models"?{hours:Number($("#cp-period").value)}:{});
    if (seq!==cpPending || project!==cpSelector.value) return;
    ({access:cpAccess,models:cpModels,inference:cpInference,specialists:cpSpecialists})[cpTab](result);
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
  $("#cp-review").hidden=mcp;
  $("#cp-review input").checked=false;
  $("#cp-media-label").textContent=mcp?"List shared capture titles":"View shared captures";
}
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
