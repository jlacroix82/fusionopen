"""Outbound device agent. The owner of this device controls what it can execute."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from getpass import getpass

import yaml

from . import artifacts, briefing, config, fleet, hardware, ledger, peer, relay, team, worktree


def _path(profile):
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", profile):
        raise ValueError("use a simple profile name")
    directory = config.home() / "devices"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory / (profile + ".json")


def _command(project, capability):
    path = config.home() / "runner.yaml"
    if not path.exists():
        raise ValueError("configure local adapters in runner.yaml first")
    commands = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    argv = commands.get(project, {}).get(capability)
    if not isinstance(argv, list) or not argv or not all(isinstance(v, str) and v for v in argv):
        raise ValueError("expected a local argument list for this project and capability")
    return argv


def _check_project(name):
    p = config.load_projects().get(name)
    if not p or not p.test or p.isolation != "worktree":
        raise ValueError("check requires a registered worktree project with a local test command")
    return p


def join(args):
    path = _path(args.profile)
    output = getattr(args, "output_name", "result.bin")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", output)
            or output.lower() in ("input.asset", "source.pack", "checkout")):
        raise ValueError("choose a plain result filename")
    tags = sorted({team._tag(c.strip()) for c in args.offer.split(",")})
    spec = fleet.spec(pool=getattr(args, "pool", ""), gpus=getattr(args, "gpus", 0),
                      ram_gb=getattr(args, "ram_gb", 0), models=getattr(args, "model", []))
    if getattr(args, "share_hardware", False):
        spec["hardware"] = hardware.inspect_host()
    for tag in tags:
        if tag in ("check", "sync-check"):
            _check_project(args.project)
        elif tag == "hermes":
            if not shutil.which("hermes") or not spec["models"]:
                raise ValueError("hermes requires its CLI on PATH and a local --model selection")
        elif tag != "probe":
            _command(args.project, tag)
    profile = dict(url=args.url, pin=args.pin, project=args.project,
                   spec=spec, provider=getattr(args, "provider", None), output_name=output,
                   capabilities=tags, token=secrets.token_hex(32))
    # Exclusive create also prevents a second join from replacing working credentials.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        try:
            result = relay.call(profile, "enroll", name=args.name, project=args.project, capabilities=tags, spec=spec)
            json.dump(profile | {"id": result["id"]}, f)
        except Exception:
            f.close()
            path.unlink(missing_ok=True)
            raise
    print(f"Device {result['id']} · confirm code {result['code']} with the owner within 10 minutes.",
          flush=True)
    if not args.enroll_only:
        run(args)


def _check(task):
    p = _check_project(task["project"])
    revision = worktree.revision(p)
    if revision != task["revision"]:
        return {"outcome": "failed", "evidence": "Local HEAD does not match the requested Git revision."}
    wt, branch = worktree.create(p, "check-" + secrets.token_hex(8), "runner", base=revision)
    try:
        status = subprocess.run(p.test, shell=True, cwd=wt, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1800)
        return {"outcome": "done" if status.returncode == 0 else "failed",
                "evidence": f"Project check exited {status.returncode} at {revision}."}
    finally:
        worktree.remove(p, wt, branch, delete_branch=True)


def perform(profile, task, turn, lease=None):
    tag = task["capability"]
    if task["project"] != profile["project"] or tag not in profile["capabilities"]:
        raise ValueError("outside this device profile")
    if tag == "probe":
        return {"outcome": "done", "evidence": team.proof(task, turn)}
    if tag == "check":
        return _check(task)
    if tag == "hermes":
        return peer.hermes(profile, task)
    if tag == "sync-check":
        return peer.sync_check(profile, task, dict(turn=turn, lease=lease), _check_project(task["project"]))
    # No remote argument substitution, environment variables, paths or shell fragments.
    argv = _command(profile["project"], tag)
    proc = subprocess.run(argv, input=json.dumps(task).encode(), capture_output=True, timeout=1800,
                          cwd=config.home())
    if proc.returncode or len(proc.stdout) > 32000:
        raise ValueError("invalid local adapter response")
    result = json.loads(proc.stdout)
    if not isinstance(result, dict) or result.get("outcome") not in ("done", "failed", "needs_input", "handoff"):
        raise ValueError("invalid adapter outcome")
    return {k: result[k] for k in ("outcome", "question", "evidence", "need", "criteria", "capability")
            if k in result}


def _pulse(profile, reference, stop):
    while not stop.wait(20):
        try:
            if relay.call(profile, "pulse", **reference)["state"] != "running":
                return
        except (PermissionError, ValueError):
            return
        except (OSError, http.client.HTTPException):
            continue


def _vitals():
    try:
        import psutil
    except ImportError:
        raise ValueError("--share-vitals requires the fusionopen[vitals] extra") from None
    sample = {"cpu": round(psutil.cpu_percent(interval=0.1))}
    try:
        battery = psutil.sensors_battery()
    except (AttributeError, NotImplementedError, OSError):
        battery = None
    if battery and 0 <= battery.percent <= 100:
        sample["battery"] = round(battery.percent)
        if battery.power_plugged is not None:
            sample["power"] = "plugged" if battery.power_plugged else "battery"
    return sample


def once(profile, *, share_vitals=False):
    def status():
        return {"vitals": _vitals()} if share_vitals else {}

    assignment = relay.call(profile, "poll", **status())
    if assignment["state"] != "reserved":
        return assignment["state"]
    ref = {k: assignment[k] for k in ("turn", "lease")}
    state = relay.call(profile, "launch", **ref, **status())["state"]
    if state != "running":
        return state
    stop = threading.Event()
    pulse = threading.Thread(target=_pulse, args=(profile, ref, stop), daemon=True)
    pulse.start()
    try:
        try:
            report = perform(profile, assignment["task"], **ref)
        except Exception as exc:
            detail = str(exc)[:200] if type(exc) is ValueError else type(exc).__name__
            report = {"outcome": "failed", "evidence": f"Local worker error ({detail})."}
        for retry in range(3):
            try:
                return relay.call(profile, "finish", **ref, report=report)["state"]
            except (OSError, http.client.HTTPException) as exc:
                if isinstance(exc, PermissionError) or retry == 2:
                    raise
                time.sleep(2)
    finally:
        stop.set()
        pulse.join(timeout=1)


def run(args):
    profile = json.loads(_path(args.profile).read_text(encoding="utf-8"))
    last = None
    while True:
        try:
            state = once(profile, share_vitals=getattr(args, "share_vitals", False))
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            if args.once:
                raise RuntimeError("worker endpoint unreachable") from exc
            state = "reconnecting"
        if state != last or state == "received":
            print(state, flush=True)
        if args.once:
            return
        last = state
        time.sleep(1 if state == "received" else 5)


def owner(args):
    op, rid = args.action, args.id
    if op == "status":
        data = team.snapshot() | {"endpoint": json.loads(ledger.kv_get("worker_endpoint") or "null")}
    elif op == "show":
        data = team.read(rid)
    elif op == "approve":
        team.approve(rid, getpass("Pairing code: ") if sys.stdin.isatty() else input())
        return
    elif op == "revoke":
        team.revoke(rid)
        return
    elif op in ("publish", "dismiss"):
        team.decide_note(rid, op == "publish")
        return
    elif op == "draft":
        data = {"id": team.draft(args.project, args.capability, args.need, args.criteria, target=args.target,
                                 run_id=args.run_id, objective=args.objective,
                                 requirements={k: getattr(args, k) for k in
                                               ("pool", "units", "gpus", "ram_gb", "model", "asset", "return_mb",
                                                "system", "arch", "threads", "tool")})}
    elif op == "brief":
        data = team.brief(args.project, args.query)
    elif op == "remember":
        data = {"id": team.remember(args.project, args.summary, args.source, args.technical)}
    else:
        team.decide(rid, op, args.answer, args.note)
        return
    print(json.dumps(data, indent=2))


def commands(sub: argparse._SubParsersAction):
    s = sub.add_parser("brief", help="work completed, provider estimates and pending decisions")
    s.add_argument("--hours", type=int, default=24)
    s.add_argument("--latest", action="store_true", help="show last saved 07:00 local briefing")
    s.set_defaults(fn=lambda a: print(ledger.dumps(briefing.latest() if a.latest else briefing.report(a.hours))))
    s = sub.add_parser("pool", help="set total and externally reserved shared capacity")
    s.add_argument("name")
    s.add_argument("capacity", type=int)
    s.add_argument("--reserved", type=int, default=0)
    s.set_defaults(fn=lambda a: fleet.set_pool(a.name, a.capacity, a.reserved))
    s = sub.add_parser("onboard", help="guide pairing without credentials")
    s.add_argument("--project", default="")
    s.add_argument("--role", default="")
    s.add_argument("--model", default="")
    s.add_argument("--device", default="")
    s.add_argument("--share-hardware", action="store_true")
    s.set_defaults(fn=lambda a: print(ledger.dumps(fleet.onboard(a.project, a.role, a.device, a.model,
                                                               share_hardware=a.share_hardware))))
    s = sub.add_parser("artifact", help="manage immutable files and storage")
    ops = s.add_subparsers(dest="operation", required=True)
    ops.add_parser("status").set_defaults(fn=lambda a: print(ledger.dumps(artifacts.status())))
    cmd = ops.add_parser("list")
    cmd.add_argument("--project")
    cmd.set_defaults(fn=lambda a: print(ledger.dumps(artifacts.listing(a.project))))
    cmd = ops.add_parser("add")
    cmd.add_argument("project")
    cmd.add_argument("file")
    cmd.add_argument("--kind", default="asset", choices=["build","asset","checkpoint","evidence"])
    cmd.set_defaults(fn=lambda a: print(artifacts.add(a.project, a.file, a.kind)))
    for op in ("verify", "export"):
        cmd = ops.add_parser(op)
        cmd.add_argument("id")
        if op == "export":
            cmd.add_argument("destination")
        cmd.set_defaults(fn=lambda a: print(ledger.dumps(artifacts.export(a.id, getattr(a, "destination", None)))))
    cmd = ops.add_parser("migrate")
    cmd.add_argument("directory")
    cmd.set_defaults(fn=lambda a: print(ledger.dumps(artifacts.migrate(a.directory))))
    s = sub.add_parser("relay", help="serve only the private HTTPS worker protocol")
    s.add_argument("--bind", default="127.0.0.1")
    s.add_argument("--port", type=int, default=18766)
    s.add_argument("--cert", required=True)
    s.add_argument("--key", required=True)
    s.set_defaults(fn=relay.serve)
    s = sub.add_parser("join", help="pair this device and wait for approved work")
    s.add_argument("--url", required=True)
    s.add_argument("--pin", required=True)
    s.add_argument("--project", required=True)
    s.add_argument("--name", default=socket.gethostname())
    s.add_argument("--offer", default="probe")
    s.add_argument("--model", action="append", help="advertise a locally available model, repeatable")
    s.add_argument("--provider", help="worker-side Hermes provider")
    s.add_argument("--output-name", default="result.bin", help="local sync-check result filename")
    s.add_argument("--pool", default="")
    s.add_argument("--gpus", type=int, default=0)
    s.add_argument("--ram-gb", type=int, default=0)
    s.add_argument("--share-hardware", action="store_true", help="send one local inventory with pairing")
    s.add_argument("--enroll-only", action="store_true")
    s.set_defaults(fn=join, once=False)
    r = sub.add_parser("runner", help="resume an enrolled outbound worker")
    r.add_argument("--once", action="store_true")
    r.set_defaults(fn=run)
    for parser in (s, r):
        parser.add_argument("--profile", default="default")
        parser.add_argument("--share-vitals", action="store_true",
                            help="report CPU and available battery readings on polls and launches")
    s = sub.add_parser("team", help="manage devices, handoffs and project memory locally")
    s.set_defaults(fn=owner, id=None, answer="", note=None)
    actions = s.add_subparsers(dest="action", required=True)
    actions.add_parser("status")
    for op in ("approve", "revoke", "show", "release", "answer", "accept", "decline", "confirm-retry", "confirm-reroute",
               "publish", "dismiss"):
        cmd = actions.add_parser(op)
        cmd.add_argument("id")
        if op == "answer":
            cmd.add_argument("answer")
        if op == "release":
            cmd.add_argument("--note")
    draft = actions.add_parser("draft")
    draft.add_argument("project")
    draft.add_argument("capability")
    draft.add_argument("need")
    draft.add_argument("criteria")
    draft.add_argument("--target")
    draft.add_argument("--objective")
    draft.add_argument("--run-id")
    draft.add_argument("--model", default="")
    draft.add_argument("--pool", default="")
    draft.add_argument("--asset")
    hardware.flags(draft)
    for flag in ("units", "gpus", "ram-gb", "return-mb"):
        draft.add_argument("--" + flag, type=int, default=0)
    brief = actions.add_parser("brief")
    brief.add_argument("project")
    brief.add_argument("--query", default="")
    note = actions.add_parser("remember")
    note.add_argument("project")
    note.add_argument("summary")
    note.add_argument("source")
    note.add_argument("--technical", default="")
