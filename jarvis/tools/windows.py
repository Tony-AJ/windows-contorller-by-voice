"""Window management through the Win32 API (pywin32)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psutil

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

try:  # imported lazily so the package still imports (and tests run) without pywin32
    import win32api
    import win32con
    import win32gui
    import win32process
except ImportError:  # pragma: no cover
    win32api = win32con = win32gui = win32process = None

SKIP_TITLES = {"Program Manager", "Windows Input Experience", "Settings", ""}


@dataclass(frozen=True)
class Window:
    hwnd: int
    title: str
    process: str
    pid: int


def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return "?"


def list_windows() -> list[Window]:
    """Visible, titled, top-level application windows."""
    out: list[Window] = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetParent(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if title in SKIP_TITLES:
            return True
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex & win32con.WS_EX_TOOLWINDOW:
            return True
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        out.append(Window(hwnd, title, _process_name(pid), pid))
        return True

    win32gui.EnumWindows(visit, None)
    return out


def find_windows(query: str) -> list[Window]:
    """Windows whose title or process name contains `query` (case-insensitive)."""
    q = query.lower().strip()
    if q.endswith(".exe"):
        q = q[:-4]
    return [w for w in list_windows() if q in w.title.lower() or q in w.process.lower().removesuffix(".exe")]


def find_one(query: str) -> Window:
    matches = find_windows(query)
    if not matches:
        raise ToolError(f"no open window matches {query!r}")
    return matches[0]  # EnumWindows is in z-order: the first is the most recently used


def focus(hwnd: int) -> None:
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    # Windows only lets the foreground process change focus; a synthetic Alt press satisfies that rule.
    win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
    win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32gui.SetForegroundWindow(hwnd)


def close_window(hwnd: int) -> None:
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)


def snap(hwnd: int, side: str) -> None:
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
    left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Work"]
    width = (right - left) // 2
    x = left if side == "left" else left + width
    win32gui.MoveWindow(hwnd, x, top, width, bottom - top, True)


class ListWindows(Tool):
    name = "list_windows"
    description = "List open application windows with their titles and process names."
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        windows = list_windows()
        text = "; ".join(f"{w.title} [{w.process}]" for w in windows[:30]) or "No open windows."
        return ToolResult(True, text, {"windows": [{"title": w.title, "process": w.process} for w in windows]})


ACTIONS = ["focus", "minimize", "maximize", "restore", "snap_left", "snap_right", "minimize_all"]


class WindowAction(Tool):
    name = "window_action"
    description = (
        "Act on an open window found by part of its title or its app name: focus (switch to), minimize, maximize, "
        "restore, snap_left, snap_right. minimize_all shows the desktop and needs no target."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ACTIONS},
            "target": {"type": "string", "description": "Part of the window title or app name"},
        },
        "required": ["action"],
    }
    risk = RiskTier.REVERSIBLE

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{args.get('action')} {args.get('target', '')}".strip()

    def run(self, args: dict[str, Any]) -> ToolResult:
        action = args["action"]
        if action == "minimize_all":
            shell = win32gui.FindWindow("Shell_TrayWnd", None)
            win32gui.SendMessage(shell, win32con.WM_COMMAND, 419, 0)  # 419: minimize all
            return ToolResult(True, "Showing the desktop.")
        if not args.get("target"):
            raise ToolError(f"{action} needs a target window")
        w = find_one(args["target"])
        if action == "focus":
            focus(w.hwnd)
        elif action == "minimize":
            win32gui.ShowWindow(w.hwnd, win32con.SW_MINIMIZE)
        elif action == "maximize":
            win32gui.ShowWindow(w.hwnd, win32con.SW_MAXIMIZE)
            focus(w.hwnd)
        elif action == "restore":
            win32gui.ShowWindow(w.hwnd, win32con.SW_RESTORE)
        elif action in ("snap_left", "snap_right"):
            snap(w.hwnd, action.removeprefix("snap_"))
            focus(w.hwnd)
        return ToolResult(True, f"{action.replace('_', ' ').capitalize()}: {w.title}.")


TOOLS = [ListWindows(), WindowAction()]
