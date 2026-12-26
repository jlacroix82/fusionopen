"""Owner-registered, read-only experiment sources and comparable build evidence."""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
import struct
import time
from pathlib import Path

from . import features
from . import ledger, scope

MB = 1024 * 1024
LABEL = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(value):
    require(type(value) in (float, int) and abs(value) <= 1e15 and math.isfinite(value),
            "expected a finite measurement")
    return value


def identifier(value):
    require(type(value) is int and 1 <= value <= 999999, "invalid build number")
    return value


def label(value):
    require(isinstance(value, str) and LABEL.fullmatch(value), "invalid evidence label")
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(data, sha, what):
    require(digest(data) == sha, what + " digest mismatch")


def decode(raw):
    def invalid(_):
        raise ValueError("nonfinite number")
    try:
        return json.loads(raw, object_pairs_hook=scope._unique, parse_constant=invalid)
    except (ValueError, RecursionError):
        raise ValueError("invalid or incomplete evidence document") from None


def png(data):
    require(45 <= len(data) <= 8 * MB and data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
            and data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")
            and all(0 < x <= 8192 for x in struct.unpack(">II", data[16:24])), "invalid frame")
    return data


class Source:
    """Adapters can read bounded regular files only. Tool callers never supply paths."""
    def __init__(self, name, folder, kind, frames):
        self.name = label(name)
        self.root = Path(folder)
        self.kind, self.frames = kind, bool(frames)
        self.index = {}
        self.status = {}
        self._events = None
        if kind == "godot-race":
            features.require("game_evidence")
            from . import race_evidence
            race_evidence.index(self)
        else:
            require(kind == "portable", "unsupported experiment format")
            doc = self.read("experiment.json")
            require(doc["schema"] == 1, "unsupported experiment schema")
            for item in doc["builds"]:
                self.add(item["build"], item)
            self.status = {"phase": str(doc["phase"])[:120], "updated": str(doc["updated"])[:64]}

    def path(self, name):
        scope.paths([name])
        p = self.root
        for part in name.split("/"):
            p = p / part
            require(not p.is_symlink(), "links are not evidence")
        require(p.is_file() and p.resolve().is_relative_to(self.root), "missing or unsafe evidence file")
        return p

    def raw(self, name, limit=MB):
        with self.path(name).open("rb") as stream:
            data = stream.read(limit + 1)
        require(len(data) <= limit, "oversized evidence file")
        return data

    def read(self, name):
        return decode(self.raw(name))

    def add(self, build, item):
        require(identifier(build) not in self.index, "duplicate build")
        require(isinstance(item["sha256"], str) and re.fullmatch("[a-f0-9]{64}", item["sha256"]),
                "invalid artifact digest")
        self.index[build] = item

    def status_view(self):
        builds = sorted(self.index)
        return self.status | {"experiment": self.name, "format": self.kind, "builds": builds,
                              "latest": builds[-1] if builds else None, "local_frames": self.frames,
                              "status_source": "producer", "observed_at": time.time()}

    def verify(self, build):
        build = identifier(build)
        require(build in self.index, "unknown or unfinished build")
        item = self.index[build]
        if self.kind == "godot-race":
            from . import race_evidence
            record = race_evidence.verify(self, build, item)
        else:
            record = _portable(self, build, item)
        return {"experiment": self.name, "build": build, "sha256": item["sha256"],
                "verification": "cross-checked", "rerun": False, "visual_judgment": False, **record}


def metric(value, unit, protocol, samples, aggregation="value"):
    require(type(samples) is int and 1 <= samples <= 10**9, "invalid sample count")
    return {"value": number(value), "unit": label(unit), "protocol": label(protocol),
            "samples": samples, "aggregation": label(aggregation)}


def _portable(src, build, item):
    base = f"builds/{build}/"
    check(src.raw(base + "artifact", 64 * MB), item["sha256"], "artifact")
    raw = src.raw(base + "measurements.json")
    check(raw, item["measurements_sha256"], "measurement")
    data = decode(raw)
    require(identifier(data["build"]) == build and data["sha256"] == item["sha256"], "build binding mismatch")
    require(1 <= len(item["metrics"]) <= 32 and set(data["series"]) == set(item["metrics"]),
            "missing or unexpected measurements")
    result = {}
    for name, series in data["series"].items():
        values = series["values"]
        require(isinstance(values, list) and 1 <= len(values) <= 10000, "invalid measurement series")
        values = [number(v) for v in values]
        op = series["aggregation"]
        funcs = {"mean": statistics.mean, "sum": sum, "min": min, "max": max, "median": statistics.median}
        require(op in funcs, "unknown aggregation")
        value = funcs[op](values)
        require(math.isclose(value, number(item["metrics"][name]), rel_tol=1e-9, abs_tol=1e-9),
                "measurement mismatch")
        result[label(name)] = metric(value, series["unit"], series["protocol"], len(values), op)
    frames = data.get("frames", [])
    require(isinstance(frames, list) and len(frames) <= 8, "invalid frame list")
    for i, sha in enumerate(frames):
        check(png(src.raw(base + f"frame-{i}.png", 8 * MB)), sha, "frame")
    return {"metrics": result, "frame_digests": frames, "checks": ["artifact", "measurement series", "aggregates"]}


