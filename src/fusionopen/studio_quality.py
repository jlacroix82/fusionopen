"""Optional owner-pinned integration limits and a read-only Studio retrospective."""
from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from pathlib import Path

from . import engine, evidence, quality
from .evidence import require


def pin(con, board, rid):
    report = quality._load(con, rid)
    require(report["rules"], "select a report with numeric limits")
    con.execute("insert into studio_gates values(?,?,?)", (board, rid, quality._encode(report["rules"])))


def gate(con, board):
    row = con.execute("select report,rules from studio_gates where board=?", (board,)).fetchone()
    return dict(report=row[0], rules=json.loads(row[1])) if row else None


def _read(path, revision, job, rules):
    require(path.is_file() and not path.is_symlink(), "missing test receipt")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "oversized test receipt")
    data = evidence.decode(raw)
    require(isinstance(data, dict) and data.get("revision") == revision and data.get("job") == job,
            "wrong test receipt")
    metrics = data.get("metrics")
    require(isinstance(metrics, dict) and set(metrics) == set(rules), "unexpected metrics")
    for sample in metrics.values():
        require(isinstance(sample, dict) and set(sample) == {"value", "unit", "protocol", "samples", "aggregation"},
                "invalid measurement")
        evidence.metric(**sample)
    return metrics


def measure(project, path, revision, job, contract):
    """Only the existing project test receives the fresh output location."""
    if not contract:
        return (*engine._judge_tests(project, path), None)
    with tempfile.TemporaryDirectory(prefix="fo-check-") as folder:
        receipt = Path(folder) / "measurements.json"
        passed, detail = engine._judge_tests(project, path, quality_env={
            "FUSIONOPEN_QUALITY_FILE": str(receipt),
            "FUSIONOPEN_REVISION": revision, "FUSIONOPEN_JOB": job,
        })
        if not passed:
            return passed, detail, None
        try:
            metrics = _read(receipt, revision, job, contract["rules"])
        except (OSError, ValueError):
            return passed, detail, dict(report=contract["report"], failures={"receipt": "missing or invalid"})
    return passed, detail, dict(report=contract["report"], metrics=metrics,
                                failures=quality.failures(contract["rules"], metrics))


def retrospective(con, board):
    """Derive findings from structured outcomes, never from workers' prose."""
    from . import gpu
    groups = defaultdict(list)
    receipts = []
    for row in con.execute("""select c.* from checks c join studio_jobs s on s.job=c.run_id
                              where s.studio=? and s.role='review' order by c.id desc""", (board["id"],)):
        if row["worker"] == "studio-quality":
            receipt = json.loads(row["detail"])
            if len(receipts) < 8:
                receipts.append(dict(job=row["run_id"], revision=row["revision"], **receipt))
            if not row["passed"]:
                groups["quality_hold"].append(row["run_id"])
        elif row["worker"] == "studio-tests" and not row["passed"]:
            groups["test_failure"].append(row["run_id"])
    for j in board["jobs"]:
        if j["state"] == "uncertain":
            groups["uncertain_job"].append(j["job"])
    for row in con.execute("""select job,kind from studio_events where studio=? and kind in ('replacement','held')
                              and job is not null order by seq desc""", (board["id"],)):
        if row["job"] not in groups.get("quality_hold", ()) and row["job"] not in groups.get("test_failure", ()):
            groups[row["kind"]].append(row["job"])
    seen = {}
    for brief in (board["swarm"] or {}).get("briefs", []):
        if brief["answer"]:
            key = " ".join(brief["answer"].casefold().split())
            if key in seen:
                groups["repeated_answer"].append(brief["slot"])
            seen[key] = brief["slot"]
        elif brief["state"] == "done":
            groups["missing_answer"].append(brief["slot"])
        elif brief["state"] == "uncertain":
            groups["uncertain_brief"].append(brief["slot"])
    for row in con.execute("""select id,state,created,started from gpu_runs where board=? and state!='completed'
                              order by created desc""", (board["id"],)):
        state = gpu.run_state(row)
        if state in ("failed", "uncertain", "expired"):
            groups["gpu_" + state].append(row["id"])
    actions = {
        "quality_hold": "Inspect the receipt and pinned measurements before revising the candidate.",
        "test_failure": "Inspect the project test and reproduce the failure on the recorded revision.",
        "held": "Review the held assignment before retrying.",
        "replacement": "Check editor availability and replacement costs.",
        "repeated_answer": "Compare repeated answers by slot and diversify the next briefs.",
        "missing_answer": "Check the missing, oversized or late replies before increasing concurrency.",
        "gpu_failed": "Check the replay station and capture driver separately from the model.",
        "gpu_expired": "Check station availability before scheduling another capture.",
    }
    return dict(receipts=receipts, findings=[
        dict(key=k, count=len(v), examples=v[:8], action=actions.get(k, "Resolve the uncertain outcome before retrying."))
        for k, v in sorted(groups.items())])
