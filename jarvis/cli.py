"""Command line: `python -m jarvis` (text), `python -m jarvis --voice` (voice), or one request as arguments."""

from __future__ import annotations

import argparse
import json
import sys

from jarvis.config import Settings
from jarvis.llm.providers import LLMError, from_settings
from jarvis.orchestrator.agent_loop import Agent, Limits
from jarvis.orchestrator.audit import AuditLog
from jarvis.orchestrator.fast_path import FastPath
from jarvis.orchestrator.policy import Confirmer
from jarvis.orchestrator.session import Session
from jarvis.orchestrator.undo import UndoJournal
from jarvis.tools.base import RiskTier
from jarvis.tools.registry import default_registry


def ask_user(description: str, tier: RiskTier) -> bool:
    answer = input(f"  Confirm ({tier.name.lower()}): {description}? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def build_agent(settings: Settings, confirmer: Confirmer = ask_user) -> Agent:
    journal = UndoJournal(settings.data_dir / "undo.jsonl")
    return Agent(
        provider=from_settings(settings),
        registry=default_registry(journal),
        journal=journal,
        confirmer=confirmer,
        audit=AuditLog(settings.data_dir / "audit.jsonl"),
        limits=Limits(settings.agent_max_steps, settings.agent_max_input_tokens),
    )


def build_session(settings: Settings, confirmer: Confirmer = ask_user, fast: bool = True) -> Session:
    from jarvis.tools.apps import INDEX

    return Session(build_agent(settings, confirmer), FastPath(app_resolver=INDEX.confident) if fast else None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("request", nargs="*", help="one request; omit for an interactive session")
    parser.add_argument("--voice", action="store_true", help="voice mode: say 'Hey Jarvis'")
    parser.add_argument("--no-tray", action="store_true", help="voice mode without the tray icon")
    parser.add_argument("--no-speech", action="store_true", help="voice mode: print replies instead of speaking")
    parser.add_argument("--no-fast", action="store_true", help="send everything to the LLM (no fast path)")
    parser.add_argument("--health", action="store_true", help="check the LLM providers and exit")
    parser.add_argument("--trace", action="store_true", help="print the step trace")
    args = parser.parse_args(argv)
    # Windows consoles default to cp1252; model output often has characters outside it (e.g. U+202F).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env()
    try:
        if args.voice:
            from jarvis.voice.runtime import run_voice

            return run_voice(
                settings,
                lambda confirmer: build_session(settings, confirmer, fast=not args.no_fast),
                tray=not args.no_tray,
                speak=not args.no_speech,
            )
        session = build_session(settings, fast=not args.no_fast)
    except LLMError as exc:
        print(f"LLM not configured: {exc}", file=sys.stderr)
        return 2

    if args.health:
        print(json.dumps(session.agent.provider.health(), indent=2))
        return 0

    def handle(text: str) -> None:
        result = session.handle(text)
        print(f"Jarvis: {result.answer}")
        if args.trace:
            trace = {"via": result.via, "ms": result.total_ms, "stop": result.stop_reason, "steps": result.steps}
            print(json.dumps(trace, indent=2, default=str))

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
