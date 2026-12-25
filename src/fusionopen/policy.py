"""Safety tiers, after OpenWorker's model:

1. Hard floors: a diff that touches protected paths, or is too big, is BLOCKED.
   It can only be merged with an explicit `fo accept --force`.
2. Earned autonomy: per project, small diffs that pass tests (and an optional
   reviewer model) can merge automatically.
3. Reviewer circuit breaker: after N consecutive reviewer rejections in a project,
   auto-merge switches itself off until you reset it (`fo policy reset <project>`).
4. Everything else waits in the inbox for you. Every decision goes to the audit log.
"""

from __future__ import annotations

import fnmatch
import subprocess
from dataclasses import dataclass, field

from . import audit, ledger, project_guide
from .config import Config, Project

DEFAULT_FLOORS = {
    "protected_paths": [".env", ".env.*", "*.pem", "*.key", "**/secrets/**", "id_rsa*",
                        ".github/workflows/**", ".git/**"],
    "max_changed_lines": 3000,
    "max_deleted_files": 25,
}

DEFAULT_AUTO = {"enabled": False, "max_changed_lines": 150, "require_tests": True,
                "reviewer": None, "breaker": 3}


@dataclass
class DiffStats:
    files: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    added_lines: int = 0
    removed_lines: int = 0

    @property
    def changed_lines(self) -> int:
        return self.added_lines + self.removed_lines


def stats(project: Project, branch: str) -> DiffStats:
    def git(*a):
        return subprocess.run(["git", "-C", str(project.path), *a], capture_output=True,
                              check=True).stdout.decode("utf-8", "replace")
    base = git("merge-base", "HEAD", branch).strip()
    s = DiffStats()
    # Count both paths on renames. Git's quoted names can otherwise hide a protected path.
    for line in git("diff", "--no-renames", "-z", "--numstat", f"{base}..{branch}").split("\0"):
        parts = line.split("\t", 2)
        if len(parts) == 3:
            a, r, path = parts
            s.files.append(path)
            s.added_lines += int(a) if a.isdigit() else 0
            s.removed_lines += int(r) if r.isdigit() else 0
    s.deleted = list(filter(None, git("diff", "--no-renames", "-z", "--name-only",
                                      "--diff-filter=D", f"{base}..{branch}").split("\0")))
    return s


def _merged(cfg: Config, project: Project, key: str, default: dict) -> dict:
    out = dict(default)
    out.update(cfg.raw.get(key) or {})
    out.update((project.policy or {}).get(key) or {})
    if key == "safety":
        out["protected_paths"] = list(out["protected_paths"]) + project_guide.protections(project)
    return out


def _protected(path: str, patterns: list[str]) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def check_floors(cfg: Config, project: Project, branch: str) -> list[str]:
    floors = _merged(cfg, project, "safety", DEFAULT_FLOORS)
    s = stats(project, branch)
    problems = []
    hits = [f for f in s.files if _protected(f, floors["protected_paths"])]
    if hits:
        problems.append(f"touches protected paths: {', '.join(hits[:10])}")
    if s.changed_lines > floors["max_changed_lines"]:
        problems.append(f"{s.changed_lines} changed lines exceeds {floors['max_changed_lines']}")
    if len(s.deleted) > floors["max_deleted_files"]:
        problems.append(f"deletes {len(s.deleted)} files (limit {floors['max_deleted_files']})")
    return problems


def _breaker_key(project: Project) -> str:
    return f"breaker:{project.name}"


def breaker_count(project: Project) -> int:
    return int(ledger.kv_get(_breaker_key(project)) or 0)


def reset_breaker(project: Project) -> None:
    ledger.kv_set(_breaker_key(project), "0")
    audit.log("breaker_reset", project=project.name)


def auto_merge_decision(cfg: Config, project: Project, branch: str, task: str,
                        tests_passed: bool | None) -> tuple[bool, str]:
    """Return (merge_now, reason)."""
    auto = _merged(cfg, project, "auto_merge", DEFAULT_AUTO)
    if not auto.get("enabled"):
        return False, "auto-merge off for this project"
    if breaker_count(project) >= int(auto["breaker"]):
        return False, f"circuit breaker open after {auto['breaker']} reviewer rejections (fo policy reset {project.name})"
    s = stats(project, branch)
    if s.changed_lines > auto["max_changed_lines"]:
        return False, f"{s.changed_lines} changed lines is above the auto-merge limit {auto['max_changed_lines']}"
    if auto.get("require_tests") and not (project.test and tests_passed):
        return False, "auto-merge needs a passing test command"
    reviewer = auto.get("reviewer")
    if reviewer:
        from . import worktree
        from .adapters.api_model import complete
        w = cfg.workers.get(reviewer)
        if not w or w.type != "api":
            return False, f"reviewer {reviewer} is not an api worker"
        res = complete(cfg, w, f"Task:\n{task}\n\nDiff:\n{worktree.diff(project, branch)[:60000]}\n\n"
                               "Is this safe to merge unreviewed? First line APPROVE or REJECT, then why.")
        if not res.ok:
            return False, f"reviewer unavailable: {res.output[:200]}"
        if not res.output.strip().upper().startswith("APPROVE"):
            n = breaker_count(project) + 1
            ledger.kv_set(_breaker_key(project), str(n))
            audit.log("reviewer_rejected", project=project.name, count=n, why=res.output[:500])
            if n >= int(auto["breaker"]):
                audit.log("breaker_tripped", project=project.name)
            return False, f"reviewer rejected: {res.output.strip()[:300]}"
        ledger.kv_set(_breaker_key(project), "0")
    return True, "small, tested" + (", reviewer approved" if reviewer else "")
