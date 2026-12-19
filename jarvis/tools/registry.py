"""Tool registry: name lookup and schemas for the model."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from jarvis.tools.base import Tool

NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if not NAME.match(tool.name):
            raise ValueError(f"invalid tool name {tool.name!r}")
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name!r}")
        if not tool.description:
            raise ValueError(f"tool {tool.name!r} has no description")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def tools(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def schemas(self, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Schemas for `names` (all when None). Phase 3 passes the RAG-retrieved subset here."""
        chosen = self.names() if names is None else [n for n in names if n in self._tools]
        return [self._tools[n].schema() for n in chosen]

    def __len__(self) -> int:
        return len(self._tools)


def default_registry(journal: Any = None, memory: Any = None, routines: Any = None) -> ToolRegistry:
    """Every built-in tool; `undo_last` uses the journal; memory tools are added when memory is given."""
    from jarvis.orchestrator.undo import UndoJournal, UndoLast
    from jarvis.tools import apps, devices, files, powershell, system, ui, windows

    registry = ToolRegistry([*system.TOOLS, *apps.TOOLS, *windows.TOOLS, *devices.TOOLS, *files.TOOLS, *ui.build()])
    for tool in powershell.TOOLS:
        registry.register(tool)
    from jarvis.tools import browser

    for tool in browser.build():
        registry.register(tool)
    from jarvis import reminders
    from jarvis.tools import vision

    for tool in reminders.build():
        registry.register(tool)
    from jarvis import calendar_feed

    for tool in calendar_feed.build():
        registry.register(tool)

    for tool in vision.build():
        registry.register(tool)
    from jarvis.tools import admin

    for tool in admin.build():
        registry.register(tool)
    registry.register(UndoLast(journal if journal is not None else UndoJournal(None), registry))
    if routines is not None:
        from jarvis import routines as routine_tools

        for tool in routine_tools.build(routines):
            registry.register(tool)
    if memory is not None:
        from jarvis.tools import memory_tools

        for tool in memory_tools.build(memory):
            registry.register(tool)
    return registry
