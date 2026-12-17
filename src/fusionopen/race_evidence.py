"""Read a Godot race lab's saved reports, event receipts and raw logs without invoking the game."""
from __future__ import annotations

import re
import statistics
import time

from .evidence import MB, check, decode, digest, identifier, metric, number, png, require

SNAPS = (35, 65, 115, 794, 1401)


def frame_path(build, index):
    return f"evidence/night{build:02d}final/frame{SNAPS[index]:05d}.png"


def index(src):
    report = src.read("reports/overnight.json")
    unavailable = []
    for item in report["proposals"]:
        name = item["round"]
        if not isinstance(name, str) or not re.fullmatch(r"[1-9][0-9]?", name):
            continue  # previews have a separate identity
        n = identifier(int(name))
        if item.get("edition") != "Surge":
            unavailable.append(n)
            continue
        require(item["file"] == f"Breakwater-Night-{n:02d}.zip", "build name mismatch")
        src.add(n, item)
    src.status = {"phase": str(report["phase"])[:120], "round": identifier(report["round"]),
                  "updated": str(report["updated"])[:64], "deadline": str(report["deadline_et"])[:64],
                  "prior_errors": len(report["errors"]), "without_race_reports": unavailable}
    try:
        with src.path("logs/samples.jsonl").open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 16384))
            rows = stream.read(16384).split(b"\n")[:-1]
        last = decode(rows[-1])
        age = round(time.time() - number(last["ts"]), 2)
        src.status["telemetry"] = {"sample_time": last["ts"], "age_seconds": age, "stale": not 0 <= age <= 60,
                                   "jobs": number(last["queue"].get("running", 0)),
                                   "requests": number(last["num_requests_running"]),
                                   "waiting": number(last["num_requests_waiting"])}
    except (OSError, IndexError, KeyError, TypeError, ValueError, AttributeError):
        src.status["telemetry"] = {"stale": True}


def _tests(src):
    if src._events is None:
        receipts = {}
        with src.path("logs/events.jsonl").open("rb") as stream:
            size = 0
            while raw := stream.readline(MB + 1):
                size += len(raw)
                require(size <= 128 * MB and len(raw) <= MB, "event log exceeds read limit")
                if not raw.endswith(b"\n"):
                    break  # an in-flight append is not a test receipt
                if b'"test"' in raw:
                    event = decode(raw)
                    if event.get("event") == "test":
                        receipts[event["test"]] = event
        src._events = receipts
    return src._events


def _log(src, name):
    event = _tests(src).get(name)
    require(event and event["ok"] is True and event["exit"] == 0, "missing or failed test receipt")
    raw = src.raw(f"evidence/{name}/godot.log")
    check(raw, event["log_hash"], "Godot log")
    return raw.decode("utf-8")


def _line(log, marker):
    rows = re.findall("^" + marker + " (.+)$", log, re.M)
    require(len(rows) == 1, f"missing or ambiguous {marker} record")
    return decode(rows[0])


def _course(src, name, reported):
    log = _log(src, name)
    require("SURGE_INPUT_PASS" in log and "BREAKWATER_PLAYTEST_PASS" in log, "course check missing")
    record = _line(log, "SURGE_RUN")
    require(record == reported, "course result mismatch")
    return record


def _strategies(src, build, data):
    rows = data["results"]
    require(len(rows) == data["courses"] == 8, "eight course pairs required")
    points, seconds, wins = [], [], 0
    for i, row in enumerate(rows):
        require(row["course"] == i + 1, "course sequence mismatch")
        tag = f"surf{build:02d}aab{i}"
        bank = _course(src, tag + "score", row["score"])
        speed = _course(src, tag + "speed", row["speed"])
        delta = number(bank["points"]) - number(speed["points"])
        gap = round(number(bank["seconds"]) - number(speed["seconds"]), 3)
        require(delta == row["deltaPoints"] and gap == row["deltaSeconds"], "paired difference mismatch")
        points.append(delta)
        seconds.append(gap)
        wins += delta > 1000 and gap > .2 and min(bank["gates"], speed["gates"]) >= 34
    advantage = round(statistics.mean(points))
    gain = round(statistics.mean(seconds), 2)
    require((advantage, gain, wins) == (data["points"], data["seconds"], data["both"]) and wins >= 6,
            "paired strategy aggregate mismatch")
    return {"bank_advantage_points": metric(advantage, "points", "paired_courses", 8, "mean"),
            "speed_advantage_s": metric(gain, "seconds", "paired_courses", 8, "mean"),
            "both_strategies_viable": metric(wins, "courses", "paired_courses", 8, "count")}


