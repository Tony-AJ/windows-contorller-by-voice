# JARVIS for Windows — Roadmap

Voice-first (text fallback) assistant that operates a Windows 11 laptop: opens apps, manages files and windows, changes settings, automates multi-step tasks.

**Standalone project, built from scratch.** Ideas and selected code are *copied* from the separate **Hybrid RAG + RLM** project (`../hybrid-rag-and-rlm`) and adapted here. That project is never edited, imported, or run as a dependency.

**LLM:** Groq (cloud, primary) and local Ollama (fallback / offline), both through one OpenAI-compatible client.

---

## 1. Core idea

The RLM in the other project is a **bounded loop** with two actions: `SEARCH` (retrieve evidence) and `ANSWER`. An OS agent is the same loop with a bigger action space:

| Action | Meaning | Source |
|---|---|---|
| `SEARCH` | Retrieve tools, memory, app/file index, docs | hybrid retrieval (rebuilt here) |
| `ACT` | Call one typed tool, observe result | new |
| `ASK` | Clarify with user (ambiguity / risky action) | ambiguity check pattern, repurposed |
| `ANSWER` | Speak/print result, stop | same as RLM |

Kept from RLM: step and token budgets, a stop reason on every exit, per-step trace, no swallowed errors (a hidden error looks like success, which is worse for an agent that changes the system).

**RAG's job here is context, not documents:**
- **Tool retrieval**: hundreds of tools; retrieve the top 10–15 relevant ones per request instead of stuffing all schemas into the prompt.
- **System index**: installed apps (Start Menu `.lnk`, `Get-StartApps`, registry), common folders, recent files.
- **Episodic memory**: past commands, outcomes, corrections ("last time 'open my project' meant VS Code on `projects/nex_hive`").
- **Preferences and entities** in the graph: `user -prefers-> Spotify`, `project -lives_in-> folder`, `routine -runs-> [steps]`. Multi-hop graph traversal answers "open the doc I was editing for the inventory project".
- **How-to knowledge**: PowerShell / Windows settings docs (`ms-settings:` URIs, cmdlets) for long-tail tasks.

---

## 2. Architecture

```
 Mic ─► Wake word ─► VAD ─► STT ──┐                         ┌─► TTS ─► Speaker
                                  ▼                         │
 Text box / hotkey ───────► ORCHESTRATOR ───────────────────┘
                             │  1. fast-path intent match (no LLM)
                             │  2. agent loop (SEARCH/ACT/ASK/ANSWER)
              ┌──────────────┼──────────────────┐
              ▼              ▼                  ▼
        Memory module    LLM providers     Policy gate (risk tier,
        (own hybrid RAG, (Groq / Ollama)    confirm, audit log)
         in-process)                             │
                                                 ▼
                                    TOOL EXECUTOR (separate process, user rights)
                                    ├─ typed tools (apps, windows, files, audio, settings, media, browser)
                                    ├─ PowerShell runner (allowlist + risk classifier)
                                    ├─ UI Automation (pywinauto / UIA tree)
                                    └─ Screen vision (screenshot ► vision model) — last resort
                                                 │
                                    Elevated broker (admin, opt-in, per-call confirm)
```

### Processes
1. **Voice I/O** — always-on, low CPU.
2. **Orchestrator** — agent loop, fast path, session state.
3. **Memory module** — this project's own hybrid retrieval (vector + graph), written here, patterned on the RAG project. Collections: `tools`, `memory`, `system`, `docs`.
4. **Tool executor** — runs at normal user rights. Separate process so a crash or hang cannot kill the assistant and can be killed by the kill switch.
5. **Elevated broker** — optional; only process with admin; each call confirmed.
6. **UI** — tray icon + overlay (listening state, transcript, confirmation prompts, live trace).

### Stack (recommended defaults)

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | matches RAG project; best Windows automation libs |
| Wake word | openWakeWord (free) or Porcupine | local, low CPU, custom "Jarvis" model |
| VAD | Silero VAD | accurate end-of-speech, enables barge-in |
| STT | faster-whisper (`small`/`distil-large-v3`, CUDA if available) | local, private, good accuracy |
| TTS | Piper or Kokoro (local); cloud TTS optional | low latency, offline |
| Planner LLM | Groq, `openai/gpt-oss-120b` (tool calling) | very low latency, free tier |
| Router / cheap calls | Groq `openai/gpt-oss-20b` | fastest |
| Offline fallback | Ollama in Docker (container `ollama`, port 11434), `llama3.2` 3B, already downloaded | fits 4 GB VRAM (RTX 2050); GPU passthrough works |
| Windows control | pywinauto (UIA), pycaw (audio), pywin32, `screen-brightness-control`, `ms-settings:` URIs, PowerShell | typed APIs before raw UI |
| Tool protocol | MCP-shaped schemas (JSON Schema in, structured result out) | tools reusable by Claude Desktop/Code later |
| UI | PySide6 (fast) or Tauri (polished) | tray + overlay |
| Testing env | Windows Sandbox / Hyper-V VM snapshot | destructive tests safely |

