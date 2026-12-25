"use strict";
(() => {
  const project = $("#rd-project"), form = $("#rd-form"), review = $("#rd-review");
  const error = $("#rd-error"), confirm = $("#rd-confirm"), apply = $("#rd-apply");
  let revision = 0, approval, saving = false;
  const questions = {
    purpose:"What are you building?", platform:"Which platforms must it support?",
    stack:"Languages and frameworks", architecture:"How is the project organized?",
    inference:"Where should inference run?", render:"Where should visual checks run?",
    build:"How should agents build it?", verify:"How should agents verify changes?",
    preserve:"What must stay intact?", quality:"What does a passing result look like?",
    boundaries:"Which actions require owner approval?"
  };
  const list = rows => "<ul>"+rows.map(x=>"<li>"+esc(x)+"</li>").join("")+"</ul>";
  const call = (method, body={}) => api("readiness/"+method, {project:project.value, ...body});
  function reset() {
    revision++;
    approval = null;
    review.hidden = true;
    confirm.checked = false;
    apply.disabled = true;
    error.textContent = "";
  }
  function fail(e) {
    reset();
    error.textContent = e.message;
    error.scrollIntoView({block:"center"});
  }
  function report(r) {
    const labels = {unconfigured:"Needs approval", current:"Guide current", drift:"Review changes", blocked:"Blocked"};
    $("#rd-state").textContent = labels[r.state];
    $("#rd-state").className = "pill "+({current:"ok",blocked:"bad"}[r.state] || "warn");
    const languages = Object.keys(r.languages);
    $("#rd-stack").innerHTML = [...new Set([...r.frameworks,...languages])].map(x=>badge(x)).join("")+
      "<p>Configured workers · "+esc(Object.entries(r.configured).map(([kind,n])=>kind+" × "+n).join(", ") || "none")+"</p>"+
      (r.manifests.length ? "<details><summary>Detected manifests · "+r.manifests.length+"</summary>"+list(r.manifests)+"</details>" : "");
    $("#rd-findings").innerHTML = (r.gaps.length ? list(r.gaps) : "<p>No gaps found in the checks performed.</p>")+
      (r.settings.length ? "<h3>Existing settings</h3>"+list(r.settings) : "")+
      "<h3>Project files</h3>"+list(r.files.map(f=>f.action+" · "+f.path));
  }
  async function scan() {
    if (saving) return;
    reset();
    const id = revision;
    form.hidden = $("#rd-advice").hidden = true;
    $("#rd-refresh").disabled = !project.value;
    $("#rd-stack").textContent = $("#rd-findings").textContent = $("#rd-lessons").textContent = "";
    $("#rd-help").textContent = "This scan only reads metadata and guide files. It runs no commands and contacts no models.";
    $("#rd-state").textContent = project.value ? "Scanning…" : "Waiting";
    $("#rd-state").className = "pill";
    if (!project.value) return;
    try {
      const r = await call("audit");
      if (id !== revision) return;
      report(r);
      $("#rd-fields").innerHTML = Object.entries(questions).map(([key, label]) =>
        '<label>'+label+'<input name="'+key+'" maxlength="300" required value="'+esc(r.answers[key])+'"></label>').join("");
      $("#rd-protected").value = r.answers.protected.join("\n");
      $("#rd-rules").value = Object.entries(r.answers.rules).map(([k,v])=>k+" = "+v).join("\n");
      form.hidden = $("#rd-advice").hidden = false;
    } catch (e) {
      if (id === revision) { $("#rd-state").textContent = "Unavailable"; fail(e); }
    }
  }
  function answers() {
    const data = Object.fromEntries(new FormData(form));
    const lines = selector => $(selector).value.split("\n").map(x=>x.trim()).filter(Boolean);
    data.protected = lines("#rd-protected");
    data.rules = Object.create(null);
    for (const row of lines("#rd-rules")) {
      const pos = row.indexOf("="), key = row.slice(0,pos).trim();
      if (pos < 1 || key in data.rules) throw new Error("Use one unique pattern = instruction per line.");
      data.rules[key] = row.slice(pos+1).trim();
    }
    return data;
  }
  project.onchange = $("#rd-refresh").onclick = scan;
  form.oninput = reset;
  $("#rd-learn").onclick = async () => {
    const name = project.value, box = $("#rd-lessons");
    box.textContent = "Checking measured regressions…";
    try {
      const info = await call("suggestions");
      if (project.value === name) box.innerHTML = info.suggestions.length ?
        "<p>Consider these checks when editing the brief.</p>"+list(info.suggestions) :
        "<p>No measured regressions in this report.</p>";
    } catch (e) { if (project.value === name) box.textContent = e.message; }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (saving) return;
    reset();
    const id = revision;
    try {
      const r = await call("preview", {answers:answers()});
      if (id !== revision) return;
      report(r);
      if (!r.approval) throw new Error("Resolve the blocked files listed above and scan again.");
      approval = r.approval;
      $("#rd-files").innerHTML = r.files.map(f=>f.content ?
        "<details><summary>"+esc(f.action+" · "+f.path)+"</summary><pre>"+esc(f.content)+"</pre></details>" :
        "<p>"+esc(f.action+" · "+f.path)+"</p>").join("");
      review.hidden = false;
      review.scrollIntoView({block:"start"});
    } catch (e) { if (id === revision) fail(e); }
  };
  confirm.onchange = () => { apply.disabled = !approval || !confirm.checked || saving; };
  apply.onclick = async () => {
    if (!approval || !confirm.checked || saving) return;
    const body = {answers:answers(), approval};
    saving = true;
    project.disabled = $("#rd-refresh").disabled = apply.disabled = confirm.disabled = true;
    form.inert = true;
    try {
      const result = await call("apply", body);
      flash("Project approved · "+result.written.length+" files written. No work started.");
    } catch (e) { fail(e); return; }
    finally {
      saving = form.inert = project.disabled = $("#rd-refresh").disabled = confirm.disabled = false;
    }
    await scan();
    $("#rd-project").scrollIntoView({block:"center"});
  };
})();
