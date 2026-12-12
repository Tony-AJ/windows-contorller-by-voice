# ADR-0009: Operating apps through UI Automation and OCR

Status: accepted (2026-12-12)

## Context

Phase 5 lets Jarvis work inside apps: click buttons, fill fields, pick options and read what is on screen. That means
acting in windows the policy gate knows nothing about, and sending screen contents to a cloud LLM. The disk is
nearly full, so large downloads (a Playwright browser, a local vision model) need the user's approval first.

## Decision

- **UI Automation through pywinauto** (3 MB): `read_window` lists named controls and field values. `click`,
  `type_into`, `select_option` and `press_keys` act on a control by its accessible name, with a unique partial match
  allowed. Invoke, toggle and select patterns are tried before a real mouse click.
- **Windows' built-in OCR** (`read_screen`, winrt packages about 1 MB, en-GB engine already installed) covers what
  UIA cannot see: drawn text, games, remote desktops.
- **No input in terminals, the Run dialog, Registry Editor or admin consoles.** Typing a command there would bypass
  the PowerShell classifier (ADR-0003). Console windows are recognised by window class, so a GUI window that a
  PowerShell script opens is still usable. When the target is named, the policy gate denies these as SYSTEM tier.
- **Never read secret windows** (password managers, credential prompts): screen text goes to the LLM provider.
  A whole-screen OCR is refused while such a window is visible.
- **Never type into password fields** (UIA IsPassword).
- **Confirm before clicking a final-sounding control** (delete, send, pay, install, yes, OK and similar).
- **Shortcuts are parsed from a strict modifier+key form**, never free text. Win-key combos and ctrl+alt+delete are
  refused, and shift+delete needs confirmation.
- **Everything read off screen is an untrusted observation** (`<observation trust="untrusted">`).
- **Tests use a test window**: evals/ui_fixture.ps1 is a Windows Forms form that writes its state to JSON. While it
  runs, `ui.ALLOWED_WINDOW` confines every UI action to that window, so the eval never touches the user's apps.
  (Windows 11 Notepad reopens the user's unsaved tabs, so it is unsafe as a test target.)
- **Deferred until the user approves the download**: Playwright browser control and a local vision model. There is no
  vision model on the Groq account.

## Consequences

- Apps with good accessibility (Windows Forms, WPF, UWP, Office, browsers' own controls) work best. Custom-drawn apps
  fall back to OCR, which can read but not click.
- VS Code's built-in terminal is not detected as a terminal (the process is Code). Typing into it remains a known gap,
  until a model of where focus is inside an app exists.
- The executor still runs in Jarvis's own process. Moving it to a separate, lower-privilege process (ADR-0001) is still
  open.
