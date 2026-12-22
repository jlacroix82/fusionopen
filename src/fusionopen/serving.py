"""Descriptive deployment profiles for existing, pinned loopback providers."""
from __future__ import annotations

from . import fleet

ENGINES = ("vllm", "sglang", "tensorrt-llm", "openai-compatible")


def profile(provider):
    raw = provider.get("serving", {})
    if not isinstance(raw, dict) or set(raw) - {
        "engine", "frontend", "version", "replicas", "tp", "context", "group_prefixes"
    }:
        raise ValueError("invalid serving configuration")
    kind = raw.get("engine", "openai-compatible")
    frontend = raw.get("frontend", "direct")
    grouped = raw.get("group_prefixes", False)
    if (kind not in ENGINES or frontend not in ("direct", "dynamo")
            or type(grouped) is not bool):
        raise ValueError("invalid engine, frontend or grouping flag")
    if frontend == "dynamo" and kind == "openai-compatible":
        raise ValueError("declare the engine behind Dynamo")
    def count(key):
        if key in raw:
            if not fleet.integer(raw[key], 100_000_000 if key == "context" else 4096):
                raise ValueError("topology and context values must be positive")
            return raw[key]
    return dict(engine=kind, frontend=frontend, replicas=count("replicas"), tp=count("tp"),
                context=count("context"), group_prefixes=grouped,
                version=fleet.label(raw["version"], fleet.MODEL) if "version" in raw else None)


def family(provider):
    if "serving" not in provider:  # Legacy loopback samplers use vLLM gauges.
        return "vllm"
    p = profile(provider)
    return "dynamo" if p["frontend"] == "dynamo" else p["engine"]


def ordered(briefs, provider):
    """Group identical approved prefixes at enqueue, keeping public slot IDs stable."""
    if not profile(provider)["group_prefixes"]:
        return briefs
    groups = {}
    for brief in briefs:
        groups.setdefault(brief["prefix"], []).append(brief)
    return [b for group in groups.values() for b in group]
