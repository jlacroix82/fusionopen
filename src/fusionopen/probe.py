"""Check what a model endpoint actually supports: reachable, models listed, chat works,
tool calling works. Any OpenAI- or Anthropic-compatible server is supported in principle;
this tells you what yours does in practice (tool calling varies by server and model).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .config import Config

LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal")

TOOL = {"name": "get_time", "description": "Get the current time in a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}


@dataclass
class ProbeResult:
    provider: str
    base_url: str
    reachable: bool = False
    models: list[str] = field(default_factory=list)
    model: str | None = None
    chat: bool | None = None
    tools: bool | None = None
    notes: list[str] = field(default_factory=list)

    def line(self) -> str:
        def mark(v):
            return "yes" if v else ("no" if v is False else "-")
        if not self.reachable:
            return f"{self.provider:14} {self.base_url}  UNREACHABLE  {'; '.join(self.notes)}"
        return (f"{self.provider:14} {self.base_url}  models={len(self.models)}  "
                f"model={self.model or '-'}  chat={mark(self.chat)}  tools={mark(self.tools)}"
                + (f"  ({'; '.join(self.notes)})" if self.notes else ""))


def is_local(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host in LOCAL_HOSTS or host.endswith(".local") or host.startswith(("192.168.", "10.")) \
        or any(host.startswith(f"172.{n}.") for n in range(16, 32))


def _req(url: str, headers: dict, body: dict | None = None, timeout: int = 60) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def _err(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}: {e.read().decode(errors='replace')[:160]}"
    return f"{type(e).__name__}: {e}"[:200]


def probe(cfg: Config, provider: str, model: str | None = None, timeout: int = 60) -> ProbeResult:
    prov = cfg.providers[provider]
    base = prov["base_url"].rstrip("/")
    res = ProbeResult(provider, base)
    if prov.get("kind") == "loopback":
        from .loopback import fetch
        try:
            data = fetch(prov, "/models", timeout=min(timeout, 10))
            res.models = [m["id"] for m in data["data"]]
            res.reachable = True
            res.notes.append("metadata only, use fo cluster sample for readiness")
        except (OSError, KeyError, TypeError, ValueError):
            res.notes.append("local model list unavailable")
        return res
    env = prov.get("api_key_env")
    key = os.environ.get(env, "") if env else ""
    if env and not key:
        res.notes.append(f"{env} not set")
        return res
    anthropic = prov.get("kind") == "anthropic"
    headers = ({"x-api-key": key, "anthropic-version": "2023-06-01"} if anthropic
               else ({"authorization": f"Bearer {key}"} if key else {}))

    # 1. models
    try:
        data = _req(f"{base}/models", headers, timeout=min(timeout, 10))
        res.reachable = True
        res.models = [m.get("id") or m.get("name") for m in (data.get("data") or data.get("models") or [])]
    except urllib.error.HTTPError as e:
        res.reachable = True  # server answered; some don't implement /models
        res.notes.append(f"/models {_err(e)}")
    except Exception as e:  # noqa: BLE001
        res.notes.append(_err(e))
        return res

    # Model to test: explicit, else one an enabled worker uses, else the first listed.
    res.model = model or next((w.model for w in cfg.workers.values()
                               if w.type == "api" and w.provider == provider and w.enabled and w.model), None) \
        or next((w.model for w in cfg.workers.values() if w.type == "api" and w.provider == provider and w.model), None) \
        or (res.models[0] if res.models else None)
    if not res.model:
        res.notes.append("no model to test (set one on an api worker or pass --model)")
        return res
    if res.models and res.model not in res.models:
        res.notes.append(f"{res.model} is not in the server's model list")

    # 2. chat
    try:
        if anthropic:
            d = _req(f"{base}/messages", headers, {"model": res.model, "max_tokens": 16,
                     "messages": [{"role": "user", "content": "Reply with OK."}]}, timeout)
            res.chat = bool(d.get("content"))
        else:
            d = _req(f"{base}/chat/completions", headers, {"model": res.model, "max_tokens": 16,
                     "messages": [{"role": "user", "content": "Reply with OK."}]}, timeout)
            res.chat = bool(d.get("choices"))
    except Exception as e:  # noqa: BLE001
        res.chat = False
        res.notes.append(f"chat {_err(e)}")
        return res

    # 3. tool calling
    ask = [{"role": "user", "content": "What time is it in Paris? Use the get_time tool."}]
    try:
        if anthropic:
            d = _req(f"{base}/messages", headers, {"model": res.model, "max_tokens": 128, "messages": ask,
                     "tools": [{"name": TOOL["name"], "description": TOOL["description"],
                                "input_schema": TOOL["parameters"]}],
                     "tool_choice": {"type": "any"}}, timeout)
            res.tools = any(b.get("type") == "tool_use" for b in d.get("content") or [])
        else:
            d = _req(f"{base}/chat/completions", headers, {"model": res.model, "max_tokens": 128, "messages": ask,
                     "tools": [{"type": "function", "function": TOOL}]}, timeout)
            msg = ((d.get("choices") or [{}])[0]).get("message") or {}
            res.tools = bool(msg.get("tool_calls"))
        if not res.tools:
            res.notes.append("model answered without calling the tool")
    except Exception as e:  # noqa: BLE001
        res.tools = False
        res.notes.append(f"tools {_err(e)}")
    return res


def probe_all(cfg: Config, include_remote: bool = False) -> list[ProbeResult]:
    out = []
    for name, prov in cfg.providers.items():
        local = is_local(prov.get("base_url", ""))
        used = any(w.type == "api" and w.provider == name and w.enabled for w in cfg.workers.values())
        if local and (used or prov.get("probe", True)) or (include_remote and used):
            out.append(probe(cfg, name))
    return out
