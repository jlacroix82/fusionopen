"""Local web dashboard (stdlib only). Binds to 127.0.0.1.

Read endpoints are open on localhost; every action needs the per-launch token
that is embedded in the page, so other local web pages can't trigger runs.
"""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import urlparse

from . import audit, config, engine, ledger, schedule, worktree
from .adapters import cli_agent
from .orchestrator import make_plan

TOKEN = secrets.token_urlsafe(24)


def state() -> dict:
    cfg = config.load()
    workers = []
    for n, w in cfg.workers.items():
        row = {"name": n, "type": w.type, "tier": w.tier, "enabled": w.enabled,
               "cooling": ledger.cooling(n),
               "detail": w.model or w.preset or (Path(w.command[0]).name if w.command else "")}
        if w.type == "cli":
            row["installed"] = cli_agent.is_installed(w)
            row["transport"] = w.transport
        workers.append(row)
    return {
        "orchestrator": cfg.orchestrator,
        "workers": workers,
        "projects": [{"name": p.name, "path": str(p.path), "test": p.test} for p in cfg.projects.values()],
        "inbox": ledger.inbox(),
        "runs": ledger.list_runs(30),
        "cooldowns": ledger.cooldowns(),
        "schedules": schedule.load(),
        "audit": audit.tail(40),
    }


def _start_task(body: dict) -> dict:
    cfg = config.load()
    proj = cfg.projects.get(body.get("project") or "")
    workers = [w for w in (body.get("workers") or "").split(",") if w] or None
    plan = make_plan(cfg, body["task"], proj, effort=body.get("effort") or None,
                     pattern=body.get("pattern") or None, workers=workers)
    if plan.kind == "code" and proj is None:
        raise ValueError("code tasks need a project")
    threading.Thread(target=engine.execute, args=(cfg, plan, proj, body["task"]), daemon=True).start()
    return {"started": True, "plan": plan.__dict__}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload, ctype="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, default=str).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/":
                html = resources.files("fusionopen").joinpath("dashboard.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, state())
            if path.startswith("/api/run/"):
                return self._send(200, ledger.get_run(path.rsplit("/", 1)[1]) or {})
            if path.startswith("/api/diff/"):
                r = ledger.get_run(path.rsplit("/", 1)[1])
                if not r or not r.get("branch"):
                    return self._send(404, {"error": "no branch"})
                d = worktree.diff(config.load().projects[r["project"]], r["branch"])
                return self._send(200, {"diff": d[:300000]})
            return self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        if self.headers.get("x-fusionopen-token") != TOKEN:
            return self._send(403, {"error": "bad token"})
        path = urlparse(self.path).path
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        try:
            cfg = config.load()
            if path == "/api/accept":
                return self._send(200, {"out": engine.accept(cfg, body["run_id"], force=bool(body.get("force")))})
            if path == "/api/discard":
                engine.discard(cfg, body["run_id"])
                return self._send(200, {"ok": True})
            if path == "/api/task":
                return self._send(200, _start_task(body))
            if path == "/api/schedule":
                return self._send(200, schedule.add(body["cron"], body["task"], body["project"],
                                                    body.get("effort") or None))
            if path == "/api/schedule/remove":
                return self._send(200, {"removed": schedule.remove(body["id"])})
            return self._send(404, {"error": "not found"})
        except (RuntimeError, ValueError, KeyError) as e:
            return self._send(400, {"error": str(e)})


def make_server(port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(port: int = 8765, with_scheduler: bool = True) -> None:
    sched = None
    if with_scheduler:
        sched = schedule.Scheduler()
        sched.start()
    srv = make_server(port)
    print(f"FusionOpen dashboard on http://127.0.0.1:{port}" + (" (scheduler running)" if sched else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if sched:
            sched.stop_event.set()
        srv.server_close()
