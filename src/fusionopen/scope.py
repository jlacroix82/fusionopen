"""Validate the declared files for a milestone and verify its Git commits."""
from __future__ import annotations

import json
import subprocess

from . import exe, policy


def paths(value):
    """Exact, portable Git paths only. No directories, pathspecs or implicit expansion."""
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ValueError("choose 1–100 exact project-relative file paths")
    for path in value:
        if (not isinstance(path, str) or not path or len(path) > 512
                or any(c in '\\:*?"<>|[]' or not c.isprintable() for c in path)
                or any(not part or part.strip() != part or part.endswith(".") or part.casefold() == ".git"
                       for part in path.split("/"))):
            raise ValueError("use exact relative file paths with /, without wildcards or traversal")
    if len({p.casefold() for p in value}) != len(value):
        raise ValueError("duplicate file path")
    return sorted(value)


def authorize(cfg, project, value):
    files = paths(value)
    protected = policy._merged(cfg, project, "safety", policy.DEFAULT_FLOORS)["protected_paths"]
    if any(policy._protected(p, protected) for p in files):
        raise ValueError("a protected path cannot be authorized")
    return files


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate fields")
    return dict(pairs)


def proposal(output, approved, steps):
    try:
        offer = json.loads(output, object_pairs_hook=_unique)
        if offer == {"step": None}:
            return None, "planner finished"
        if not isinstance(offer, dict) or set(offer) != {"step", "files"}:
            return None, "missing or invalid file declaration"
        task, files = offer["step"], paths(offer["files"])
        if not set(files) <= set(approved):
            return None, "planner requested unapproved files"
        if (not isinstance(task, str) or not task.strip() or len(task) > 2000 or "\0" in task
                or task.strip().casefold() in {x.casefold() for x in steps}):
            return None, "invalid or repeated suggestion"
        task.encode("utf-8")
        return (task.strip(), files), ""
    except (TypeError, ValueError, RecursionError):
        return None, "invalid planner response"


def changes(project, parent, revision, files):
    """Inspect each commit, including changes later undone and both sides of renames."""
    def git(*args, data=None):
        return subprocess.check_output([exe.git(), "-C", str(project.path), *args], input=data)

    # Reject merged or disconnected history. Inspect the full range in two Git processes.
    commits = []
    expected = revision.encode("ascii")
    for line in git("rev-list", "--parents", f"{parent}..{revision}").splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[0] != expected:
            return [], "expected linear commits from the verified parent"
        commits.append(parts[0])
        expected = parts[1]
    if not commits or expected != parent.encode("ascii"):
        return [], "expected a child of the verified parent"
    raw = git("diff-tree", "--stdin", "-r", "--no-commit-id", "--no-renames", "--raw", "-z",
              "--no-ext-diff", "--no-textconv", data=b"\n".join(commits) + b"\n")
    fields = raw.split(b"\0")
    if not raw or fields[-1] or len(fields) % 2 != 1:
        return [], "empty or invalid Git diff"
    touched, invalid = set(), set()
    for header, name in zip(fields[::2], fields[1::2]):
        try:
            path = name.decode("utf-8")
        except UnicodeDecodeError:
            return [], "unrecognized file name"
        touched.add(path)
        old, new, _, _, action = header.split()
        if not ((action == b"M" and old == b":" + new and new in (b"100644", b"100755"))
                or (action == b"A" and new == b"100644")):
            invalid.add(path)
    outside = touched.difference(files)
    if outside:
        reason = "unapproved files " + json.dumps(sorted(outside)[:10])
    elif invalid:
        reason = "deletion, type or mode change " + json.dumps(sorted(invalid)[:10])
    else:
        reason = ""
    return sorted(touched), reason
