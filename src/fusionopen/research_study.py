"""Deterministic, offline comparisons. Never dispatch, infer causality or set live limits."""
from __future__ import annotations

import bisect
import hashlib
import heapq
import json
import math
import re
import statistics
from datetime import datetime

from . import fleet

VERSION = 2
DEADLINES = (30, 60, 90, 120, 180, 240, 360, 600, 720)
MIN_WAVES = 12


def _p(values, percent):
    return sorted(values)[math.ceil(len(values) * percent / 100) - 1] if values else None


def _change(before, after):
    return round(100 * (after - before) / before, 3) if before else None


def _launch(durations, capacity, spacing, grace=0, offsets=None):
    """Respect release times, spacing and the first available slot in claim order."""
    pool = [0] * min(capacity, len(durations))
    if grace:
        pool[-2:] = [grace, grace]
    ready = end = 0
    starts = []
    for i, duration in enumerate(durations):
        start = max(ready, pool[0], offsets[i] if offsets is not None else 0)
        starts.append(start)
        heapq.heapreplace(pool, start + duration)
        end = max(end, start + duration)
        ready = start + spacing
    return starts, end


def _check(durations, capacity, spacing, starts, end, grace=0, offsets=None):
    """Reconstruct start times independently with a sorted list of completion events."""
    busy = [grace, grace] if grace else []
    earliest = 0
    for i, (duration, actual) in enumerate(zip(durations, starts, strict=True)):
        if offsets is not None:
            earliest = max(earliest, offsets[i])
        del busy[:bisect.bisect_right(busy, earliest)]
        if len(busy) >= capacity:
            earliest = busy.pop(0)
        if actual != earliest:
            raise ValueError("launch comparison failed")
        bisect.insort(busy, earliest + duration)
        earliest += spacing
    if max(start + ms for start, ms in zip(starts, durations, strict=True)) != end:
        raise ValueError("completion comparison failed")


def _burst(starts):
    # Peak starts within a half-open, rolling one-second window.
    first = peak = 0
    for i, start in enumerate(starts):
        while start - starts[first] >= 1000:
            first += 1
        peak = max(peak, i - first + 1)
    return peak


def _probe(starts, durations, slots, arrival):
    """Last start delay for two priority requests. In-flight jobs cannot be preempted."""
    occupied = [start + ms for start, ms in zip(starts, durations, strict=True)
                if start < arrival < start + ms]
    available = [arrival] * (slots - len(occupied)) + occupied
    heapq.heapify(available)
    # Both interactive requests last one second. Stop at the second start.
    heapq.heapreplace(available, available[0] + 1000)
    return available[0] - arrival


def _scenario(batches, slots, reserve, spacing, grace=0, offsets=None):
    capacity = slots - reserve
    spans, peaks = [], []
    moments = (1, 5, 10, 30, 60) if offsets is None else (1, 5, 10, 30, 45, 60, 90, 120)
    waits = {seconds: [] for seconds in moments}
    for index, durations in enumerate(batches):
        times = offsets[index] if offsets is not None else None
        starts, end = _launch(durations, capacity, spacing, grace, times)
        _check(durations, capacity, spacing, starts, end, grace, times)
        spans.append(end)
        peaks.append(_burst(starts))
        for seconds, bucket in waits.items():
            bucket.append(_probe(starts, durations, slots, seconds * 1000))
    return sum(spans), _p(spans, 95), _p(peaks, 95), {str(t): _p(v, 95) for t, v in waits.items()}


def _compare(batches, slots, offsets=None):
    """Separate batch-only cost and independent synthetic priority probes."""
    base, p95, peak, waits = _scenario(batches, slots, 0, 0, offsets=offsets)
    rows = []
    grid = [(n, 0, 0) for n in (1, 2, 4, 8) if n < slots] + [(0, n, 0) for n in (5, 10, 20, 50)]
    if slots > 2:
        grid.extend((0, spacing, grace) for spacing in (0, 10, 20, 50) for grace in (3, 7, 12, 20))
    for reserve, spacing, grace in grid:
        total, tail, burst, trial = _scenario(batches, slots, reserve, spacing, grace * 1000, offsets)
        budget = bool(base and p95 and base * 100 >= total * 95 and tail * 100 <= p95 * 105)
        early = bool(waits["1"] and trial["1"] * 4 <= waits["1"] * 3 and trial["5"] <= waits["5"])
        guard = all(trial[t] <= 1.05 * waits[t] for t in waits if int(t) >= 10)
        rows.append(dict(reserve=reserve, spacing_ms=spacing, grace_s=grace, p95_ms=tail,
                         peak_starts=burst, waits=trial, passes=budget and early and guard and burst * 5 <= peak * 4,
                         throughput_pct=_change(total, base), p95_change_pct=_change(p95, tail),
                         peak_change_pct=_change(peak, burst)))
    return dict(waves=len(batches), p95_ms=p95, peak_starts=peak, scenarios=rows, waits=waits)


