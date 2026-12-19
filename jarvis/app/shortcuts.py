"""Start menu and desktop shortcuts for the Jarvis app (`jarvis --shortcuts on|off`). Per user, no admin rights."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from jarvis.startup import launcher

NAME = "Jarvis.lnk"
ICON = Path(__file__).with_name("jarvis.ico")
MAKE = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JARVIS_LNK); $s.TargetPath = $env:JARVIS_EXE; "
    "$s.Arguments = '--app'; $s.WorkingDirectory = $env:JARVIS_DIR; $s.IconLocation = $env:JARVIS_ICON; "
    "$s.Description = 'Jarvis: your voice and text assistant'; $s.Save()"
)


def _known_folder(csidl: int) -> Path | None:
    import ctypes

    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer) != 0:
        return None
    return Path(buffer.value)


def places() -> list[Path]:
    """Start menu Programs and the desktop, wherever Windows keeps them (the desktop may live in OneDrive)."""
    found = [_known_folder(0x02), _known_folder(0x10)]  # CSIDL_PROGRAMS, CSIDL_DESKTOPDIRECTORY
    return [folder / NAME for folder in found if folder is not None]


def target() -> tuple[str, str]:
    """(program, working folder) for the shortcut: jarvisw.exe, so no console window opens."""
    exe = launcher(windowless=True).split('" ', 1)[0].strip('"')
    return exe, str(Path(__file__).resolve().parents[2])


def create(run=subprocess.run) -> list[Path]:
    exe, folder = target()
    made = []
    for path in places():
        if not path.parent.exists():
            continue
        env = {**os.environ, "JARVIS_LNK": str(path), "JARVIS_EXE": exe, "JARVIS_DIR": folder, "JARVIS_ICON": str(ICON)}
        result = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", MAKE], env=env, capture_output=True,
                     timeout=30, creationflags=0x08000000)  # fmt: skip
        if result.returncode == 0:
            made.append(path)
    return made


def remove() -> list[Path]:
    gone = []
    for path in places():
        try:
            path.unlink()
            gone.append(path)
        except FileNotFoundError:
            pass
    return gone
