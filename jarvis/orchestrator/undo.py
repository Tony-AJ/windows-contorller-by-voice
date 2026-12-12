"""Undo journal: reversible tool calls record how to reverse themselves; `undo_last` replays the newest."""

from __future__ import annotations

import datetime as dt
import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

MAX_ENTRIES = 50


@dataclass
class UndoEntry:
    tool: str
    description: str
    payload: dict[str, Any]
    ts: str


class UndoJournal:
    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        self.entries: list[UndoEntry] = []
        if path is not None and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines()[-MAX_ENTRIES:]:
                try:
                    self.entries.append(UndoEntry(**json.loads(line)))
                except (ValueError, TypeError):
                    continue

    def push(self, tool: str, description: str, payload: dict[str, Any]) -> None:
        entry = UndoEntry(tool, description, payload, dt.datetime.now().astimezone().isoformat())
        with self._lock:
            self.entries.append(entry)
            self.entries = self.entries[-MAX_ENTRIES:]
            self._save()

    def pop(self) -> UndoEntry | None:
        with self._lock:
            entry = self.entries.pop() if self.entries else None
            self._save()
            return entry

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("".join(json.dumps(asdict(e)) + "\n" for e in self.entries), encoding="utf-8")


class UndoLast(Tool):
    name = "undo_last"
    description = "Undo the most recent reversible action Jarvis took (volume, brightness, move, rename, new folder)."
    risk = RiskTier.REVERSIBLE

    def __init__(self, journal: UndoJournal, registry: Any):
        self.journal = journal
        self.registry = registry

    def describe_call(self, args: dict[str, Any]) -> str:
        top = self.journal.entries[-1].description if self.journal.entries else "nothing"
        return f"undo: {top}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        entry = self.journal.pop()
        if entry is None:
            raise ToolError("there is nothing to undo")
        tool = self.registry.get(entry.tool)
        if tool is None:
            raise ToolError(f"cannot undo {entry.description}: tool {entry.tool} is gone")
        result = tool.undo(entry.payload)
        prefix = "Undid" if result.ok else "Could not undo"
        return ToolResult(result.ok, f"{prefix} '{entry.description}': {result.output}")
