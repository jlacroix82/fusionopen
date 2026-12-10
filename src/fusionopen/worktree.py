"""Per-attempt git worktrees so agents never edit the user's checkout directly."""

from __future__ import annotations

import shutil
import subprocess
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


def create(project: Project, run_id: str, label: str) -> tuple[Path, str]:
    """Return (workdir, branch). With isolation: none the project folder is used as is."""
    if project.isolation == "none":
        return project.path, ""
    if not is_git_repo(project.path):
        raise RuntimeError(f"{project.path} is not a git repository; run `git init` there "
                           f"or set isolation: none for project {project.name}")
    base = _git(project.path, "rev-parse", "HEAD")
    branch = f"fo/{run_id}-{label}"
    wt = home() / "worktrees" / project.name / f"{run_id}-{label}"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(project.path, "worktree", "add", "-q", "-b", branch, str(wt), base)
    return wt, branch


def commit_all(workdir: Path, message: str) -> bool:
    """Commit whatever the agent changed. Returns True if there was a change."""
    _git(workdir, "add", "-A")
    if not _git(workdir, "status", "--porcelain"):
        return False
    _git(workdir, "-c", "user.name=FusionOpen", "-c", "user.email=fusionopen@localhost",
         "commit", "-q", "-m", message)
    return True


def diff(project: Project, branch: str) -> str:
    if not branch:
        return _git(project.path, "diff", check=False)
    base = _git(project.path, "merge-base", "HEAD", branch)
    return _git(project.path, "diff", f"{base}..{branch}")


def remove(project: Project, workdir: Path, branch: str, delete_branch: bool) -> None:
    if not branch:
        return
    subprocess.run(["git", "-C", str(project.path), "worktree", "remove", "--force", str(workdir)],
                   capture_output=True)
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    if delete_branch:
        subprocess.run(["git", "-C", str(project.path), "branch", "-D", branch], capture_output=True)


def merge(project: Project, branch: str) -> str:
    """Merge a run's branch into the project's checkout. On a conflict the merge is aborted,
    so the checkout is left exactly as it was and the branch stays for review."""
    if _git(project.path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False):
        raise RuntimeError(f"{project.path} is in the middle of another merge; finish or abort it first")
    proc = subprocess.run(["git", "-C", str(project.path), "merge", "--no-ff", "-m",
                           f"Merge {branch} (FusionOpen)", branch], capture_output=True, text=True)
    if proc.returncode == 0:
        return proc.stdout.strip()
    subprocess.run(["git", "-C", str(project.path), "merge", "--abort"], capture_output=True)
    why = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
    raise RuntimeError(f"could not merge {branch} into {project.name}; nothing was changed. "
                       f"Resolve it by hand (git merge {branch}) or discard the run.\n{why}")
