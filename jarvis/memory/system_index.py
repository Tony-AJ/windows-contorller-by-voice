"""System index: installed apps, files in the user's folders, and projects, kept in the memory store.

Files are matched by name with trigram search plus a fuzzy re-rank, so spoken or
misheard names still find the real file: "notes.text" finds notes.txt, "budget
spreadsheet" finds budget.xlsx.
"""

from __future__ import annotations

import difflib
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from jarvis.memory.store import MemoryStore
from jarvis.tools.winutil import known_folder

SKIP_DIRS = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin", ".gradle", ".cache",
             "build", "dist", ".dart_tool", ".idea", ".vscode", "site-packages", "target", ".next", "obj", "bin",
             ".pytest_cache", ".ruff_cache", ".mypy_cache", "backups"}  # fmt: skip
PROJECT_MARKERS = (".git", "pyproject.toml", "package.json", "pubspec.yaml", "pom.xml", "build.gradle", "Cargo.toml",
                   "go.mod", "requirements.txt", "docker-compose.yml")  # fmt: skip
ROOTS = ("desktop", "documents", "downloads", "pictures", "music", "videos")
MAX_FILES = 150_000
MAX_DEPTH = 7
STALE_S = 6 * 3600

SPOKEN_EXT = {
    "text": "txt", "txt": "txt", "pdf": "pdf", "doc": "doc", "docx": "docx", "word": "docx", "excel": "xlsx",
    "xlsx": "xlsx", "spreadsheet": "xlsx", "csv": "csv", "powerpoint": "pptx", "slides": "pptx", "pptx": "pptx",
    "python": "py", "py": "py", "json": "json", "jpeg": "jpg", "jpg": "jpg", "png": "png", "zip": "zip",
    "markdown": "md", "md": "md", "mp3": "mp3", "mp4": "mp4", "html": "html", "java": "java", "dart": "dart",
}  # fmt: skip


def spoken_to_filename(text: str) -> tuple[str, str | None]:
    """('notes', 'txt') from 'notes.text', 'notes dot txt', 'the notes text file', 'budget spreadsheet'."""
    t = text.lower().strip().strip("\"'")
    t = re.sub(r"^(?:the|my|a)\s+", "", t)
    t = re.sub(r"\s+(?:file|document|doc)$", "", t) if not re.search(r"\.\w+$", t) else t
    t = re.sub(r"\s+dot\s+", ".", t)
    m = re.match(r"^(.*?)[.\s]+(\w+)$", t)
    if m and m.group(2) in SPOKEN_EXT and m.group(1):
        return m.group(1).strip(" ."), SPOKEN_EXT[m.group(2)]
    return t, None


def _norm(name: str) -> str:
    return re.sub(r"[\s_\-.]+", " ", name.lower()).strip()


