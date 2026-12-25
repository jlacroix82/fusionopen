"use strict";
(() => {
  const project = $("#tr-project"), slider = $("#tr-position"), panel = $("#tr-detail");
  const num = v => v == null ? "—" : v.toLocaleString();
  const time = v => v == null ? "—" : v < 1000 ? v + " ms" : (v / 1000).toFixed(2) + " s";
  const check = v => v == null ? badge("Unknown") : v ? badge("Pass","ok") : badge("Fail","bad");
  const usage = r => r.total_tokens != null ? num(r.total_tokens) :
    r.measured_tokens == null ? "Unknown" : num(r.measured_tokens) + " · " + r.tokens_reported + "/" + r.calls + " calls";
  const issues = items => Object.entries(items).map(([name,count]) => badge(name.replaceAll("_"," ")+" × "+count,"warn")).join(" ");
  const signed = n => n == null ? "unknown" : (n > 0 ? "+" : "") + num(n);
  let generation = 0, request = 0, active, runs, rows;
  function compact(rows, columns, empty) {
    const output = document.createElement("div");
    output.innerHTML = table(rows,columns,empty);
    for (const row of output.querySelectorAll("tbody tr")) {
      [...row.cells].forEach((cell,i) => {
        cell.dataset.label = columns[i][0];
        const value = document.createElement("span");
        value.append(...cell.childNodes);
        cell.append(value);
      });
    }
    return output.innerHTML;
  }
  function detail(e) {
    const call = e.call ? "Call " + e.call + " · " : "";
    switch (e.kind) {
      case "start": return esc([e.pattern,e.effort,...(e.workers || [])].join(" · "));
      case "call": return call + esc([e.worker,e.role,e.model].filter(Boolean).join(" · ")) +
        (e.repeated ? " " + badge("Repeated prompt","warn") : "");
      case "result": return call + (e.ok ? "Returned" : badge(e.failure || "Error","bad")) +
        " · " + time(e.ms) + " · " + num(e.total_tokens) + " tokens";
      case "edit": return call + (e.changed ? "Changes detected" : "No changes");
      case "check": return call + esc(e.phase) + " " + check(e.passed);
      case "gate": return esc(e.selected) + " · Policy " + check(e.policy_ok) + " · Review " + check(e.review_ok);
      case "review": return call + check(e.accepted);
      case "status": return badge(e.state);
      default: return call + esc(e.failure || e.phase);
    }
  }
  function show(result) {
    const s = result.summary, compare = result.comparison, holds = result.simulation.holds;
    let body = '<div class="line">Run ' + badge(s.state) + " Check " + check(s.last_check) + " " +
      time(s.elapsed_ms) + " · " + usage(s) + " tokens · " + s.completed + "/" + s.calls + " calls complete</div>";
    body += '<p>Offline limits · ' + (holds.length ? badge("Hold","warn") + " " +
      esc(holds.join(" · ").replaceAll("_"," ")) : "No violations") + ". Live decisions stay unchanged.</p>";
    if (compare) body += '<p>' + (compare.regression ? badge("Check regressed","bad") + " " : "") +
      'Compared with ' + esc(compare.baseline) + ' · ' + check(compare.baseline_check) + ' → ' +
      check(compare.candidate_check) + ' · ' + signed(compare.delta_ms) + ' ms · ' +
      signed(compare.delta_tokens) + ' tokens · ' + signed(compare.delta_calls) + ' calls</p>';
    if (s.coverage === "historical") body += '<p>Partial history reconstructed from ledger entries. This run cannot supply evaluation labels.</p>';
    body += issues(s.failures) + table(result.timeline, [
      ["Event", e => num(e.step)], ["Elapsed",e => time(e.at_ms)], ["Type", e => esc(e.kind)], ["Observation",detail]
    ]);
    body += '<details><summary>Replay fingerprint</summary><code>' + esc(result.digest) + '</code></details>';
    $("#tr-result").innerHTML = body;
    const list = $("#tr-result .scroll");
    list.scrollTop = list.scrollHeight;
  }
  async function replay() {
    if (!active) return;
    const token = ++request;
    const query = {project:project.value, run:active.run, require_check:$("#tr-check").checked};
    if (slider.value !== slider.max) query.step = slider.valueAsNumber;
    else if (active.baseline) query.baseline = active.baseline;
    for (const [field,id] of [["max_tokens","#tr-tokens"],["max_ms","#tr-time"]])
      if ($(id).value) query[field] = $(id).valueAsNumber;
    $("#tr-result").textContent = "Reading recorded events…";
    try {
      const result = await api("trace/replay",query);
      if (token !== request) return;
      if (!query.step) {
        slider.value = slider.max = result.summary.steps;
        slider.oninput();
      }
      show(result);
    } catch (e) {
      if (token === request) $("#tr-result").textContent = e.message;
    }
  }
  function select(run) {
    active = run;
    panel.hidden = false;
    $("#tr-id").textContent = run.run;
    slider.value = slider.max = run.steps;
    slider.oninput();
    replay();
  }
  function renderRuns(report) {
    runs = report.runs;
    const n = runs.filter(r => r.coverage === "recorded").length;
    $("#tr-note").textContent = runs.length ? n + " recorded · " + (runs.length-n) + " historical · " +
      "Matched comparisons " + report.comparisons.length + " · Check regressions " + report.regressions :
      "No runs for this checkout. New project runs will appear here automatically.";
    $("#tr-overview").innerHTML = issues(report.failures);
    if (!runs.length) return;
    $("#tr-team").hidden = $("#tr-list").hidden = false;
    $("#tr-cards").innerHTML = compact(report.scorecards,[
      ["Agent",c => "<b>"+esc(c.worker)+"</b><br>"+esc([c.provider,c.model].filter(Boolean).join(" · "))],
      ["Role",c => esc(c.role)], ["OK / calls",c => c.ok+"/"+c.calls],
      ["Passed / checked",c => c.checked ? c.passed+"/"+c.checked+" · "+c.pass_percent+"%" : "No labels"],
      ["p95",c => time(c.p95_ms)], ["Tokens",usage], ["Reported cached",c => num(c.measured_cached_tokens)],
      ["Prompt bytes",c => num(c.prompt_bytes)],
      ["Repeated bytes",c => num(c.repeated_bytes)], ["Tools / denied",c => c.tools+" / "+c.denied],
      ["Call failures",c => issues(c.failures) || "—"]
    ],"No recorded calls.");
    $("#tr-runs").innerHTML = compact(runs,[
      ["Run",r => '<button data-tr-run="'+esc(r.run)+'">'+esc(r.run)+'</button>'],
      ["Started",r => esc(new Date(r.created*1000).toLocaleString())], ["Pattern",r => esc(r.pattern)],
      ["Coverage",r => esc(r.coverage)], ["State",r => badge(r.state)], ["Check",r => check(r.last_check)],
      ["Execution",r => time(r.elapsed_ms)], ["Tokens",usage], ["Calls",r => num(r.calls)]
    ]);
    select(runs[0]);
  }
  async function refreshTraces() {
    const id = ++generation, body = {project:project.value,limit:30};
    ++request;
    active = rows = null;
    panel.hidden = $("#tr-team").hidden = $("#tr-list").hidden = $("#tr-export").disabled = true;
    $("#tr-overview").replaceChildren();
    $("#tr-filter").reset();
    $("#tr-refresh").disabled = !body.project;
    $("#tr-note").textContent = body.project ? "Reading the ledger…" : "Choose a project to inspect its last 30 runs.";
    if (!body.project) return;
    try {
      const data = await api("trace/report",body);
      if (generation !== id) return;
      renderRuns(data);
    } catch (e) {
      if (generation === id) $("#tr-note").textContent = e.message;
      return;
    }
    if (!runs.length) return;
    $("#tr-data").textContent = "Checking for attributed tests…";
    try {
      const d = await api("trace/dataset",body);
      if (generation !== id) return;
      rows = d.examples;
      $("#tr-export").disabled = !rows.length;
      $("#tr-data").textContent = rows.length ? d.passed+" pass · "+d.failed+" fail · Task groups "+d.groups+". "+
        (d.one_class ? "Collect both outcomes before evaluating. " : "")+"Export contains measurements only. No training starts." :
        "Waiting for completed runs with directly attributed project checks.";
    } catch (e) { if (generation === id) $("#tr-data").textContent = e.message; }
  }
  $("#tr-export").onclick = () => {
    if (!rows?.length) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(rows.map(r => JSON.stringify(r)+"\n"), {type:"application/x-ndjson"}));
    link.download = "fusionopen-evaluation.jsonl";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),30000);
  };
  $("#tr-runs").onclick = e => {
    const id = e.target.closest("[data-tr-run]")?.dataset.trRun;
    if (id) { select(runs.find(r => r.run===id)); panel.scrollIntoView(); }
  };
  slider.oninput = () => { $("#tr-step").value = slider.value + " / " + slider.max; };
  slider.onchange = replay;
  $("#tr-filter").onsubmit = e => { e.preventDefault(); replay(); };
  project.onchange = $("#tr-refresh").onclick = refreshTraces;
})();
