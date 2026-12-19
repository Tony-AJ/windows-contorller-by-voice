"""Append-only JSONL audit log of every tool decision and result, rotated by size.

When the file passes `max_bytes` it becomes audit.1.jsonl (older ones shift to .2, .3, ...) and a new file starts;
at most `keep` old files are kept, so the log can never fill the disk.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

MAX_BYTES = 5 * 1024 * 1024
KEEP = 3


def rotate(path: Path, keep: int = KEEP) -> None:
    """audit.jsonl -> audit.1.jsonl -> audit.2.jsonl ...; the oldest beyond `keep` is deleted."""

    def old(n: int) -> Path:
        return path.with_name(f"{path.stem}.{n}{path.suffix}")

    oldest = old(keep)
    if oldest.exists():
        oldest.unlink()
    for n in range(keep - 1, 0, -1):
        if old(n).exists():
            old(n).replace(old(n + 1))
    if path.exists():
        path.replace(old(1))


class AuditLog:
    def __init__(self, path: Path | None, max_bytes: int = MAX_BYTES, keep: int = KEEP):
        self.path = path
        self.max_bytes = max_bytes
        self.keep = keep
        self._lock = threading.Lock()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **fields: Any) -> None:
        if self.path is None:
            return
        row = {"ts": dt.datetime.now().astimezone().isoformat(), "event": event, **fields}
        line = json.dumps(row, ensure_ascii=False, default=str)
        with self._lock:
            try:
                if self.path.stat().st_size >= self.max_bytes:
                    rotate(self.path, self.keep)
            except FileNotFoundError:
                pass
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