def _deadlines(samples):
    ok = [ms for ms, answered in samples if answered]
    bad = [ms for ms, answered in samples if not answered]
    wait = sum(bad)
    rows = []
    for seconds in DEADLINES:
        limit = seconds * 1000
        lost = sum(ms > limit for ms in ok)
        saved = sum(max(0, ms - limit) for ms in bad)
        rows.append(dict(seconds=seconds, answers_lost=lost, failed_wait_ms=saved,
                         passes=bool(ok and wait and 1000 * lost <= len(ok) and 20 * saved >= wait)))
    return dict(answers=len(ok), failures=len(bad), failed_ms=wait, thresholds=rows)


def _trial(waves, slots):
    def measure(group):
        samples = [item for row in group for item in row["jobs"]]
        complete = [r for r in group if len(r["jobs"]) >= slots]
        full = [[ms for ms, _ in r["jobs"]] for r in complete]
        result = dict(waves=len(group), deadlines=_deadlines(samples),
                      burst=_compare(full, slots) if full else None)
        if full and "offsets" in complete[0]:
            from . import research_timing
            offsets = [r["offsets"] for r in complete]
            recorded = _compare(full, slots, offsets)
            recorded.update(span_ms=statistics.median(x[-1] for x in offsets),
                            feedback=research_timing.simulate(complete, slots))
            result["recorded"] = recorded
        return result

    # Split before selecting parameters. The last third never affects selection.
    split = len(waves) * 2 // 3
    train, test = measure(waves[:split]), measure(waves[split:])
    chosen = next((r for r in train["deadlines"]["thresholds"] if r["passes"]), None)
    confirm = next((r for r in test["deadlines"]["thresholds"]
                    if chosen and r["seconds"] == chosen["seconds"]), None)
    selected = dict(deadline=chosen["seconds"] if chosen else None,
                    repeated=confirm["passes"] if confirm and test["deadlines"]["failed_ms"] else None)
    # Prefer the lowest wait across the five probes, then the least throughput cost.
    early, late = train["burst"], test["burst"]
    choice = None
    if early and early["waves"] >= 8:
        choice = min((i for i, s in enumerate(early["scenarios"]) if s["passes"]),
                     key=lambda i: (sum(early["scenarios"][i]["waits"].values()),
                                    -early["scenarios"][i]["throughput_pct"]), default=None)
    repeat = None
    if choice is not None and late and late["waves"] >= 4:
        repeat = late["scenarios"][choice]["passes"]
    selected.update(scenario=choice, spacing_repeated=repeat)
    # Check the same burst pick against observed timing. Never reselect on later outcomes.
    if "recorded" in train or "recorded" in test:
        realistic = None
        if choice is not None and repeat is not None:
            realistic = all(g["recorded"]["scenarios"][choice]["passes"] for g in (train, test))
        selected["recorded_repeated"] = realistic
    return dict(calibration=train, holdout=test, selected=selected)


def _route(value):
    if value == "fusionopen-loopback":
        return "loopback"
    if isinstance(value, str) and re.fullmatch(r"codex-tp8 --slots [1-9][0-9]{0,3}", value):
        return "codex-tp8"
    return "other"


def _group(rows, slots):
    durations = [ms for row in rows for ms, ok in row["jobs"] if ok]
    failed = [ms for row in rows for ms, ok in row["jobs"] if not ok]
    counts = [r["decodes"] for r in rows if r["decodes"] is not None]
    peaks = [r["peak"] for r in rows if r["peak"] is not None]
    return dict(waves=len(rows), requests=len(durations) + len(failed), answered=len(durations),
                failed=len(failed), p50_ms=_p(durations, 50), p95_ms=_p(durations, 95),
                p99_ms=_p(durations, 99), failed_ms=sum(failed), decodes=sum(counts) if counts else None,
                decode_waves=len(counts), peak_waves=len(peaks), at_capacity=sum(n >= slots for n in peaks),
                full=sum(len(r["jobs"]) >= slots for r in rows))


