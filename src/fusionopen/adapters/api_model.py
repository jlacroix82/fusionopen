"""Raw model calls for API-key providers and local servers (stdlib only).

OpenAI-compatible chat completions cover OpenRouter, OpenAI, OpenCode Zen,
vLLM, llama.cpp, LM Studio and Ollama. Anthropic uses its Messages API.
Subscription sign-ins are never used here: only API keys from env vars.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from ..config import Config, Worker
from .base import Result


def _post(url: str, body: dict, headers: dict, timeout: int) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def complete(cfg: Config, worker: Worker, prompt: str, system: str | None = None, *, image=None) -> Result:
    prov = cfg.providers[worker.provider]
    if image is not None:
        if prov.get("kind") != "loopback":
            raise ValueError("frames require a loopback provider")
        prompt = [{"type": "text", "text": prompt},
                  {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}}]
    if prov.get("kind") == "loopback":
        from ..loopback import fetch
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}]
        body = {"model": worker.model, "messages": messages, "stream": False}
        try:
            data = fetch(prov, "/chat/completions", body=body, timeout=worker.timeout)
            choice = data["choices"][0]
            output = choice["message"]["content"]
            if (data.get("model", worker.model) != worker.model or not isinstance(output, str)
                    or not output.strip() or choice.get("finish_reason") in ("length", "content_filter")):
                raise ValueError("unexpected local response")
            return Result(worker.name, True, output, meta={"usage": data.get("usage")})
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            return Result(worker.name, False, "Local model request failed", rate_limited=getattr(exc, "code", 0) == 429)
    key = os.environ.get(prov["api_key_env"], "") if prov.get("api_key_env") else ""
    if prov.get("api_key_env") and not key:
        return Result(worker.name, False, f"{prov['api_key_env']} is not set")
    base = prov["base_url"].rstrip("/")
    try:
        if prov.get("kind") == "anthropic":
            body = {"model": worker.model, "max_tokens": 8192,
                    "messages": [{"role": "user", "content": prompt}]}
            if system:
                body["system"] = system
            data = _post(f"{base}/messages", body,
                         {"x-api-key": key, "anthropic-version": "2023-06-01"}, worker.timeout)
            text = "".join(b.get("text", "") for b in data.get("content", []))
        else:
            msgs = ([{"role": "system", "content": system}] if system else []) + \
                   [{"role": "user", "content": prompt}]
            headers = {"authorization": f"Bearer {key}"} if key else {}
            data = _post(f"{base}/chat/completions", {"model": worker.model, "messages": msgs},
                         headers, worker.timeout)
            text = data["choices"][0]["message"]["content"] or ""
        return Result(worker.name, True, text, meta={"usage": data.get("usage")})
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        return Result(worker.name, False, f"HTTP {e.code}: {detail}", rate_limited=e.code == 429)
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
        return Result(worker.name, False, f"{type(e).__name__}: {e}")
