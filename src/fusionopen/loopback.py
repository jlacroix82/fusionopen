"""A pinned local chat provider and a readiness check that never generates tokens."""
from __future__ import annotations

import ipaddress
import json
import math
import os
from pathlib import Path
import time
import urllib.parse
import urllib.request

from . import cluster, config, ledger


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(provider, path, *, body=None, timeout=5, metrics=False):
    url = urllib.parse.urlsplit(provider["base_url"])
    if (url.scheme not in ("http", "https") or url.username is not None or url.password is not None
            or url.query or url.fragment or not url.hostname
            or not ipaddress.ip_address(url.hostname).is_loopback):
        raise ValueError("expected a loopback IP address")
    base = urllib.parse.urlunsplit((url.scheme, url.netloc, "" if metrics else url.path.rstrip("/"), "", ""))
    headers = {"Content-Type": "application/json"}
    if provider.get("api_key_file") or provider.get("api_key_env"):
        key = (Path(provider["api_key_file"]).expanduser().read_text().strip() if provider.get("api_key_file")
               else os.environ.get(provider["api_key_env"], ""))
        if not key:
            raise ValueError("missing local credential")
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=timeout) as response:
        payload = response.read(8 * 1024 * 1024 + 1)
        if len(payload) > 8 * 1024 * 1024:
            raise ValueError("oversized response")
        return payload.decode() if metrics else json.loads(payload)


def headroom(text, capacity):
    """Subtract running requests conservatively, including any belonging to this coordinator."""
    values = {}
    for line in text.splitlines():
        for name in ("vllm:num_requests_running", "vllm:num_requests_waiting"):
            if line.startswith((name + "{", name + " ")):
                count = float(line.rsplit("}", 1)[-1].split()[0] if "{" in line else line.split()[1])
                if not math.isfinite(count) or count < 0:
                    raise ValueError("invalid request gauge")
                values[name] = values.get(name, 0) + math.ceil(count)
    if len(values) != 2:
        raise ValueError("expected running and waiting gauges")
    return 0 if values["vllm:num_requests_waiting"] else max(0, capacity - values["vllm:num_requests_running"])


def sample(name, worker, *, metrics=False):
    cfg = config.load()
    w = cfg.enabled_workers().get(worker)
    if not w or w.pool != name or w.type != "api" or cfg.providers[w.provider].get("kind") != "loopback":
        raise ValueError("choose a loopback API worker assigned to this pool")
    with ledger.db() as db:
        pool = db.execute("""select capacity,ttl from pools join cluster_limits using(name)
                             where name=?""", (name,)).fetchone()
    if not pool or not pool["ttl"]:
        raise ValueError("configure the cluster with a positive signal TTL first")
    provider = cfg.providers[w.provider]
    observed = time.time()
    try:
        data = fetch(provider, "/models")
        if not any(model["id"] == w.model for model in data["data"]):
            raise ValueError("model missing")
        capacity = pool["capacity"]
        if metrics:
            capacity = headroom(fetch(provider, "/metrics", metrics=True), capacity)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        capacity = 0
    cluster.report(name, capacity, observed=observed)
    return capacity
