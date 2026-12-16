"""Scheduled runs: 5-field cron expressions in ~/.fusionopen/schedules.yaml.

Unattended runs follow the same rules as any other: work lands on a branch, hard
floors apply, and only a project's own auto-merge rules can merge without you.
Everything else waits in the inbox.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
import uuid

import yaml

from . import audit, config, coordinator, engine
from .orchestrator import make_plan


def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b or step < 1:
            raise ValueError(f"cron field {spec!r} out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> tuple[set[int], ...]:
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("cron needs 5 fields: minute hour day-of-month month day-of-week")
    m, h, dom, mon, dow = parts
    dows = {d % 7 for d in _field(dow, 0, 7)}  # 0 and 7 are Sunday
    return _field(m, 0, 59), _field(h, 0, 23), _field(dom, 1, 31), _field(mon, 1, 12), dows


def matches(expr: str, when: dt.datetime) -> bool:
    m, h, dom, mon, dow = parse_cron(expr)
    cron_dow = (when.weekday() + 1) % 7  # Python Monday=0 -> cron Monday=1
    return when.minute in m and when.hour in h and when.day in dom and when.month in mon and cron_dow in dow


def _path():
    return config.home() / "schedules.yaml"


def load() -> list[dict]:
    p = _path()
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("schedules", []) if p.exists() else []


def save(items: list[dict]) -> None:
    config.home().mkdir(parents=True, exist_ok=True)
    _path().write_text(yaml.safe_dump({"schedules": items}, sort_keys=False), encoding="utf-8")


def add(cron: str, task: str, project: str, effort: str | None = None, pattern: str | None = None,
        workers: list[str] | None = None) -> dict:
    parse_cron(cron)
    cfg = config.load()
    if project not in cfg.projects:
        raise ValueError(f"unknown project {project}")
    item = {"id": uuid.uuid4().hex[:6], "cron": cron, "task": task, "project": project, "enabled": True}
    for k, v in (("effort", effort), ("pattern", pattern), ("workers", workers)):
        if v:
            item[k] = v
    items = load()
    items.append(item)
    save(items)
    audit.log("schedule_added", **item)
    return item


def remove(sid: str) -> bool:
    items = load()
    keep = [i for i in items if i["id"] != sid]
    save(keep)
    if len(keep) != len(items):
        audit.log("schedule_removed", id=sid)
    return len(keep) != len(items)


def run_one(item: dict) -> engine.Outcome:
    cfg = config.load()
    project = cfg.projects[item["project"]]
    plan = make_plan(cfg, item["task"], project, effort=item.get("effort"), pattern=item.get("pattern"),
                     workers=item.get("workers"))
    audit.log("schedule_fired", id=item["id"], project=item["project"])
    return coordinator.run_now(cfg, plan, project, item["task"], lane="batch")


def due(now: dt.datetime) -> list[dict]:
    return [i for i in load() if i.get("enabled", True) and matches(i["cron"], now)]


class Scheduler(threading.Thread):
    """Persist due occurrences. In service mode the coordinator handles all dispatch."""

    def __init__(self, standalone=True):
        super().__init__(daemon=True)
        self.standalone = standalone
        self.running: set[str] = set()
        self.stop_event = threading.Event()

    def tick(self, now: dt.datetime, *, submit_only=False) -> list[str]:
        started = []
        for item in due(now):
            try:
                cfg = config.load()
                project = cfg.projects[item["project"]]
                plan = make_plan(cfg, item["task"], project, effort=item.get("effort"),
                                 pattern=item.get("pattern"), workers=item.get("workers"))
                rid = coordinator.submit(cfg, plan, project, item["task"],
                                         occurrence=(item["id"], now.isoformat(timespec="minutes")))
            except Exception as exc:
                audit.log("schedule_error", id=item["id"], error=str(exc))
                continue
            if not rid:
                audit.log("schedule_skipped", id=item["id"], why="duplicate or previous run still active")
                continue
            started.append(item["id"])
            audit.log("schedule_fired", id=item["id"], run_id=rid)
            if submit_only:
                continue
            self.running.add(item["id"])

            def go(it=item, job_id=rid):
                try:
                    if job := coordinator.claim(job_id):
                        coordinator.perform(job)
                except Exception as e:  # noqa: BLE001 - logged, scheduler keeps going
                    audit.log("schedule_error", id=it["id"], error=f"{type(e).__name__}: {e}")
                finally:
                    self.running.discard(it["id"])

            threading.Thread(target=go, daemon=True).start()
        return started

    def run(self):
        runner = coordinator.Runner()
        if self.standalone:
            runner.start()
        last = None
        try:
            while not self.stop_event.is_set():
                now = dt.datetime.now().replace(second=0, microsecond=0)
                if now != last:
                    last = now
                    self.tick(now, submit_only=True)
                self.stop_event.wait(5)
        finally:
            runner.stop_event.set()