class SystemIndex:
    def __init__(self, store: MemoryStore, embedder: Any = None, roots: list[Path] | None = None):
        self.store = store
        self.embedder = embedder
        self.roots = roots
        self._lock = threading.Lock()
        self.last_stats: dict[str, Any] = {}

    # --------------------------------------------------------------- building
    def _roots(self) -> list[Path]:
        if self.roots is not None:
            return self.roots
        seen, out = set(), []
        for alias in ROOTS:
            p = known_folder(alias)
            if p.exists() and str(p).lower() not in seen:
                seen.add(str(p).lower())
                out.append(p)
        return out

    def is_stale(self) -> bool:
        last = self.store.get_kv("system_index_at")
        return last is None or time.time() - float(last) > STALE_S

    def build(self, apps: list[Any] | None = None) -> dict[str, Any]:
        """Walk the user folders, record files and projects, index apps. Safe to call from a thread."""
        with self._lock:
            started = time.perf_counter()
            rows: list[tuple[str, str, str, str, float, int]] = []
            projects: list[Path] = []
            for root in self._roots():
                base_depth = len(root.parts)
                for dirpath, dirnames, filenames in os.walk(root):
                    depth = len(Path(dirpath).parts) - base_depth
                    names = set(dirnames) | set(filenames)
                    if depth > 0 and any(m in names for m in PROJECT_MARKERS):
                        projects.append(Path(dirpath))
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if d.lower() not in SKIP_DIRS and not d.startswith(".") and depth < MAX_DEPTH
                    ]
                    for name in filenames:
                        if name.startswith("~$") or name.lower() in ("desktop.ini", "thumbs.db"):
                            continue
                        path = os.path.join(dirpath, name)
                        try:
                            st = os.stat(path)
                        except OSError:
                            continue
                        ext = os.path.splitext(name)[1].lower().lstrip(".")
                        rows.append((path, name, dirpath, ext, st.st_mtime, st.st_size))
                        if len(rows) >= MAX_FILES:
                            break
                    if len(rows) >= MAX_FILES:
                        break
            self.store.replace_files(rows)
            self._index_projects(projects)
            if apps is not None:
                self._index_apps(apps)
            self.store.set_kv("system_index_at", str(time.time()))
            self.last_stats = {
                "files": len(rows),
                "projects": len(projects),
                "apps": len(apps or []),
                "seconds": round(time.perf_counter() - started, 1),
            }
            return self.last_stats

    def _index_projects(self, projects: list[Path]) -> None:
        self.store.clear("projects")
        outer = {p for p in projects if not any(q != p and q in p.parents for q in projects)}  # skip nested ones
        texts = [f"project {p.name.replace('_', ' ').replace('-', ' ')} ({p.name}) folder {p}" for p in sorted(outer)]
        vectors = self.embedder.embed(texts) if self.embedder and texts else [None] * len(texts)
        for p, text, vec in zip(sorted(outer), texts, vectors, strict=True):
            item = f"project:{str(p).lower()}"
            self.store.upsert("projects", item, text, {"name": p.name, "path": str(p)}, vec)

    def _index_apps(self, apps: list[Any]) -> None:
        self.store.clear("apps")
        texts = [f"{a.name} application" for a in apps]
        vectors = self.embedder.embed(texts) if self.embedder and texts else [None] * len(texts)
        for app, text, vec in zip(apps, texts, vectors, strict=True):
            self.store.upsert("apps", f"app:{app.app_id}", text, {"name": app.name}, vec)

    def build_in_background(self, apps_loader=None) -> threading.Thread:
        def work():
            try:
                self.build(apps_loader() if apps_loader else None)
            except Exception as exc:  # indexing must never take the assistant down
                self.last_stats = {"error": f"{type(exc).__name__}: {exc}"}

        t = threading.Thread(target=work, name="system-index", daemon=True)
        t.start()
        return t

    # ---------------------------------------------------------------- lookups
    def find_files(self, spoken: str, limit: int = 5) -> list[tuple[str, float]]:
        """Best matching files for a spoken/misheard name: (path, score 0..1), best first."""
        stem, ext = spoken_to_filename(spoken)
        target = _norm(stem)
        if not target:
            return []
        candidates = self.store.file_candidates(stem.replace(" ", "")[:40] or stem) + self.store.file_candidates(stem)
        best: dict[str, float] = {}
        now = time.time()
        for path, name, mtime in candidates:
            base, dot, file_ext = name.rpartition(".")
            if not dot:
                base, file_ext = name, ""
            base_n = _norm(base)
            ratio = difflib.SequenceMatcher(None, target, base_n).ratio()
            if base_n == target:
                ratio = 1.0
            elif re.search(rf"(?:^| ){re.escape(target)}(?: |$)", base_n):
                ratio = max(ratio, 0.75)  # whole words inside a longer name: good, not as good as exact
            if ext:
                ratio += 0.15 if file_ext.lower() == ext else -0.1
            recency = 0.03 if now - (mtime or 0) < 7 * 86400 else 0.0
            best[path] = max(best.get(path, 0.0), ratio + recency)
        ranked = sorted(best.items(), key=lambda kv: (-kv[1], len(kv[0])))
        return [(p, round(min(s, 1.0), 3)) for p, s in ranked if s >= 0.55][:limit]

    def find_projects(self, text: str, limit: int = 3) -> list[dict[str, Any]]:
        hits = dict(self.store.search_keyword("projects", text, 10))
        if self.embedder is not None:
            for item, sim in self.store.search_vector("projects", self.embedder.embed_query(text), 10):
                if sim >= 0.62:
                    hits[item] = hits.get(item, 0.0) + sim
        out = []
        for item, _ in sorted(hits.items(), key=lambda kv: -kv[1])[:limit]:
            row = self.store.get(item)
            if row:
                out.append(row["meta"])
        return out
