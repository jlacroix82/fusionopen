"""Drive an official agent CLI through the Agent Client Protocol (ACP).

ACP is JSON-RPC 2.0 over the agent's stdin/stdout, one JSON message per line
(https://agentclientprotocol.com). FusionOpen plays the *client* side, the role
an editor plays: it starts the vendor's own CLI in its ACP server mode
(`agy acp`, `gemini --acp`, `copilot --acp`, `opencode acp`), opens one session
in the run's worktree, sends the whole task as one prompt and collects the reply.

Compared with print mode this gives FusionOpen:
- a real stop reason (end_turn, refusal, max_tokens, ...) instead of an exit code,
- every tool call the agent made, for the audit log,
- the permission decisions: in read-only runs FusionOpen refuses edits and
  commands itself, instead of trusting a CLI flag,
- file reads and writes the agent routes through the client, confined to the worktree,
- clean cancellation on timeout (`session/cancel`, then the process is stopped).

The CLI still signs in with its own login and keeps its own tokens. FusionOpen
never sees them and only ever hands the agent whole tasks, so this transport has
the same terms-of-service footing as print mode (see presets.py and the README).
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import presets
from ..config import Worker
from .base import Result

PROTOCOL_VERSION = 1

# Tool kinds that only look at things. In read-only runs every other kind is refused.
READ_KINDS = {"read", "search", "fetch", "think"}
# Stop reasons that mean the agent finished its turn normally.
OK_STOPS = {"end_turn"}


class AcpError(Exception):
    def __init__(self, message: str, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


class AcpDisconnected(AcpError):
    """The ACP transport closed, possibly before the process exit was visible."""

    def __init__(self, message: str = "agent process exited"):
        super().__init__(message, -32000)


@dataclass
class Transcript:
    """What the agent said and did during one prompt turn."""
    text: list[str] = field(default_factory=list)
    tool_calls: dict[str, dict] = field(default_factory=dict)
    permissions: list[dict] = field(default_factory=list)
    refused_writes: list[str] = field(default_factory=list)
    stderr: list[str] = field(default_factory=list)

    def message(self) -> str:
        return "".join(self.text).strip()


def _inside(root: Path, p: str) -> Path | None:
    """Resolve p and return it only if it lies inside root."""
    try:
        target = Path(p)
        if not target.is_absolute():
            target = root / target
        target = target.resolve()
        target.relative_to(root)
        return target
    except (ValueError, OSError):
        return None


class AcpClient:
    """One ACP connection to one agent process."""

    def __init__(self, cmd: list[str], cwd: Path, env: dict[str, str], readonly: bool = False):
        self.cwd = cwd.resolve()
        self.readonly = readonly
        self.transcript = Transcript()
        self._next_id = 0
        self._pending: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed = threading.Event()
        self.proc = subprocess.Popen(
            cmd, cwd=str(self.cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._err_reader.start()

    # -- transport -------------------------------------------------------

    def _send(self, msg: dict) -> None:
        msg["jsonrpc"] = "2.0"
        line = json.dumps(msg, ensure_ascii=False)
        with self._write_lock:
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                raise AcpDisconnected(f"agent process closed its input: {e}") from e

    def request(self, method: str, params: dict, timeout: float | None = None) -> Any:
        with self._lock:
            if self._closed.is_set():
                raise AcpDisconnected()
            self._next_id += 1
            rid = self._next_id
            box: queue.Queue = queue.Queue(maxsize=1)
            self._pending[rid] = box
        try:
            self._send({"id": rid, "method": method, "params": params})
            kind, value = box.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"{method} did not answer within {timeout}s") from None
        finally:
            with self._lock:
                self._pending.pop(rid, None)
        if kind == "closed":
            raise AcpDisconnected()
        if kind == "error":
            raise AcpError(str(value.get("message", "error")), value.get("code"), value.get("data"))
        return value

    def notify(self, method: str, params: dict) -> None:
        self._send({"method": method, "params": params})

    def _read_stderr(self) -> None:
        for line in self.proc.stderr:
            if len(self.transcript.stderr) < 400:
                self.transcript.stderr.append(line.rstrip("\n"))

    def _read_loop(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    # Some agents log to stdout before the protocol starts; keep it as stderr.
                    self.transcript.stderr.append(line)
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg and "id" in msg:
                    try:
                        self._answer(msg)
                    except AcpDisconnected:
                        break
                elif "method" in msg:
                    self._on_notification(msg["method"], msg.get("params") or {})
                elif "id" in msg:
                    with self._lock:
                        box = self._pending.get(msg["id"])
                    if box is not None:
                        if "error" in msg:
                            box.put(("error", msg["error"] or {}))
                        else:
                            box.put(("result", msg.get("result")))
        finally:
            self._closed.set()
            with self._lock:
                boxes = list(self._pending.values())
            for box in boxes:
                if box.empty():
                    box.put(("closed", None))

    # -- agent -> client -------------------------------------------------

    def _answer(self, msg: dict) -> None:
        method, params, rid = msg["method"], msg.get("params") or {}, msg["id"]
        try:
            if method == "session/request_permission":
                result = self._permission(params)
            elif method == "fs/read_text_file":
                result = self._read_file(params)
            elif method == "fs/write_text_file":
                result = self._write_file(params)
            else:
                self._send({"id": rid, "error": {"code": -32601, "message": f"method not supported: {method}"}})
                return
            self._send({"id": rid, "result": result})
        except AcpDisconnected:
            raise
        except AcpError as e:
            self._send({"id": rid, "error": {"code": e.code or -32000, "message": str(e)}})
        except Exception as e:  # never let one bad request kill the reader thread
            self._send({"id": rid, "error": {"code": -32603, "message": f"client error: {e}"}})

    def _permission(self, params: dict) -> dict:
        call = params.get("toolCall") or {}
        known = self.transcript.tool_calls.get(call.get("toolCallId", ""), {})
        kind = call.get("kind") or known.get("kind") or "other"
        title = call.get("title") or known.get("title") or ""
        options = params.get("options") or []
        allow = (not self.readonly) or kind in READ_KINDS
        prefer = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
        chosen = next((o for k in prefer for o in options if o.get("kind") == k), None)
        self.transcript.permissions.append({"kind": kind, "title": title, "allowed": allow,
                                            "option": chosen.get("optionId") if chosen else None})
        if chosen is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": chosen["optionId"]}}

    def _read_file(self, params: dict) -> dict:
        path = _inside(self.cwd, params.get("path", ""))
        if path is None:
            raise AcpError("reads are limited to the run's working folder", -32602)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise AcpError(f"cannot read {path.name}: {e.strerror or e}", -32002) from e
        line, limit = params.get("line"), params.get("limit")
        if line or limit:
            lines = text.splitlines(keepends=True)
            start = max(int(line or 1) - 1, 0)
            end = start + int(limit) if limit else None
            text = "".join(lines[start:end])
        return {"content": text}

    def _write_file(self, params: dict) -> None:
        raw = params.get("path", "")
        path = _inside(self.cwd, raw)
        if self.readonly or path is None:
            self.transcript.refused_writes.append(raw)
            why = "this run is read-only" if self.readonly else "writes are limited to the run's working folder"
            raise AcpError(why, -32602)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(params.get("content", ""), encoding="utf-8", newline="")
        return None

    def _on_notification(self, method: str, params: dict) -> None:
        if method != "session/update":
            return
        u = params.get("update") or {}
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            c = u.get("content") or {}
            if c.get("type") == "text":
                self.transcript.text.append(c.get("text", ""))
        elif kind in ("tool_call", "tool_call_update"):
            tid = u.get("toolCallId") or ""
            rec = self.transcript.tool_calls.setdefault(tid, {"id": tid})
            for k in ("title", "kind", "status"):
                if u.get(k):
                    rec[k] = u[k]

    # -- lifecycle -------------------------------------------------------

    def close(self, grace: float = 3.0) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._reader.join(timeout=grace)


def acp_command(worker: Worker) -> list[str] | None:
    p = presets.PRESETS.get(worker.preset or "", {})
    cmd = worker.acp_command or p.get("acp_command")
    if not cmd:
        return None
    fill = {"model": worker.model or "", "profile_dir": str(worker.profile_dir)}
    return [part.format(**fill) if "{" in part else part for part in cmd]


def _limited(*texts: str) -> bool:
    blob = "\n".join(t for t in texts if t).lower()
    return any(m in blob for m in presets.LIMIT_MARKERS)


def run_acp(worker: Worker, prompt: str, workdir: Path | None, readonly: bool = False,
            handshake_timeout: float = 60.0) -> Result:
    from .cli_agent import build_env, resolve

    cmd = acp_command(worker)
    if not cmd:
        return Result(worker.name, False, f"{worker.name}: no ACP command known; set acp_command in config.yaml")
    resolved = resolve(cmd)
    if resolved is None:
        return Result(worker.name, False, f"{cmd[0]} is not installed or not on PATH")
    cwd = Path(workdir) if workdir else Path.cwd()
    try:
        client = AcpClient(resolved, cwd, build_env(worker), readonly=readonly)
    except OSError as e:
        return Result(worker.name, False, f"could not start {cmd[0]}: {e}")

    t = client.transcript
    meta: dict[str, Any] = {"transport": "acp"}
    stop = None
    error = ""
    disconnected = False
    session_id = None
    try:
        init = client.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": False},
            "clientInfo": {"name": "fusionopen", "version": _version()},
        }, timeout=handshake_timeout) or {}
        meta["protocol_version"] = init.get("protocolVersion")
        agent = init.get("agentInfo") or {}
        if agent:
            meta["agent"] = f"{agent.get('name', '')} {agent.get('version', '')}".strip()
        sess = client.request("session/new", {"cwd": str(client.cwd), "mcpServers": []},
                              timeout=handshake_timeout) or {}
        session_id = sess.get("sessionId")
        if not session_id:
            raise AcpError("agent did not return a session id")
        mode = (worker.acp_readonly_mode if readonly else None) or worker.acp_mode
        if mode:
            client.request("session/set_mode", {"sessionId": session_id, "modeId": mode},
                           timeout=handshake_timeout)
        started = time.monotonic()
        try:
            res = client.request("session/prompt", {
                "sessionId": session_id, "prompt": [{"type": "text", "text": prompt}],
            }, timeout=worker.timeout) or {}
            stop = res.get("stopReason")
        except TimeoutError:
            client.notify("session/cancel", {"sessionId": session_id})
            stop = "timeout"
            error = f"timed out after {worker.timeout}s"
        meta["seconds"] = round(time.monotonic() - started, 1)
    except AcpError as e:
        disconnected = isinstance(e, AcpDisconnected)
        error = str(e)
        if e.data:
            error += f" ({e.data})" if not isinstance(e.data, (dict, list)) else f" {json.dumps(e.data)[:300]}"
        if e.code is not None:
            meta["error_code"] = e.code
        # An auth_required error during setup means the CLI has no sign-in yet.
        if e.code == -32000 and "auth" in str(e).lower():
            error += f". Sign in first: fo auth {worker.name}"
    except TimeoutError as e:
        error = str(e)
    finally:
        client.close()

    meta["stop_reason"] = stop
    meta["tool_calls"] = list(t.tool_calls.values())
    meta["permissions"] = t.permissions
    if t.refused_writes:
        meta["refused_writes"] = t.refused_writes
    text = t.message()
    stderr = "\n".join(t.stderr[-40:])
    ok = stop in OK_STOPS and not error
    if ok:
        return Result(worker.name, True, text, exit_code=0, meta=meta)
    reason = error or f"agent stopped: {stop or 'no answer'}"
    # A crash can surface first as EOF or as a broken pipe on the next send.
    # Reap before reporting its status. Preserve genuine RPC errors and timeouts.
    if (disconnected or not error) and client.proc.returncode not in (None, 0) and stop is None:
        reason = f"agent exited with code {client.proc.returncode}"
    output = "\n".join(x for x in (text, reason, stderr) if x).strip()
    return Result(worker.name, False, output, rate_limited=_limited(error, stderr, text if stop is None else ""),
                  exit_code=client.proc.returncode, meta=meta)


def _version() -> str:
    try:
        from .. import __version__
        return __version__
    except ImportError:
        return "0"


def handshake(worker: Worker, timeout: float = 20.0) -> tuple[bool, str]:
    """Start the agent's ACP server, run `initialize` only, and stop it.

    Costs no usage: no session is opened and no prompt is sent. Used by `fo doctor`.
    """
    from .cli_agent import build_env, resolve

    cmd = acp_command(worker)
    resolved = resolve(cmd) if cmd else None
    if resolved is None:
        return False, "ACP command not found"
    try:
        client = AcpClient(resolved, Path.cwd(), build_env(worker))
    except OSError as e:
        return False, f"could not start: {e}"
    try:
        init = client.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": False},
            "clientInfo": {"name": "fusionopen", "version": _version()},
        }, timeout=timeout) or {}
    except (AcpError, TimeoutError) as e:
        tail = " ".join(client.transcript.stderr[-2:])[:160]
        return False, f"ACP handshake failed: {e}" + (f" ({tail})" if tail else "")
    finally:
        client.close()
    agent = init.get("agentInfo") or {}
    name = f"{agent.get('name', '')} {agent.get('version', '')}".strip()
    auth = [m.get("id") for m in init.get("authMethods") or [] if isinstance(m, dict)]
    detail = f"ACP v{init.get('protocolVersion')}" + (f", {name}" if name else "")
    if auth:
        detail += f", sign-in methods: {', '.join(str(a) for a in auth)}"
    return True, detail
