"""Optional engine statistics from the existing owner-triggered loopback sample."""
from __future__ import annotations

import json
import math

_NAMES = {
    "vllm:prompt_tokens_total": "input",
    "vllm:generation_tokens_total": "output",
    "vllm:time_to_first_token_seconds_sum": "first_sum",
    "vllm:time_to_first_token_seconds_count": "first_count",
    "vllm:num_requests_running": "running",
    "vllm:num_requests_waiting": "waiting",
    "vllm:kv_cache_usage_perc": "cache",
    "DCGM_FI_DEV_GPU_UTIL": "gpu",
}


def parse(text):
    """Drop labels. Sum counts, use the busiest device for pressure gauges."""
    values = {}
    missing = set()
    for line in text.splitlines():
        name, _, rest = line.partition("{")
        key = _NAMES.get(name if rest else line.partition(" ")[0])
        if not key:
            continue
        try:
            value = float(rest.rsplit("}", 1)[1].split()[0] if rest else line.split()[1])
            maximum = {"cache": 1, "gpu": 100}.get(key, 1e24)
            if not math.isfinite(value) or not 0 <= value <= maximum:
                raise ValueError
            previous = values.get(key, 0)
            values[key] = max(previous, value) if key in ("cache", "gpu") else previous + value
        except (IndexError, ValueError):
            missing.add(key)
    return {k: v for k, v in values.items() if k not in missing}


def record(db, pool, stamp, ttl, engine, values):
    """Never infer rate from a first sample, reset, changed route or stale baseline."""
    old = db.execute("select * from inference_signals where pool=? and engine=?", (pool, engine)).fetchone()
    elapsed = stamp - old["observed"] if old else 0
    prev = json.loads(old["counters"]) if 0 < elapsed < ttl else {}

    def delta(key):
        if key in values and key in prev and values[key] >= prev[key]:
            return values[key] - prev[key]

    def rate(key):
        change = delta(key)
        return round(change / elapsed, 2) if change is not None else None

    first, count = delta("first_sum"), delta("first_count")
    metrics = dict(running=values.get("running"), waiting=values.get("waiting"),
                   cache_pct=round(100 * values["cache"], 2) if "cache" in values else None,
                   gpu_pct=values.get("gpu"), input_tps=rate("input"), output_tps=rate("output"),
                   ttft_ms=round(1000 * first / count, 1) if count and first is not None else None)
    db.execute("insert or replace into inference_signals values(?,?,?,?,?)",
               (pool, engine, stamp, json.dumps(values), json.dumps(metrics)))


def read(db, pool, engine):
    if pool.get("signal") not in ("online", "draining"):
        return None
    row = db.execute("select metrics from inference_signals where pool=? and engine=? and observed=?",
                     (pool["name"], engine, pool["observed"])).fetchone()
    return json.loads(row[0]) if row else None