def _ordered(data):
    try:
        windows = [(datetime.fromisoformat(w["window"]), datetime.fromisoformat(w["last"]))
                   for w in data.values()]
        return all(a <= b for a, b in windows) and all(
            prev[1] <= cur[0] and prev[0] < cur[0] for prev, cur in zip(windows, windows[1:]))
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def _findings(trials, ordered, incident, totals):
    """Fixed language only. These are hypotheses to investigate, never approvals."""
    findings = []
    if incident and 2 * incident["failures"] >= totals["failed"]:
        findings.append(dict(kind="concentration", verdict="investigate",
            title=f'Wave {incident["wave"]} accounts for {incident["failures"]} of {totals["failed"]} failures',
            test="Compare the affected route and output budget with matched successful waves before changing capacity."))
    if not trials or not ordered:
        findings.append(dict(kind="validation", verdict="insufficient",
            title="No chronological validation",
            test="Use at least 12 completed waves with ordered, non-overlapping recording windows."))
        return findings
    choice = trials["selected"]
    if choice["deadline"]:
        repeated = choice["repeated"]
        findings.append(dict(kind="deadline", verdict="review" if repeated else "hold",
            title=f'{choice["deadline"]} s deadline ' + ("met both replay checks" if repeated else
                  "failed the later test" if repeated is False else "needs more evidence"),
            test="Keep the existing timeout. A controlled trial must check recovered capacity and verified answers."))
    else:
        findings.append(dict(kind="deadline", verdict="hold", title="No tested deadline qualified",
            test="Check the failed requests individually before proposing a global timeout."))
    if choice["scenario"] is not None:
        winner = trials["calibration"]["burst"]["scenarios"][choice["scenario"]]
        repeated = choice["spacing_repeated"]
        label = f'{winner["spacing_ms"]} ms spacing'
        if winner["grace_s"]:
            label += f' with two slots held for {winner["grace_s"]} s'
        findings.append(dict(kind="pacing", verdict="review" if repeated else "hold",
            title=label + (" passed both replays" if repeated else " needs more evidence"),
            test="Test foreground arrivals throughout a batch and measure real first-token delay before any change."))
    else:
        findings.append(dict(kind="pacing", verdict="hold", title="No launch interval qualified",
            test="Compare background queue depth with foreground arrivals on a larger matched sample."))
    if "recorded" in trials["holdout"] and choice["scenario"] is not None:
        if not choice.get("recorded_repeated"):
            findings[-1].update(verdict="hold", title="Burst proposal lacks recorded-timing support",
                                test="Keep current scheduling. Check priority arrivals during saturation and measure first-token delay.")
    return findings


