"""Tools backed by the memory store: facts, file lookup by (spoken) name, recent files."""

from __future__ import annotations

import datetime as dt
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

EXT_GROUPS = {
    "documents": ("pdf", "doc", "docx", "txt", "md", "odt", "rtf", "xlsx", "xls", "csv", "pptx", "ppt"),
    "images": ("png", "jpg", "jpeg", "gif", "webp", "bmp", "heic"),
    "code": ("py", "js", "ts", "tsx", "jsx", "java", "dart", "go", "rs", "cs", "cpp", "c", "html", "css", "json"),
    "media": ("mp3", "mp4", "wav", "mkv", "mov", "m4a"),
}


class Remember(Tool):
    name = "remember"
    description = (
        "Store a fact or preference the user wants you to keep, as subject / relation / value. "
        "E.g. 'my manager is Priya' -> subject 'user', relation 'manager', value 'Priya'. "
        "A new value for the same subject and relation replaces the old one."
    )
    parameters = {
        "type": "object",
        "properties": {
            "subject": {"type": "string", "description": "Who or what the fact is about; 'user' for the user"},
            "relation": {"type": "string", "description": "e.g. manager, favourite browser, usual music app"},
            "value": {"type": "string"},
        },
        "required": ["subject", "relation", "value"],
    }
    risk = RiskTier.REVERSIBLE

    def __init__(self, memory: Any):
        self.memory = memory

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"remember that {args.get('subject')} {args.get('relation')} is {args.get('value')}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        item = self.memory.facts.remember(args["subject"], args["relation"], args["value"])
        return ToolResult(True, f"I'll remember that {args['subject']} {args['relation']} is {args['value']}.",
                          {"id": item}, undo={"id": item})  # fmt: skip

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        ok = self.memory.store.delete(undo["id"])
        return ToolResult(ok, "Forgot it again." if ok else "That memory was already gone.")


class Forget(Tool):
    name = "forget"
    description = "Delete a remembered fact, found by words from it (e.g. 'manager')."
    parameters = {"type": "object", "properties": {"about": {"type": "string"}}, "required": ["about"]}
    risk = RiskTier.REVERSIBLE

    def __init__(self, memory: Any):
        self.memory = memory

    def run(self, args: dict[str, Any]) -> ToolResult:
        removed = self.memory.facts.forget(args["about"])
        if not removed:
            raise ToolError(f"I don't have anything remembered about {args['about']!r}")
        return ToolResult(True, "Forgot: " + "; ".join(removed))


class RecallMemory(Tool):
    name = "recall_memory"
    description = "Look up what the user told you to remember. Empty query lists everything."
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}, "required": []}
    risk = RiskTier.READ

    def __init__(self, memory: Any):
        self.memory = memory

    def run(self, args: dict[str, Any]) -> ToolResult:
        query = (args.get("query") or "").strip()
        facts = self.memory.facts.recall(query, k=10, min_score=0.0) if query else self.memory.facts.all()[:30]
        if not facts:
            return ToolResult(True, "Nothing remembered" + (f" about {query!r}." if query else " yet."))
        return ToolResult(True, "; ".join(f["text"] for f in facts))


class FindFile(Tool):
    name = "find_file"
    description = (
        "Find a file by its name as the user said it, even if misheard ('notes dot text' finds notes.txt, "
        "'budget spreadsheet' finds budget.xlsx). Searches the indexed user folders; returns full paths."
    )
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
        "required": ["name"],
    }
    risk = RiskTier.READ

    def __init__(self, memory: Any):
        self.memory = memory

    def run(self, args: dict[str, Any]) -> ToolResult:
        if self.memory.store.file_count() == 0:
            raise ToolError("the file index is still being built; use search_files instead")
        hits = self.memory.system.find_files(args["name"], args.get("limit", 5))
        if not hits:
            return ToolResult(True, f"No file named like {args['name']!r} in the indexed folders.")
        return ToolResult(True, "; ".join(p for p, _ in hits), {"paths": [p for p, _ in hits]})


class RecentFiles(Tool):
    name = "recent_files"
    description = (
        "Most recently modified files in the user's folders, optionally only documents, images, code or media."
    )
    parameters = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["any", *EXT_GROUPS]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30},
        },
        "required": [],
    }
    risk = RiskTier.READ

    def __init__(self, memory: Any):
        self.memory = memory

    def run(self, args: dict[str, Any]) -> ToolResult:
        exts = EXT_GROUPS.get(args.get("kind", "any"), ())
        rows = self.memory.store.recent_files(args.get("limit", 10), exts)
        if not rows:
            return ToolResult(True, "No indexed files yet.")
        text = "; ".join(f"{p} ({dt.datetime.fromtimestamp(m):%d %b %H:%M})" for p, m in rows)
        return ToolResult(True, text, {"paths": [p for p, _ in rows]})


def build(memory: Any) -> list[Tool]:
    return [Remember(memory), Forget(memory), RecallMemory(memory), FindFile(memory), RecentFiles(memory)]
