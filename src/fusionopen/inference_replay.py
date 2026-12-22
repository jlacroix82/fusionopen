"""Bounded, offline replay of completed Swarm exports. No execution or prompt storage."""
from __future__ import annotations

import heapq
import json
import math
import re
from pathlib import Path

from . import fleet, research_study

MAX_BYTES = 8 * 1024 * 1024
MAX_WAVES = 1024
MAX_JOBS = 100_000
PREVIEW = 16


def percentile(values, fraction):
    return sorted(values)[math.ceil(fraction * len(values)) - 1] if values else None


def _seconds(value):
    if type(value) not in (int, float) or not 0 <= value <= 86400 * 31:
        raise ValueError("invalid trace timing")
    return value


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field or wave")
    return fields


def _simulate(durations, slots):
    """All jobs ready at time zero. Concurrency does not alter recorded service times."""
    heap = [0.0] * slots
    for seconds in durations:
        heapq.heapreplace(heap, heap[0] + seconds)
    return round(max(heap), 2)


def _wave(name, wave, slots):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", name):
        raise ValueError("use opaque wave labels up to 64 characters")
    if not isinstance(wave, dict) or wave.get("finished") is not True:
        raise ValueError("only completed waves can be replayed")
    jobs = wave.get("jobs")
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= 4096:
        raise ValueError("expected 1 to 4096 jobs per wave")
    succeeded, failed, seen, ordered = [], [], set(), []
    for job in jobs:
        if not isinstance(job, list) or len(job) != 4:
            raise ValueError("expected job ID, start, finish and outcome")
        key, start, end, outcome = job
        if not isinstance(key, str) or not key or len(key) > 256 or key in seen:
            raise ValueError("invalid or repeated job ID")
        seen.add(key)
        duration = _seconds(end) - _seconds(start)
        if duration < 0 or outcome not in ("answered", "failed"):
            raise ValueError("invalid trace interval or outcome")
        (succeeded if outcome == "answered" else failed).append(duration)
        ordered.append((start, duration))
    for key, count in (("answered", len(succeeded)), ("failed", len(failed)), ("submitted", len(jobs))):
        if key in wave and fleet.integer(wave[key], 4096) != count:
            raise ValueError("wave totals do not match job records")
    ordered.sort(key=lambda item: item[0])
    durations = [d for _, d in ordered]
    cap = min(slots, len(durations))
    # This signals a potential timeout cluster. It cannot identify the cause of a failure.
    median = percentile(failed, .5)
    repeated = bool(len(failed) >= 3 and median >= 1 and
                    sum(abs(d - median) <= max(.1, median * .01) for d in failed) >= .8 * len(failed))
    risky = len(failed) * 10 >= len(jobs)
    trial = max(1, cap // 2) if risky else cap
    peak = wave.get("peakServer")
    tokens = wave.get("decodes")
    span = _seconds(wave.get("duration", max(row[2] for row in jobs)))
    return dict(wave=name, requests=len(jobs), answered=len(succeeded), failed=len(failed),
                elapsed_s=span, peak=fleet.integer(peak, 1000000) if peak is not None else None,
                output_tps=round(fleet.integer(tokens, 10**15) / span, 2) if tokens is not None and span else None,
                p90_s=round(percentile(succeeded, .9), 3) if succeeded else None,
                failure_cluster_s=round(median, 2) if repeated else None,
                sweep=[dict(slots=n, seconds=_simulate(durations, n))
                       for n in sorted({cap, *(v for v in (8, 32, 64, 128) if v < cap)})],
                trial_slots=trial, fixed_s=_simulate(durations, cap), trial_s=_simulate(durations, trial),
                advice=("Inspect timeouts and output limits before a smaller trial" if repeated else
                        "Test a smaller batch and review failures" if risky else "Keep the comparison cap"))


def read(path):
    source = Path(path)
    if not source.is_file():
        raise ValueError("choose a regular trace file")
    with source.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("trace exceeds 8 MiB")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (RecursionError, UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid trace JSON") from None
    if not isinstance(data, dict) or not 1 <= len(data) <= MAX_WAVES:
        raise ValueError(f"expected a map of 1 to {MAX_WAVES} waves")
    return data


def replay(path, slots=128):
    return evaluate(read(path), slots)


def evaluate(data, slots, *, version=research_study.VERSION):
    if not fleet.integer(slots, 128):
        raise ValueError("choose 1 to 128 slots")
    waves = []
    count = 0
    for key, record in data.items():
        item = _wave(key, record, slots)
        count += item["requests"]
        if count > MAX_JOBS:
            raise ValueError(f"trace exceeds {MAX_JOBS} jobs")
        waves.append(item)
    return dict(mode="offline replay", slots=slots, waves=waves, wave_count=len(waves),
                study=research_study.build(data, waves, slots, version=version),
                requests=sum(w["requests"] for w in waves), answered=sum(w["answered"] for w in waves),
                failed=sum(w["failed"] for w in waves),
                assumption="Constant recorded durations and outcomes, all jobs available at time zero. "
                           "Trial times do not predict recovered answers or verified work.")


def preview(summary, *, shared=False):
    """Bound the plan payload. Keep a stable, numbered sample of the highest failure counts."""
    waves = summary["waves"]
    selected = list(enumerate(waves, 1))
    if len(waves) > PREVIEW:
        selected = sorted(selected, key=lambda item: -item[1]["failed"])[:PREVIEW]
    return {k: v for k, v in summary.items() if k not in ("study", "study_key", "waves")} | dict(
        wave_count=len(waves), waves=[row | {"number": index, "wave": f"Wave {index}" if shared else row["wave"]}
                                      for index, row in selected])
