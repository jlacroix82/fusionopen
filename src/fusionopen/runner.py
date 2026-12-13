"""Outbound device agent. The owner of this device controls what it can execute."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from getpass import getpass

import yaml

from . import config, ledger, relay, team, worktree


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
    tags = sorted({team._tag(c.strip()) for c in args.offer.split(",")})
    for tag in tags:
        if tag == "check":
            _check_project(args.project)
        elif tag != "probe":
            _command(args.project, tag)
    profile = dict(url=args.url, pin=args.pin, project=args.project,
                   capabilities=tags, token=secrets.token_hex(32))
    # Exclusive create also prevents a second join from replacing working credentials.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        try:
            result = relay.call(profile, "enroll", name=args.name, project=args.project, capabilities=tags)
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


def perform(profile, task, turn):
    tag = task["capability"]
    if task["project"] != profile["project"] or tag not in profile["capabilities"]:
        raise ValueError("outside this device profile")
    if tag == "probe":
        return {"outcome": "done", "evidence": team.proof(task, turn)}
    if tag == "check":
        return _check(task)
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


def once(profile):
    assignment = relay.call(profile, "poll")
    if assignment["state"] != "reserved":
        return assignment["state"]
    ref = {k: assignment[k] for k in ("turn", "lease")}
    state = relay.call(profile, "launch", **ref)["state"]
    if state != "running":
        return state
    stop = threading.Event()
    pulse = threading.Thread(target=_pulse, args=(profile, ref, stop), daemon=True)
    pulse.start()
    try:
        try:
            report = perform(profile, assignment["task"], ref["turn"])
        except Exception as exc:
            report = {"outcome": "failed", "evidence": f"Local worker error ({type(exc).__name__})."}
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
            state = once(profile)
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
                                 run_id=args.run_id, objective=args.objective)}
    elif op == "brief":
        data = team.brief(args.project, args.query)
    elif op == "remember":
        data = {"id": team.remember(args.project, args.summary, args.source, args.technical)}
    else:
        team.decide(rid, op, args.answer, args.note)
        return
    print(json.dumps(data, indent=2))


def commands(sub: argparse._SubParsersAction):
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
    s.add_argument("--enroll-only", action="store_true")
    s.set_defaults(fn=join, once=False)
    r = sub.add_parser("runner", help="resume an enrolled outbound worker")
    r.add_argument("--once", action="store_true")
    r.set_defaults(fn=run)
    for parser in (s, r):
        parser.add_argument("--profile", default="default")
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
    brief = actions.add_parser("brief")
    brief.add_argument("project")
    brief.add_argument("--query", default="")
    note = actions.add_parser("remember")
    note.add_argument("project")
    note.add_argument("summary")
    note.add_argument("source")
    note.add_argument("--technical", default="")
