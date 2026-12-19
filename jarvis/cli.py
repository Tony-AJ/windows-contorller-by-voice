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
from jarvis.orchestrator.policy import Confirmer, Policy
from jarvis.orchestrator.session import Session
from jarvis.orchestrator.undo import UndoJournal
from jarvis.tools.base import RiskTier
from jarvis.tools.registry import default_registry


def ask_user(description: str, tier: RiskTier) -> bool:
    answer = input(f"  Confirm ({tier.name.lower()}): {description}? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def build_memory(settings: Settings, log=print):
    """Open local memory, index the tools, refresh the system index in the background when stale."""
    from jarvis.memory.context import Memory
    from jarvis.memory.embedder import try_load
    from jarvis.tools import files
    from jarvis.tools.apps import INDEX

    embedder = try_load()
    if embedder is None:
        log("(memory: embedding model unavailable, using keyword search only)")
    memory = Memory.open(settings.data_dir / "memory.sqlite", embedder)
    files.SUGGEST = memory.system.find_files
    if memory.system.is_stale():
        log("(memory: indexing your apps, files and projects in the background)")
        memory.system.build_in_background(INDEX.apps)
    return memory


def build_agent(
    settings: Settings, confirmer: Confirmer = ask_user, memory=None, provider=None, admin_approver=None
) -> Agent:
    from jarvis.routines import RoutineManager, RoutineStore

    journal = UndoJournal(settings.data_dir / "undo.jsonl")
    routines = RoutineManager(RoutineStore(settings.data_dir / "routines.json"))
    registry = default_registry(journal, memory, routines)
    if memory is not None:
        memory.tools.index(registry.tools())
    agent = Agent(
        provider=provider if provider is not None else from_settings(settings),
        registry=registry,
        memory=memory,
        journal=journal,
        confirmer=confirmer,
        audit=AuditLog(settings.data_dir / "audit.jsonl"),
        limits=Limits(settings.agent_max_steps, settings.agent_max_input_tokens),
        policy=Policy.from_setting(settings.confirm_from),
        admin_approver=admin_approver,
    )
    routines.bind(agent)
    agent.routines = routines
    return agent


def build_session(
    settings: Settings,
    confirmer: Confirmer = ask_user,
    fast: bool = True,
    use_memory: bool = True,
    admin_approver=None,
) -> Session:
    from jarvis.tools.apps import INDEX

    memory = build_memory(settings) if use_memory else None
    agent = build_agent(settings, confirmer, memory, admin_approver=admin_approver)
    store = agent.routines.store

    def routine_name(spoken: str) -> str | None:
        found = store.find(spoken)
        return found.name if found else None

    fast_path = FastPath(app_resolver=INDEX.confident, routine_resolver=routine_name) if fast else None
    return Session(agent, fast_path)


def run_routine_headless(settings: Settings, name: str) -> int:
    """`jarvis --routine NAME` (Task Scheduler): no LLM, no one to confirm, so risky steps are declined."""
    from jarvis.llm.providers import MockProvider
    from jarvis.orchestrator.policy import deny_all

    # a routine never calls the model; the stub keeps a missing key or quota from stopping a schedule
    agent = build_agent(settings, confirmer=deny_all, provider=MockProvider([]))
    routine = agent.routines.store.find(name)
    if routine is None:
        print(f"no routine called {name!r}", file=sys.stderr)
        return 1
    agent.audit.write("request", text=f"scheduled routine {routine.name}", via="schedule")
    result = agent.routines.run(routine)
    print(result.output)
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("request", nargs="*", help="one request; omit for an interactive session")
    parser.add_argument("--voice", action="store_true", help="voice mode: say 'Hey Jarvis'")
    parser.add_argument("--no-tray", action="store_true", help="voice mode without the tray icon")
    parser.add_argument("--no-speech", action="store_true", help="voice mode: print replies instead of speaking")
    parser.add_argument("--no-fast", action="store_true", help="send everything to the LLM (no fast path)")
    parser.add_argument("--no-memory", action="store_true", help="no memory, tool retrieval or system index")
    parser.add_argument("--reindex", action="store_true", help="rebuild the app/file/project index now and exit")
    parser.add_argument("--health", action="store_true", help="check the LLM providers and exit")
    parser.add_argument("--settings", action="store_true", help="open the settings window")
    parser.add_argument("--update", action="store_true", help="update Jarvis from its git remote (fast-forward only)")
    parser.add_argument("--startup", choices=["on", "off", "status"], help="start Jarvis (voice) at sign-in")
    parser.add_argument("--routine", help="run a saved routine without the LLM and exit (used by schedules)")
    parser.add_argument("--remind", metavar="ID", help="deliver a reminder now and exit (used by its scheduled task)")
    parser.add_argument("--set-password", action="store_true", help="set or change the admin password")
    parser.add_argument("--app", action="store_true", help="open the Jarvis app (window, tray and voice)")
    parser.add_argument("--hidden", action="store_true", help="with --app: start in the tray, window hidden")
    parser.add_argument("--no-voice", action="store_true", help="with --app: typing only, no microphone")
    parser.add_argument("--shortcuts", choices=["on", "off"], help="add or remove the Start menu and desktop shortcuts")
    parser.add_argument("--verify-me", action="store_true", help="try the admin voice/password check")
    parser.add_argument(
        "--enroll-voice",
        nargs="?",
        const="",
        metavar="DIR",
        help="record your voice for admin actions (or use the audio files in DIR)",
    )
    parser.add_argument("--trace", action="store_true", help="print the step trace")
    args = parser.parse_args(argv)
    # Windows consoles default to cp1252; model output often has characters outside it (e.g. U+202F).
    for stream in (sys.stdout, sys.stderr):  # None under the windowless launcher
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env()
    try:
        if args.update:
            from jarvis.update import update

            return update()
        if args.settings:
            from jarvis.config import ROOT
            from jarvis.settings_ui import open_window

            open_window(ROOT / ".env")
            return 0
        if args.startup:
            from jarvis import startup

            print({"on": startup.enable, "off": startup.disable, "status": startup.status}[args.startup]())
            return 0
        if args.routine:
            return run_routine_headless(settings, args.routine)
        if args.shortcuts:
            from jarvis.app import shortcuts

            if args.shortcuts == "on":
                made = shortcuts.create()
                print("Shortcuts added: " + ", ".join(str(p) for p in made) if made else "No shortcut could be made.")
                return 0 if made else 1
            gone = shortcuts.remove()
            print(f"Removed {len(gone)} shortcut(s).")
            return 0
        if args.app:
            from jarvis.app.window import run_app

            return run_app(settings, hidden=args.hidden, voice=not args.no_voice)
        if args.verify_me:
            from jarvis.security.admin_gate import verify_interactive

            return 0 if verify_interactive(settings.data_dir) else 1
        if args.set_password:
            from jarvis.security.admin_password import setup_interactive

            return 0 if setup_interactive(settings.data_dir) else 1
        if args.enroll_voice is not None:
            from pathlib import Path

            from jarvis.voice import enroll

            if args.enroll_voice:
                files = enroll.enroll_from_files(Path(args.enroll_voice), settings.data_dir)
            else:
                files = enroll.enroll_from_mic(settings.data_dir)
            enroll.build_voiceprint(settings.data_dir, files)
            return 0
        if args.remind:
            from jarvis import reminders

            reminders.deliver(args.remind, reminders.ReminderStore(settings.data_dir / "reminders.json"))
            return 0
        if args.voice:
            from jarvis.voice.runtime import run_voice

            return run_voice(
                settings,
                lambda confirmer, admin_approver=None: build_session(
                    settings,
                    confirmer,
                    fast=not args.no_fast,
                    use_memory=not args.no_memory,
                    admin_approver=admin_approver,
                ),
                tray=not args.no_tray,
                speak=not args.no_speech,
            )
        if args.reindex:
            from jarvis.memory.context import Memory
            from jarvis.memory.embedder import try_load
            from jarvis.tools.apps import INDEX

            stats = Memory.open(settings.data_dir / "memory.sqlite", try_load()).system.build(INDEX.apps())
            print(json.dumps(stats))
            return 0
        from jarvis.security.admin_gate import text_approver

        session = build_session(settings, fast=not args.no_fast, use_memory=not args.no_memory,
                                admin_approver=text_approver(settings.data_dir))  # fmt: skip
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
            trace = {
                "via": result.via,
                "ms": result.total_ms,
                "stop": result.stop_reason,
                "providers": result.providers_used,
                "fallback_from": [s.get("fallback_from") for s in result.steps if s.get("fallback_from")],
                "memory": result.memory,
                "steps": result.steps,
            }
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
