"""Single-station, outbound JSON lines protocol. The link runs under the coordinator owner."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from . import gpu


def _read(stream, limit=65536):
    line = stream.readline(limit + 1)
    if not line:
        raise EOFError
    if len(line) > limit or not line.endswith(b"\n"):
        raise ValueError("oversized GPU message")
    return json.loads(line)


def _send(stream, obj):
    stream.write(json.dumps(obj, separators=(",", ":"), allow_nan=False).encode() + b"\n")
    stream.flush()


def link(reader, writer):
    """One trusted local pipe or owner SSH session. Never served on an HTTP port."""
    hello = _read(reader)
    profile = hello["profile"]
    name = profile["name"]
    session = gpu.connect(profile)
    try:
        if hello.get("auto") is True:
            station = next((d for d in gpu.listing() if d["name"] == name), None)
            if station and station["state"] == "needs benchmark":
                gpu.benchmark(name)
        _send(writer, {"connected": name})
        while True:
            msg = _read(reader)
            if msg == "bye":
                break
            if msg != "poll":
                raise ValueError("expected GPU poll")
            run = gpu.claim(name, session)
            _send(writer, run)
            if not run:
                continue
            # If the pipe is lost, leave the claim for explicit recovery. Do not retry it.
            reply = _read(reader, 2 * gpu.MAX_BYTES)
            if reply["id"] != run["id"]:
                raise ValueError("unexpected GPU run")
            if reply.get("failed") is True:
                gpu.failed(name, session, run["id"])
                _send(writer, {"ok": False})
                continue
            try:
                gpu.finish(name, session, run["id"], reply["report"])
            except (KeyError, TypeError, ValueError, RuntimeError, OSError):
                gpu.failed(name, session, run["id"])
                _send(writer, {"ok": False})
            else:
                _send(writer, {"ok": True})
    except EOFError:
        pass
    finally:
        gpu.disconnect(name, session)


def _output(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("invalid GPU driver output")
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized GPU driver output")
    return raw


def _driver(command, profile, kind, folder):
    """Only two fixed operations can leave the pipe. No coordinator-provided argv or paths."""
    if kind not in ("benchmark", "capture"):
        raise ValueError("unknown GPU operation")
    folder = Path(folder)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        path = Path(temp)
        with (folder / (kind + ".log")).open("wb") as log:
            result = subprocess.run([*command, kind, str(path)], cwd=folder, check=False, timeout=220,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(f"driver exited with code {result.returncode}")
        data = json.loads(_output(path / "report.json", 131072))
        report = dict(size=data["size"], log=data["log"])
        if kind == "capture":
            frames, total = [], 0
            for i, cue in enumerate(profile["cues"]):
                raw = _output(path / f"{cue}.png", 16 * 1024**2)
                total += len(raw)
                if total > gpu.MAX_BYTES:
                    raise ValueError("capture too large")
                frame = dict(cue=cue, digest=hashlib.sha256(raw).hexdigest(), png=base64.b64encode(raw).decode())
                if profile["source"] == "noca":
                    frame["observation"] = data["observations"][i]
                frames.append(frame)
            report["frames"] = frames
        return report


def agent(file, auto=False, minutes=None):
    """Profile, local driver and transport are installed by this machine's owner."""
    path = Path(file).resolve()
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for key in ("link", "driver"):
        if not (isinstance(cfg[key], list) and cfg[key] and all(isinstance(v, str) and v for v in cfg[key])):
            raise ValueError("expected local argv arrays")
    if minutes is not None and not 1 <= minutes <= 1440:
        raise ValueError("choose 1–1440 minutes")
    deadline = time.monotonic() + minutes * 60 if minutes else None
    peer = subprocess.Popen(cfg["link"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=path.parent)
    try:
        _send(peer.stdin, dict(profile=cfg["profile"], auto=auto))
        if _read(peer.stdout) != {"connected": cfg["profile"]["name"]}:
            raise ValueError("unexpected GPU link response")
        print("GPU workstation connected", flush=True)
        while deadline is None or time.monotonic() < deadline:
            _send(peer.stdin, "poll")
            run = _read(peer.stdout)
            if run is None:
                time.sleep(5)
                continue
            try:
                reply = dict(id=run["id"], report=_driver(cfg["driver"], cfg["profile"], run["kind"], path.parent))
            except subprocess.TimeoutExpired:
                # A driver may have descendants. Preserve the reservation until confirmed stopped.
                raise RuntimeError("GPU driver timeout, check the workstation before recovery") from None
            except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError) as e:
                print("Local GPU driver failed", e, file=sys.stderr, flush=True)
                reply = dict(id=run["id"], failed=True)
            _send(peer.stdin, reply)
            ack = _read(peer.stdout)
            print(run["kind"], "completed" if ack["ok"] else "failed", flush=True)
        _send(peer.stdin, "bye")
    except EOFError:
        raise RuntimeError("GPU link closed") from None
    finally:
        try:
            peer.stdin.close()
            peer.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            peer.terminate()
            peer.wait(timeout=5)
        peer.stdout.close()


def commands(sub):
    from .qa_cli import run

    parser = sub.add_parser("gpu", help="benchmark and assign private replay workstations")
    commands = parser.add_subparsers(required=True)

    def add(name, fn, args="", **flags):
        cmd = commands.add_parser(name)
        for key in args.split():
            cmd.add_argument(key)
        for key, opts in flags.items():
            cmd.add_argument("--" + key.replace("_", "-"), **opts)
        cmd.set_defaults(fn=run, operation=fn, parameters=[*args.split(), *flags])

    required = dict(required=True)
    add("register", gpu.register, "name board", source=dict(choices=["engine", "noca"], required=True),
        width=dict(type=int, required=True), height=dict(type=int, required=True),
        camera=required, replay=required, cues=dict(type=int, nargs="+", required=True))
    add("list", gpu.listing)
    add("history", gpu.history, "board")
    add("manage", gpu.manage, "name action", run_id={})
    add("benchmark", gpu.benchmark, "name")
    target = dict(fps=dict(type=int, default=60), source=dict(default="any"), preset={})
    add("plan", gpu.plan, "board", **target)
    add("assign", gpu.assign, "board", expected={}, **target)
    cmd = commands.add_parser("link", help="serve a single workstation over private owner stdio")
    cmd.set_defaults(fn=lambda _: link(sys.stdin.buffer, sys.stdout.buffer))
    cmd = commands.add_parser("agent", help="connect a trusted local replay driver")
    cmd.add_argument("profile")
    cmd.add_argument("--auto", action="store_true", help="benchmark on connection if needed")
    cmd.add_argument("--minutes", type=int)
    cmd.set_defaults(fn=lambda a: agent(a.profile, a.auto, a.minutes))
