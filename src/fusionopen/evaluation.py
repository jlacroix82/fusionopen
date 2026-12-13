"""Offline, paired model comparison. Every timeout and error stays in the denominator."""
from __future__ import annotations

import math
from collections import Counter


def compare(report, *, min_cases=20, max_slowdown=1.25):
    if min_cases < 1 or not math.isfinite(max_slowdown) or max_slowdown <= 0:
        raise ValueError("invalid comparison thresholds")
    if not isinstance(report, dict) or not isinstance(report.get("cases"), list) or not report["cases"]:
        raise ValueError("provide a nonempty list of paired cases")
    cases = report["cases"]
    ids = set()
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip()
                or case["id"] in ids or not isinstance(case.get("family"), str) or not case["family"].strip()):
            raise ValueError("each case needs a unique id and a family")
        ids.add(case["id"])

    def metrics(side):
        counts, families, passed = Counter(), Counter(), Counter()
        times, device_seconds = [], 0
        for case in cases:
            obs = case.get(side)
            if not isinstance(obs, dict) or obs.get("status") not in ("pass", "fail", "timeout", "error"):
                raise ValueError(f"invalid or missing {side} result for {case['id']}")
            seconds, devices = obs.get("seconds"), obs.get("devices", 1)
            if (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0
                    or type(devices) is not int or devices < 1):
                raise ValueError("each observation needs positive seconds and a positive device count")
            counts[obs["status"]] += 1
            families[case["family"]] += 1
            passed[case["family"]] += int(obs["status"] == "pass")
            times.append(seconds)
            device_seconds += seconds * devices
        return {
            "passed": counts["pass"], "failed": counts["fail"], "errors": counts["error"],
            "timeouts": counts["timeout"], "pass_rate": counts["pass"] / len(cases),
            "family_pass_rate": {f: passed[f] / n for f, n in families.items()},
            "p95_seconds": sorted(times)[math.ceil(.95 * len(times)) - 1],
            "device_hours": device_seconds / 3600, "passes_per_device_hour": counts["pass"] * 3600 / device_seconds,
        }

    old, new = metrics("baseline"), metrics("candidate")
    holds = []
    if len(cases) < min_cases:
        holds.append(f"need at least {min_cases} paired cases")
    if new["passed"] <= old["passed"]:
        holds.append("no increase in passing cases")
    for family, rate in old["family_pass_rate"].items():
        if new["family_pass_rate"][family] < rate:
            holds.append(f"regression in {family}")
    for key in ("timeouts", "errors"):
        if new[key] > old[key]:
            holds.append(f"more {key}")
    if new["p95_seconds"] > old["p95_seconds"] * max_slowdown:
        holds.append("p95 latency above limit")
    return {"cases": len(cases), "baseline": old, "candidate": new, "holds": holds,
            "recommendation": "hold" if holds else "review candidate"}
