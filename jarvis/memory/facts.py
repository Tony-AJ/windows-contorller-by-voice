"""Facts the user asked Jarvis to remember, as (subject, relation, value) triples linked in a graph.

"my manager is Priya" -> (user, manager, Priya). Entities become graph nodes, so a
question about one thing can reach facts about things linked to it ("the project my
manager owns" -> Priya -> owns -> inventory app).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from jarvis.memory.fusion import FusionConfig, expand, rrf, score
from jarvis.memory.store import MemoryStore

COLLECTION = "facts"
HUBS = frozenset({"entity:user", "entity:me", "entity:i", "entity:my"})


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "x"


def fact_id(subject: str, relation: str, value: str) -> str:
    key = f"{slug(subject)}|{slug(relation)}|{slug(value)}"
    return "fact:" + hashlib.sha1(key.encode()).hexdigest()[:16]


def fact_text(subject: str, relation: str, value: str) -> str:
    return f"{subject} {relation.replace('_', ' ')}: {value}"


class FactStore:
    def __init__(self, store: MemoryStore, embedder: Any = None):
        self.store = store
        self.embedder = embedder
        self.config = FusionConfig(top_k=6, max_depth=2, alpha=0.7, beta=0.4, gamma=0.1)

    def remember(self, subject: str, relation: str, value: str, source: str = "user") -> str:
        subject, relation, value = subject.strip(), relation.strip(), value.strip()
        # one value per (subject, relation): "my browser is firefox" replaces "my browser is chrome"
        for row in self.store.items(COLLECTION):
            m = row["meta"]
            if slug(m.get("subject", "")) == slug(subject) and slug(m.get("relation", "")) == slug(relation):
                self.store.delete(row["id"])
        item = fact_id(subject, relation, value)
        text = fact_text(subject, relation, value)
        vec = self.embedder.embed([text])[0] if self.embedder else None
        meta = {"subject": subject, "relation": relation, "value": value, "source": source}
        self.store.upsert(COLLECTION, item, text, meta, vec)
        subj, val = f"entity:{slug(subject)}", f"entity:{slug(value)}"
        self.store.add_edge(item, "about", subj)
        self.store.add_edge(item, "about", val)
        self.store.add_edge(subj, "has_fact", item)
        self.store.add_edge(val, "has_fact", item)
        return item

    def _successors(self, node: str, limit: int) -> list:
        # the user is the subject of nearly every fact: expanding through that hub links everything to everything
        if node in HUBS:
            return []
        return self.store.successors(node, limit)

    def forget(self, query: str) -> list[str]:
        """Delete the facts that best match `query` (an id, or words from the fact)."""
        if query.startswith("fact:"):
            return [query] if self.store.delete(query) else []
        hits = self.recall(query, k=1, min_score=0.0)
        removed = []
        for h in hits:
            if self.store.delete(h["id"]):
                removed.append(h["text"])
        return removed

    def all(self) -> list[dict[str, Any]]:
        return self.store.items(COLLECTION)

    def recall(self, text: str, k: int = 5, min_score: float = 0.15) -> list[dict[str, Any]]:
        """Facts relevant to `text`: keyword + vector seeds, then 2-hop expansion through entities."""
        if self.store.count(COLLECTION) == 0:
            return []
        keyword = [i for i, _ in self.store.search_keyword(COLLECTION, text, 10)]
        vector: list[str] = []
        if self.embedder is not None:
            vector = [
                i for i, s in self.store.search_vector(COLLECTION, self.embedder.embed_query(text), 10) if s >= 0.5
            ]
        seeds = rrf(vector, keyword)
        if not seeds:
            return []
        ranked = score(expand(seeds, self._successors, self.config), self.config)
        out = []
        for c in ranked:
            # graph hits score low by construction (beta * decay); reaching one at all is the signal
            if not c.id.startswith("fact:") or (c.origin == "seed" and c.score < min_score):
                continue
            row = self.store.get(c.id)
            if row:
                out.append({"id": c.id, "text": row["text"], "score": c.score, "via": c.origin, **row["meta"]})
            if len(out) >= k:
                break
        return out
