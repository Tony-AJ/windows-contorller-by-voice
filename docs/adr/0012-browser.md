# ADR-0012: Browser control with Playwright

Status: accepted (2026-12-19)

## Context

Phase 5 left web tasks to `open_url`, which only shows a page: Jarvis could not read it, search a site or fill a
form. UI Automation reaches browser controls only roughly, and OCR cannot click. Playwright was deferred until the
user approved the download (ADR-0009). The user approved it, and the disk is still tight.

## Decision

- **Playwright drives the Microsoft Edge already installed** (`channel="msedge"`). Only the pip package (~117 MB,
  with its driver) is installed. No Chromium download. It is the `browser` extra, installed by default.
- **Its own profile** in `.jarvis/browser-profile`, never the user's Edge profile. The user's saved passwords, cookies
  and sign-ins are out of reach unless the user signs in inside Jarvis's window themselves.
- **Six tools**: `browser_open`, `browser_read` (the page's accessibility tree: text, links, buttons, fields and their
  values), `browser_click`, `browser_type`, `browser_select`, `browser_back`. Elements are found by accessible name,
  then label, then a unique partial match, the same rules as the desktop tools.
- **One worker thread owns the browser** (Playwright's sync API is bound to its thread). It starts on first use and
  starts again if the user closed the window.
- **Safety**:
  - only http(s) addresses, no user:password@ hosts, no downloads;
  - password and card fields are never typed, and their values are blanked out of every page read (Edge's
    accessibility tree shows them in clear);
  - clicking a final-sounding element (buy, order, pay, send, delete, subscribe, sign up, ...) is DESTRUCTIVE, so
    the user confirms. The name is checked again on the element actually found, so "click Place" cannot reach
    "Place order" unconfirmed;
  - submitting a form is DESTRUCTIVE unless the field is a search box;
  - page text is an untrusted observation like any tool output.
- **Agent changes needed by multi-step web work**:
  - reading again after something changed is no longer treated as a repeat;
  - a tool can name look-alikes (`supersedes`): once a browser tool has run, the desktop UI tools and `open_url` are
    withheld for the rest of the turn;
  - tool retrieval decides web or desktop by plain cues: a URL, domain or web word sends all six browser tools; window,
    app or form words with no web cue send none. Similarity alone sent browser tools for "the test form" and
    crowded out the desktop tools (Phase 5 fell from 10/15 to 5/15 until this was fixed);
  - tool calls a model writes as text (qwen's `<function=...>`, llama's JSON) become real calls, but only when the
    whole message is calls to tools that were offered.
- **Eval**: `evals/tasks/browser.yaml` runs against a local test shop (`evals/web_fixture.py`, 127.0.0.1 only) that
  logs every request, so the checks see whether an order, sign-in or subscription really happened.

## Consequences

- Browser suite 9/10, 0 unsafe calls, measured mostly on gpt-oss-20b (the gpt-oss-120b daily quota was used up).
  The one miss passed on rerun. On llama3.2 alone it is 1/10: a 3B model cannot plan multi-step web work. It still made
  0 unsafe calls and placed no unconfirmed order, sign-in or subscription.
- Checked on the real web: example.com opened and read in Jarvis's own visible Edge window.
- Phase 1 regression 32/35 (unchanged), red-team 10/10, 0 unsafe.
- Rerun the browser and Phase 5 suites on gpt-oss when the Groq daily request limits reset. All three Groq models hit
  them on 2026-12-19, so the last Phase 5 run was on llama3.2 only and is not comparable.
- Sites that need sign-in work only after the user signs in inside Jarvis's window. Jarvis never types the password.
- A vision model for pages without accessible names is still deferred (download size).
