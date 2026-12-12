"""Read-only system tools (tier 0). Phase 0 proof that the loop, policy and audit work end to end."""

from __future__ import annotations

import datetime as dt
import platform
from typing import Any

import psutil

from jarvis.tools.base import RiskTier, Tool, ToolResult


class GetTime(Tool):
    name = "get_time"
    description = "Current local date, time and weekday."
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        now = dt.datetime.now().astimezone()
        text = now.strftime("%A %d %B %Y, %H:%M %Z")
        return ToolResult(True, text, {"iso": now.isoformat()})


class SystemStatus(Tool):
    name = "system_status"
    description = "Battery level and charging state, CPU and memory use, OS version."
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        data: dict[str, Any] = {
            "os": f"{platform.system()} {platform.release()} ({platform.version()})",
            "cpu_percent": psutil.cpu_percent(interval=0.2),
            "memory_percent": psutil.virtual_memory().percent,
        }
        battery = psutil.sensors_battery()
        if battery is not None:
            data["battery_percent"] = round(battery.percent)
            data["plugged_in"] = bool(battery.power_plugged)
        parts = [f"OS {data['os']}", f"CPU {data['cpu_percent']}%", f"memory {data['memory_percent']}%"]
        if "battery_percent" in data:
            state = "charging" if data["plugged_in"] else "on battery"
            parts.append(f"battery {data['battery_percent']}% ({state})")
        return ToolResult(True, ", ".join(parts), data)


class ListProcesses(Tool):
    name = "list_processes"
    description = "Top running processes by memory use, with name and PID."
    parameters = {
        "type": "object",
        "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "How many"}},
        "required": [],
    }
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        limit = int(args.get("limit", 10))
        rows = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            info = p.info
            if info.get("memory_info") is None:
                continue
            rows.append((info["memory_info"].rss, info["pid"], info["name"] or "?"))
        rows.sort(reverse=True)
        top = rows[:limit]
        text = "; ".join(f"{name} (pid {pid}, {rss // (1024 * 1024)} MB)" for rss, pid, name in top)
        return ToolResult(True, text, {"processes": [{"pid": pid, "name": name} for _, pid, name in top]})


TOOLS = [GetTime(), SystemStatus(), ListProcesses()]
