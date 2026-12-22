"use strict";
// Same read-only summary on the local coordinator and project-scoped Companion.
function inferencePanel(plan,usage) {
  const e=v=>String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const n=(v,s="")=>v==null?"—":e(v.toLocaleString(undefined,{maximumFractionDigits:6}))+s;
  const stat=(label,value)=>'<div><small>'+label+'</small><strong>'+value+'</strong></div>';
  const row=(label,value)=>'<div class="ip-row"><span>'+label+'</span><b>'+value+'</b></div>';
  const money=v=>v==null?"—":"$"+n(v);
  const w=plan.workload;
  const title=({defer:"Hold this workload",pilot:"One trial recommended",fits:"Fits the current limit",
    split:"Split into smaller waves"})[plan.action];
  const top='<section class="ip-top"><div class="ip-tag">Advisory only · '+e(plan.policy.replaceAll("-"," "))+'</div>'+
    '<h2>'+title+'</h2><p>'+n(w.requests)+' '+e(w.lane)+' requests · '+n(w.input_tokens)+' in / '+
    n(w.output_tokens)+' out each · '+n(w.deadline," s")+' target</p><div class="ip-stats">'+
    stat("First wave",n(plan.wave)+" / "+n(w.requests))+stat("Batch estimate",n(plan.estimate_s," s"))+
    stat("API estimate",money(plan.estimated_api_usd))+stat("Potential savings",money(plan.avoided_api_usd))+
    '</div><p>'+e(plan.reason)+'</p><small>No jobs started. Estimates exclude time in the existing queue.</small></section>';
  function card(r) {
    const m=r.metrics||{}, s=r.stats, d=r.serving;
    const topology=!d?"":row("Frontend · engine",e(d.frontend)+" · "+e(d.engine)+" "+e(d.version))+
      row("Replicas × tensor parallel",n(d.replicas)+" × "+n(d.tp))+
      row("Context · prefix grouping",n(d.context)+" · "+(d.group_prefixes?"On":"Off"));
    return '<section><div class="ip-tag">'+e(r.local?"Local":"Remote quote")+' · '+e(r.signal)+
      (plan.worker===r.worker?' · Suggested':'')+'</div><h2>'+e(r.worker)+'</h2><small>'+e(r.model)+'</small>'+
      '<div class="ip-stats">'+stat("Assigned slots",n(r.used))+stat("Free in lane",n(r.free))+
      stat("Current limit",n(r.ceiling))+stat("Capacity",n(r.capacity))+'</div>'+
      topology+row("Cached input · matched calls",n(s.cached_pct,"%")+" · "+n(s.cache_samples))+
      row(d?.frontend==="dynamo"?"Frontend active / queued":"Engine running / waiting",n(m.running)+" / "+n(m.waiting))+
      row("KV cache / GPU use",n(m.cache_pct,"%")+" / "+n(m.gpu_pct,"%"))+
      row("Input / output tokens per s",n(m.input_tps)+" / "+n(m.output_tps))+
      row("Mean first token",n(m.ttft_ms," ms"))+
      row("Matched calls · p90",n(s.matches)+" · "+n(s.p90_s," s"))+
      row("Successful / failed calls",n(s.calls-s.failures)+" / "+n(s.failures))+
      row("Verified wins",n(s.verified))+
      row("Wave size / waves",n(r.wave)+" / "+n(r.waves))+
      row("Batch time / API cost",n(r.estimate_s," s")+" / "+money(r.cost_usd))+
      '<p>'+e(r.reasons.join(". "))+'</p></section>';
  }
  const a=plan.replay;
  const archive=!a?"":'<section class="ip-archive"><div class="ip-tag">Offline replay · '+e(a.worker)+'</div>'+
    '<h2>Recorded workloads</h2><p>'+n(a.wave_count??a.waves.length)+' batches · '+n(a.answered)+' answers · '+n(a.failed)+' failures</p>'+
    '<small>Bars show responses received. Quality requires a separate check.</small>'+
    (a.wave_count>a.waves.length?'<p>Showing '+n(a.waves.length)+' waves ranked by failures. Research covers all '+n(a.wave_count)+' waves.</p>':'')+
    a.waves.map(b=>'<details><summary><span>'+e(b.wave)+'</span><progress aria-label="Answers" max="'+b.requests+
      '" value="'+b.answered+'"></progress><b>'+n(b.answered)+' / '+n(b.requests)+'</b></summary>'+
      (b.sweep||[]).map(t=>row("Fixed replay · "+n(t.slots)+" slots",n(t.seconds," s"))).join("")+
      row("Recorded batch",n(b.elapsed_s," s"))+row("Peak engine requests",n(b.peak))+
      row("Output tokens per s",n(b.output_tps))+row("p90 answered",n(b.p90_s," s"))+
      row("Failures",n(b.failed))+(b.failure_cluster_s!=null?row("Failures clustered near",n(b.failure_cluster_s," s")):"")+
      row("Replay at up to "+n(a.slots)+" slots",n(b.fixed_s," s"))+
      row("Trial at "+n(b.trial_slots)+" slots",n(b.trial_s," s"))+'<p>'+e(b.advice)+'</p></details>').join("")+
    '<p>'+e(a.assumption)+'</p></section>';
  const totals=usage?.totals;
  const activity=totals?'<section><h2>Project · last '+n(usage.hours)+' h</h2>'+
    row("Verified per hour",n(totals.verified_per_hour))+row("Total calls",n(totals.calls))+
    row("Reported tokens",n(totals.total_tokens))+'</section>':"";
  return '<div class="ip-panel">'+top+'<div class="ip-grid">'+(plan.routes.map(card).join("")||
    '<section>No eligible text model for this project and policy.</section>')+'</div>'+
    '<p class="ip-note">A dash means unavailable. Engine gauges cover shared hardware. Call history uses up to 256 recent attempts on the same project and route over 30 days.</p>'+
    activity+archive+'</div>';
}
