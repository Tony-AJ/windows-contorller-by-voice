# ADR-0010: Routines, schedules and notices

Status: accepted (2026-12-12)

## Context

Phase 6 lets the user bundle actions ("work mode": open VS Code and Spotify, volume 30), teach them by doing them,
run them on a schedule, and hear warnings without asking. All of these run actions with less attention from the user,
so they must not become a way around the policy gate.

## Decision

- **Routines are tool calls, not scripts.** A routine is a list of `{tool, args}` steps in `.jarvis/routines.json`,
  a small hand-editable file. Every step runs through `Agent.execute`, with the same policy, confirmation, audit log
  and undo journal as a normal request.
- **Checked when saved:** each step must name a real tool with valid arguments (with the usual type repair).
  SYSTEM-tier steps are refused, and so are routine tools as steps (no recursion). At most 20 steps.
- **One question per run:** two or more steps that need confirmation are confirmed once, as a plan. A "no" skips only
  those steps.
- **Recording by demonstration:** `start_recording` / `stop_recording`. The agent calls an `on_action` hook after each
  successful action. Read-only calls, routine tools, undo and memory tools are not recorded. A routine is only saved
  when recording stops, and the save can be undone.
- **Schedules are Windows Task Scheduler tasks** under `Jarvis\`, running `jarvis.exe --routine "<name>"`. No admin
  rights are needed and nothing runs in the background while Jarvis is closed. A headless run has no one to confirm,
  so (a) a routine with any step that needs confirmation cannot be scheduled, and (b) the headless confirmer declines
  everything anyway. Creating a schedule is DESTRUCTIVE tier, so it is always confirmed. Routine names are limited to
  `[a-z0-9 _-]`, so the task command line cannot be injected.
- **The headless run uses no LLM.** It gets a stub provider, so a missing key or used-up quota cannot stop a schedule.
- **Fast path:** "start work mode", "work mode" or "run the gaming routine" runs a saved routine with no LLM call.
  The `run_routine` tool description lists saved names, so the model can map "set me up for work" to one.
- **Notices are opt-in** (`NOTICES=battery`): one spoken warning at `BATTERY_WARN` % while unplugged, and not again
  until the battery recharges. They run only in voice mode.
- **Wi-Fi triggers** (added 2026-12-19): `when = "wifi <network name>"` creates a Task Scheduler event trigger on
  NetworkProfile event 10000 (connected), filtered by the Windows profile name or the SSID. Per-user event tasks need
  no admin rights and fire while Jarvis is not running. Checked on the laptop: the query matched its real connect
  events, and a real task was created and deleted. Network names are limited to `[A-Za-z0-9 _.-()]`, 32 characters,
  so they cannot break out of the event query.
- **Not built yet:** meeting reminders (need a calendar connection).

## Consequences

- Scheduled routines run through the windowless `jarvisw.exe` (Phase 7), so no console window flashes.
- Routine steps store literal arguments, so "open today's report" style steps need a lookup at run time. That would be
  a later extension (steps that are requests for the agent rather than tool calls).
