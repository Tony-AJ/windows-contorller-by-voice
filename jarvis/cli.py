"""Text interface: `python -m jarvis` or `jarvis`. Voice arrives in Phase 2."""

from __future__ import annotations

import argparse
import json
import sys

from jarvis.config import Settings
from jarvis.llm.providers import LLMError, from_settings
from jarvis.orchestrator.agent_loop import Agent, Limits
from jarvis.orchestrator.audit import AuditLog
from jarvis.orchestrator.undo import UndoJournal
from jarvis.tools.base import RiskTier
from jarvis.tools.registry import default_registry

HISTORY_TURNS = 6


def ask_user(description: str, tier: RiskTier) -> bool:
    answer = input(f"  Confirm ({tier.name.lower()}): {description}? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def build_agent(settings: Settings) -> Agent:
    journal = UndoJournal(settings.data_dir / "undo.jsonl")
    return Agent(
        provider=from_settings(settings),
        registry=default_registry(journal),
        journal=journal,
        confirmer=ask_user,
        audit=AuditLog(settings.data_dir / "audit.jsonl"),
        limits=Limits(settings.agent_max_steps, settings.agent_max_input_tokens),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("request", nargs="*", help="one request; omit for an interactive session")
    parser.add_argument("--health", action="store_true", help="check the LLM providers and exit")
    parser.add_argument("--trace", action="store_true", help="print the step trace")
    args = parser.parse_args(argv)
    # Windows consoles default to cp1252; model output often has characters outside it (e.g. U+202F).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env()
    try:
        agent = build_agent(settings)
    except LLMError as exc:
        print(f"LLM not configured: {exc}", file=sys.stderr)
        return 2

    if args.health:
        print(json.dumps(agent.provider.health(), indent=2))
        return 0

    history: list[dict] = []

    def handle(text: str) -> None:
        try:
            result = agent.run(text, history[-2 * HISTORY_TURNS :])
        except LLMError as exc:
            print(f"Jarvis: I can't reach the language model ({exc.kind}: {exc}).")
            return
        print(f"Jarvis: {result.answer}")
        if args.trace:
            print(json.dumps({"stop": result.stop_reason, "steps": result.steps}, indent=2, default=str))
        history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": result.answer}])

    if args.request:
        handle(" ".join(args.request))
        return 0

    print("Jarvis (text mode). Ctrl+C or 'exit' to quit.")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text.lower() in ("exit", "quit"):
            return 0
        if text:
            handle(text)


if __name__ == "__main__":
    raise SystemExit(main())