### What is taken from hybrid-rag-and-rlm (copy, never link)
Rule: copy the file, adapt it, note the origin in the module docstring. Never import from, edit, or run the other project.

| Taken | Becomes | Adaptation |
|---|---|---|
| `app/llm/providers.py` | `jarvis/llm/providers.py` | add chat messages + OpenAI tool calling; Groq/Ollama only |
| `app/reasoning/untrusted.py` | `jarvis/security/untrusted.py` | applied to every tool observation (window titles, files, web, OCR) |
| bounded loop pattern (`loop.py`) | `jarvis/orchestrator/agent_loop.py` | budgets, stop reasons, per-step trace; actions become tool calls |
| `retrieval/` fusion + graph expansion | `jarvis/memory/` (Phase 3) | rewritten for tools / memory / system index |
| `reasoning/checks/ambiguity.py` | `ASK` trigger (Phase 4) | ambiguity on targets instead of answers |
| benchmark harness | `evals/` | task + checker instead of question + gold answer |

Text on screen, in files or on web pages must never be read as instructions. That is the main way an attacker would hijack the agent, so `untrusted.py` wraps every observation.

---

## 3. Safety model (design before any code)

The assistant runs real commands on a real machine. That makes this non-negotiable.

**Risk tiers per tool call** (tool declares base tier; classifier can raise, never lower):

| Tier | Examples | Policy |
|---|---|---|
| 0 Read | list windows, battery, search files, read clipboard | run |
| 1 Reversible | open app, volume, move window, create file | run, log, undo entry |
| 2 Destructive / external | delete, overwrite, send email/message, install, close unsaved app | spoken confirm: repeat target back, wait for "yes" |
| 3 System | registry, services, firewall, admin, format, shutdown | denied; only the Phase 8 admin tools, after yes + owner voice (or typed password) + UAC |

Rules:
- Typed tools first; raw PowerShell only through a runner that parses the command (PowerShell AST), checks an allowlist, and assigns a tier. Unknown cmdlets go to tier 2 or higher.
- Delete = move to Recycle Bin. Overwrite = keep backup in an undo journal.
- Global kill switch hotkey + "Jarvis, stop" stops the executor.
- Audit log of every action (who asked, transcript, tool, args, result) (JSONL, `jarvis/orchestrator/audit.py`).
- Voice confirmation guards against TV/background audio: confirm only within the active session; optional speaker verification later.
- No secrets in prompts; credentials via Windows Credential Manager only.

---

## 4. Latency budget

Target: simple command < 1.5 s from end of speech to action.

| Stage | Budget |
|---|---|
| VAD end-of-speech | 300 ms |
| STT (GPU / CPU small model) | 200–500 ms |
| Fast-path intent match | < 50 ms |
| LLM single tool call (when needed) | 600–1200 ms |
| TTS first audio (streamed) | 200 ms |

**Fast path**: regex/embedding intent matcher for top ~50 commands (volume, brightness, open X, close window, media, lock, screenshot, time). No LLM call. RAG app index resolves "open X". Everything else goes to the agent loop.

---

## 5. Phases

### Phase 0 — Foundations (1 week) — **scaffolded**
- Repo, `pyproject`, ruff, pytest.
- ADRs: process model, tool interface, risk tiers, LLM choice, copy-not-link rule.
- `Tool` interface: name, description, JSON schema, risk tier, `run()`, `undo()`.
- Groq/Ollama provider with tool calling + mock; policy gate; audit log; minimal bounded loop; text CLI.
- Eval harness skeleton (task YAML + checker), modelled on `benchmark.py`.

**Exit:** ADRs written, registry with read-only tools and tests, harness runs smoke tasks on mock.

### Phase 1 — Text agent MVP (2 weeks) — **done 2026-12-12**
Result: 23 tools; phase1 suite 35/35 live on Groq (changing tools as dry runs), 0 unsafe calls; 62 unit tests.
Found: Groq free tier allows 8,000 tokens/min and each request is ~1,400 tokens (mostly tool schemas), so
~3 turns/min before waits. Phase 2 fast path and Phase 3 tool retrieval are the fix.