def _looks(src, build, item):
    winners = src.read(f"reports/night{build:02d}-lineage.json")["winners"]
    require(len(winners) == 8 and {w["mood"] for w in winners} == set(range(8)), "expected eight visual groups")
    previews = []
    for row in winners:
        tag = row["trial"]
        require(re.fullmatch(f"view{build:02d}_[0-9]{{3}}", tag) and row["ok"] is True, "invalid preview")
        perf = _line(_log(src, tag), "PERF_US")
        require(perf == row["perf"] and perf["samples"] == 95, "preview timing mismatch")
        require(len(row["sha256"]) == len(row["images"]) == len(row["diagnostics"]) == 2,
                "expected two preview frames")
        for i, at in enumerate((42, 111)):
            path = f"{tag}/frame{at:05d}.png"
            require(row["images"][i] == path and row["diagnostics"][i]["ok"] is True, "preview mismatch")
            check(png(src.raw("evidence/" + path, 8 * MB)), row["sha256"][i], "preview frame")
        score = round(statistics.mean(number(d["score"]) for d in row["diagnostics"]), 2)
        require(score == row["score"], "preview score mismatch")
        previews.append({"trial": tag, "score": score, "samples": 95,
                         "p95_ms": number(perf["p95"]) / 1000, "p99_ms": number(perf["p99"]) / 1000})
    require(len(set(p["trial"] for p in previews)) == 8, "duplicate preview")
    mean = round(statistics.mean(p["score"] for p in previews), 2)
    require(mean == item["score"], "visual aggregate mismatch")
    return mean, previews


def verify(src, build, item):
    tag = f"night{build:02d}"
    check(src.raw(f"ready/{item['file']}", 64 * MB), item["sha256"], "build archive")
    report = src.read(f"reports/{tag}-surge.json")
    require(report["round"] == build and report["sha256"] == item["sha256"], "race report binding mismatch")
    log = _log(src, tag + "final")
    perf, pilot = _line(log, "PERF_US"), _line(log, "SURGE_RUN")
    require(_line(log, "RACE_END")[0] == "finish" and pilot == report["pilot"], "race result mismatch")
    require(perf == report["performance"] and perf["samples"] == 1440, "final race timing mismatch")
    require(0 < number(perf["p50"]) <= number(perf["p95"]) <= number(perf["p99"]), "invalid percentiles")
    require(len(report["tests"]) == 8, "incomplete course suite")
    for i, result in enumerate(report["tests"]):
        _course(src, f"{tag}course{i}", result)
    metrics = _strategies(src, build, report["ab"])
    for field in ("p50", "p95", "p99"):
        metrics[f"frame_{field}_ms"] = metric(perf[field] / 1000, "ms", "final_race", 1440, field)
    for key, field, unit in (("missed_rings", "misses", "rings"), ("score", "points", "points"),
                             ("finish_seconds", "seconds", "seconds"), ("challenges", "challenges", "count")):
        metrics[key] = metric(round(number(pilot[field]), 3), unit, "final_race", 1)
    mean, previews = _looks(src, build, item)
    metrics["candidate_visual_score"] = metric(mean, "points", "visual_groups", 8, "mean")
    frames = [decode(row) for row in re.findall("^FRAME (.+)$", log, re.M)]
    require([f[0] for f in frames] == list(SNAPS) and all(f[-1] == 0 for f in frames), "capture failed")
    hashes = [digest(png(src.raw(frame_path(build, i), 8 * MB))) for i in range(len(frames))]
    diagnostics = report["images"]
    require(len(diagnostics) == 4 and all(type(x["ok"]) is bool for x in diagnostics), "missing diagnostics")
    return {"metrics": metrics, "frame_digests": hashes, "previews": previews,
            "producer_frame_checks": {"passed": sum(d["ok"] for d in diagnostics), "examined": 4},
            "checks": ["archive and report identity", "33 test log hashes", "16 preview frame hashes",
                       "8 paired course results", "8 visual group means", "final race log and capture records"]}
