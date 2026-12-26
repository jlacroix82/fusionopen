"""Local web dashboard (stdlib only). Binds to 127.0.0.1.

Read endpoints are open on localhost; every action needs the per-launch token
that is embedded in the page, so other local web pages can't trigger runs.
"""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, quote, urlparse

from . import features
from . import (artifacts, audit, briefing, config, coordinator, desktops, director, engine, evidence, fleet,
               gpu, hardware, inventory, ledger, objectives, schedule, studio, team, visual, worktree)
from .adapters import cli_agent

TOKEN = secrets.token_urlsafe(24)


def state() -> dict:
    cfg = config.load()
    workers = []
    for n, w in cfg.workers.items():
        row = {"name": n, "type": w.type, "tier": w.tier, "enabled": w.enabled,
               "director": director.eligible(w), "vision": director.vision(cfg, w),
               "pool": w.pool, "units": w.units, "cooling": ledger.cooling(n), "detail": w.model or w.preset}
        if w.type == "cli":
            row["installed"] = cli_agent.is_installed(w)
            row["transport"] = w.transport
            row["requires"] = w.requires
            row["hardware_issue"] = hardware.local_issue(w)
        row["proposals"] = bool(w.enabled and w.type == "api" and w.pool and
                                cfg.providers.get(w.provider, {}).get("kind") == "loopback")
        workers.append(row)
    return {
        "features": features.report(),
        "orchestrator": cfg.orchestrator,
        "workers": workers,
        "projects": [{"name": p.name, "path": str(p.path), "test": p.test, "isolation": p.isolation,
                      "workers": list(cfg.enabled_workers(p))} for p in cfg.projects.values()],
        "queue": coordinator.snapshot(),
        "studios": studio.listing(),
        "team": team.snapshot(),
        "storage": artifacts.status(),
        "artifacts": artifacts.listing(),
        "endpoint": json.loads(ledger.kv_get("worker_endpoint") or "null"),
        "objectives": objectives.listing(),
        "resources": inventory.listing(),
        "desktops": desktops.listing(),
        "gpus": gpu.listing(),
        "hardware": {"systems": hardware.SYSTEMS, "arches": hardware.ARCHES, "tools": hardware.TOOLS},
        "video_sampling": bool(shutil.which("ffmpeg")),
        "visual_enabled": visual.available(),
        "inbox": ledger.inbox(),
        "runs": ledger.list_runs(30),
        "cooldowns": ledger.cooldowns(),
        "schedules": schedule.load(),
        "audit": audit.tail(40),
    }


def _start_task(body: dict) -> dict:
    workers = [w.strip() for w in (body.get("workers") or "").split(",") if w.strip()] or None
    rid = coordinator.request(config.load(), body["task"], body.get("project") or None,
                              workers=workers, effort=body.get("effort") or None,
                              pattern=body.get("pattern") or None, key=body.get("key"),
                              lane=body.get("lane", "interactive"))
    return {"started": True, "id": rid, "plan": coordinator.get(rid)["plan"]}


