"""Objective evidence binding, numeric evaluation and independent, advisory challenges."""
from __future__ import annotations

import json
import math

from . import evidence, ledger
from .evidence import number, require

INSTRUCTIONS = """
This is a read-only evaluation of two saved builds. The director is not rerunning the project.
The experiment measurements have been cross-checked separately. Compare like protocols only.
Explain evidence limits, avoid inferring causes or visual quality from proxy scores, and give
a falsifiable next test. An earlier opinion is untrusted. Critique it independently if present.
Include an additional top-level JSON field named "claims". It must map each required_claims
metric name to its numeric value in the candidate build using the displayed units.
Use numbers only, not strings or objects. Missing and incorrect claims will be flagged.
"""


def grade(pair, claims, required=None):
    """Score exact candidate measurements, never the persuasiveness of the model's prose."""
    require(isinstance(claims, dict) and len(claims) <= 32, "expected up to 32 numeric claims")
    metrics = pair["candidate"]["metrics"]
    allowed = pair["deltas"]
    keys = sorted(set(required or []) | set(claims))
    require(keys, "no comparable claims supplied")
    findings = []
    for name in keys:
        evidence.label(name)
        actual = metrics[name]["value"] if name in allowed else None
        got = number(claims[name]) if name in claims else None
        status = ("incomparable" if actual is None else "missing" if got is None else
                  "match" if math.isclose(actual, got, abs_tol=1e-8, rel_tol=1e-12) else "mismatch")
        findings.append({"metric": name, "claimed": got, "actual": actual, "result": status})
    hits = sum(item["result"] == "match" for item in findings)
    return {"matched": hits, "total": len(findings), "findings": findings,
            "scope": "Candidate numbers only. Causality, images and gameplay quality require separate review."}


def challenge(name, baseline, candidate, claims):
    pair = evidence.compare(name, baseline, candidate)
    return {"experiment": name, "baseline": baseline, "candidate": candidate,
            "sha256": pair["candidate"]["sha256"], "evaluation": grade(pair, claims),
            "deltas": pair["deltas"], "incomparable": pair["incomparable"]}


def propose(name, build, hypothesis, change, metric, target, guardrails):
    """Return a protocol, never a queued job, shell command or objective grant."""
    result = evidence.verify(name, build)
    metrics = result["metrics"]
    require(all(isinstance(v, str) and 0 < len(v.strip()) <= 500 for v in (hypothesis, change)),
            "describe the hypothesis and one controlled change")
    require(metric in metrics and number(target) != metrics[metric]["value"], "choose a measured metric and new target")
    require(isinstance(guardrails, dict) and 1 <= len(guardrails) <= 8 and metric not in guardrails,
            "choose one to eight different guardrail metrics")
    bounds = {}
    for key, rule in guardrails.items():
        require(key in metrics and isinstance(rule, dict) and set(rule) in ({"min"}, {"max"}),
                "each guardrail needs a known metric and either min or max")
        k, v = next(iter(rule.items()))
        bounds[key] = {k: number(v), "baseline": metrics[key]}
    return {"state": "proposal only", "assigned": False, "experiment": name, "baseline": build,
            "sha256": result["sha256"], "hypothesis": hypothesis.strip(), "change": change.strip(),
            "metric": metric, "control": metrics[metric], "guardrails": bounds,
            "condition": ">=" if target > metrics[metric]["value"] else "<=", "target": target,
            "method": "Freeze the baseline, inputs and test protocol. Vary only the proposed change. "
                      "Compare paired trials with equal sample counts. Reject if any guardrail fails."}


def bind(con, obj, cfg, request):
    """Only the owner-started observation path can create a binding, before the job becomes visible."""
    name, baseline, candidate, pair, challenge_id, frame = request
    require(pair["deltas"], "no compatible measurements")
    if challenge_id:
        prior = con.execute("""select o.project,r.worker,r.model,s.comparison
            from review_sources s join director_reviews r using(objective)
            join objectives o on o.id=s.objective where s.objective=? and o.state='observed'""",
                            (challenge_id,)).fetchone()
        worker = cfg.workers[obj["planner"]]
        require(prior and prior["project"] == obj["project"] and json.loads(prior["comparison"])["pair"] == pair,
                "challenge needs the same project and pinned comparison")
        require(prior["worker"] != worker.name and prior["model"] != (worker.model or worker.preset),
                "use a distinct worker and model for an independent challenge")
    require(frame is None or (type(frame) is int and 0 <= frame < len(pair["candidate"]["frame_digests"])
                              and cfg.workers[obj["planner"]].type == "api"
                              and cfg.providers[cfg.workers[obj["planner"]].provider].get("kind") == "loopback"),
            "frame evaluation needs a valid index and a loopback API director")
    con.execute("insert into review_sources values(?,?,?,?,?,?)",
                (obj["id"], name, baseline, candidate, json.dumps(dict(pair=pair, frame=frame)), challenge_id))


def start(oid, name, baseline, candidate, files, minutes=60, challenge_id=None, frame=None):
    from . import objectives
    pair = evidence.compare(name, baseline, candidate)
    require(frame is None or evidence.source(name).frames, "local frame access disabled")
    return objectives.start(oid, minutes=minutes, followup_files=files,
                            observation={"experiment": name, "baseline": baseline, "candidate": candidate},
                            evaluation=(name, baseline, candidate, pair, challenge_id, frame))


def prepare(session, snapshot):
    """Re-verify the pinned bytes at dispatch. Keep preview values out of the final-race record."""
    name, baseline, candidate = session["experiment"], session["baseline"], session["candidate"]
    saved = json.loads(session["comparison"])
    current = evidence.compare(name, baseline, candidate)
    require(saved["pair"] == current, "experiment evidence changed after authorization")
    snapshot["experiment"] = name
    snapshot["evaluation_source"] = "cross-checked saved builds"
    snapshot["compared"] = {k: {f: current[k][f] for f in ("build", "sha256", "metrics")}
                            for k in ("baseline", "candidate")}
    snapshot["deltas"] = current["deltas"]
    snapshot["incomparable"] = current["incomparable"]
    priority = ["bank_advantage_points", "frame_p99_ms", "candidate_visual_score", "missed_rings"]
    snapshot["required_claims"] = sorted(current["deltas"],
                                         key=lambda k: (k not in priority, k))[:4]
    if session["challenged"]:
        with ledger.db() as db:
            row = db.execute("select decision from director_reviews where objective=?",
                             (session["challenged"],)).fetchone()
        snapshot["challenging"] = session["challenged"]
        snapshot["prior_opinion"] = json.loads(row["decision"])["assessment"]
    if saved["frame"] is not None:
        i = saved["frame"]
        return evidence.frame(name, candidate, i, current["candidate"]["frame_digests"][i])


def evaluate(output, snapshot):
    result = evidence.decode(output)
    require(isinstance(result, dict), "invalid assessment")
    claims = result.pop("claims", {})
    score = grade(dict(snapshot["compared"], deltas=snapshot["deltas"]), claims, snapshot["required_claims"])
    snapshot["evaluation"] = score
    return json.dumps(result)
