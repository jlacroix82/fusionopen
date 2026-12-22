"use strict";
// Coordinator includes IDs and history. Project grants receive counts and fixed reasons only.
function researchPanel(r) {
  const e=v=>String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmt=t=>new Date(t*1000).toLocaleString("en-US",{month:"short",day:"numeric",
    hour:"numeric",minute:"2-digit",timeZone:"America/New_York"})+" ET";
  const stat=(k,v)=>'<div><small>'+k+'</small><strong>'+e(v)+'</strong></div>';
  const line=(k,v)=>'<div class="ip-row"><span>'+e(k)+'</span><b>'+e(v)+'</b></div>';
  const progress=(k,v,total)=>line(k,v+" / "+total)+(total?'<progress aria-label="'+k+'" max="'+
    e(total)+'" value="'+e(Math.min(total,v))+'"></progress>':"");
  const start='<div class="ip-panel"><section class="ip-top"><div class="ip-tag">Research · Observation only</div>'+
    '<h2>'+e(r.decision)+'</h2>';
  if(!r.window) return start+'<p>Open Research on the coordinator to check the fleet. This device has no observations yet.</p></section></div>';
  const l=r.limits;
  const header=start+'<p>'+(r.holds.length?r.holds.map(e).join("<br>"):"No experiments will be launched.")+'</p>'+
    '<div class="ip-stats">'+stat("Protected",r.protected??"Unknown")+stat("Verified spare",r.spare)+
    stat("Screened",r.screened)+stat("Costed",r.proposed)+'</div><small>Fleet observation · '+fmt(r.sampled)+'</small></section>';
  const guard='<section><h2>Safety checks</h2>'+line("Controller",r.controller)+
    line("Watchdog",r.watchdog?"Active":"Unconfirmed")+line("Production service",r.serving?"Active":"Unconfirmed")+
    line("Qualified nights",r.qualified+" / "+r.required)+
    '<p>Full nights require continuous monitoring with no holds. Live trials require separate operator approval.</p></section>';
  const budget='<section><h2>Simulated budget</h2>'+progress("Node hours",Number((r.node_minutes/60).toFixed(2)),l.node_minutes/60)+
    progress("Downloads (GiB)",r.download_gib,l.nightly_gib)+line("Finish by",fmt(r.window.cutoff))+
    line("Restore reserve",l.reserve+" min")+(r.expires?line("Reservation ends",fmt(r.expires)):"")+
    '<p>One four-node group at a time. No compute or downloads are allocated.</p></section>';
  const reports='<section><h2>Morning reports</h2>'+(r.reports.length?r.reports.map(b=>
    '<details><summary><span>'+e(b.night)+'</span><b>'+(b.qualified?"Qualified":b.complete?"Held":"Partial")+
    '</b><small>'+e(b.samples)+' checks</small></summary>'+line("Checks held",b.blocked)+
    line("Screened / proposed",b.screened+" / "+b.proposed)+line("Simulated reservations",b.reservations)+
    line("Node minutes / GiB",b.node_minutes+" / "+b.download_gib)+
    (b.holds.length?'<p>'+b.holds.map(e).join("<br>")+'</p>':"")+'</details>').join(""):
    '<p>The first report is due '+fmt(r.window.report_at)+'.</p>')+'</section>';
  const past='<section><h2>Lab outcomes</h2>'+Object.entries(r.outcomes).map(([k,n])=>line(k,n)).join("")+
    '<small>Controller history, separate from simulated reservations.</small></section>';
  const queue=r.backlog?'<section><h2>Fleet backlog</h2><p>Ranked by score. Only costed proposals enter the simulation.</p>'+
    r.backlog.map(x=>line(x.id,x.score+" · "+(x.source==="screening"?"Screened":x.minutes+" min · "+x.gib+" GiB"))).join("")+'</section>':"";
  const history=r.history?.length?'<section><h2>Reservation history</h2>'+
    r.history.map(x=>line(x.id,x.state+" · "+fmt(x.started))).join("")+'</section>':"";
  return header+'<div class="ip-grid">'+guard+budget+reports+past+'</div>'+history+queue+'</div>';
}
