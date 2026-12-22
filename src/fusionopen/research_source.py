"""Opt-in, append-only monitoring of one owner-selected Swarm file per project."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path

from . import audit, config, inference, inference_replay, ledger


def pin(path):
    p = Path(path).expanduser().absolute()
    if os.name == "nt" and p.drive.startswith("\\\\"):
        raise ValueError("choose a local trace file")
    info = p.lstat()
    if not stat.S_ISREG(info.st_mode) or p.resolve(strict=True) != p:
        raise ValueError("choose the original regular trace file")
    stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    return p, json.dumps(stamp)


def prefix(data, n=None):
    """Keep wave order and canonicalize nested object keys, including individual outcomes."""
    rows = list(data.items())[:n]
    try:
        return hashlib.sha256(json.dumps(rows, sort_keys=True, allow_nan=False,
                                         separators=(",", ":")).encode()).hexdigest()
    except (RecursionError, ValueError, OverflowError):
        raise ValueError("invalid trace values") from None


def save(db, project, scope, worker, route, summary, recorded):
    study = summary["study"]
    compact = {k: v for k, v in summary.items() if k != "study"}
    compact["study_key"] = study["digest"]
    db.execute("insert or replace into research_studies values(?,?,?,?,?,?,?)",
               (project, scope, worker, route, study["digest"], recorded, json.dumps(study)))
    db.execute("""delete from research_studies where project=? and rowid not in
                  (select rowid from research_studies where project=? order by recorded desc,rowid desc limit 8)""",
               (project, project))
    db.execute("insert or replace into inference_replays values(?,?,?,?,?,?)",
               (project, scope, worker, route, recorded, json.dumps(compact)))


def _bound(row):
    cfg = config.load()
    p = cfg.projects.get(row["project"])
    if not p or inference.binding(p) != row["binding"]:
        return False
    w = inference._workers(cfg, p).get(row["worker"])
    return bool(w and w.pool and inference.identity(cfg, w) == row["route"]
                and inference._local(cfg.providers[w.provider]))


def _load(row):
    if not _bound(row):
        return "route changed", None
    path, stamp = pin(row["path"])
    # Upgrade only a followed source after checking the original full prefix.
    from . import research_study
    with ledger.db() as db:
        saved = db.execute("""select json_extract(summary,'$.version') from research_studies
            where project=? and binding=? and worker=? and route=? order by recorded desc,rowid desc limit 1""",
            (row["project"], row["binding"], row["worker"], row["route"])).fetchone()
    upgrade = bool(saved and saved[0] < research_study.VERSION)
    if not upgrade and stamp == row["stamp"] and row["state"] == "current":
        return "current", None
    data = inference_replay.read(path)
    if len(data) < row["waves"] or prefix(data, row["waves"]) != row["prefix"]:
        return "history changed", None
    if len(data) == row["waves"] and not upgrade:
        return "current", (stamp, row["prefix"], None)
    summary = inference_replay.evaluate(data, row["slots"])
    if pin(path)[1] != stamp:
        return "file changing", None
    return "current", (stamp, prefix(data), summary)


def refresh():
    """Check the least recently sampled source. Parse and run the study outside write locks."""
    with ledger.db() as db:
        row = db.execute("select * from research_sources order by checked, project limit 1").fetchone()
    if not row:
        return None
    try:
        state, update = _load(row)
    except (OSError, ValueError, RuntimeError, OverflowError, RecursionError):
        state, update = "incomplete or unavailable", None
    with ledger.db(write=True) as db:
        prior = db.execute("select * from research_sources where project=?", (row["project"],)).fetchone()
        if prior != row:
            return None  # Concurrent import, removal or successful refresh.
        now = time.time()
        if update:
            stamp, digest, summary = update
            try:
                if pin(row["path"])[1] != stamp or not _bound(row):
                    state = "file or route changed"
            except (OSError, RuntimeError, ValueError):
                state = "incomplete or unavailable"
            if state == "current":
                if summary:
                    save(db, row["project"], row["binding"], row["worker"], row["route"], summary, now)
                db.execute("update research_sources set stamp=?, prefix=?, waves=? where project=?",
                           (stamp, digest, summary["wave_count"] if summary else row["waves"], row["project"]))
        db.execute("update research_sources set state=?,checked=? where project=?", (state, now, row["project"]))
    return state


def unfollow(project):
    with ledger.db(write=True) as db:
        removed = db.execute("delete from research_sources where project=?", (project,)).rowcount
    return dict(project=project, removed=bool(removed))


def background():
    try:
        refresh()
    except Exception as exc:
        audit.log("research_source_error", error=type(exc).__name__)
    try:
        from . import learning
        learning.follow_once()
    except Exception as exc:
        audit.log("learning_refresh_error", error=type(exc).__name__)
