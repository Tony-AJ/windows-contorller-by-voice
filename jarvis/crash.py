"""Crash recovery: write crashes to .jarvis/crash.log (local only, rotated) and restart the voice loop.

A crash in the listening loop (microphone unplugged, audio driver reset, a bug) restarts it, up to
`max_restarts` times within `window_s`; after that Jarvis stops instead of crash-looping.
"""

from __future__ import annotations

import datetime as dt
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

from jarvis.orchestrator.audit import rotate

MAX_LOG_BYTES = 1024 * 1024


def record(path: Path, exc: BaseException, where: str = "") -> None:
    """Append a traceback; never raises (it runs while something is already going wrong)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            rotate(path, keep=2)
        stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"=== {stamp} {where}\n{text}\n")
    except Exception:
        pass


def install(path: Path) -> None:
    """Log uncaught exceptions from the main thread and from worker threads."""
    previous = sys.excepthook

    def hook(kind, exc, tb):
        if not issubclass(kind, KeyboardInterrupt):
            record(path, exc, "uncaught")
        previous(kind, exc, tb)

    def thread_hook(args):
        if args.exc_value is not None and not isinstance(args.exc_value, SystemExit):
            record(path, args.exc_value, f"thread {args.thread.name if args.thread else '?'}")

    sys.excepthook = hook
    threading.excepthook = thread_hook


def supervise(
    run: Callable[[], None],
    restart: Callable[[], None],
    log_path: Path,
    max_restarts: int = 5,
    window_s: float = 300.0,
    say: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Call `run` until it returns; on a crash log it, call `restart`, and run again. Returns the restart count."""
    crashes: list[float] = []
    while True:
        try:
            run()
            return len(crashes)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            record(log_path, exc, "voice loop")
            now = clock()
            crashes = [t for t in crashes if now - t < window_s] + [now]
            if len(crashes) > max_restarts:
                say(f"Jarvis stopped after {len(crashes)} crashes in a row; see {log_path}.")
                raise
            say(f"Something went wrong ({type(exc).__name__}); restarting.")
            try:
                restart()
            except Exception as again:
                record(log_path, again, "restart")
