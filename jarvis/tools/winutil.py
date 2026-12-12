"""Small Windows helpers shared by tools: PowerShell calls, known folders, path scope."""

from __future__ import annotations

import base64
import os
import subprocess
from functools import cache
from pathlib import Path

from jarvis.tools.base import RiskTier, ToolError

CREATE_NO_WINDOW = 0x08000000


def run_powershell(
    script: str, timeout_s: float = 20.0, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run a PowerShell script without a profile or a window. The script is passed encoded, never quoted."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        creationflags=CREATE_NO_WINDOW,
        env={**os.environ, **env} if env else None,
    )


UTF8_PREAMBLE = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"


# ------------------------------------------------------------------ folders

_FOLDER_IDS = {
    "desktop": "FOLDERID_Desktop",
    "documents": "FOLDERID_Documents",
    "downloads": "FOLDERID_Downloads",
    "pictures": "FOLDERID_Pictures",
    "music": "FOLDERID_Music",
    "videos": "FOLDERID_Videos",
}


@cache
def known_folder(alias: str) -> Path:
    """The real location of a user folder (Desktop and Documents may be redirected to OneDrive)."""
    alias = alias.lower()
    if alias == "home":
        return Path.home()
    try:
        from win32com.shell import shell, shellcon

        return Path(shell.SHGetKnownFolderPath(getattr(shellcon, _FOLDER_IDS[alias])))
    except Exception:
        return Path.home() / alias.capitalize()


ALIASES = tuple(_FOLDER_IDS) + ("home",)


def resolve_path(raw: str) -> Path:
    """An absolute path from an absolute path, `~`, or a folder alias such as `downloads/report.pdf`."""
    text = os.path.expandvars(raw.strip().strip('"'))
    if not text:
        raise ToolError("empty path")
    if text.startswith("~"):
        return Path(os.path.expanduser(text)).resolve()
    head, _, rest = text.replace("\\", "/").partition("/")
    if head.lower() in ALIASES:
        return (known_folder(head) / rest).resolve() if rest else known_folder(head)
    path = Path(text)
    if not path.is_absolute():
        raise ToolError(f"path {raw!r} must be absolute or start with one of: {', '.join(ALIASES)}")
    return path.resolve()


def _protected_roots() -> list[Path]:
    roots = []
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "ProgramW6432"):
        value = os.environ.get(var)
        if value:
            roots.append(Path(value).resolve())
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    roots += [drive / "$Recycle.Bin", drive / "System Volume Information", drive / "Recovery"]
    return roots


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def path_tier(path: Path) -> RiskTier:
    """SYSTEM for OS / program locations and drive roots, else READ (the tool decides the rest)."""
    if path.parent == path:  # a drive root such as C:\
        return RiskTier.SYSTEM
    if any(is_within(path, root) for root in _protected_roots()):
        return RiskTier.SYSTEM
    return RiskTier.READ
