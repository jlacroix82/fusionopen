"""Read-only bridge to the local research controller. No worker RPCs or lab commands."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import stat
import subprocess
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from . import config

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}")
DEFAULTS = dict(minutes=180, job_gib=20, nightly_gib=40, node_minutes=1920, reserve=60, disk=15)
TERMINAL = ("retained", "interrupted", "rejected", "inconclusive")
EVIDENCE = ("inventory", "restore_test", "interrupt_test", "head_route_test",
            "remote_lease_test", "quotas_test", "watchdog_test", "delivery_test")
OPTIONS = "research.json"
ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError,
          OverflowError, sqlite3.Error, subprocess.SubprocessError)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field in lab data")
    return obj


def _read(path, limit=128 * 1024):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("not a regular file")
    with path.open("rb") as fh:
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("input too large")
    return json.loads(raw, object_pairs_hook=_unique)


def settings():
    path = config.home() / OPTIONS
    try:
        data = _read(path, 4096)
    except FileNotFoundError:
        return None
    except ERRORS:
        return {}
    return data if isinstance(data, dict) else {}


def _active(unit):
    if not isinstance(unit, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.@_-]{0,120}\.service", unit):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], timeout=2,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _controller(root, facts):
    path = root / "lab.sqlite"
    # Include the live WAL. Never initialize, migrate or run controller code.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("pragma query_only=on")
        db.execute("begin")
        mode, generation, blocked, until = db.execute(
            "select mode,generation,blocked,until_time from control where id=1").fetchone()
        counts = dict(db.execute("select state,count(*) from jobs group by state"))
    facts["outcomes"] = {k: counts.get(k, 0) for k in TERMINAL}
    facts["controller"] = mode if mode in ("paused", "running", "stopped", "hold") else "unknown"
    if mode != "running" or blocked != 0 or until is not None:
        facts["holds"].append("Controller paused, blocked or time limited")
    if set(counts) - set(TERMINAL):
        facts["holds"].append("Lab work or recovery outstanding")
    if type(generation) is not int:
        raise ValueError("bad generation")
    facts["generation"] = generation


def _policy(root, facts):
    p = _read(root / "policy.json")
    if (p["timezone"] != "America/New_York" or p["start_hour"] != 16 or p["end_hour"] != 8
            or p["automatic_candidate_promotion"] is not False or p["rtx5090_automatic_allocation"] is not False):
        facts["holds"].append("Lab schedule or automatic actions conflict with policy")
    for field, key in (("minutes", "max_experiment_minutes"), ("job_gib", "max_download_gib"),
                       ("nightly_gib", "max_nightly_download_gib"), ("reserve", "restore_reserve_minutes"),
                       ("disk", "minimum_free_disk_percent")):
        n = p[key]
        if type(n) is not int or n < 0 or (field == "reserve" and n > 480):
            raise ValueError("bad policy limit")
        facts["limits"][field] = (max if field in ("disk", "reserve") else min)(n, DEFAULTS[field])


def _nodes(seq, size):
    if (not isinstance(seq, list) or len(seq) != size or not all(
            isinstance(n, str) and ID.fullmatch(n) for n in seq) or len(set(seq)) != size):
        raise ValueError("invalid node set")
    return set(seq)


def _topology(root, options, facts, now):
    inv = _read(root / "inventory.json")
    groups = inv["groups"]
    if (inv["commissioned"] is not True or inv["head"]["control_independent"] is not True
            or not all(inv["commissioning_evidence"].get(k) for k in EVIDENCE)
            or set(groups) != {"A", "B"} or not all(g["restore_recipe"] and g["model_id"] for g in groups.values())):
        facts["holds"].append("Commissioning or recovery evidence incomplete")
    a, b = (_nodes(groups[k]["nodes"], 4) for k in ("A", "B"))
    if a & b or len({node.casefold() for node in a | b}) != 8:
        raise ValueError("overlapping groups")
    protected = _nodes(options["protected"], len(options["protected"]))
    if protected not in (a, b, a | b):
        raise ValueError("unknown production membership")
    facts["identity"] = hashlib.sha256(json.dumps([options, groups, facts["generation"]],
                                                sort_keys=True).encode()).hexdigest()
    facts["protected"] = len(protected)
    if len(protected) == 8:
        facts["holds"].append("TP8 protected · no independent TP4")
        return
    # Only fresh, independently collected per-node facts can establish spare capacity.
    health = _read(config.home() / "research-health.json")
    ts = health["observed"]
    if (type(ts) not in (int, float) or not 0 <= now - ts <= 120 or
            type(health["generation"]) is not int or health["generation"] != facts["generation"]
            or health["restorable"] is not True
            or set(health["nodes"]) != a | b):
        raise ValueError("stale or incomplete health")
    for node, v in health["nodes"].items():
        if (v["healthy"] is not True or v["owner"] != ("production" if node in protected else "free")
                or not all(type(v[k]) in (int, float) and math.isfinite(v[k]) and v[k] >= minimum
                           for k, minimum in (("free_gib", 8), ("disk_percent", facts["limits"]["disk"])))
                or v["disk_percent"] > 100):
            raise ValueError("unhealthy or occupied")
    facts["spare"] = 4


@lru_cache(maxsize=1)
def _candidates(path, signature):
    # Large queue histories are parsed only when the file changes. Never pass
    # hypotheses, notes, scripts, sources or unstructured costs to an agent.
    rows = _read(path, 32 * 1024 * 1024)["candidates"]
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("bad queue")
    items = {}
    for row in rows:
        key, score = row["id"], row["score"]["total"]
        if not ID.fullmatch(key) or key in items or type(score) is not int or not 0 <= score <= 100:
            raise ValueError("invalid candidate")
        items[key] = dict(id=key, score=score, source="screening")
    return list(items.values())


def observe(options, now):
    root = Path.home() / ".local" / "share" / "advance-local-ai"
    facts = dict(holds=[], limits=DEFAULTS.copy(), controller="unknown", watchdog=False, serving=False,
                 protected=None, spare=0, outcomes={}, candidates=[], generation=None)
    if options.get("mode") != "observe":
        facts["holds"].append("Invalid observer configuration")
        return facts
    watchdog, service = options.get("watchdog_unit"), options.get("production_unit")
    facts["watchdog"] = _active(watchdog)
    facts["serving"] = watchdog != service and _active(service)
    if not facts["watchdog"]:
        facts["holds"].append("Independent watchdog unavailable")
    if not facts["serving"]:
        facts["holds"].append("Production service unconfirmed")
    for fn, message in ((_controller, "Controller state unavailable"), (_policy, "Policy unavailable")):
        try:
            fn(root, facts)
        except ERRORS:
            facts["holds"].append(message)
    try:
        _topology(root, options, facts, now)
    except ERRORS:
        facts["holds"].append("Ownership, health or recovery unverified")
    try:
        path = root / "queue.json"
        info = path.stat()
        facts["candidates"] = _candidates(path, (info.st_ino, info.st_mtime_ns, info.st_size))
    except ERRORS:
        facts["holds"].append("Screening queue unavailable")
    return facts
