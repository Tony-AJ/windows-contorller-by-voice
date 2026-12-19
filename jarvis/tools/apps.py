"""Launch and close applications.

Apps are found through `Get-StartApps` (everything in the Start menu, desktop and
Store apps alike) and launched through `shell:AppsFolder\\<AppID>`, the same path the
Start menu uses. Names are matched fuzzily; a tie is returned to the model as a
question instead of a guess.
"""

from __future__ import annotations

import difflib
import json
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import psutil

from jarvis.tools import windows as win
from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.winutil import UTF8_PREAMBLE, run_powershell


@dataclass(frozen=True)
class App:
    name: str
    app_id: str


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("-", " ").replace("_", " ").split())


class AppIndex:
    """Start-menu apps, loaded once and refreshed on demand."""

    TTL_S = 600

    def __init__(self, loader=None):
        self._loader = loader or self._load_start_apps
        self._apps: list[App] = []
        self._loaded_at = 0.0

    @staticmethod
    def _load_start_apps() -> list[App]:
        script = UTF8_PREAMBLE + "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        try:
            proc = run_powershell(script, timeout_s=45.0)  # slow when the laptop is busy (e.g. a model loading)
        except subprocess.TimeoutExpired as exc:
            raise ToolError("the Start menu app list took too long to read") from exc
        if proc.returncode != 0 or not proc.stdout.strip():
            raise ToolError("could not read the Start menu app list")
        rows = json.loads(proc.stdout)
        if isinstance(rows, dict):
            rows = [rows]
        return [App(r["Name"], r["AppID"]) for r in rows if r.get("Name") and r.get("AppID")]

    def apps(self) -> list[App]:
        if not self._apps or time.monotonic() - self._loaded_at > self.TTL_S:
            self._apps = self._loader()
            self._loaded_at = time.monotonic()
        return self._apps

    def match(self, query: str, limit: int = 5) -> list[tuple[float, App]]:
        """Best matches, best first: exact 1.0, prefix 0.9, word prefix 0.85, substring 0.8, else fuzzy ratio."""
        q = _norm(query)
        scored = []
        for app in self.apps():
            n = _norm(app.name)
            if n == q:
                score = 1.0
            elif n.startswith(q):
                score = 0.9
            elif any(w.startswith(q) for w in n.split()):
                score = 0.85
            elif q in n:
                score = 0.8
            else:
                score = difflib.SequenceMatcher(None, q, n).ratio() * 0.9
            if score >= 0.6:
                scored.append((round(score, 3), app))
        scored.sort(key=lambda s: (-s[0], len(s[1].name)))
        return scored[:limit]

    def confident(self, query: str, min_score: float = 0.85) -> bool:
        """True when `query` names one installed app clearly enough to launch without asking the model."""
        try:
            matches = self.match(query)
        except ToolError:
            return False
        if not matches or matches[0][0] < min_score:
            return False
        return len([s for s, _ in matches if s == matches[0][0]]) == 1 or matches[0][0] == 1.0

    def resolve(self, query: str) -> App:
        matches = self.match(query)
        if not matches:
            raise ToolError(f"no installed app matches {query!r}")
        best_score, best = matches[0]
        ties = [a.name for s, a in matches if s == best_score and a.name != best.name]
        # equal score with different names: ask, unless one name is the exact query
        if ties and best_score < 1.0:
            names = ", ".join([best.name, *ties][:5])
            raise ToolError(f"{query!r} is ambiguous; which one: {names}?")
        return best


INDEX = AppIndex()


class OpenApp(Tool):
    name = "open_app"
    description = "Open (launch) an installed application by name, e.g. 'notepad', 'chrome', 'spotify', 'vs code'."
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "App name as the user said it"}},
        "required": ["name"],
    }
    risk = RiskTier.REVERSIBLE

    def __init__(self, index: AppIndex = INDEX):
        self.index = index

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"open {args.get('name')}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        app = self.index.resolve(args["name"])
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.app_id}"])
        return ToolResult(True, f"Opened {app.name}.", {"app": app.name, "app_id": app.app_id})


class FindApps(Tool):
    name = "find_apps"
    description = "Search installed applications by name; use when unsure what an app is called."
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    risk = RiskTier.READ

    def __init__(self, index: AppIndex = INDEX):
        self.index = index

    def run(self, args: dict[str, Any]) -> ToolResult:
        matches = self.index.match(args["query"], limit=10)
        if not matches:
            return ToolResult(True, f"No installed app matches {args['query']!r}.")
        return ToolResult(True, "; ".join(a.name for _, a in matches), {"apps": [a.name for _, a in matches]})


class CloseApp(Tool):
    name = "close_app"
    description = (
        "Close an application by name or window title. Normally asks it to close politely (it can still offer to "
        "save). force=true kills the process and loses unsaved work."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "App/process name or part of a window title"},
            "force": {
                "type": "boolean",
                "description": "Kill instead of closing. Only if the user says it is frozen or asks to force it",
            },
        },
        "required": ["name"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return RiskTier.DESTRUCTIVE if args.get("force") else self.risk

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{'force-kill' if args.get('force') else 'close'} {args.get('name')}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        windows = win.find_windows(args["name"])
        if not windows:
            raise ToolError(f"no open window matches {args['name']!r}")
        if args.get("force"):
            pids = {w.pid for w in windows}
            killed = []
            for pid in pids:
                try:
                    proc = psutil.Process(pid)
                    killed.append(proc.name())
                    proc.kill()
                except psutil.Error:
                    pass
            return ToolResult(True, f"Killed {', '.join(sorted(set(killed))) or 'nothing'}.")
        for w in windows:
            win.close_window(w.hwnd)
        titles = ", ".join(w.title for w in windows[:5])
        return ToolResult(True, f"Asked {len(windows)} window(s) to close: {titles}.")


TOOLS = [OpenApp(), FindApps(), CloseApp()]
