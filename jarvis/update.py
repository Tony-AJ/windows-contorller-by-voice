"""`jarvis --update`: bring this copy up to date from its git remote, safely.

Refuses when there are local changes (nothing is ever overwritten or stashed), only fast-forwards, then reinstalls
the package so new dependencies and launchers appear. .env, .jarvis/ (memory, logs, routines) are untouched.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

from jarvis.config import ROOT

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=300)


def update(run: Runner = _run, say: Callable[[str], None] = print) -> int:
    if run(["git", "rev-parse", "--is-inside-work-tree"]).returncode != 0:
        say("This copy is not a git checkout; reinstall with install.ps1 instead.")
        return 2
    dirty = run(["git", "status", "--porcelain", "--untracked-files=no"]).stdout.strip()
    if dirty:
        say("You have local changes to Jarvis's files; commit or undo them first. Nothing was changed.")
        return 1
    if run(["git", "fetch", "--quiet"]).returncode != 0:
        say("Could not reach the git remote.")
        return 1
    behind = run(["git", "rev-list", "--count", "HEAD..@{u}"]).stdout.strip() or "0"
    if behind == "0":
        say("Jarvis is up to date.")
        return 0
    pull = run(["git", "pull", "--ff-only", "--quiet"])
    if pull.returncode != 0:
        say("Can't update by fast-forward (this branch has its own commits). Nothing was changed.")
        return 1
    install = run([sys.executable, "-m", "pip", "install", "--quiet", "-e", "."])
    if install.returncode != 0:
        say("Updated the code, but reinstalling failed: " + (install.stderr or "").strip()[-300:])
        return 1
    say(f"Updated: {behind} new change(s). Restart Jarvis to use them.")
    return 0
