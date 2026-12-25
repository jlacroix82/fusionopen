"""Find programs on PATH, skipping folders that Windows will not let us launch from.

An MSIX-packaged host (Hermes Agent, for one) puts its bundled tools, such as git,
under C:\\Program Files\\WindowsApps\\<package> at the front of PATH for the
processes it starts. Those files can only be launched by the package itself, so
CreateProcess from FusionOpen fails with "Access is denied". Skipping those
folders finds the user's own copy further down PATH instead.
"""

from __future__ import annotations

import os
import shutil


def _launchable(folder: str) -> bool:
    if os.name != "nt":
        return True
    norm = os.path.normcase(os.path.normpath(folder))
    pf = os.path.normcase(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files")
    return not norm.startswith(os.path.join(pf, "windowsapps") + os.sep)


def which(name: str) -> str | None:
    """shutil.which, minus PATH folders that belong to a packaged app."""
    if os.path.dirname(name):
        return shutil.which(name)
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d and _launchable(d)]
    return shutil.which(name, path=os.pathsep.join(dirs))


def git() -> str:
    return "git" if os.name != "nt" else which("git") or "git"
