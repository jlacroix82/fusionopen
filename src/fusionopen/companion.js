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
  resetStudio();el("confirm").close();el("workspace").hidden=el("exit").hidden=true;
  for (const id of ["latest","gallery","boards","history","counts","attention","metrics","pending","inference","research"]) render(id,"");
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
    (current?.studio?.messages?'<button data-mark="'+esc(m.id)+'">Mark frame</button>':'')+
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
  const allowed={overview:true,studio:!!d.studio,captures:!!d.media,reviews:!!d.pending,models:!!d.usage,inference:!!d.usage?.inference,research:!!d.usage?.research};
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
  if (d.studio) paintStudio(d.studio);
  if (d.usage) render("metrics",usage(d.usage));
  if(d.usage?.research)drawResearch(el("research"),d.usage.research);else render("research","");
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

// Browser actions are authorized separately from the legacy report and review grants.
let mark=null, listener=null, alertKeys=null, alertsEnabled=false;
const canvas=el("mark-canvas"), drawing=canvas.getContext("2d");
const frame=document.createElement("canvas");
function resetStudio(){
  listener?.abort();listener=null;alertKeys=null;alertsEnabled=false;
  el("mark-dialog").close();
  for (const id of ["direction-form","chat-form","mark-form"]) {
    el(id).reset();delete el(id).dataset.nonce;
  }
  for(const id of ["choices","directions","round","chat-history"]) render(id,"");
  for(const id of ["chat-title","mark-ref","mark-error"]) el(id).textContent="";
  el("studio-tab").textContent="Studio";el("alerts").textContent="Enable alerts";
  mark=null;frame.width=canvas.width=1;
}
function paintStudio(s){
  const questions=s.questions||[], msgs=s.messages||[], chat=s.chat, round=s.round;
  const notify=questions.map(q=>q.id).concat(msgs.filter(m=>m.answered).map(m=>m.id),
    (chat?.turns||[]).filter(t=>t.reply).map(t=>t.job));
  if(alertsEnabled && alertKeys && notify.some(id=>!alertKeys.has(id))){
    try {new Notification("FusionOpen",{body:"New reply or decision in Studio."});} catch {}
  }
  alertKeys=new Set(notify);
  el("alerts").hidden=!("Notification" in window);
  el("studio-tab").textContent="Studio"+(questions.length?" · "+questions.length:"");
  el("direction-card").hidden=!s.messages;
  el("thread-card").hidden=!("chat" in s);
  el("chat-title").textContent=chat?chat.name:"Specialist unavailable";
  el("chat-form").hidden=!chat||chat.busy;
  render("chat-history",chat?'<small>Local advice · '+(chat.busy?"Waiting for response":"Ready")+'</small>'+
    chat.turns.map(t=>'<div class="exchange"><strong>'+esc(t.prompt)+'</strong><p>'+esc(t.reply||t.status||t.state)+'</p></div>').join(""):"");
  render("choices",questions.map(q=>'<section class="choice"><small>DECISION · '+esc(q.board)+'</small><h2>'+esc(q.question)+
    '</h2><p>An active board may continue after you choose.</p><div class="choices">'+q.options.map((o,i)=>
    '<button data-choice="'+esc(q.id)+'" data-number="'+i+'">'+esc(o)+'</button>').join("")+'</div></section>').join(""));
  render("round",round?'<section><div class="row"><h2>Proposal round</h2>'+badge(round.state)+'</div><p>'+esc(round.board)+' · '+
    esc(round.revision.slice(0,8))+'</p><p>'+num(round.count)+' briefs · '+esc(round.worker)+' · '+(round.deadline?"Ends "+when(round.deadline):round.minutes+" min")+
    (round.adaptive?" · Adaptive with "+esc(round.adaptive.tester)+" · up to "+round.adaptive.parallel+" calls at once · "+num(round.adaptive.max_tokens)+" token threshold":"")+
    '</p><p>Read-only proposals use local inference. Running calls finish when paused.</p><button class="round-action" data-round="'+esc(round.version)+'">'+
    (round.state==="running"?"Pause proposals":round.state==="paused"?"Resume proposals":"Start proposals")+'</button></section>':
    "round" in s?"<section>Round unavailable or changed. Ask the owner to check the plan.</section>":"");
  render("directions",!s.messages?"":'<section><h2>Directions · '+msgs.length+'</h2>'+
    (msgs.map(m=>'<div class="exchange"><small>'+when(m.created)+' · '+(m.answered?"Replied":"Pending")+'</small>'+
      (m.anchor?'<p class="cue">'+esc(m.anchor.title)+' · '+(m.anchor.ms/1000).toFixed(3)+' s · '+(m.anchor.box?"Region":"Whole frame")+'</p>':"")+
      '<strong>'+esc(m.message)+'</strong>'+(m.reply?'<p>'+esc(m.reply)+'</p>':"")+'</div>').join("")||
      "<p>Mark a frame in Captures or send a project note. Replies appear here.</p>")+'</section>');
  if(mark && !current.media?.some(m=>m.id===mark.media)) el("mark-dialog").close();
}
el("alerts").onclick=async()=>{
  try {
    alertsEnabled=(await Notification.requestPermission())==="granted";
    el("alerts").textContent=alertsEnabled?"Alerts while page is open":"Alerts unavailable";
  } catch {el("alerts").textContent="Alerts unavailable";}
};
async function submitStudio(button,payload,success,done){
  const before=current;
  button.disabled=true;
  try{
    await request("/studio",payload);
    if (!current || current.project!==before.project) return;
    done?.();
    await reload();
    if(current) el("message").textContent=success;
  } catch(error){
    if(error.status===401) return lock("Sign in again to continue.");
    const text="Could not confirm. Refresh and check the current state before retrying.";
    el(el("mark-dialog").open?"mark-error":"message").textContent=text;
  } finally {button.disabled=false;}
}
el("studio").onclick=e=>{
  const b=e.target.closest("button");
  if(!b || !current?.studio) return;
  const d=b.dataset, s=current.studio;
  if(d.choice){
    const q=s.questions.find(q=>q.id===d.choice), answer=q.options[d.number];
    if(confirm("Confirm “"+answer+"”? This choice is final.")) submitStudio(b,
      {op:"answer",decision:q.id,answer},"Decision recorded.");
  }
  if(d.round){
    const action=s.round.state==="running"?"pause":"launch";
    if(confirm(action==="pause"?"Pause new proposals?":"Run this round using local compute?"))
      submitStudio(b,{op:"round",action,version:d.round},"Round updated.");
  }
};
for(const key of ["direction","mark","chat"]){
  const form=el(key+"-form");
  form.onsubmit=e=>{
    e.preventDefault();
    const text=el(key+"-text").value.trim();
    if(!text || (key==="mark"&&!mark))return;
    if(key==="chat"&&!confirm("Queue a request using local inference?"))return;
    const nonce=form.dataset.nonce ||= crypto.randomUUID();
    const data=key==="chat"?{op:"ask",prompt:text,nonce}:{op:"note",message:text,nonce,
      anchor:key==="mark"?{media:mark.media,ms:mark.ms,box:mark.box}:null};
    submitStudio(e.submitter||form.querySelector("button.primary"),data,key==="chat"?"Question queued.":"Sent to the project inbox.",()=>{
      delete form.dataset.nonce;form.reset();
      if(key==="mark"){el("mark-dialog").close();view("studio");}
    });
  };
}
function drawMark(){
  drawing.drawImage(frame,0,0);
  const box=mark?.box;
  el("region").textContent=box?"Region marked":"Whole frame · drag to select";
  if(!box)return;
  const [x,y,x2,y2]=box.map((n,i)=>n/10000*(i%2?canvas.height:canvas.width));
  drawing.lineWidth=Math.max(2,canvas.width/240);drawing.strokeStyle="#72ffbd";
  drawing.fillStyle="#72ffbd28";drawing.fillRect(x,y,x2-x,y2-y);drawing.strokeRect(x,y,x2-x,y2-y);
}
el("workspace").addEventListener("click",e=>{
  const b=e.target.closest("button[data-mark]");
  if(!b)return;
  const media=b.closest("figure").querySelector("video,img"), video=media.tagName==="VIDEO";
  if(video)media.pause();
  const w=video?media.videoWidth:media.naturalWidth, h=video?media.videoHeight:media.naturalHeight;
  if(!w||!h||(video&&(media.readyState<2||media.seeking)))return el("message").textContent="Load the image or pause the video after playback starts.";
  const scale=Math.min(1,1280/w,1280/h);
  frame.width=canvas.width=Math.max(1,Math.round(w*scale));frame.height=canvas.height=Math.max(1,Math.round(h*scale));
  frame.getContext("2d").drawImage(media,0,0,frame.width,frame.height);
  mark={media:b.dataset.mark,ms:video?Math.round(media.currentTime*1000):0,box:null};
  el("mark-ref").textContent=current.media.find(m=>m.id===mark.media).title+" · "+(mark.ms/1000).toFixed(3)+" s";
  el("mark-error").textContent="";drawMark();el("mark-dialog").showModal();
});
function point(e){
  const b=canvas.getBoundingClientRect(), coord=n=>Math.max(0,Math.min(10000,Math.round(n*10000)));
  return [coord((e.clientX-b.left)/b.width),coord((e.clientY-b.top)/b.height)];
}
canvas.onpointerdown=e=>{if(mark && e.isPrimary){canvas.setPointerCapture(e.pointerId);mark.start=point(e);}};
canvas.onpointermove=e=>{
  if(!mark?.start||!canvas.hasPointerCapture(e.pointerId))return;
  const [x,y]=mark.start,[u,v]=point(e);
  mark.box=x===u||y===v?null:[Math.min(x,u),Math.min(y,v),Math.max(x,u),Math.max(y,v)];drawMark();
};
canvas.onlostpointercapture=()=>{if(mark)mark.start=null;};
el("mark-clear").onclick=()=>{mark.box=null;drawMark();};
el("mark-close").onclick=()=>el("mark-dialog").close();
el("mark-dialog").onclose=()=>{
  mark=null;frame.width=canvas.width=1;el("mark-form").reset();delete el("mark-form").dataset.nonce;
  listener?.abort();
};
// On-device dictation only. Never fall through to a browser's remote recognizer.
for(const button of document.querySelectorAll(".dictate")){
  const Speech=window.SpeechRecognition||window.webkitSpeechRecognition;
  const field=el(button.dataset.input);
  if(!Speech || !("processLocally" in Speech.prototype)) button.textContent="Use keyboard dictation";
  button.onclick=()=>{
    const fallback=()=>{field.focus();button.textContent="Use keyboard dictation";};
    if(!Speech || !("processLocally" in Speech.prototype)) return fallback();
    if(listener){listener.abort();return;}
    try{
      const rec=new Speech();rec.processLocally=true;
      if(!rec.processLocally)return fallback();
      rec.lang=navigator.language;listener=rec;
      rec.onresult=e=>{if(listener===rec && current)field.value=(field.value+" "+e.results[0][0].transcript).trim().slice(0,field.maxLength);};
      rec.onerror=fallback;
      rec.onend=()=>{if(listener===rec)listener=null;if(button.textContent==="Listening…")button.textContent="Dictate";};
      rec.start();button.textContent="Listening…";
    }catch{listener=null;fallback();}
  };
}
reload(true);
