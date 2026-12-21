"use strict";
const el = id=>document.getElementById(id);
const esc = v=>String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const num = v=>v==null?"—":v.toLocaleString();
const when = n=>new Date(1000*n).toLocaleString([], {month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
const tabs = [...document.querySelectorAll("nav button")];
let page="overview", sequence=0, current, selection;
function render(id,html) {
  const node=el(id);
  if (node.rendered!==html) {
    node.innerHTML=html;
    node.rendered=html;
  }
}
function view(target) {
  page=target;
  for (const tab of tabs) {
    const visible=tab.dataset.page===page;
    tab.setAttribute("aria-pressed",String(visible));
    el(tab.dataset.page).hidden=!visible;
  }
  for (const video of document.querySelectorAll("video")) if (!video.offsetWidth) video.pause();
}
tabs.forEach(tab=>tab.onclick=()=>view(tab.dataset.page));
async function request(path,body,key) {
  const headers={"x-fusionopen":"companion"};
  if (key) headers.authorization="Bearer "+key;
  if (body) headers["content-type"]="application/json";
  const res=await fetch(path,{method:body || key?"POST":"GET",headers,body:body?JSON.stringify(body):undefined,
    cache:"no-store",redirect:"error"});
  if (res.status===204) return;
  if (!res.ok) {
    const error=new Error((await res.json().catch(()=>({}))).error || "Connection unavailable.");
    error.status=res.status;throw error;
  }
  return res.json();
}
function lock(message="") {
  ++sequence;current=null;selection=null;page="overview";
  el("confirm").close();el("workspace").hidden=el("exit").hidden=true;
  for (const id of ["latest","gallery","boards","history","counts","attention","metrics","pending","inference"]) render(id,"");
  el("project").textContent=el("updated").textContent=el("reference").textContent=el("question").textContent="";
  el("login").hidden=false;el("login").reset();el("message").textContent=message;
}
const tiles=items=>items.map(([label,n])=>'<div><small>'+label+'</small><strong>'+num(n)+'</strong></div>').join("");
function badge(state) {
  const tone=["merged","answered","integrated","ready","complete"].includes(state)?"ok":
    ["blocked","held","failed","uncertain","paused"].includes(state)?"warn":"";
  return '<span class="state '+tone+'">'+esc(state)+'</span>';
}
function figure(m,preview) {
  const path="/media/"+encodeURIComponent(m.id);
  const player=m.mime==="video/mp4"?'<video aria-label="'+esc(m.title)+'" src="'+path+'#t=0.001" controls playsinline preload="'+
    (preview?"metadata":"none")+'"></video>':'<a href="'+path+'" target="_blank" rel="noopener"><img loading="lazy" src="'+path+'" alt="'+esc(m.title)+'"></a>';
  return '<figure>'+player+'<figcaption class="row"><div><strong>'+esc(m.title)+'</strong><small>'+
    (m.mime==="video/mp4"?"MP4":"PNG")+' · '+(m.size/1048576).toFixed(1)+' MB · '+when(m.created)+'</small></div>'+
    (preview?'<button class="quiet" data-go="captures">View all →</button>':'')+'</figcaption></figure>';
}
function usage(u) {
  const t=u.totals;
  const line=(label,value)=>'<div class="measure"><span>'+label+'</span><strong>'+value+'</strong></div>';
  return '<div class="tiles">'+tiles([["Calls",t.calls],["Successful",t.successes],["Tokens",t.total_tokens],["Reports",t.reports]])+'</div>'+
    u.routes.map(r=>'<section><h2>'+esc(r.model || "Unrecorded model")+'</h2><small>'+esc([r.worker,r.provider].filter(Boolean).join(" · "))+'</small>'+
      line("Successful calls",r.successes+" / "+r.calls)+line("Successful first calls",r.first_calls?r.first_call_successes+" / "+r.first_calls:"—")+
      line("Input / output tokens",num(r.input_tokens)+" / "+num(r.output_tokens))+line("Cached input",num(r.cached_tokens))+
      line("Calls reporting tokens",r.reports+" / "+r.calls)+line("Output tokens per second",num(r.output_per_second))+
      line("p95 call time",num(r.p95_ms)+" ms")+line("Verified results per hour",num(r.verified_per_hour))+
      line("Merged wins",num(r.merged))+line("Studio integrations reviewed",num(r.integrations_reviewed))+
      '</section>').join("");
}
function review(r) {
  let text=r.evidence;
  try {text=JSON.stringify(JSON.parse(text),null,2);} catch {}
  const action=(op,label)=>'<button class="'+(op==="accept"?"primary":"")+'" data-act="'+op+'" data-ref="'+esc(r.id)+'">'+label+'</button>';
  return '<section><div class="row"><strong>'+esc(r.capability)+'</strong><time>'+when(r.updated)+'</time></div>'+
    '<small>'+esc(r.id)+(r.revision?" · "+esc(r.revision.slice(0,10)):"")+'</small><h3>Request</h3><p>'+esc(r.need)+
    '</p><h3>Acceptance criteria</h3><p>'+esc(r.criteria)+'</p><h3>Worker evidence</h3><pre>'+esc(text)+'</pre>'+
    '<div class="row">'+action("decline","Decline")+action("accept","Accept result")+'</div></section>';
}
function paint(d) {
  if (current && (d.project!==current.project || String(d.scopes)!==String(current.scopes))) lock();
  current=d;
  el("project").textContent=d.project;
  el("updated").className="";
  el("updated").textContent="Updated "+when(d.as_of);
  el("login").hidden=true;
  el("workspace").hidden=el("exit").hidden=false;
  const allowed={overview:true,captures:!!d.media,reviews:!!d.pending,models:!!d.usage,inference:!!d.usage?.inference};
  for (const tab of tabs) tab.hidden=!allowed[tab.dataset.page];
  view(allowed[page]?page:"overview");
  const j=d.jobs;
  render("counts",tiles([["Running",j.running||0],["Queued",j.queued||0],["Uncertain",j.uncertain||0],["Reviews",d.reviews]]));
  if (d.media) {
    render("latest",d.media.length?figure(d.media[0],true):"");
    render("gallery",d.media.map(m=>figure(m,false)).join("")||"<p>No captures have been shared yet.</p>");
  }
  render("boards",'<h2>Studio progress</h2>'+(d.boards.map(b=>'<article><div class="row"><strong>'+esc(b.id)+'</strong>'+
    badge(b.state)+'</div><progress aria-label="Integrated items" value="'+b.integrated+'" max="'+Math.max(b.items,1)+'"></progress><small>'+
    b.integrated+' of '+b.items+' integrated · '+b.held+' held · '+esc(b.head.slice(0,8))+'</small></article>').join("")||
    "<p>No Studio boards in this project.</p>"));
  render("attention",'<h2>Result reviews</h2><p>'+(d.reviews?d.reviews+' awaiting a decision.':"You're up to date.")+'</p>'+
    (d.reviews && d.pending?'<button class="primary" data-go="reviews">Review results →</button>':""));
  render("history",'<h2>Recent runs</h2>'+(d.recent.map(r=>'<article><div><strong>'+esc(r.pattern)+'</strong><small>'+
    when(r.finished)+' · '+esc(r.id.slice(-6))+'</small></div>'+badge(r.status)+'</article>').join("")||'<p>No completed runs yet.</p>'));
  if (d.usage) render("metrics",usage(d.usage));
  const forecast=d.usage?.inference;
  render("inference",forecast?inferencePanel(forecast,d.usage):"");
  if (d.pending) render("pending",d.pending.map(review).join("")||"<p>All results reviewed.</p>");
}
async function reload(silent=false) {
  const id=++sequence;
  try {
    const d=await request("/report/"+el("period").value);
    if (id!==sequence) return;
    el("message").textContent="";
    paint(d);
  } catch(error) {
    if (id!==sequence) return;
    if (error.status===401) return lock(silent?"":error.message);
    if (!current) lock();
    el("updated").className="stale";
    el("message").textContent="Could not refresh. Check your connection and retry.";
  }
}
el("login").onsubmit=async e=>{
  e.preventDefault();
  const key=e.target.elements.secret.value.trim();
  e.target.reset();
  try {await request("/login",null,key);await reload();}
  catch {lock("Check the browser key and its expiry, then try again.");}
};
el("exit").onclick=async()=>{
  lock();
  try {await request("/logout",{});}
  catch {el("message").textContent="Sign-out could not be confirmed. Revoke this key on the coordinator.";}
};
el("workspace").onclick=e=>{
  const b=e.target.closest("button");
  if (b?.dataset.go) view(b.dataset.go);
  if (!b?.dataset.act) return;
  const r=current.pending.find(item=>item.id===b.dataset.ref);
  if (!r) return;
  selection={request:r.id,version:r.version,action:b.dataset.act};
  el("question").textContent=b.dataset.act==="accept"?"Accept this result?":"Decline this result?";
  el("reference").textContent=current.project+" · "+r.id+" · This will close the handoff.";
  el("confirm").showModal();
};
el("cancel").onclick=()=>el("confirm").close();
el("commit").onclick=async()=>{
  const choice=selection;
  if (!choice) return;
  selection=null;
  el("commit").disabled=true;
  let notice="";
  try {await request("/decision",choice);notice=choice.action==="accept"?"Result accepted.":"Result declined.";}
  catch(error) {notice=error.status===409?error.message:"Could not confirm the decision. Check the latest result before retrying.";}
  finally {el("confirm").close();el("commit").disabled=false;}
  await reload();
  if (current) el("message").textContent=notice;
};
el("refresh").onclick=el("period").onchange=()=>reload();
document.addEventListener("visibilitychange",()=>{if (!document.hidden && current) reload();});
setInterval(()=>{if (current && !document.hidden && !el("confirm").open) reload();},30000);
reload(true);
