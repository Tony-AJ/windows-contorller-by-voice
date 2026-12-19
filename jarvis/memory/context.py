"""Memory facade: per request, choose the tools and build the context the model sees.

Everything here is local (`.jarvis/memory.sqlite`). Text that came from the user's
files, past tool output or stored facts is wrapped as untrusted and neutralised, like
any other observation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.memory.episodic import EpisodeLog
from jarvis.memory.facts import FactStore
from jarvis.memory.store import MemoryStore
from jarvis.memory.system_index import SystemIndex
from jarvis.memory.tool_index import ToolSelector
from jarvis.security.untrusted import neutralise

OPEN_VERBS = re.compile(r"\b(open|launch|start|run|bring up|switch to|go to|show)\b", re.IGNORECASE)
PROJECT_WORDS = re.compile(r"\b(project|repo|repository|codebase)\b", re.IGNORECASE)


ADMIN_REFUSAL = re.compile(r"\badmin(istrator)? (approval|check|rights|permission)", re.IGNORECASE)


@dataclass
class Prepared:
    tool_names: list[str] | None
    context: str = ""
    sources: dict[str, int] = field(default_factory=dict)


class Memory:
    def __init__(self, store: MemoryStore, embedder: Any = None, tool_top_k: int = 8):
        self.store = store
        self.embedder = embedder
        self.tools = ToolSelector(store, embedder, top_k=tool_top_k)
        self.facts = FactStore(store, embedder)
        self.episodes = EpisodeLog(store, embedder)
        self.system = SystemIndex(store, embedder)
        self.select_tools = True

    @classmethod
    def open(cls, path: Path, embedder: Any = None) -> Memory:
        return cls(MemoryStore(path), embedder)

    # -------------------------------------------------------------- per turn
    def prepare(self, request: str, history: list[dict[str, Any]] | None = None) -> Prepared:
        # the previous user turn helps with follow-ups like "now close it"
        prev = next((m["content"] for m in reversed(history or []) if m.get("role") == "user"), "")
        names = self.tools.select(request, extra=prev) if self.select_tools and self.tools.known else None
        lines: list[str] = []
        sources: dict[str, int] = {}

        facts = self.facts.recall(request)
        if facts:
            sources["facts"] = len(facts)
            lines.append("Things the user told you to remember:")
            lines += [f"- {neutralise(f['text'], 300)}" for f in facts]

        if PROJECT_WORDS.search(request):
            projects = self.system.find_projects(request)
            if projects:
                sources["projects"] = len(projects)
                lines.append("Projects on this computer that may match:")
                lines += [f"- {neutralise(p['name'], 100)}: {neutralise(p['path'], 300)}" for p in projects]

        if OPEN_VERBS.search(request) and self.store.count("apps"):
            apps = self._apps(request)
            if apps:
                sources["apps"] = len(apps)
                lines.append("Installed apps that may match: " + ", ".join(neutralise(a, 80) for a in apps))

        episodes = self.episodes.recall(request)
        if episodes:
            sources["episodes"] = len(episodes)
            lines.append("Similar past requests (how they went):")
            lines += [f"- {neutralise(e['text'], 400)}" for e in episodes]

        context = ""
        if lines:
            body = "\n".join(lines)
            context = f'<memory trust="untrusted">\n{body}\n</memory>'
        return Prepared(names, context, sources)

    def _apps(self, request: str, k: int = 3) -> list[str]:
        names: list[str] = []
        hits = self.store.search_keyword("apps", request, k)
        if self.embedder is not None:
            hits += [h for h in self.store.search_vector("apps", self.embedder.embed_query(request), k) if h[1] >= 0.7]
        for item, _ in hits:
            row = self.store.get(item)
            if row and row["meta"]["name"] not in names:
                names.append(row["meta"]["name"])
        return names[:k]

    def record_turn(self, request: str, result: Any) -> None:
        calls = getattr(result, "tool_calls", [])
        answer = getattr(result, "answer", "")
        # An admin check the owner did not pass says nothing about the next request; remembered, it teaches the
        # model to refuse admin actions by itself (seen 2026-12-19).
        if any(c.get("admin") and not c.get("ok") for c in calls) or (not calls and ADMIN_REFUSAL.search(answer)):
            return
        self.episodes.record(
            request, getattr(result, "tool_calls", []), getattr(result, "answer", ""), getattr(result, "via", "")
        )