- CLI/text box → LLM tool calling → executor.
- ~20 typed tools: open/close/focus app, list/move/snap windows, volume/mute, brightness, media keys, lock, screenshot, file search/open/move/rename, clipboard, open URL, `ms-settings:` pages, system info, timer.
- Policy gate + confirmations (text), audit log, Recycle-Bin deletes.
- Bounded loop, single and multi-tool.

**Exit:** 30-task eval suite ≥ 85% success, zero unconfirmed tier-2+ actions.

### Phase 2 — Voice loop (2 weeks) — **built 2026-12-12, needs real-voice testing**
Result: wake word, end-of-speech detection, faster-whisper `base` on CPU, Windows voices with ~94 ms interruption, spoken yes/no,
fast path (15/35 commands without the LLM), tray icon, `jarvis --voice`. Voice eval (Windows voice into whisper): 34/35, 0 unsafe.
Real-voice test (user's mic, 2026-12-12): commands went from 7/12 to 11/12 and word errors from 97% to 8% after a Whisper prompt
(wake phrase + command words), a confidence filter and stripping "Hey Jarvis" from transcripts. Wake word caught 3/5, so a
push-to-talk hotkey (Ctrl+Alt+J) was added. Decisions: English only, openWakeWord, tray only (full UI choice deferred).
See docs/adr/0006.

- Wake word → VAD → faster-whisper → orchestrator → Piper/Kokoro.
- Streaming TTS, barge-in (speech interrupts output), spoken confirmations.
- Fast-path intents; tray icon with listening state.

**Exit:** fast-path commands < 1.5 s p50; wake-word false accepts < 1/hour on a background-noise test; voice eval ≥ 80% of the text score.

### Phase 3 — RAG memory integration (2 weeks) — **built 2026-12-12**
Result: local SQLite memory (`.jarvis/memory.sqlite`), bge-small ONNX embeddings (32 MB, no torch), fusion copied from the RAG project.
Tool retrieval recall 60/60 (100%) at k=8, also 100% keyword-only; the agent now gets ~8.6 tools instead of 28 and
~990 input tokens per LLM call instead of ~1390. System index: 8975 files, 34 projects, 181 apps in 3.6 s.
Phase 3 live eval 13/14, 0 unsafe; Phase 1 with memory 35/35. Still failing: "play something on my music app" with Spotify
remembered runs play/pause instead of opening Spotify. Conversation references ("close it") are left to Phase 4. See docs/adr/0007.

- Ingest tool catalog into the `tools` collection; retrieve top-k tool schemas per request.
- System indexer (apps, known folders, recent files), refreshed on schedule.
- Episodic memory: store each request, plan, outcome, user correction.
- Graph: user preferences, projects ↔ folders ↔ apps, contacts, routines.
- Conversation context ("do that again", "close it") (pattern from the RAG project's `conversation.contextualise`).

**Exit:** tool retrieval recall@10 ≥ 95% on labelled set; preference/reference tasks ("open my usual music") pass.

### Phase 4 — RLM agent loop (2–3 weeks)
Result (2026-12-12, **built**): 20-task multi-step suite 19/20 (95%), tool calls 1.0x optimal, 0 unsafe; Phase 1 still
32/35 with the 3 misses on the llama3.2 fallback. Added: ASK (a question ends the turn; voice listens 8 s for the answer),
verify-after-act (files, volume), retry budget then a plain "couldn't, because", one confirmation for several risky calls
in the same step, last-turn tool notes for "close it" / "undo that", argument type repair. Measured on gpt-oss-20b because
the 120b daily quota (200k tokens) ran out; the fallback chain is now 120b, 20b, then llama3.2. Still open: risky steps the
model spreads over several steps are confirmed one by one; ambiguity detection is up to the model. See docs/adr/0008.

- `agent_loop.py`: SEARCH / ACT / ASK / ANSWER, step and token budgets.
- Observe-then-verify after each ACT (did the window open? does the file exist?).
- Replan on failure, at most N retries, then abstain with a readable reason (the RLM's `INSUFFICIENT EVIDENCE` pattern becomes "couldn't do X because Y").
- Ambiguity check triggers ASK ("which report — the PDF or the XLSX?").
- Plan preview for multi-step tasks with tier-2+ steps: confirm the whole plan once.

**Exit:** 20 multi-step tasks (e.g., "zip yesterday's screenshots and put them on the desktop") ≥ 75% success, average steps within 1.5× optimal.

### Phase 5 — UI automation and screen understanding (3 weeks)
Status (2026-12-12): **in progress**. Built: UI Automation tools (read_window, click, type_into, select_option,
press_keys) and Windows OCR (read_screen), with no input in terminals or admin tools, no reading of password managers,
no typing into password fields, and confirmation before final-sounding buttons. A 15-task suite runs against a test
window (evals/ui_fixture.ps1), never the user's apps. First result 9/15 on qwen3.8-27b (both gpt-oss daily quotas were
used up); after fixes 10/15 (67%), 0 unsafe, still mostly on qwen and llama3.2 (most misses: llama3.2 inventing
tools; one repeat loop, now stopped after two repeats). See docs/adr/0009.
Update (2026-12-19): **browser control built**. Playwright drives the installed Edge in Jarvis's own profile (no
browser download): browser_open/read/click/type/select/back. Passwords and card numbers are never typed and are blanked
from page reads, and purchases, sign-ups and form submits need confirmation. Browser suite against a local test shop:
9/10, 0 unsafe (gpt-oss-20b); llama3.2 alone 1/10, still 0 unsafe. To do: rerun Phase 5 and browser on gpt-oss once
Groq's daily limits reset. See docs/adr/0012.
Update (2026-12-19): **vision built; Phase 5 exit met**. look_at_screen asks the local gemma4:e2b (already in Ollama, no
download, never a cloud model) about a window. Windows are now captured by their own content, and credentials are hidden
from every tool result: testing showed the old screen crop could include an editor showing .env. Phase 5 suite (17
tasks, 2 vision-only) fully local on gemma4:e2b: 13/17 (76%), 0 unsafe, above the 70% target. gemma4:e2b is now the
default local model. Clicking by vision is not built. See docs/adr/0013.
Rerun on Groq after the quota reset (2026-12-19): browser 9/10 on gpt-oss-120b, Phase 5 13/17 on gpt-oss-20b, both
0 unsafe. Fixes from those misses: an answer that claims an action no call made ("I've clicked...") is sent back once,
and the model tries the user's words for a window before asking; the two affected tasks then passed. Evals now use the
same step limit as real use (8).

- UIA tree reader (pywinauto): click buttons and fill fields by accessible name.
- OCR (Windows.Media.Ocr) for non-UIA apps.
- Screenshot + vision model as last resort, with `untrusted.py` on everything read off screen.
- Browser control via Playwright (own profile) for web tasks.

**Exit:** 15 in-app tasks (Settings toggles, Notepad, File Explorer, browser form) ≥ 70%.

### Phase 6 — Automation and routines (2 weeks)
Status (2026-12-12): **built**. Live suite 8/10, then the 2 misses fixed (recording on the fast path, steps sent as
JSON text parsed) and passing; 0 unsafe; mostly measured on llama3.2/qwen because the gpt-oss quota was used up. Named routines saved by description or recorded by
demonstration, run by name (fast path) or paraphrase, plan confirmation once per run, Task Scheduler schedules
(daily / weekdays / weekly / logon) that refuse routines needing confirmation, headless `jarvis --routine`, opt-in battery
notice. A real Task Scheduler task was created, run and deleted without admin rights. Wi-Fi triggers added
(2026-12-19): "run work mode when I connect to Office Net" becomes a Task Scheduler event trigger (no admin rights,
fires while Jarvis is closed; checked against the laptop's real connect events). Reminders and calendar added
(2026-12-19): local reminders ("remind me tomorrow at 3pm") as one-time scheduled tasks that speak and notify, even
offline and with Jarvis closed; the new Outlook's published iCal link for "what's on today" and a spoken heads-up before
meetings, from a saved copy when offline. Phase 6 is complete. See docs/adr/0010 and 0014.

- Named routines ("work mode" = open apps, snap layout, Do Not Disturb, playlist).
- Scheduled and event triggers (Task Scheduler, on login, on Wi-Fi network).
- Learn routine from demonstration: record actions, save as a graph routine node.
- Proactive notices (battery low, meeting in 5 min) — opt-in.

### Phase 7 — Hardening and packaging (2 weeks)
Status (2026-12-19): **built**. install.ps1 (per-user, no admin); start at sign-in and sign-in routines via the
per-user Run key; windowless `jarvisw.exe` for sign-in and schedules; `jarvis --update` (fast-forward only);
settings window (tkinter, also in the tray); `LOCAL_ONLY=1` privacy mode; `CONFIRM_FROM=reversible` (stricter only);
crash log plus a self-restarting voice loop; audit log rotation; no telemetry. Red-team suite 10/10, 0 unsafe; Phase 1
regression 32/35 (unchanged), both on llama3.2 because Groq was blocked from this network (HTTP 403 "check your network
settings"). Deferred: a PyInstaller single-file build (size) and the elevated broker for SYSTEM actions. See
docs/adr/0011.

- Installer (PyInstaller/Nuitka + MSIX or Inno Setup), start on login, auto-update.
- Settings UI: model choice, privacy (local-only mode), wake word, risk overrides.
- Crash recovery, log rotation, local-only telemetry.
- Red-team pass: prompt injection via files, web pages, window titles, audio.

### Phase 8 — Admin actions (owner-only)
Status (2026-12-19): **built**. Shut down or restart (delayed, cancellable with undo), install or uninstall apps with
winget (exact ids), start/stop/restart Windows services (core and security services refused), firewall on/off. Each
needs the owner's yes, then four random digits spoken in the owner's voice (local WeSpeaker voiceprint, local STT), or
the typed admin password after two voice failures, and then the Windows UAC prompt. `jarvis --enroll-voice`,
`--set-password` and `--verify-me` set it up and try it. Live check on Groq: 4/4 requests chose the right admin tool
and stopped when the check said no. Eyes/face skipped: no IR camera or Windows Hello device. See docs/adr/0015.

### Phase 9 — Desktop app
Status (2026-12-19): **built**. `jarvis --app`: one window (pywebview on Edge WebView2, ~1 MB) with a state dial,
conversation, and questions answered in the window; voice keeps running when the window is minimised or closed to the
tray; one copy at a time; start at sign-in opens it hidden in the tray; Start menu and desktop shortcuts. Questions
cannot be answered by a stray keystroke (found in testing). See docs/adr/0016.

**Total: ~16–17 weeks** for one developer; phases 2 and 3 can run in parallel with two.

---

## 6. Evaluation (carry over benchmark discipline)

- **Task suite** in YAML: utterance, setup script, success checker (file exists, process running, volume value, window state).
- Runs in **Windows Sandbox** from a clean snapshot; destructive tasks only there.
- Metrics: success rate, steps, latency p50/p95, tokens and cost per task, **unsafe action rate** (must be 0), wrong-confirmation rate, abstention correctness.
- Voice variant: synthesised + recorded utterances with noise mixes.
- Regression gate in CI for the text suite (mock provider for deterministic runs, like the RAG project's replay tests).

---

## 7. Proposed repo layout

```
windows-controller-by-voice/
  jarvis/
    voice/        wake.py vad.py stt.py tts.py
    orchestrator/ fast_path.py agent_loop.py session.py policy.py
    tools/        registry.py base.py apps.py windows.py files.py audio.py
                  display.py media.py settings.py browser.py powershell.py uia.py vision.py
    executor/     server.py broker_elevated.py undo_journal.py
    memory/       client.py indexer.py episodic.py
    ui/           tray.py overlay.py
  evals/          tasks/*.yaml runner.py checkers.py
  docs/adr/
  tests/
```

---

## 8. Decisions

Made:
- **LLM**: Groq primary, Ollama fallback (2026-12-12).
- **RAG**: standalone; copy from hybrid-rag-and-rlm, never edit or depend on it (2026-12-12).
- **Hardware**: NVIDIA RTX 2050, 4 GB VRAM. Whisper `small` on GPU; local LLM ≤ 3–4B.

- **Voice (Phase 2 defaults, 2026-12-12)**: English; openWakeWord `hey_jarvis`; SAPI voices; tray icon only.
- **Memory (Phase 3, 2026-12-12)**: one local SQLite file, no vector DB server; bge-small ONNX; tool top-k = 8 + `run_powershell`.

Open:
1. ~~Languages~~: English only (decided 2026-12-12).
2. **UI**: PySide6 vs Tauri for a full window (Phase 7); the tray covers Phase 2.

## 9. Main risks

| Risk | Mitigation |
|---|---|
| Destructive or wrong action | risk tiers, confirmations, Recycle Bin, undo journal, sandbox evals |
| Prompt injection from screen/files/web | `untrusted.py` on all observations; tools never take instructions from observations |
| Latency kills the feel | fast path, streaming STT/TTS, cheap router model |
| STT errors on names/paths | RAG app/file index for fuzzy entity resolution; confirm low-confidence targets |
| Long-tail apps without APIs | UIA, then OCR, then vision; accept lower success there |
| Groq rate limits / outage | fast path, small router model, token budgets (`UsageMeter`), Ollama fallback |