def _read(fn):
    try:
        return fn()
    except (OSError, KeyError, IndexError, AttributeError, TypeError, OverflowError, RecursionError):
        raise ValueError("missing, unreadable or malformed experiment evidence") from None


def register(name, folder, kind="portable", frames=False):
    """CLI-only trust decision. Repointing a name would change the meaning of past reviews."""
    root = str(Path(folder).expanduser().resolve(strict=True))
    src = _read(lambda: Source(name, root, kind, frames))
    with ledger.db(write=True) as db:
        if kind == "godot-race":
            features.require("game_evidence", db)
        previous = db.execute("select folder,format,frames from experiments where name=?", (name,)).fetchone()
        require(not previous or tuple(previous) == (root, kind, int(frames)), "experiment name already in use")
        db.execute("insert or ignore into experiments values(?,?,?,?)", (name, root, kind, int(frames)))
    return src.status_view()


def names():
    with ledger.db() as db:
        return [r[0] for r in db.execute("select name from experiments where format!='godot-race' or ? order by name",
                                         (features.enabled("game_evidence", db),))]


def source(name):
    with ledger.db() as db:
        row = db.execute("select * from experiments where name=?", (label(name),)).fetchone()
    require(row, "unknown experiment")
    return _read(lambda: Source(*row))


def status(name):
    result = source(name).status_view()
    with ledger.db() as db:
        result["evaluations"] = [dict(r) for r in db.execute("""
            select s.objective,s.baseline,s.candidate,s.challenged,o.state,o.planner,r.model,
              json_extract(r.evidence,'$.evaluation.matched') matched,
              json_extract(r.evidence,'$.evaluation.total') total,
              json_extract(r.decision,'$.assessment') assessment
            from review_sources s join objectives o on o.id=s.objective
            left join director_reviews r on r.objective=s.objective
            where s.experiment=? order by o.created desc limit 12""", (name,))]
    return result


def verify(name, build):
    return _read(lambda: source(name).verify(build))


def compare(name, baseline, candidate):
    require(identifier(baseline) < identifier(candidate), "choose an earlier baseline")
    src = source(name)
    old, new = _read(lambda: (src.verify(baseline), src.verify(candidate)))
    return comparison(old, new)


def comparison(old, new):
    """Compare records already verified by the same source."""
    deltas, withheld = {}, []
    for key in sorted(old["metrics"].keys() | new["metrics"].keys()):
        a, b = old["metrics"].get(key), new["metrics"].get(key)
        if not a or not b or (a | {"value": 0}) != (b | {"value": 0}):
            withheld.append(key)
            continue
        deltas[key] = round(b["value"] - a["value"], 8)
    return {"baseline": old, "candidate": new, "deltas": deltas, "incomparable": withheld,
            "interpretation": "Matched measurement protocols only. A difference alone cannot establish its cause."}


def visual(name, build):
    src = source(name)
    data = _read(lambda: src.verify(build))
    return {key: data[key] for key in ("build", "sha256", "verification", "frame_digests", "visual_judgment")} | {
        "local_frames": src.frames, "previews": data.get("previews", []),
        "producer_frame_checks": data.get("producer_frame_checks"),
        "note": "Hashes establish file identity. Review the actual frames locally before judging appearance."}


def frame(name, build, index, expected):
    src = source(name)
    require(src.frames and type(index) is int and index >= 0, "local frame access is disabled or index invalid")
    require(identifier(build) in src.index, "unknown build")
    if src.kind == "godot-race":
        from . import race_evidence
        require(index < len(race_evidence.SNAPS), "invalid frame index")
        path = race_evidence.frame_path(build, index)
    else:
        listed = _read(lambda: src.verify(build))["frame_digests"]
        require(index < len(listed) and listed[index] == expected, "unlisted or changed frame")
        path = f"builds/{build}/frame-{index}.png"
    raw = _read(lambda: png(src.raw(path, 8 * MB)))
    check(raw, expected, "frame")
    return raw
