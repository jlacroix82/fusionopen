"use strict";
// Both dashboards use the same renderer. The server limits Companion to shared aggregates.
function drawResearch(node,r) {
  const e=v=>String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const num=(v,d=2)=>v==null?"—":Number(v).toLocaleString("en-US",{maximumFractionDigits:d});
  const pct=v=>v==null?"—":(v>0?"+":"")+num(v,3)+"%";
  const seconds=ms=>ms==null?"—":num(ms/1000)+" s";
  const fmt=(t,opts)=>new Date(t*1000).toLocaleString("en-US",{timeZone:"America/New_York",
    ...(opts||{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"})});
  const stat=(k,v)=>'<div><small>'+e(k)+'</small><strong>'+e(v)+'</strong></div>';
  const line=(k,v)=>'<div class="rs-line"><span>'+e(k)+'</span><b>'+e(v)+'</b></div>';
  const box=(title,content)=>'<section><h3>'+e(title)+'</h3>'+content+'</section>';
  const tag=t=>'<span class="rs-tag">'+e(t)+'</span>';
  const details=(title,content,id)=>'<details data-detail="'+id+'"><summary>'+e(title)+'</summary>'+content+'</details>';
  const progress=(k,v,total)=>line(k,num(v)+" / "+num(total))+(total?'<progress aria-label="'+k+'" max="'+
    e(total)+'" value="'+e(Math.min(total,v))+'"></progress>':"");
  const hourStrip=hours=>'<div class="rs-hours">'+hours.map(h=>{
    const title=fmt(h.start,{hour:"numeric",timeZoneName:"short"})+" · "+h.samples+" checks · "+h.blocked+" held";
    return '<span role="img" title="'+e(title)+'" aria-label="'+e(title)+'" class="'+
      (!h.samples?"":h.blocked?"rs-held":"rs-clear")+'"></span>';
  }).join("")+'</div><div class="rs-axis"><span>4 PM</span><span>Midnight</span><span>8 AM ET</span></div>';
  const study=r.study, m=r.monitor, learned=r.learning;
  const active=node.contains(document.activeElement)?document.activeElement.dataset.rs:null;
  const key=[r.study_project,study?.recorded,learned?.updated,r.window?.night].join("/");
  const same=node.dataset.researchKey===key;
  const opened=same?[...node.querySelectorAll("details[open]")].map(d=>d.dataset.detail):[];
  const controls=same?Object.fromEntries([...node.querySelectorAll("[data-rs]")].map(x=>[x.dataset.rs,x.value])):{};
  const header=()=>{
    if (!r.window) return box(r.decision,"<p>Use the coordinator for live research observations. This computer has no current sample.</p>");
    const holds=r.holds.map(h=>h.startsWith("Controller paused,")&&r.controller==="paused"?"Controller paused":h);
    const health=(label,ok)=>'<span class="'+(ok?"rs-good":"rs-caution")+'">'+label+(ok?" active":" unconfirmed")+'</span>';
    return '<section class="rs-lead"><div class="rs-flex">'+tag("Observation only")+'<small>Checked '+e(fmt(r.sampled))+' ET</small></div>'+
      '<h2>'+e(r.decision)+'</h2><p>'+e(holds.join(" · ")||"No compute or downloads are allocated.")+'</p>'+
      '<div class="rs-stats">'+stat("Protected",r.protected??"Unknown")+stat("Verified spare",r.spare)+
      stat("Screened",r.screened)+stat("Costed",r.proposed)+'</div><div class="rs-flex">'+
      health("Watchdog",r.watchdog)+health("Service",r.serving)+'</div></section>';
  };
  function monitor() {
    if(!r.window)return "";
    const state=m?(m.gap?"Gap detected":m.partial?"Partial night":"Monitoring"):"Waiting for data";
    return '<section class="rs-monitor"><div class="rs-flex">'+tag(state)+'<small>'+e(r.window.night)+'</small></div>'+
      '<h2>'+num(m?.samples??0)+' checks</h2>'+(m?hourStrip(m.hours)+
      '<p>'+num(m.blocked)+' held · '+num(r.qualified)+' of '+num(r.required)+' nights qualified</p>':"")+
      '<small>Report '+fmt(r.window.report_at)+' ET</small>'+
      details("Coverage and earlier alerts",'<p>Each bar represents an hour. Gold means at least one hold. Empty hours have no detailed samples.</p>'+
        (m?.earlier?'<p>'+num(m.earlier)+' earlier checks predate the hourly view.</p>':"")+
        (m?.cleared?.length?'<p>Cleared · '+m.cleared.map(e).join(" · ")+'</p>':"")+
        '<p>Only complete nights without holds qualify. Live trials always require operator approval.</p>',"coverage")+'</section>';
  }
  function plot(points) {
    const max=Math.max(1,...points.map(x=>x.p95_ms||0)),step=640/points.length;
    return '<svg class="rs-chart" viewBox="0 0 640 104" role="img" aria-label="Answered request p95 by wave group. Gold indicates failures.">'+
      points.map((x,i)=>{
        const h=Math.max(3,Math.round(100*(x.p95_ms||0)/max));
        return '<rect class="'+(x.failed?"rs-warn":"rs-ok")+'" rx="2" x="'+(i*step+1)+'" y="'+(102-h)+
          '" width="'+(step-3)+'" height="'+h+'"><title>Waves '+num(x.first)+'–'+num(x.last)+' · '+seconds(x.p95_ms)+' p95 · '+num(x.failed)+' failures</title></rect>';
      }).join("")+'</svg><div class="rs-axis"><span>Wave 1</span><span>p95 · max '+seconds(max)+'</span><span>Wave '+num(points.at(-1).last)+'</span></div>';
  }
  function archive() {
    if(!study)return "";
    const a=study.totals, routes=Object.entries(study.cohorts);
    const routeNames={"codex-tp8":"Codex TP8",loopback:"FusionOpen loopback",other:"Other source"};
    const rows=routes.map(([route,d])=>'<div class="rs-route"><b>'+e(routeNames[route])+'</b>'+
      line("Waves · requests",num(d.waves)+" · "+num(d.requests))+line("Answers · failures",num(d.answered)+" · "+num(d.failed))+
      line("Answered p95",seconds(d.p95_ms))+line("Recorded decodes",num(d.decodes))+'</div>').join("");
    const refresh=study.follow?line("Archive check",study.follow.state+" · "+fmt(study.follow.checked)):"";
    const history=study.history?.length>1?details("Prior imports",study.history.slice(1).map(x=>
      line(fmt(x.recorded),num(x.totals.requests)+" requests · "+num(x.totals.failed)+" failed")).join(""),"history"):"";
    return '<section><div class="rs-flex">'+tag("Archived run · "+num(a.waves)+" waves")+'<small>'+e(r.study_project||"")+'</small></div>'+
      '<h2>'+num(a.requests)+' requests</h2><p>'+num(100*a.answered/a.requests)+'% answered · '+num(a.failed)+' failed</p>'+
      plot(study.segments)+'<p>Answered duration by wave group. Gold marks groups with failures.</p>'+
      line("Recorded decodes",num(a.decodes))+line("Answered p50 · p95",seconds(a.p50_ms)+" · "+seconds(a.p95_ms))+
      line("Waves reaching "+num(study.slots)+" slots",num(a.at_capacity)+" / "+num(a.peak_waves))+
      details("Routes and coverage",rows+'<p>'+num(a.decode_waves)+' waves reported decodes. '+num(study.late_waves)+
        ' waves had jobs ending more than 150 ms beyond the recorded span. Rates may cover incomplete intervals.</p>'+
        '<p>Request outcomes do not establish output quality. The archive can mix different workloads.</p>'+refresh,"routes")+history+'</section>';
  }
  function findings() {
    if(!study)return "";
    return '<section>'+tag("Evidence review")+'<h2>What to test next</h2>'+
      study.findings.map(f=>'<div class="rs-finding">'+tag(f.verdict)+'<h4>'+e(f.title)+'</h4><p>'+e(f.test)+'</p></div>').join("")+'</section>';
  }
  const select=(label,id,options)=>'<label>'+e(label)+'<select data-rs="'+id+'">'+options.map(([k,v])=>
    '<option value="'+e(k)+'">'+e(v)+'</option>').join("")+'</select></label>';
  const label=s=>s.reserve?"Hold "+s.reserve+" throughout":(s.spacing_ms?s.spacing_ms+" ms spacing":"Instant start")+
    (s.grace_s?" · Hold 2 for "+s.grace_s+" s":"");
  const trialFor=route=>study?.route_trials?.[route]||study?.trials;
  function learning() {
    if(!learned)return "";
    const l=learned, c=l.calibration;
    const results='<div class="rs-flex">'+tag("Engineering outcomes")+'<small>'+e(l.state)+' · linked '+e(fmt(l.updated))+' ET</small></div>'+
      '<h2>'+num(l.passed)+' of '+num(l.comparable)+' builds within limits</h2>'+
      '<p>'+num(l.excluded)+' excluded · '+num(l.regressions)+' comparable transitions with a regression. Only checked, distinct artifacts count.</p>'+
      '<div class="rs-stats">'+stat("Owner reviews",num(l.reviewed))+stat("Accepted",num(l.accepted))+
      stat("Node hours",l.reviewed?num(l.node_seconds/3600,3):"—")+stat("Accepted / node-hour",num(l.per_node_hour,4))+'</div>'+
      '<p>'+(l.reviewed?"Includes the declared cost of accepted and rejected attempts.":"Waiting for a reviewed comparison with measured cost. Answer counts do not measure improvement.")+'</p>';
    const lessons=l.lessons?details("Limits and regressions",l.lessons.map(x=>
      '<div class="rs-route"><b>'+e(x.metric)+'</b>'+line("Latest · build "+l.latest,num(x.latest,3)+" "+x.unit)+
      line(x.direction==="min"?"Required minimum":"Allowed maximum",num(x.limit,3))+
      line("Outside limit",x.failures+" / "+l.comparable)+line("Regressions",x.regressions)+
      (x.recent.length?line("Recent builds",x.recent.join(", ")):"")+'</div>').join("")+
      '<p>Changes are associated with builds. Establish the cause with controlled tests.</p>',"lessons"):"";
    const recent=l.recent?.length?details("Recent changes",l.recent.slice().reverse().map(x=>
      '<div class="rs-route"><b>Build '+num(x.baseline)+' → '+num(x.candidate)+'</b>'+
      (Object.keys(x.deltas).length?Object.entries(x.deltas).map(([metric,diff])=>
        line(metric,(diff>0?"+":"")+num(diff,3)+(x.regressed.includes(metric)?" · regression":" · improved"))).join(""):"No change")+
      '</div>').join(""),"changes"):"";
    const agents=l.agents?details("Agent and model scorecards",l.agents.length?l.agents.map(a=>
      line(a.worker+" · "+a.model,a.accepted+" / "+a.reviewed+" · "+num(a.per_node_hour,4)+" per node-hour")).join(""):
      "<p>No attributed outcomes. Record both accepted and rejected work before comparing workers.</p>","agents"):"";
    const max=Math.max(1,...c.map(x=>x.mean_error));
    const courses=c.length?'<div class="rs-study"><h3>How many courses to test?</h3>'+
      '<p>Mean error in banking points against all eight courses, across every subset of these builds.</p>'+
      c.map(x=>{
        const label=num(x.courses)+(x.courses===1?" course":" courses");
        return '<div class="rs-bar"><span>'+label+'</span><meter aria-label="Mean error for '+label+
          '" aria-valuetext="'+num(x.mean_error)+' points" min="0" max="'+e(max)+'" value="'+e(x.mean_error)+
          '"></meter><strong>'+num(x.mean_error,0)+'</strong></div>';
      }).join("")+
      '<p>Screen on four common courses. Retest up to three finalists on all eight, including the performance limits. Keep the incumbent if none improves without a regression.</p></div>':"";
    return '<section class="rs-learning"><div>'+results+lessons+recent+agents+'</div>'+courses+'</section>';
  }
  function feedback(f) {
    if(!f)return "";
    return details("Adaptive admission simulation",
      line("Median longest gap",seconds(f.gap_ms))+line("Gaps with waiting requests",num(f.queued_gaps)+" / "+num(f.observed_gaps))+
      line("Paired waves",f.paired+" / "+f.sampled)+line("Incomplete pairs",f.incomplete)+
      (f.paired?line("Peak starts per sample · p95",f.reference_peak+" → "+f.adaptive_peak)+
        line("Modeled throughput",pct(f.throughput_pct)):"")+
      '<p>Both simulations pause when requests queue or cache usage reaches 92%. After congestion the adaptive policy reopens one slot at a time and doubles the allowance on clear samples. Only complete pairs enter the comparison.</p>'+
      '<p>Recorded engine readings stay fixed. Changes cannot predict how a live engine would respond.</p>',"admission");
  }
  function compare(route) {
    const t=trialFor(route);
    if(!t)return "";
    const scenarios=t.holdout.burst?.scenarios||t.calibration.burst?.scenarios;
    return '<section class="rs-compare"><div class="rs-flex">'+tag("Offline experiment")+'<small>'+e(study.ordered?"Chronological split":"Export order only")+
      '</small></div><h2>Compare launch policies</h2><p>Compare '+num(scenarios?.length||0)+' launch policies under the same workload.</p>'+
      '<div class="rs-modes">'+
      ((t.holdout.recorded||t.calibration.recorded)?select("Launch timing","timing",[["recorded","Recorded claims"],["burst","All jobs ready at once"]]):"")+
      (Object.keys(study.route_trials||{}).length?select("Traffic","route",[["all","All routes"],
        ...Object.keys(study.route_trials).map(name=>[name,({loopback:"FusionOpen loopback","codex-tp8":"Codex TP8",other:"Other source"})[name]])]):"")+"</div>"+
      '<div class="rs-selects">'+select("Evidence","split",[["holdout","Final "+t.holdout.waves+" waves"],["calibration","First "+t.calibration.waves+" waves"]])+
      (scenarios?select("Launch policy","policy",scenarios.map((s,i)=>[i,label(s)+(i===t.selected.scenario?" · Burst pick":"")])):"")+
      select("Timeout sensitivity","deadline",t.calibration.deadlines.thresholds.map((x,i)=>[i,x.seconds+" seconds"+(x.seconds===t.selected.deadline?" · Selected":"")]))+
      '</div><div data-rs-output aria-live="polite"></div>'+
      details("How to read this replay",'<p>'+e(study.assumption)+'</p><p>For temporary holds, two slots open to batch jobs after the specified time. The fixed hold keeps them out for the entire batch.</p>'+
      '<p>The selection uses the first two thirds of waves. Each policy must cut peak starts by 20% and one-second wait by 25%, avoid increasing five-second wait and limit later delays, p95 duration and throughput penalties to 5%.</p>'+
      '<p>The timeout check requires losing at most 0.1% of recorded answers while removing at least 5% of failed request time. Request time can overlap.</p>',"method")+'</section>';
  }
  function update() {
    if(!study?.trials)return;
    const value=k=>node.querySelector('[data-rs="'+k+'"]')?.value;
    const trials=trialFor(value("route")),group=trials[value("split")],timed=value("timing")==="recorded";
    const base=timed?group.recorded:group.burst,c=base?.scenarios[Number(value("policy"))];
    const open=!!node.querySelector('[data-detail="admission"][open]');
    let view='<p>Too few full waves in this group for a launch comparison.</p>';
    if(c) {
      const waits=Object.entries(base.waits).map(([s,w])=>'<tr><th scope="row">'+num(s)+' s</th><td>'+seconds(w)+'</td><td>'+
        seconds(c.waits[s])+'</td><td class="'+(c.waits[s]>w?"rs-caution":"rs-good")+'">'+(c.waits[s]>w?"+":"")+seconds(c.waits[s]-w)+'</td></tr>').join("");
      view='<div class="rs-stats">'+stat("Full waves",num(base.waves))+stat("Throughput",pct(c.throughput_pct))+
        stat("Batch p95",pct(c.p95_change_pct))+stat("Peak starts / s",num(c.peak_starts))+'</div>'+
        (timed?'<p>Median time from first to last claim · <b>'+num(base.span_ms/1000,3)+' s</b></p>':
          '<p>Stress test with every job ready immediately.</p>')+
        '<h4>Simulated foreground wait · p95</h4><table><thead><tr><th>Arrival</th><th>'+(timed?"Recorded":"Instant")+'</th><th>Trial</th><th>Change</th></tr></thead>'+
        '<tbody>'+waits+'</tbody></table><p>'+(!base.waits["1"]?"No wait to reduce at one second. ":
          (c.passes?"Meets":"Misses")+" the replay criteria. ")+'Two synthetic requests arrive together in each test. Live scheduling stays unchanged.</p>'+feedback(base.feedback);
    }
    const d=group.deadlines.thresholds[Number(value("deadline"))];
    node.querySelector("[data-rs-output]").innerHTML=view+'<div class="rs-cut"><h4>At a '+num(d.seconds)+' s timeout</h4>'+
      line("Answers lost",num(d.answers_lost)+" / "+num(group.deadlines.answers))+
      line("Failed request time avoided",seconds(d.failed_wait_ms))+'</div>';
    if(open)node.querySelector('[data-detail="admission"]')?.setAttribute("open","");
    node.querySelectorAll("[data-rs]").forEach(x=>x.onchange=x.dataset.rs==="route"?()=>{
      const route=x.value,valueSplit=value("split");
      node.querySelector(".rs-compare").outerHTML=compare(route);
      const picker=node.querySelector('[data-rs="route"]');
      picker.value=route;
      choose(route,{timing:timed?"recorded":"burst",split:valueSplit});
      update();
      picker.focus({preventScroll:true});
    }:update);
  }
  function records() {
    if(!r.window)return "";
    const l=r.limits;
    const budget=box("Simulated budget",progress("Node hours",r.node_minutes/60,l.node_minutes/60)+
      progress("Downloads (GiB)",r.download_gib,l.nightly_gib)+line("Finish by",fmt(r.window.cutoff)+" ET")+
      line("Restore reserve",l.reserve+" min")+(r.expires?line("Reservation ends",fmt(r.expires)+" ET"):"")+
      details("Lab outcomes",Object.entries(r.outcomes).map(([k,n])=>line(k,n)).join("")+
      '<p>Controller history is separate from simulated reservations.</p>',"lab"));
    const outcome=b=>{
      const h=learned?.mornings?.find(item=>item.night===b.night);
      return h?line("Accepted / reviewed",h.accepted+" / "+h.reviewed)+line("Accepted per node-hour",num(h.per_node_hour,4))+
        line("Linked builds within limits",h.passed+" / "+h.comparable)+'<p>'+e(h.action)+'</p>':"";
    };
    const reports=box("Morning reports",r.reports.length?r.reports.map(b=>details(b.night+" · "+
      (b.qualified?"Qualified":b.complete?"Held":"Partial"),(b.timeline?hourStrip(b.timeline):"")+
      outcome(b)+line("Checks held",b.blocked+" / "+b.samples)+line("Screened / proposed",b.screened+" / "+b.proposed)+
      line("Simulated reservations",b.reservations)+line("Node minutes / GiB",b.node_minutes+" / "+b.download_gib)+
      (b.holds.length?'<p>'+b.holds.map(e).join("<br>")+'</p>':""),b.night)).join(""):
      '<p>The first report is due '+fmt(r.window.report_at)+' ET.</p><p>Each morning report records observed conditions and planned costs. Nothing runs automatically.</p>');
    const queue=r.backlog?box("Fleet backlog",'<p>Only costed proposals enter the simulation.</p>'+
      r.backlog.filter(x=>x.source==="proposal").map(x=>line(x.id,x.score+" · "+x.minutes+" min · "+x.gib+" GiB")).join("")+
      details(num(r.screened)+" screened candidates",r.backlog.filter(x=>x.source==="screening").map(x=>line(x.id,x.score)).join(""),"screen")):"";
    const history=r.history?.length?box("Reservation history",r.history.map(x=>line(x.id,x.state+" · "+fmt(x.started))).join("")):"";
    return '<div class="rs-grid">'+budget+reports+'</div>'+queue+history;
  }
  node.dataset.researchKey=key;
  const jumps=study?'<div class="rs-jumps"><button type="button" data-go-rs="0">Monitor</button>'+
    '<button type="button" data-go-rs="1">Evidence</button>'+
    (learned?'<button type="button" data-go-rs="4">Learning</button>':"")+
    (study.trials?'<button type="button" data-go-rs="2">Compare</button>':"")+
    (r.window?'<button type="button" data-go-rs="3">Reports</button>':"")+'</div>':"";
  node.innerHTML='<div class="rs">'+jumps+'<div class="rs-grid">'+header()+monitor()+'</div><div class="rs-grid">'+
    archive()+findings()+'</div>'+learning()+compare(controls.route)+records()+'</div>';
  node.querySelectorAll("[data-go-rs]").forEach(b=>b.onclick=()=>{
    const parts=[...node.querySelectorAll(".rs-grid")];
    parts.splice(2,0,node.querySelector(".rs-compare"));
    const part=b.dataset.goRs==="4"?node.querySelector(".rs-learning"):parts[Number(b.dataset.goRs)];
    if(part){part.tabIndex=-1;part.focus({preventScroll:true});part.scrollIntoView({block:"start"});}
  });
  node.rendered=node.innerHTML;
  node.querySelectorAll("details").forEach(d=>d.open=opened.includes(d.dataset.detail));
  function choose(route,saved={}) {
    const t=trialFor(route);
    for(const field of node.querySelectorAll("[data-rs]")) {
      if(saved[field.dataset.rs]!=null)field.value=saved[field.dataset.rs];
      else if(field.dataset.rs==="policy")field.selectedIndex=t.selected.scenario??0;
      else if(field.dataset.rs==="deadline")field.selectedIndex=Math.max(0,t.calibration.deadlines.thresholds.findIndex(
        row=>row.seconds===t.selected.deadline));
    }
  }
  choose(controls.route,controls);
  update();
  if(same&&active)node.querySelectorAll("[data-rs]").forEach(x=>{if(x.dataset.rs===active)x.focus({preventScroll:true});});
}
