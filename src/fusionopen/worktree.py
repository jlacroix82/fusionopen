"""Per-attempt git worktrees so agents never edit the user's checkout directly."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path

from .config import Project, home


def _git(path: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def is_git_repo(path: Path) -> bool:
    return subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace").returncode == 0


def revision(project: Project, ref: str = "HEAD") -> str:
    return _git(project.path, "rev-parse", "--verify", f"{ref}^{{commit}}")


@contextmanager
def _metadata_lock(project: Project):
    """Serialize Git's worktree registry mutations across workers sharing this home."""
    common = (project.path / _git(project.path, "rev-parse", "--git-common-dir")).resolve()
    key = hashlib.sha256(os.fsencode(os.path.normcase(common))).hexdigest()
    folder = home() / "worktree-locks"
    folder.mkdir(parents=True, exist_ok=True)
    # A dedicated SQLite writer lock survives multiple coordinators and is released
    # on close or process exit. Never hold the job ledger while waiting on Git.
    with closing(sqlite3.connect(folder / (key + ".sqlite"), timeout=120)) as lock:
        try:
            lock.execute("begin immediate")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("could not lock the Git worktree registry") from exc
        yield


def create(project: Project, run_id: str, label: str, *, base: str | None = None) -> tuple[Path, str]:
    """Return (workdir, branch). With isolation: none the project folder is used as is."""
    if project.isolation == "none":
        return project.path, ""
    if not is_git_repo(project.path):
        raise RuntimeError(f"{project.path} is not a git repository; run `git init` there "
                           f"or set isolation: none for project {project.name}")
    base = base or revision(project)
    branch = f"fo/{run_id}-{label}"
    wt = home() / "worktrees" / project.name / f"{run_id}-{label}"
    wt.parent.mkdir(parents=True, exist_ok=True)
    with _metadata_lock(project):
        _git(project.path, "worktree", "add", "-q", "-b", branch, str(wt), base)
    return wt, branch


def head_tree(workdir: Path) -> str:
    return _git(workdir, "rev-parse", "HEAD^{tree}")


def commit_all(workdir: Path, message: str, *, before: str | None = None) -> bool:
    """Include edits already committed by the agent and ignore commits with no net change."""
    if before is None:
        before = head_tree(workdir)
    _git(workdir, "add", "-A")
    if _git(workdir, "status", "--porcelain"):
        _git(workdir, "-c", "user.name=FusionOpen", "-c", "user.email=fusionopen@localhost",
             "commit", "-q", "-m", message)
    return head_tree(workdir) != before


def diff(project: Project, branch: str) -> str:
    if not branch:
        return _git(project.path, "diff", check=False)
    base = _git(project.path, "merge-base", "HEAD", branch)
    return _git(project.path, "diff", f"{base}..{branch}")


def remove(project: Project, workdir: Path, branch: str, delete_branch: bool) -> None:
    if not branch:
        return
    with _metadata_lock(project):
        subprocess.run(["git", "-C", str(project.path), "worktree", "remove", "--force", str(workdir)],
                       capture_output=True)
        if workdir.exists():
            shutil.rmtree(workdir, ignore_errors=True)
        if delete_branch:
            subprocess.run(["git", "-C", str(project.path), "branch", "-D", branch], capture_output=True)


def merge(project: Project, branch: str) -> str:
    return _git(project.path, "merge", "--no-ff", "-m", f"Merge {branch} (FusionOpen)", branch)
