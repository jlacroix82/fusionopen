"""Append-only audit trail: every run, attempt, verdict, merge and policy decision."""

from __future__ import annotations

import json
import threading
import time

from .config import home

_lock = threading.Lock()


def log(event: str, **fields) -> None:
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields}
    home().mkdir(parents=True, exist_ok=True)
    with _lock, open(home() / "audit.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def tail(n: int = 50, run_id: str | None = None) -> list[dict]:
    p = home() / "audit.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if run_id and rec.get("run_id") != run_id:
            continue
        out.append(rec)
    return out[-n:]