def build(data, waves, slots, *, version=VERSION):
    """Accept only validated replay waves. Retain aggregates, never prompts, labels or job IDs."""
    rows = []
    for i, (source, summary) in enumerate(zip(data.values(), waves, strict=True)):
        jobs = [(round((end - start) * 1000), status == "answered")
                for _, start, end, status in sorted(source["jobs"], key=lambda job: job[1])]
        decodes = source.get("decodes")
        if decodes is not None:
            fleet.integer(decodes, 10**15)
        rows.append(dict(jobs=jobs, route=_route(source.get("mode")), peak=summary["peak"], decodes=decodes,
                         index=i + 1, failed=summary["failed"], cluster_s=summary["failure_cluster_s"],
                         late=max(j[2] for j in source["jobs"]) > summary["elapsed_s"] + .15))
        if version >= 2:
            from . import research_timing
            claims = sorted(round(j[1] * 1000) for j in source["jobs"])
            rows[-1].update(offsets=[x - claims[0] for x in claims],
                            telemetry=research_timing.samples(source, claims[0]))
    totals = _group(rows, slots)
    if totals["answered"] != sum(w["answered"] for w in waves) or totals["failed"] != sum(w["failed"] for w in waves):
        raise ValueError("outcome totals disagree")
    segments = []
    for i in range(min(32, len(rows))):
        n = min(32, len(rows))
        group = rows[i * len(rows) // n:(i + 1) * len(rows) // n]
        stats = _group(group, slots)
        segments.append(dict(first=group[0]["index"], last=group[-1]["index"], failed=stats["failed"],
                             requests=stats["requests"], p95_ms=stats["p95_ms"]))
    cohorts = {route: _group([r for r in rows if r["route"] == route], slots)
               for route in sorted({r["route"] for r in rows})}
    worst = max(rows, key=lambda row: row["failed"])
    incident = dict(wave=worst["index"], failures=worst["failed"], requests=len(worst["jobs"]),
                    route=worst["route"], cluster_s=worst["cluster_s"]) if worst["failed"] else None
    ordered = _ordered(data)
    fingerprint = hashlib.sha256(json.dumps([version, slots, ordered, rows], sort_keys=True,
                                             separators=(",", ":")).encode()).hexdigest()
    trials = _trial(rows, slots) if len(rows) >= MIN_WAVES else None
    route_trials = {}
    if len(cohorts) > 1 and ordered:
        for name, cohort in cohorts.items():
            if cohort["waves"] >= MIN_WAVES:
                route_trials[name] = _trial([r for r in rows if r["route"] == name], slots)
    if trials and not ordered:
        trials["selected"] = dict(deadline=None, repeated=None, scenario=None, spacing_repeated=None)
    method = ("Recorded timing uses each claim offset as the earliest possible start. Burst timing makes all "
              "jobs ready at zero. Durations and claim order stay fixed. Probes are two one-second priority "
              "requests. Wait ends when both start. Batch costs exclude probes. Observed claims already reflect "
              "scheduling. A replay cannot measure live first-token delay or output quality.")
    return dict(version=version, digest=fingerprint, slots=slots, totals=totals, cohorts=cohorts,
                assumption=method if version >= 2 else "All batch jobs ready at zero, recorded durations fixed. Batch costs exclude probes. "
                           "Wait is the p95 delay until both synthetic one-second priority requests start, "
                           "arriving together at 1, 5, 10, 30 or 60 seconds in separate full-wave replays. "
                           "This does not measure live time to first token or output quality.",
                incident=incident, segments=segments, ordered=ordered, late_waves=sum(r["late"] for r in rows),
                findings=_findings(trials, ordered, incident, totals),
                trials=trials, route_trials=route_trials, dispatch=False, evidence="archived outcomes and fixed-duration simulations")


def read(db, cfg, project, *, shared=False):
    """Bind evidence to both the project path and the current local worker definition."""
    from . import inference

    p = inference._project(cfg, project)
    scope = inference.binding(p)
    archive = db.execute("select * from inference_replays where project=? and binding=?",
                         (project, scope)).fetchone()
    if not archive:
        return None
    worker = inference._workers(cfg, p).get(archive["worker"])
    if (not worker or not worker.pool or not inference._local(cfg.providers[worker.provider])
            or inference.identity(cfg, worker) != archive["route"]):
        return None
    if shared:
        settings = db.execute("select settings from inference_settings where project=? and binding=?",
                              (project, scope)).fetchone()
        if not settings or archive["route"] not in json.loads(settings[0]).get("shared", []):
            return None
    digest = json.loads(archive["summary"]).get("study_key")
    if not digest:
        return None  # Pre-0.22 imports lack per-job evidence.
    rows = db.execute("""select digest,recorded,summary from research_studies
        where project=? and binding=? and worker=? and route=? order by recorded desc,rowid desc limit 8""",
                      (project, scope, worker.name, archive["route"])).fetchall()
    if not rows or rows[0]["digest"] != digest:
        return None
    report = json.loads(rows[0]["summary"])
    if report.get("digest") != digest:
        return None
    report["recorded"] = rows[0]["recorded"]
    watch = db.execute("select state,checked from research_sources where project=? and binding=? and route=?",
                       (project, scope, archive["route"])).fetchone()
    if watch:
        report["follow"] = dict(watch)
    if shared:
        report.pop("digest")
    else:
        report["history"] = [dict(recorded=r["recorded"], digest=r["digest"],
                                  totals=json.loads(r["summary"])["totals"]) for r in rows]
    return report


def findings(project):
    from . import config, ledger

    with ledger.db() as db:
        db.execute("begin")
        return read(db, config.load(), project)


def verify(project, path):
    """Reproduce the saved results from a local trace without writing a new study."""
    from . import inference_replay

    info = findings(project)
    if not info:
        raise ValueError("no current study to verify")
    compared = inference_replay.evaluate(inference_replay.read(path), info["slots"], version=info["version"])["study"]
    saved = {k: v for k, v in info.items() if k not in ("history", "recorded", "follow")}
    if compared != saved:
        raise ValueError("trace does not reproduce the saved research results")
    return dict(matched=True, digest=saved["digest"], totals=saved["totals"], dispatch=False)


def compact(report):
    """Keep agent context bounded. Interactive controls and history stay in the UI and CLI."""
    if "study" not in report:
        return report
    info = report["study"]
    fields = {k: v for k, v in info.items() if k not in ("segments", "trials", "route_trials", "history")}
    def selected(t):
        choice = t["selected"]
        out = dict(calibration_waves=t["calibration"]["waves"], holdout_waves=t["holdout"]["waves"], **choice)
        i = choice["scenario"]
        if i is not None:
            out["proposal"] = t["calibration"]["burst"]["scenarios"][i]
            baseline = t["holdout"]["burst"]
            if baseline:
                out["validation"] = baseline["scenarios"][i]
                out["baseline_waits"] = baseline["waits"]
        if real := t["holdout"].get("recorded"):
            out["recorded"] = dict(waves=real["waves"], span_ms=real["span_ms"],
                                   waits=real["waits"], feedback=real["feedback"])
            if i is not None:
                out["recorded"]["trial"] = real["scenarios"][i]
        return out
    if info["trials"]:
        fields["trials"] = selected(info["trials"])
        fields["route_trials"] = {k: selected(v) for k, v in info["route_trials"].items()}
    return dict(report, study=fields)
