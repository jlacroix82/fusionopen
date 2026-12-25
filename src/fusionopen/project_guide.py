"""Portable project guidance. Only the separate, local owner receipt is trusted."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

import yaml

from . import config

FIELDS = ("purpose", "platform", "stack", "architecture", "inference", "render",
          "build", "verify", "preserve", "quality", "boundaries")
AGENTS = ("codex", "claude", "hermes", "local")
ADAPTERS = ("AGENTS.md", "CLAUDE.md")
GUARDS = [".fusionopen/**", ".claude/**", "AGENTS.md", "CLAUDE.md"]
LIMIT = 65536


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def receipt_path(project):
    key = digest([project.name, os.path.normcase(str(project.path.resolve()))])
    return config.home() / "readiness" / (key + ".json")


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read(root, name, limit=LIMIT):
    """Fixed relative targets only. Refuse links, junctions, pipes and oversized files."""
    path = root
    for part in Path(name).parts:
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if linked(info):
            raise ValueError(f"unsafe link at {name}")
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError(f"expected a regular file up to {limit} bytes at {name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file changed at {name}")
    return data


def _line(value, key, size=300):
    if not isinstance(value, str) or not value.strip() or len(value) > size or not value.isprintable():
        raise ValueError(f"{key} must be one printable line of 1–{size} characters")
    return value.strip()


def _pattern(value):
    value = _line(value, "pattern", 120)
    if any(x in value for x in ("\\", ":", "[", "]", ",", "=")) or any(
            part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("use project-relative patterns with / and *")
    return value


def validate(raw):
    if not isinstance(raw, dict) or set(raw) != {*FIELDS, "protected", "rules"}:
        raise ValueError("expected the questionnaire fields, protected paths and rules")
    data = {k: _line(raw[k], k) for k in FIELDS}
    protected, rules = raw["protected"], raw["rules"]
    if not isinstance(protected, list) or len(protected) > 20 or not isinstance(rules, dict) or len(rules) > 12:
        raise ValueError("use at most 20 protected patterns and 12 scoped rules")
    data["protected"] = sorted(set(map(_pattern, protected)))
    data["rules"] = dict(sorted((_pattern(k), _line(v, "rule")) for k, v in rules.items()))
    if len(data["rules"]) != len(rules):
        raise ValueError("duplicate rule pattern")
    if len(json.dumps(data, ensure_ascii=False).encode()) > 8192:
        raise ValueError("keep shared guidance under 8 KiB")
    return data


def receipt(project):
    path = receipt_path(project)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    row = json.loads(raw)
    if row.get("schema") != 1 or validate(row["answers"]) != row["answers"]:
        raise ValueError("invalid owner receipt")
    return row


def protections(project):
    row = receipt(project)
    return GUARDS + row["answers"]["protected"] if row else []


def context(project, files=(), agent=None):
    """Never treat repository files, model output or proposed answers as authority."""
    if agent is not None and agent not in AGENTS:
        raise ValueError("unknown agent")
    row = receipt(project)
    if not row:
        return None
    if files:
        from .scope import paths
        files = paths(list(files))
    data = row["answers"].copy()
    data["rules"] = {pattern: rule for pattern, rule in data["rules"].items()
                     if any(fnmatch.fnmatchcase(f, pattern) for f in files)}
    if agent:
        data["agent"] = agent
        data["handoff"] = {
            "codex": "Respect applicable AGENTS.md files and report the diff and checks.",
            "claude": "Respect CLAUDE.md and applicable rules. Report changed paths and checks.",
            "hermes": "Use owner-approved workers only. Return evidence and unresolved decisions.",
            "local": "Stay within the assigned files. Return changes, tests and any blockers.",
        }[agent]
    data["authority"] = "Guidance only. Follow the assigned scope and owner policy. Never change routes or permissions."
    return data


def brief(project, task, files=()):
    data = context(project, files) if project else None
    return (task + "\n\nOwner-approved project guidance:\n" + json.dumps(data, ensure_ascii=False)
            if data else task)


def render(answers):
    def dump(**values):
        return yaml.safe_dump(values, sort_keys=False, allow_unicode=True, width=1000)

    a = answers
    intro = (f"# Project guide\n\n{a['purpose']}\n\n"
             f"- Target: {a['platform']} · {a['stack']}\n"
             f"- Preserve: {a['preserve']}\n- Verify: {a['verify']}\n"
             f"- Constraints: {a['boundaries']}\n\n"
             "Use .fusionopen/project.yaml for the full brief. Follow only the assigned scope.\n"
             "Commands and compute preferences are advisory. Owner permissions still apply.\n")
    rules = "# Guidance by file\n\nApply only to matching project-relative paths.\n\n"
    rules += "".join(f"- {k} — {v}\n" for k, v in a["rules"].items()) or "No extra rules.\n"
    return {
        ".fusionopen/project.yaml": dump(schema=1, **a),
        ".fusionopen/architecture.md": f"# Architecture\n\n{a['architecture']}\n\n{a['stack']} · {a['platform']}\n",
        ".fusionopen/verification.yaml": dump(advisory=True, build=a["build"], verify=a["verify"]),
        ".fusionopen/permissions.yaml": dump(boundaries=a["boundaries"], additional_protected=GUARDS + a["protected"],
                                             grants=[]),
        ".fusionopen/quality-targets.yaml": dump(preserve=a["preserve"], quality=a["quality"]),
        ".fusionopen/rules/paths.md": rules,
        ".claude/rules/fusionopen.md": rules,
        "AGENTS.md": intro + "See .fusionopen/rules/paths.md for file-specific guidance.\n",
        "CLAUDE.md": intro + "Consult .claude/rules/fusionopen.md for matching paths.\n",
    }


def _replace(path, data, original):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if read(path.parent, path.name) != original:
            raise ValueError(f"{path.name} changed during approval")
        if original is None:
            # A concurrent creator must win. Never replace its file.
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def publish(project, updates, original, row):
    """Serialize cooperating clients, including separate dashboard and CLI processes."""
    record = receipt_path(project)
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = record.with_suffix(".lock")
    try:
        lock.touch(mode=0o600, exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("approval already in progress") from exc
    try:
        _publish(project.path.resolve(), record, updates, original, row)
    finally:
        lock.unlink()


def _publish(root, record, updates, original, row):
    """Verify the receipt and undo this attempt's writes on an ordinary failure."""
    before = read(record.parent, record.name)
    if (json.loads(before) if before else None) != original:
        raise ValueError("owner approval changed, preview again")
    done = []
    try:
        for name, old, new in updates:
            if read(root, name) != old:
                raise ValueError(f"{name} changed, preview again")
            _replace(root / name, new, old)
            done.append((name, old, new))
        for name, expected in row["outputs"].items():
            if digest(read(root, name)) != expected:
                raise ValueError(f"{name} changed, preview again")
        if row != original:
            _replace(record, json.dumps(row, ensure_ascii=False, sort_keys=True).encode(), before)
    except BaseException:
        for name, old, new in reversed(done):
            if read(root, name) == new:
                if old is None:
                    (root / name).unlink()
                else:
                    _replace(root / name, old, new)
        raise
