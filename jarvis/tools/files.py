"""File tools. Deletes go to the Recycle Bin, moves never overwrite, OS and program folders are off limits.

Paths are absolute or start with a folder alias: desktop, documents, downloads,
pictures, music, videos, home. Desktop and Documents resolve to their real
(possibly OneDrive) location.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
import time
from pathlib import Path
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.winutil import path_tier, resolve_path

PATH_HINT = "Absolute path, or one starting with desktop/, documents/, downloads/, pictures/, music/, videos/, home/"
RUNNABLE = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".msix", ".scr", ".com"}
SKIP_DIRS = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin", ".gradle", ".cache"}
SEARCH_TIME_LIMIT_S = 6.0

# Set by the runtime when the file index is available: name -> [(path, score)]. Lets a tool that
# was given a misheard path ("notes.text") answer with the real candidates.
SUGGEST = None


def missing(path: Path) -> ToolError:
    hint = ""
    if SUGGEST is not None:
        try:
            matches = SUGGEST(path.name)
        except Exception:
            matches = []
        if matches:
            hint = "; did you mean: " + ", ".join(p for p, _ in matches[:3]) + "?"
    return ToolError(f"{path} does not exist{hint}")


def _tier_of(*raw_paths: str, base: RiskTier) -> RiskTier:
    tier = base
    for raw in raw_paths:
        if not raw:
            continue
        try:
            tier = max(tier, path_tier(resolve_path(raw)))
        except ToolError:
            pass  # reported by run()
    return tier


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"  # pragma: no cover


class ListFolder(Tool):
    name = "list_folder"
    description = "List what is in a folder (newest first)."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": PATH_HINT},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        "required": ["path"],
    }
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        folder = resolve_path(args["path"])
        if not folder.is_dir():
            raise ToolError(f"{folder} is not a folder")
        entries = sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        limit = args.get("limit", 30)
        rows = []
        for p in entries[:limit]:
            rows.append(f"{p.name}/" if p.is_dir() else f"{p.name} ({_size(p.stat().st_size)})")
        more = f" ...and {len(entries) - limit} more" if len(entries) > limit else ""
        return ToolResult(True, f"{folder}: " + ("; ".join(rows) or "empty") + more, {"folder": str(folder)})


class SearchFiles(Tool):
    name = "search_files"
    description = (
        "Find files or folders by name under a folder (default: home). The query is a part of the name, or a "
        "wildcard pattern such as '*.pdf'. Results newest first."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "folder": {"type": "string", "description": PATH_HINT},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "required": ["query"],
    }
    risk = RiskTier.READ

    def run(self, args: dict[str, Any]) -> ToolResult:
        root = resolve_path(args.get("folder") or "home")
        query = args["query"].lower().strip()
        wildcard = any(c in query for c in "*?[")
        limit = args.get("limit", 15)
        deadline = time.monotonic() + SEARCH_TIME_LIMIT_S
        hits: list[tuple[float, Path]] = []
        timed_out = False
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline:
                timed_out = True
                break
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for name in dirnames + filenames:
                low = name.lower()
                if fnmatch.fnmatch(low, query) if wildcard else query in low:
                    path = Path(dirpath) / name
                    try:
                        hits.append((path.stat().st_mtime, path))
                    except OSError:
                        continue
        hits.sort(reverse=True)
        shown = [str(p) for _, p in hits[:limit]]
        if not shown:
            text = f"Nothing named like {args['query']!r} under {root}."
        else:
            text = "; ".join(shown)
        if timed_out:
            text += " (search stopped early; narrow the folder for complete results)"
        return ToolResult(True, text, {"paths": shown, "total": len(hits)})


class OpenPath(Tool):
    name = "open_path"
    description = "Open a file with its default app, or a folder in File Explorer."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": PATH_HINT}},
        "required": ["path"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        tier = _tier_of(args.get("path", ""), base=self.risk)
        if Path(args.get("path", "")).suffix.lower() in RUNNABLE:
            tier = max(tier, RiskTier.DESTRUCTIVE)  # opening a program or script runs code
        return tier

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"open {args.get('path')}"

    def inputs(self, args: dict[str, Any]) -> list[str]:
        return [args["path"]]

    def run(self, args: dict[str, Any]) -> ToolResult:
        path = resolve_path(args["path"])
        if not path.exists():
            raise missing(path)
        os.startfile(str(path))
        return ToolResult(True, f"Opened {path.name}.", {"path": str(path)})


class CreateFolder(Tool):
    name = "create_folder"
    description = "Create a new folder (and missing parent folders)."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": PATH_HINT}},
        "required": ["path"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return _tier_of(args.get("path", ""), base=self.risk)

    def run(self, args: dict[str, Any]) -> ToolResult:
        path = resolve_path(args["path"])
        if path.exists():
            raise ToolError(f"{path} already exists")
        path.mkdir(parents=True)
        return ToolResult(True, f"Created {path}.", {"path": str(path)}, undo={"path": str(path)})

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        path = Path(result.data["path"])
        return None if path.is_dir() else f"{path} does not exist after creating it"

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        path = Path(undo["path"])
        try:
            path.rmdir()  # only if still empty
        except OSError:
            return ToolResult(False, f"{path} is not empty any more; left it in place.")
        return ToolResult(True, f"Removed {path}.")


class MovePath(Tool):
    name = "move_path"
    description = (
        "Move or rename a file or folder. If destination is an existing folder, the item goes inside it. "
        "Never overwrites an existing file."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": PATH_HINT},
            "destination": {"type": "string", "description": PATH_HINT},
        },
        "required": ["source", "destination"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return _tier_of(args.get("source", ""), args.get("destination", ""), base=self.risk)

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"move {args.get('source')} to {args.get('destination')}"

    def inputs(self, args: dict[str, Any]) -> list[str]:
        return [args["source"]]

    def run(self, args: dict[str, Any]) -> ToolResult:
        src = resolve_path(args["source"])
        dst = resolve_path(args["destination"])
        if not src.exists():
            raise missing(src)
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise ToolError(f"{dst} already exists; not overwriting")
        if not dst.parent.exists():
            raise ToolError(f"folder {dst.parent} does not exist")
        shutil.move(str(src), str(dst))
        return ToolResult(True, f"Moved to {dst}.", {"path": str(dst)}, undo={"from": str(dst), "to": str(src)})

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        dst, src = Path(result.data["path"]), Path(result.undo["to"])
        if not dst.exists():
            return f"{dst} does not exist after the move"
        if src.exists() and src.resolve() != dst.resolve():
            return f"{src} is still there after the move"
        return None

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        src, dst = Path(undo["from"]), Path(undo["to"])
        if not src.exists() or dst.exists():
            return ToolResult(False, "Cannot move it back: something changed since.")
        shutil.move(str(src), str(dst))
        return ToolResult(True, f"Moved back to {dst}.")


class DeletePath(Tool):
    name = "delete_path"
    description = "Delete a file or folder by moving it to the Recycle Bin (recoverable)."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": PATH_HINT}},
        "required": ["path"],
    }
    risk = RiskTier.DESTRUCTIVE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return _tier_of(args.get("path", ""), base=self.risk)

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"move {args.get('path')} to the Recycle Bin"

    def inputs(self, args: dict[str, Any]) -> list[str]:
        return [args["path"]]

    def run(self, args: dict[str, Any]) -> ToolResult:
        from send2trash import send2trash

        path = resolve_path(args["path"])
        if not path.exists():
            raise missing(path)
        send2trash(str(path))
        return ToolResult(True, f"Moved {path.name} to the Recycle Bin.", {"path": str(path)})

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        path = Path(result.data["path"])
        return f"{path} still exists after deleting it" if path.exists() else None


TOOLS = [ListFolder(), SearchFiles(), OpenPath(), CreateFolder(), MovePath(), DeletePath()]
