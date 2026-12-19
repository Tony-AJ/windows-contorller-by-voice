# ADR-0016: The Jarvis desktop app

Status: accepted (2026-12-19)

## Context

Jarvis ran as two separate things: a console for typing (`jarvis`) and a console or tray for voice (`jarvis --voice`).
The owner wants one app: open it and see a proper window, type or talk to it, and keep it working in the background
when the window is minimised or closed.

## Decision

- **`jarvis --app`**: one process with a window, the tray icon and voice.
  - The window is pywebview on Edge WebView2, which Windows 11 already has; pywebview and pythonnet are about 1 MB.
    PySide6 (~250 MB) and Electron/Tauri (another toolchain) were rejected on size.
  - The page is a single local file (`jarvis/app/ui.html`) with a strict Content-Security-Policy. It loads nothing
    from the internet: system fonts (Bahnschrift, Segoe UI) only.
  - Closing the window hides it to the tray; Jarvis keeps listening. Quit is in the window and the tray menu.
    Double-clicking the tray icon, or opening Jarvis again, brings the running window back. A named mutex keeps one
    copy, and a localhost socket with a random token carries "show" from a second launch.
  - `--hidden` starts in the tray. Start at sign-in (`jarvis --startup on`) now runs `jarvisw --app --hidden` when the
    app is installed. `--no-voice` gives a typing-only app.
  - `jarvis --shortcuts on|off` adds or removes Start menu and desktop shortcuts. They point to `jarvisw.exe --app`,
    so no console opens. The desktop location comes from Windows, because it may be in OneDrive.
- **One Session for both ways in**: typed and spoken requests share the agent, history and memory, one at a time
  (a lock). A typed request is confirmed in the window; a spoken one aloud, as before. A spoken request is never
  approved from the window, nor a typed one by voice.
- **Admin check in the window**: for a typed admin action the window asks for yes, shows the digits and records
  them with Start/Stop buttons, and offers a password field after two voice failures. It is the same gate as
  ADR-0015.
- **Questions cannot be answered by accident.** In testing, a question that popped up while the owner was typing
  elsewhere took a stray keystroke as "Yes" and deleted a test file. Now:
  - nothing in a question is focused except the password field (never "Yes");
  - every button ignores clicks and keys for 0.7 s after the question appears;
  - the window comes forward and flashes in the taskbar, but never forces itself on top;
  - an empty password submit is ignored, so a stray Enter is not a wrong try.
  Every answer is written to `.jarvis/app.log` (passwords as "(hidden)").
- `jarvis/app/core.py` holds all the logic and is tested without a window; `window.py` only shows events and passes
  clicks back.

## Consequences

- Voice in the app and a separate `jarvis --voice` would both answer "Hey Jarvis"; use one or the other.
- The page talks to Python only through `Api`'s methods; it cannot reach the agent's tools directly.
- New optional extra `app` (pywebview). Without it, `jarvis --voice` and the console work as before.
