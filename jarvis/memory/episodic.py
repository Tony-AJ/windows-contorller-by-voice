"""Past interactions: what was asked, what Jarvis did, how it went. Similar ones are shown to the model."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from jarvis.memory.store import MemoryStore

COLLECTION = "episodes"
MAX_EPISODES = 2000


class EpisodeLog:
    def __init__(self, store: MemoryStore, embedder: Any = None):
        self.store = store
        self.embedder = embedder

    def record(self, request: str, tool_calls: list[dict[str, Any]], answer: str, via: str = "") -> str | None:
        if not request.strip():
            return None
        done = [c for c in tool_calls if c.get("ok")]
        failed = [c for c in tool_calls if not c.get("ok")]
        did = "; ".join(f"{c['tool']}({json.dumps(c.get('arguments', {}), ensure_ascii=False)})" for c in done)
        parts = [f"User: {request}"]
        if did:
            parts.append(f"Did: {did}")
        if failed:
            parts.append("Failed or refused: " + ", ".join(f"{c['tool']} ({c.get('decision')})" for c in failed))
        parts.append(f"Answer: {answer[:200]}")
        text = " | ".join(parts)
        item = f"episode:{int(time.time() * 1000)}:{uuid.uuid4().hex[:6]}"
        vec = self.embedder.embed([request])[0] if self.embedder else None
        meta = {"request": request, "via": via, "ok": not failed, "ts": time.time()}
        self.store.upsert(COLLECTION, item, text, meta, vec)
        self._trim()
        return item

    def _trim(self) -> None:
        if self.store.count(COLLECTION) <= MAX_EPISODES:
            return
        for row in self.store.items(COLLECTION)[MAX_EPISODES:]:
            self.store.delete(row["id"])

    def recall(self, text: str, k: int = 3, min_sim: float = 0.72) -> list[dict[str, Any]]:
        """Most similar past requests (by meaning), most similar first."""
        if self.embedder is None:
            hits = self.store.search_keyword(COLLECTION, text, k)
        else:
            hits = [
                h for h in self.store.search_vector(COLLECTION, self.embedder.embed_query(text), k) if h[1] >= min_sim
            ]
        out = []
        for item, sim in hits:
            row = self.store.get(item)
            if row:
                out.append({"id": item, "text": row["text"], "score": round(sim, 3), **row["meta"]})
        return out
