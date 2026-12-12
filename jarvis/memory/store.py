"""Local memory store: one SQLite file with items, vectors, full-text indexes, a graph and a file index.

Collections share the `items` table: tools, apps, facts, episodes. Vectors are float32
blobs, searched brute-force in numpy (thousands of items, well under a millisecond).
Keyword search is SQLite FTS5 (bm25). Files have their own table with a trigram index
so partial and misheard names still match.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from jarvis.memory.fusion import Edge

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, collection TEXT NOT NULL, text TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}',
  vector BLOB, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS items_collection ON items(collection);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(id UNINDEXED, collection UNINDEXED, text,
  tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS edges(
  src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL, weight REAL NOT NULL DEFAULT 1.0,
  PRIMARY KEY(src, rel, dst));
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL, ext TEXT NOT NULL, mtime REAL, size INTEGER);
CREATE INDEX IF NOT EXISTS files_mtime ON files(mtime);
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(path UNINDEXED, name, tokenize='trigram');
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""

WORD = re.compile(r"[\w']+", re.UNICODE)


def fts_query(text: str) -> str:
    """Any-word FTS5 query with every token quoted, so user text cannot inject FTS syntax."""
    words = [w.replace('"', "") for w in WORD.findall(text.lower()) if len(w) > 1]
    return " OR ".join(f'"{w}"' for w in words[:16])


class MemoryStore:
    def __init__(self, path: Path | str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self._matrix: dict[str, tuple[list[str], np.ndarray]] = {}

    # ------------------------------------------------------------------ items
    def upsert(self, collection: str, item_id: str, text: str, meta: dict | None = None, vector=None) -> None:
        blob = None if vector is None else np.asarray(vector, np.float32).tobytes()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO items(id, collection, text, meta, vector, updated) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET collection=excluded.collection, text=excluded.text, "
                "meta=excluded.meta, vector=COALESCE(excluded.vector, items.vector), updated=excluded.updated",
                (item_id, collection, text, json.dumps(meta or {}), blob, time.time()),
            )
            self.db.execute("DELETE FROM items_fts WHERE id=?", (item_id,))
            self.db.execute("INSERT INTO items_fts(id, collection, text) VALUES(?,?,?)", (item_id, collection, text))
            self._matrix.pop(collection, None)

    def delete(self, item_id: str) -> bool:
        with self.lock, self.db:
            row = self.db.execute("SELECT collection FROM items WHERE id=?", (item_id,)).fetchone()
            if not row:
                return False
            self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.db.execute("DELETE FROM items_fts WHERE id=?", (item_id,))
            self.db.execute("DELETE FROM edges WHERE src=? OR dst=?", (item_id, item_id))
            self._matrix.pop(row[0], None)
            return True

    def clear(self, collection: str) -> None:
        with self.lock, self.db:
            ids = [r[0] for r in self.db.execute("SELECT id FROM items WHERE collection=?", (collection,))]
            self.db.execute("DELETE FROM items WHERE collection=?", (collection,))
            self.db.execute("DELETE FROM items_fts WHERE collection=?", (collection,))
            self.db.executemany("DELETE FROM edges WHERE src=? OR dst=?", [(i, i) for i in ids])
            self._matrix.pop(collection, None)

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT id, collection, text, meta FROM items WHERE id=?", (item_id,)).fetchone()
        return None if row is None else {"id": row[0], "collection": row[1], "text": row[2], "meta": json.loads(row[3])}

    def items(self, collection: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id, text, meta FROM items WHERE collection=? ORDER BY updated DESC", (collection,)
            ).fetchall()
        return [{"id": r[0], "text": r[1], "meta": json.loads(r[2])} for r in rows]

    def count(self, collection: str) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM items WHERE collection=?", (collection,)).fetchone()[0]

    # ----------------------------------------------------------------- search
    def search_keyword(self, collection: str, text: str, k: int = 10) -> list[tuple[str, float]]:
        query = fts_query(text)
        if not query:
            return []
        with self.lock:
            rows = self.db.execute(
                "SELECT id, bm25(items_fts) FROM items_fts WHERE items_fts MATCH ? AND collection=? "
                "ORDER BY bm25(items_fts) LIMIT ?",
                (query, collection, k),
            ).fetchall()
        return [(r[0], -float(r[1])) for r in rows]  # bm25: lower is better

    def search_vector(self, collection: str, query_vector: np.ndarray, k: int = 10) -> list[tuple[str, float]]:
        ids, matrix = self._load_matrix(collection)
        if not ids:
            return []
        sims = matrix @ np.asarray(query_vector, np.float32)
        top = np.argsort(-sims)[:k]
        return [(ids[i], float(sims[i])) for i in top]

    def _load_matrix(self, collection: str) -> tuple[list[str], np.ndarray]:
        with self.lock:
            cached = self._matrix.get(collection)
            if cached is None:
                rows = self.db.execute(
                    "SELECT id, vector FROM items WHERE collection=? AND vector IS NOT NULL", (collection,)
                ).fetchall()
                ids = [r[0] for r in rows]
                matrix = np.stack([np.frombuffer(r[1], np.float32) for r in rows]) if rows else np.zeros((0, 1))
                cached = self._matrix[collection] = (ids, matrix)
            return cached

    # ------------------------------------------------------------------ graph
    def add_edge(self, src: str, rel: str, dst: str, weight: float = 1.0) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO edges(src, rel, dst, weight) VALUES(?,?,?,?) "
                "ON CONFLICT(src, rel, dst) DO UPDATE SET weight=excluded.weight",
                (src, rel, dst, weight),
            )

    def successors(self, node: str, limit: int = 50) -> list[Edge]:
        with self.lock:
            rows = self.db.execute(
                "SELECT src, dst, rel, weight FROM edges WHERE src=? ORDER BY weight DESC, dst LIMIT ?", (node, limit)
            ).fetchall()
        return [Edge(r[0], r[1], r[2], r[3]) for r in rows]

    def edges_of(self, node: str) -> list[Edge]:
        with self.lock:
            rows = self.db.execute(
                "SELECT src, dst, rel, weight FROM edges WHERE src=? OR dst=?", (node, node)
            ).fetchall()
        return [Edge(r[0], r[1], r[2], r[3]) for r in rows]

    # ------------------------------------------------------------------ files
    def replace_files(self, rows: list[tuple[str, str, str, str, float, int]]) -> None:
        """Replace the whole file index: rows of (path, name, folder, ext, mtime, size)."""
        with self.lock, self.db:
            self.db.execute("DELETE FROM files")
            self.db.execute("DELETE FROM files_fts")
            self.db.executemany("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)", rows)
            self.db.executemany("INSERT INTO files_fts(path, name) VALUES(?,?)", [(r[0], r[1].lower()) for r in rows])

    def file_candidates(self, name: str, limit: int = 200) -> list[tuple[str, str, float]]:
        """(path, name, mtime) whose name shares trigrams with `name`."""
        grams = {name[i : i + 3] for i in range(max(0, len(name) - 2))}
        grams = [g.replace('"', "") for g in grams if g.strip()]
        if not grams:
            return []
        query = " OR ".join(f'"{g}"' for g in list(grams)[:40])
        with self.lock:
            rows = self.db.execute(
                "SELECT f.path, f.name, f.mtime FROM files_fts JOIN files f ON f.path = files_fts.path "
                "WHERE files_fts MATCH ? ORDER BY bm25(files_fts) LIMIT ?",
                (query, limit),
            ).fetchall()
        return [(r[0], r[1], r[2] or 0.0) for r in rows]

    def recent_files(self, limit: int = 15, exts: tuple[str, ...] = ()) -> list[tuple[str, float]]:
        sql = "SELECT path, mtime FROM files"
        args: list[Any] = []
        if exts:
            sql += f" WHERE ext IN ({','.join('?' * len(exts))})"
            args += list(exts)
        sql += " ORDER BY mtime DESC LIMIT ?"
        with self.lock:
            return [(r[0], r[1]) for r in self.db.execute(sql, [*args, limit]).fetchall()]

    def file_count(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM files").fetchone()[0]

    # --------------------------------------------------------------------- kv
    def get_kv(self, key: str) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_kv(self, key: str, value: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, value))

    def close(self) -> None:
        self.db.close()