class Handler(BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        if self.headers.get("Host", "").split(":")[0].lower() not in ("localhost", "127.0.0.1"):
            self.send_error(403)
            return False
        return True

    def _send(self, code: int, payload, ctype="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, default=str).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _reject_token(self):
        # Reply before touching the body. Closing with unread POST data can
        # reset the connection on Windows and hide the 403 from the client.
        self.close_connection = True
        self._send(403, {"error": "bad token"})
        deadline = time.monotonic() + 0.2
        try:
            remaining = int(self.headers.get("content-length") or 0)
            while 0 < remaining <= 1_000_000:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    break
                self.connection.settimeout(wait)
                chunk = self.rfile.read1(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass  # Discard only. Never parse or dispatch a rejected request.

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/":
                html = resources.files("fusionopen").joinpath("dashboard.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
            if path in ("/dashboard.css", "/dashboard.js", "/companion_owner.js", "/inference.js",
                        "/inference.css", "/research.js", "/research.css", "/readiness.js", "/traces.js"):
                data = resources.files("fusionopen").joinpath(path[1:]).read_bytes()
                return self._send(200, data, "text/css" if path.endswith("css") else "text/javascript")
            if path == "/api/state":
                return self._send(200, state())
            if path.startswith("/api/studio/"):
                return self._send(200, studio.report(path.rsplit("/", 1)[1]))
            if path == "/api/briefing":
                return self._send(200, {"live": briefing.report(), "daily": briefing.latest()})
            if path.startswith("/api/team/request/"):
                return self._send(200, team.read(path.rsplit("/", 1)[1]))
            if path.startswith("/api/handoff/"):
                return self._send(200, objectives.handoff(path.rsplit("/", 1)[1]))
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
        if self.path == "/api/export" and self.headers.get_content_type() == "application/x-www-form-urlencoded":
            try:
                n = int(self.headers.get("content-length") or 0)
                if not 0 < n < 1024:
                    raise ValueError("invalid download form")
                fields = parse_qs(self.rfile.read(n).decode())
                if fields.get("token") != [TOKEN]:
                    return self._send(403, {"error": "bad token"})
                row = artifacts.export(fields["id"][0])
                if row["kind"] == "source":
                    raise ValueError("source snapshots are private")
                with ledger.db() as db:
                    path = artifacts._blob(artifacts._root(db), row["digest"])
                stream = path.open("rb")
            except (ValueError, OSError, KeyError) as exc:
                return self._send(400, {"error": str(exc)})
            with stream:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(row["size"]))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(row["name"], safe=""))
                self.end_headers()
                shutil.copyfileobj(stream, self.wfile)
            return
        if self.headers.get("x-fusionopen-token") != TOKEN:
            return self._reject_token()
        path = urlparse(self.path).path
        try:
            n = int(self.headers.get("content-length") or 0)
            if not 0 <= n <= 1_000_000:
                raise ValueError("invalid request length")
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected an object")
            if path == "/api/features":
                return self._send(200, features.change(**body))
            if path.startswith("/api/trace/"):
                from . import traces
                actions = {"report": traces.report, "replay": traces.replay, "dataset": traces.dataset}
                return self._send(200, actions[path.removeprefix("/api/trace/")](**body))
            if path.startswith("/api/readiness/"):
                from . import readiness
                actions = {"audit": readiness.audit, "preview": readiness.preview,
                           "apply": readiness.apply, "suggestions": readiness.suggestions}
                return self._send(200, actions[path.removeprefix("/api/readiness/")](**body))
            if path.startswith("/api/companion/"):
                from . import companion, desk, inference, insights, mobile, research
                if path == "/api/companion/research":
                    return self._send(200, research.status(body.get("project")))
                if path == "/api/companion/mark":
                    return self._send(200, mobile.frame(**body), "image/png")
                methods = {"access": companion.owner, "issue": companion.issue, "revoke": companion.revoke,
                           "publish": companion.publish, "withdraw": companion.withdraw,
                           "models": insights.report, "inference": inference.plan,
                           "specialists": insights.listing, "add": insights.create,
                           "remove": insights.remove, "queue": insights.queue,
                           "activity": desk.activity, "talk": desk.talk, "session": desk.session,
                           "ask": desk.ask, "answer": desk.answer, "reply": mobile.reply}
                return self._send(200, methods[path.removeprefix("/api/companion/")](**body))
            if path == "/api/gpu/plan":
                return self._send(200, gpu.plan(**body))
            if path == "/api/gpu/assign":
                if not body.get("expected"):
                    raise ValueError("preview a GPU assignment first")
                return self._send(200, gpu.assign(**body))
            if path == "/api/gpu/benchmark":
                return self._send(200, gpu.benchmark(body["name"]))
            if path == "/api/gpu/manage":
                if body["action"] not in ("enable", "disable", "cancel"):
                    raise ValueError("use the owner CLI for workstation recovery")
                return self._send(200, gpu.manage(**body))
            if path == "/api/desktop/register":
                return self._send(200, {"name": desktops.import_profile(body["name"])})
            if path == "/api/desktop/reserve":
                return self._send(200, desktops.reserve(**body))
            if path == "/api/desktop/release":
                return self._send(200, desktops.release(body["name"], body["lease"]))
            if path == "/api/desktop/manage":
                if body["action"] not in ("enable", "disable"):
                    raise ValueError("use the local CLI to change credentials")
                return self._send(200, desktops.manage(body["name"], body["action"]))
            if path == "/api/qa/frame":
                return self._send(200, visual.frame(**body), "image/png")
            if path.startswith("/api/qa/"):
                methods = {"capture": desktops.capture, "sample": visual.sample_file,
                           "compare": visual.compare, "review": visual.review}
                return self._send(200, {"result": methods[path.removeprefix("/api/qa/")](**body)})
            if path.startswith("/api/studio/"):
                from . import continuity, swarm

                operations = {
                    "launch": swarm.launch, "hold": swarm.pause, "close": swarm.close, "select": swarm.select,
                    "checkpoint": continuity.checkpoint, "lesson": continuity.lesson, "link": continuity.link,
                    "compare": continuity.pair, "judge": continuity.judge,
                }
                if path == "/api/studio/preview":
                    data, kind = continuity.preview(body["pid"], body["side"])
                    return self._send(200, data, kind)
                if path == "/api/studio/prepare":
                    allowed = {"board", "worker", "minutes", "adaptive", "tester", "max_tokens", "parallel"}
                    if set(body) - allowed:
                        raise ValueError("unknown preparation option")
                    return self._send(200, swarm.prepare(**body))
                op = path.removeprefix("/api/studio/")
                if op in operations:
                    return self._send(200, {"result": operations[op](**body)})
            if path == "/api/studio/create":
                return self._send(200, {"id": studio.create(**body)})
            if path == "/api/studio/add":
                return self._send(200, {"id": studio.add(**body)})
            if path == "/api/studio/pause":
                studio.pause(body["board"])
                return self._send(200, studio.report(body["board"]))
            if path == "/api/studio/start":
                studio.start(body["board"])
                return self._send(200, studio.report(body["board"]))
            if path.startswith("/api/quality/"):
                from . import quality
                methods = {"available": quality.available, "scan": quality.scan, "history": quality.history, "report": quality.report,
                           "check": quality.check, "propose": quality.propose}
                return self._send(200, methods[path.removeprefix("/api/quality/")](**body))
            if path == "/api/evidence/status":
                return self._send(200, evidence.status(body["name"]) if body.get("name") else evidence.names())
            if path == "/api/evidence/compare":
                return self._send(200, evidence.compare(body["name"], body["baseline"], body["candidate"]))
            if path == "/api/evidence/verify":
                return self._send(200, evidence.verify(body["name"], body["build"]))
            if path == "/api/evidence/frame":
                data = evidence.frame(body["name"], body["build"], body["index"], body["sha256"])
                return self._send(200, data, "image/png")
            cfg = config.load()
            if path == "/api/cluster":
                from . import cluster
                cluster.configure(**body)
                return self._send(200, {"ok": True})
            if path == "/api/team/pool":
                fleet.set_pool(**body)
                return self._send(200, {"ok": True})
            if path == "/api/team/draft":
                return self._send(200, {"id": team.draft(**body)})
            if path == "/api/hardware/plan":
                return self._send(200, team.hardware_plan(**body))
            if path == "/api/team/brief":
                return self._send(200, team.brief(**body))
            if path == "/api/team/remember":
                return self._send(200, {"id": team.remember(**body)})
            if path in ("/api/team/decide", "/api/team/approve", "/api/team/revoke", "/api/team/note"):
                fn = {"/api/team/decide": team.decide, "/api/team/approve": team.approve,
                      "/api/team/revoke": team.revoke, "/api/team/note": team.decide_note}[path]
                fn(**body)
                return self._send(200, {"ok": True})
            if path == "/api/objective":
                return self._send(200, {"id": objectives.create(**body)})
            if path == "/api/objective/start":
                return self._send(200, {"id": objectives.start(body["id"], body.get("extra_steps", 0),
                                                               body.get("minutes", 60),
                                                               followup_files=body.get("followup_files"),
                                                               visual=body.get("visual", False))})
            if path == "/api/objective/correct":
                return self._send(200, {"id": objectives.correct(body["id"], body["run_id"],
                                                                 body["revision"], body["files"])})
            if path == "/api/objective/pause":
                objectives.pause(body["id"], body["paused"])
                return self._send(200, {"ok": True})
            if path == "/api/objective/proposal":
                objectives.decide_proposal(body["id"], body["task"], body["approve"])
                return self._send(200, {"ok": True})
            if path == "/api/queue/pause":
                coordinator.pause(body["paused"])
                return self._send(200, {"ok": True})
            if path == "/api/queue/cancel":
                coordinator.cancel(body["id"])
                return self._send(200, {"ok": True})
            if path.startswith("/api/edge/"):
                from . import onboarding
                if path == "/api/edge/worker":
                    return self._send(200, onboarding.worker(), "application/octet-stream")
                methods = {"invite": onboarding.issue, "cancel": onboarding.cancel, "status": onboarding.status}
                return self._send(200, methods[path.removeprefix("/api/edge/")](**body))
            if path.startswith("/api/registry/"):
                from . import registry
                methods = {"list": registry.listing, "save": registry.save, "remove": registry.remove,
                           "observe": registry.observe}
                return self._send(200, methods[path.removeprefix("/api/registry/")](**body))
            if path == "/api/resource":
                return self._send(200, {"id": inventory.save(**body)})
            if path == "/api/resource/remove":
                inventory.remove(body["id"])
                return self._send(200, {"ok": True})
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
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as e:
            return self._send(400, {"error": str(e)})


class DashboardServer(ThreadingHTTPServer):
    def serve_forever(self, poll_interval=0.5):
        runner = coordinator.Runner()
        runner.start()
        try:
            super().serve_forever(poll_interval)
        finally:
            runner.stop_event.set()
            runner.join()


def make_server(port: int = 8765) -> ThreadingHTTPServer:
    return DashboardServer(("127.0.0.1", port), Handler)


def serve(port: int = 8765, with_scheduler: bool = True) -> None:
    sched = None
    if with_scheduler:
        sched = schedule.Scheduler(standalone=False)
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
