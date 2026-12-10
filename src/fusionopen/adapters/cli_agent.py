"""Run an official agent CLI non-interactively in a working directory."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .. import presets
from ..config import Worker
from .base import Result


def _template(worker: Worker, readonly: bool) -> list[str]:
    p = presets.PRESETS.get(worker.preset or "", {})
    if readonly:
        return worker.readonly_command or p.get("readonly_command") or worker.command or p["command"]
    return worker.command or p["command"]


def build_command(worker: Worker, prompt: str, readonly: bool = False) -> list[str]:
    fill = {"prompt": prompt, "model": worker.model or "", "profile_dir": str(worker.profile_dir)}
    out = []
    for part in _template(worker, readonly):
        # Drop "-m {model}" pairs when no model is set.
        out.append(part.format(**fill) if "{" in part else part)
    cleaned: list[str] = []
    skip = False
    for i, part in enumerate(out):
        if skip:
            skip = False
            continue
        if part in ("-m", "--model") and i + 1 < len(out) and out[i + 1] == "":
            skip = True
            continue
        cleaned.append(part)
    return cleaned


def uses_profile(worker: Worker) -> bool:
    """True when FusionOpen gives this CLI its own config folder (a FusionOpen profile)."""
    return bool(presets.PRESETS.get(worker.preset or "", {}).get("profile_env"))


def build_env(worker: Worker) -> dict[str, str]:
    env = dict(os.environ)
    p = presets.PRESETS.get(worker.preset or "", {})
    var = p.get("profile_env")
    if var:
        worker.profile_dir.mkdir(parents=True, exist_ok=True)
        env[var] = str(worker.profile_dir)
    env.update(worker.env or {})
    return env


def login_command(worker: Worker) -> list[str]:
    p = presets.PRESETS.get(worker.preset or "", {})
    return worker.login or p.get("login") or []


def resolve(cmd: list[str]) -> list[str] | None:
    """Return cmd with its program replaced by the full path PATH lookup finds, or None.

    On Windows, npm-installed CLIs such as ``claude`` are ``claude.cmd`` shims that
    CreateProcess will not find from the bare name, so the full path is required there.
    """
    if not cmd:
        return None
    exe = shutil.which(cmd[0])
    return [exe, *cmd[1:]] if exe else None


def is_installed(worker: Worker) -> bool:
    p = presets.PRESETS.get(worker.preset or "", {})
    if worker.transport == "acp":
        cmd = worker.acp_command or p.get("acp_command") or [""]
    else:
        cmd = worker.command or p.get("command") or [""]
    return shutil.which(cmd[0]) is not None


def _parse(worker: Worker, stdout: str) -> str:
    fmt = presets.PRESETS.get(worker.preset or "", {}).get("output", "text")
    if fmt == "claude-json":
        try:
            data = json.loads(stdout)
            return str(data.get("result", stdout))
        except (json.JSONDecodeError, AttributeError):
            return stdout
    return stdout


def run_cli(worker: Worker, prompt: str, workdir: Path | None, readonly: bool = False) -> Result:
    cmd = build_command(worker, prompt, readonly)
    resolved = resolve(cmd)
    if resolved is None:
        return Result(worker.name, False, f"{cmd[0]} is not installed or not on PATH")
    cmd = resolved
    try:
        proc = subprocess.run(cmd, cwd=str(workdir) if workdir else None, env=build_env(worker),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=worker.timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Result(worker.name, False, f"timed out after {worker.timeout}s")
    text = _parse(worker, proc.stdout)
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    limited = proc.returncode != 0 and any(m in combined for m in presets.LIMIT_MARKERS)
    output = text if proc.returncode == 0 else (text + "\n" + proc.stderr).strip()
    return Result(worker.name, proc.returncode == 0, output, rate_limited=limited,
                  exit_code=proc.returncode)
