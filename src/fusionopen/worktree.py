"""Per-attempt git worktrees so agents never edit the user's checkout directly."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path

from . import exe
from .config import Project, home


class HeadMoved(RuntimeError):
    """The checkout is not at the commit the caller tested against."""


def _git(path: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run([exe.git(), "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def is_git_repo(path: Path) -> bool:
    return subprocess.run([exe.git(), "-C", str(path), "rev-parse", "--is-inside-work-tree"],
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
        subprocess.run([exe.git(), "-C", str(project.path), "worktree", "remove", "--force", str(workdir)],
                       capture_output=True)
        if workdir.exists():
            shutil.rmtree(workdir, ignore_errors=True)
        if delete_branch:
            subprocess.run([exe.git(), "-C", str(project.path), "branch", "-D", branch], capture_output=True)


def _identity(path: Path) -> list[str]:
    """The merge commit is the user's, so use their identity. Fall back only when git has none."""
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if subprocess.run([exe.git(), "-C", str(path), "var", who], capture_output=True).returncode:
            return ["-c", "user.name=FusionOpen", "-c", "user.email=fusionopen@localhost"]
    return []


def merge_into(path: Path, ref: str) -> str:
    """Merge ref into the checkout at path. A merge that cannot finish is backed out."""
    def merging():
        return bool(_git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False))

    if merging():
        raise RuntimeError(f"{path} is in the middle of another merge; finish or abort it first")
    proc = subprocess.run([exe.git(), "-C", str(path), *_identity(path), "merge", "--no-ff", "-m",
                           f"Merge {ref} (FusionOpen)", ref],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode == 0:
        return proc.stdout.strip()
    why = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
    if merging():
        try:
            _git(path, "merge", "--abort")
        except RuntimeError as exc:
            raise RuntimeError(f"could not merge {ref}, and backing out failed. "
                               f"Inspect {path} before continuing.\n{exc}\n{why}") from exc
    raise RuntimeError(f"could not merge {ref}; the checkout was left as it was. "
                       f"Merge it by hand or discard the run.\n{why}")


def merge(project: Project, ref: str, *, expect: str | None = None) -> str:
    """Merge into the user's checkout. With expect, refuse if HEAD is no longer that commit."""
    with _metadata_lock(project):
        if expect is not None and revision(project) != expect:
            raise HeadMoved("the project moved to another commit")
        return merge_into(project.path, ref)
