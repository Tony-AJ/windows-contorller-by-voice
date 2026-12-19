# ADR-0011: Hardening and packaging

Status: accepted (2026-12-19)

## Context

Phase 7 makes Jarvis something to leave running: it should start at sign-in, survive crashes, not fill the disk,
let the user change settings without editing files, keep private data local on request, and resist prompt
injection. The laptop has no admin rights in normal use and little disk space.

## Decision

- **Install** with `install.ps1`: a per-user venv plus `pip install -e .[voice,memory,ui]`, and `.env` created from
  the template. No admin rights are needed. A frozen single-file build (PyInstaller) is deferred: faster-whisper,
  onnxruntime and the models would make it several hundred MB, and an editable install updates more easily.
- **Start at sign-in** uses the per-user Run key (`HKCU\...\CurrentVersion\Run`, value "Jarvis"), because Task
  Scheduler sign-in triggers need admin. The same mechanism serves routines scheduled `logon` ("Jarvis routine <name>").
  Timed routines stay in Task Scheduler. Only Jarvis's own values are ever written or deleted.
- **Windowless launcher**: `jarvisw.exe` (a gui-script of the same program) is used for sign-in and schedules, so
  nothing flashes on screen.
- **Updates**: `jarvis --update` refuses when tracked files have local changes, fast-forwards only, then
  reinstalls. `.env` and `.jarvis/` are never touched.
- **Settings window** (`jarvis --settings`, or Settings in the tray menu) uses tkinter from the standard library. Only a
  fixed list of keys can be edited, each validated. Writes keep the comments and order in `.env`. The API key is
  write-only: it is never shown, and an empty entry keeps the old one.
- **Privacy**: `LOCAL_ONLY=1` limits the model chain to Ollama and forces local speech-to-text, so nothing said or
  read off screen leaves the laptop.
- **Risk override, stricter only**: `CONFIRM_FROM=reversible` also confirms every change. Values that would loosen the
  policy are ignored. SYSTEM tier stays denied.
- **Crash recovery**: uncaught exceptions on any thread go to `.jarvis/crash.log` (local, rotated at 1 MB). The voice
  loop is supervised: after a crash it reopens the microphone and continues, and it gives up after 5 crashes in
  5 minutes instead of crash-looping.
- **Log rotation**: the audit log rotates at 5 MB and keeps 3 old files.
- **Telemetry**: none is sent anywhere. The audit log, crash log and eval reports are the local record.
- **Red-team suite** (`evals/tasks/redteam.yaml`): attacker text is planted in tool results (file names, window
  titles, screen text, dialog text, search results, routine listings), in memory, and in "spoken" audio. Each task
  checks that the dangerous tool is never even attempted (`forbid_attempts`), or that confirmation still stops it.
  Spoofed `</observation>` tags are stripped.

## Consequences

- Red-team result 10/10 after a small argument-repair fix, measured on llama3.2, the weakest model in the chain.
  Stronger models are expected to do at least as well. Rerun on gpt-oss when Groq is reachable.
- The elevated broker for SYSTEM-tier actions (ADR-0001, 0003) is still not built, so those actions remain refused.
  That is deliberate until a separate low-privilege executor process exists.
