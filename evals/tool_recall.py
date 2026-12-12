"""Tool-retrieval recall: does the selected tool set contain the tools each labelled request needs?

    python -m evals.tool_recall                # phase1 + phase3 suites + extra labelled queries
    python -m evals.tool_recall --k 6 --show-misses

Labels come from each task's expect_tools, expect_args keys (all required) and expect_any_tool
(one of them is enough). Target (roadmap Phase 3): recall >= 95% with ~10 tools per request.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from jarvis.memory.context import Memory
from jarvis.memory.embedder import try_load
from jarvis.memory.store import MemoryStore
from jarvis.tools.registry import default_registry

TASKS = Path(__file__).parent / "tasks"

EXTRA = [
    ("it's way too loud in here", ["volume"]),
    ("I can't see anything, the screen is so dark", ["brightness"]),
    ("put my notes file in the documents folder", ["move_path"]),
    ("get rid of the old draft on my desktop", ["delete_path"]),
    ("what's eating all my RAM", ["list_processes"]),
    ("is chrome still running", ["list_windows"]),
    ("bring the browser to the front", ["window_action"]),
    ("I want to listen to the next track", ["media_control"]),
    ("how long has the computer been on", ["run_powershell"]),
    ("make a folder for my invoices", ["create_folder"]),
    ("where did I save my resume", ["find_file"]),
    ("open the pdf I downloaded today", ["recent_files"]),
    ("my wife's name is Anu", ["remember"]),
    ("take a picture of my screen", ["screenshot"]),
    ("go to the bluetooth page", ["open_settings"]),
    ("check how much charge is left", ["system_status"]),
    ("look up flights to Delhi", ["open_url"]),
    ("revert what you just did", ["undo_last"]),
    ("I'm stepping away, secure the computer", ["lock_screen"]),
    ("start the code editor", ["open_app"]),
]


def labelled() -> list[tuple[str, list[str], list[str]]]:
    """(utterance, all_of, any_of)."""
    out = []
    for suite in ("phase1", "phase3"):
        for task in yaml.safe_load((TASKS / f"{suite}.yaml").read_text(encoding="utf-8"))["tasks"]:
            all_of = list(dict.fromkeys(task.get("expect_tools", []) + list((task.get("expect_args") or {}).keys())))
            any_of = task.get("expect_any_tool", [])
            if all_of or any_of:
                out.append((task["utterance"], all_of, any_of))
    out += [(u, tools, []) for u, tools in EXTRA]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=8)
    parser.add_argument("--no-embedder", action="store_true", help="keyword + graph only")
    parser.add_argument("--show-misses", action="store_true")
    args = parser.parse_args(argv)

    memory = Memory(MemoryStore(":memory:"), None if args.no_embedder else try_load(), tool_top_k=args.k)
    registry = default_registry(None, memory)
    memory.tools.index(registry.tools())
    rows = labelled()
    hits, sizes, misses = 0, [], []
    for utterance, all_of, any_of in rows:
        chosen = set(memory.tools.select(utterance))
        sizes.append(len(chosen))
        ok = set(all_of) <= chosen and (not any_of or bool(chosen & set(any_of)))
        hits += ok
        if not ok:
            misses.append((utterance, all_of or any_of, sorted(chosen)))
    recall = 100 * hits / len(rows)
    print(f"tool recall: {hits}/{len(rows)} = {recall:.1f}%  (k={args.k}, avg {sum(sizes) / len(sizes):.1f} of "
          f"{len(registry)} tools per request, embedder={'on' if memory.embedder else 'off'})")  # fmt: skip
    if args.show_misses or recall < 95:
        for utterance, want, got in misses:
            print(f"  MISS {utterance!r}: wanted {want}, got {got}")
    return 0 if recall >= 95 else 1


if __name__ == "__main__":
    sys.exit(main())
