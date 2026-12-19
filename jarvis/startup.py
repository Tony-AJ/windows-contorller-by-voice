"""Start things when the user signs in, through the per-user Run key (HKCU\\...\\CurrentVersion\\Run).

No admin rights (Task Scheduler sign-in triggers need them). Used for Jarvis itself (`jarvis --startup on|off|status`)
and for routines scheduled 'logon'. Values are named "Jarvis" and "Jarvis routine <name>"; nothing else is touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_VALUE = "Jarvis"


def launcher(windowless: bool = True) -> str:
    """jarvisw.exe (no console window) when installed, else jarvis.exe, else the interpreter."""
    scripts = Path(sys.executable).parent
    for name in (["jarvisw.exe"] if windowless else []) + ["jarvis.exe"]:
        if (scripts / name).exists():
            return f'"{scripts / name}"'
    pythonw = scripts / "pythonw.exe"
    interpreter = pythonw if windowless and pythonw.exists() else Path(sys.executable)
    return f'"{interpreter}" -m jarvis.cli'


class RunKey:
    """The per-user Run key; replaceable in tests."""

    def set(self, name: str, command: str) -> None:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)

    def get(self, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return None

    def delete(self, name: str) -> bool:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
            return True
        except FileNotFoundError:
            return False


REGISTRY = RunKey()


def app_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("webview") is not None


def enable(reg: RunKey = REGISTRY, app: bool | None = None) -> str:
    """The app (in the tray, window hidden) when pywebview is installed, else console-free voice mode."""
    app = app_available() if app is None else app
    reg.set(APP_VALUE, f"{launcher()} --app --hidden" if app else f"{launcher()} --voice")
    if app:
        return "Jarvis will start in the tray when you sign in."
    return "Jarvis will start in voice mode when you sign in."


def disable(reg: RunKey = REGISTRY) -> str:
    return "Jarvis will no longer start at sign-in." if reg.delete(APP_VALUE) else "Start at sign-in was not on."


def status(reg: RunKey = REGISTRY) -> str:
    return "Start at sign-in is on." if reg.get(APP_VALUE) else "Start at sign-in is off."


def routine_value(name: str) -> str:
    return f"{APP_VALUE} routine {name}"
