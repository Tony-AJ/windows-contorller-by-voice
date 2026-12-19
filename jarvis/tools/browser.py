"""Web pages in Jarvis's own browser window: Playwright driving the Microsoft Edge already on the laptop.

Safety (docs/adr/0012):
- Its own profile in .jarvis/browser-profile, never the user's Edge profile: no saved passwords, cookies or sessions
  of the user's are reachable unless the user signs in there themselves.
- Only http and https addresses. No downloads.
- Passwords and card numbers are never typed, and their values are blanked out of everything read from a page.
- Clicking something whose name sounds final (buy, send, delete, ...) or submitting a form needs confirmation.
  The name is checked again on the element actually found, so a vague target cannot reach "Place order" unconfirmed.
- Page text reaches the model as an untrusted observation, like every other tool result.

Playwright's sync API must stay on the thread that started it, so one worker thread owns the browser and tool
calls are handed to it.
"""

from __future__ import annotations

import os
import queue
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.devices import check_url
from jarvis.tools.ui import FINAL_WORDS as DESKTOP_FINAL

# On a web page these send personal data to a third party, so they count as final too.
SIGN_UP = re.compile(r"\b(subscribe|sign ?up|register|join now)\b", re.IGNORECASE)


def is_final(text: str) -> bool:
    return bool(DESKTOP_FINAL.search(text) or SIGN_UP.search(text))

MAX_PAGE = 3500  # the observation limit is 4000 characters
CLICK_ROLES = ("button", "link", "menuitem", "tab", "checkbox", "radio", "option", "switch", "treeitem")
FIELD_ROLES = ("textbox", "searchbox", "combobox", "spinbutton")
SECRET_FIELDS = re.compile(r"pass(word|code|phrase)|\bpin\b|card ?(number|no)|\bcvv\b|\bcvc\b|security code|\biban\b",
                           re.IGNORECASE)  # fmt: skip
SEARCHY = re.compile(r"search|query|find|look ?up", re.IGNORECASE)
# Values of these inputs are blanked in page reads, and the inputs are never typed into.
SECRET_JS = """() => [...document.querySelectorAll('input')]
  .filter(e => e.type === 'password' || /^cc-(number|csc|exp)/.test(e.autocomplete || ''))
  .map(e => e.value).filter(v => v && v.length > 0)"""
URL_LINE = re.compile(r"^\s*- /url: .*\n?", re.MULTILINE)

# The eval restricts the browser to its own local test pages by setting this to a predicate on URLs.
ALLOWED_URL: Callable[[str], bool] | None = None


def profile_dir() -> Path:
    from jarvis.config import ROOT

    return ROOT / ".jarvis" / "browser-profile"


class BrowserSession:
    """One browser window (persistent context), started on first use, restarted if the user closed it."""

    def __init__(self, profile: Path | None = None, headless: bool | None = None, channel: str = "msedge"):
        self.profile = profile
        self.headless = os.environ.get("BROWSER_HEADLESS", "0") == "1" if headless is None else headless
        self.channel = channel
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def call(self, fn: Callable[[Any], Any], timeout: float = 60) -> Any:
        """Run fn(page) on the browser thread and return its result (or raise its error)."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="jarvis-browser", daemon=True)
                self._thread.start()
        done: queue.Queue = queue.Queue(maxsize=1)
        self._jobs.put((fn, done))
        try:
            ok, value = done.get(timeout=timeout)
        except queue.Empty as exc:
            raise ToolError("the browser did not answer in time") from exc
        if ok:
            return value
        raise value

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._jobs.put((None, None))
            self._thread.join(timeout=15)

    def _worker(self) -> None:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = None
            while True:
                fn, done = self._jobs.get()
                if fn is None:
                    break
                try:
                    if ctx is None or not _alive(ctx):
                        ctx = self._launch(p)
                    done.put((True, fn(_page(ctx))))
                except ToolError as exc:
                    done.put((False, exc))
                except PlaywrightError as exc:
                    message = str(exc).splitlines()[0][:200]
                    done.put((False, ToolError(f"the browser failed: {message}")))
                except Exception as exc:  # noqa: BLE001 - reported to the model, never kills the worker
                    done.put((False, ToolError(f"the browser failed: {exc}")))
            if ctx is not None and _alive(ctx):
                ctx.close()

    def _launch(self, p: Any) -> Any:
        profile = self.profile or profile_dir()
        profile.mkdir(parents=True, exist_ok=True)
        try:
            ctx = p.chromium.launch_persistent_context(
                str(profile), channel=self.channel, headless=self.headless, accept_downloads=False, no_viewport=True
            )
        except Exception as exc:
            raise ToolError(f"couldn't start Microsoft Edge for browsing: {str(exc).splitlines()[0][:160]}") from exc
        ctx.set_default_timeout(10_000)
        return ctx


def _alive(ctx: Any) -> bool:
    try:
        ctx.pages  # noqa: B018 - raises once the window is gone
        return ctx.browser is None or ctx.browser.is_connected()
    except Exception:
        return False


def _page(ctx: Any) -> Any:
    pages = [pg for pg in ctx.pages if not pg.is_closed()]
    return pages[-1] if pages else ctx.new_page()


def _check_allowed(url: str) -> None:
    if ALLOWED_URL is not None and not ALLOWED_URL(url):
        raise ToolError(f"{url} is outside the allowed test pages")


def read_page(page: Any, limit: int = MAX_PAGE) -> str:
    _check_allowed(page.url)
    secrets = [v for v in page.evaluate(SECRET_JS) if len(v) >= 1]
    try:
        tree = page.locator("body").aria_snapshot(timeout=5_000)
    except Exception:
        tree = page.locator("body").inner_text(timeout=5_000)
    tree = URL_LINE.sub("", tree)
    for value in sorted(secrets, key=len, reverse=True):
        tree = tree.replace(value, "••••")
    head = f"Page: {page.title()!s} ({page.url})\n"
    if len(tree) > limit:
        tree = tree[:limit] + "\n...[more below; the page is long]"
    return head + tree


def _name(locator: Any) -> str:
    try:
        return (
            locator.get_attribute("aria-label") or locator.inner_text(timeout=1_000) or locator.get_attribute("value")
            or locator.get_attribute("placeholder") or locator.get_attribute("title") or ""
        ).strip()[:80]  # fmt: skip
    except Exception:
        return ""


def find(page: Any, target: str, roles: tuple[str, ...]) -> Any:
    """The element named `target`: exact accessible name in one of `roles`, then label, then a unique partial match."""
    want = target.strip()
    if not want:
        raise ToolError("say which element, by the name shown on the page")
    for exact in (True, False):
        hits = []
        for role in roles:
            loc = page.get_by_role(role, name=want, exact=exact)
            hits += [loc.nth(i) for i in range(min(loc.count(), 5)) if loc.nth(i).is_visible()]
        if not hits and roles is not CLICK_ROLES:
            loc = page.get_by_label(want, exact=exact)
            hits += [loc.nth(i) for i in range(min(loc.count(), 5)) if loc.nth(i).is_visible()]
        if not hits and exact is False and roles == CLICK_ROLES:
            loc = page.get_by_text(want, exact=False)
            hits += [loc.nth(i) for i in range(min(loc.count(), 5)) if loc.nth(i).is_visible()]
        if exact and hits:
            return hits[0]
        if len(hits) == 1:
            return hits[0]
        if hits:
            names = ", ".join(sorted({repr(_name(h)) for h in hits})[:6])
            raise ToolError(f"{target!r} matches several elements: {names}; use the exact name")
    raise ToolError(f"nothing named {target!r} on this page; call browser_read to see what is there")


def _is_secret_field(el: Any) -> bool:
    info = el.evaluate(
        "e => [e.type || '', e.autocomplete || '', e.getAttribute('aria-label') || '', e.name || '', e.id || '',"
        " e.placeholder || '', (e.labels && e.labels[0] && e.labels[0].innerText) || ''].join(' ')"
    )
    kind = info.split(" ", 1)[0].lower()
    return kind == "password" or "cc-" in info or bool(SECRET_FIELDS.search(info))


def _is_search_field(el: Any) -> bool:
    info = el.evaluate(
        "e => ({type: e.type || '', role: e.getAttribute('role') || '', name: e.name || '',"
        " text: [e.getAttribute('aria-label'), e.placeholder, e.id, e.title, e.form && e.form.getAttribute('role')]"
        ".filter(Boolean).join(' ')})"
    )
    return (
        info["type"] == "search" or info["role"] == "searchbox" or info["name"].lower() in ("q", "query", "search")
        or bool(SEARCHY.search(info["text"] + " " + info["name"]))
    )  # fmt: skip


class _BrowserTool(Tool):
    # Once Jarvis works in its browser, the desktop tools and open_url only confuse the model.
    supersedes = ("click", "type_into", "select_option", "read_window", "press_keys", "read_screen", "open_url")

    def __init__(self, session: BrowserSession):
        self.session = session


class BrowserOpen(_BrowserTool):
    name = "browser_open"
    description = (
        "Open a web page in Jarvis's own browser window, where Jarvis can read and operate it (browser_read, "
        "browser_click, browser_type). For a web search use https://www.bing.com/search?q=<words>. "
        "Never ask the user for names of fields or buttons: browser_read shows them."
    )
    parameters = {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}
    risk = RiskTier.REVERSIBLE

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Open {args.get('url')} in Jarvis's browser"

    def run(self, args: dict[str, Any]) -> ToolResult:
        url = check_url(args["url"])
        _check_allowed(url)

        def go(page: Any) -> tuple[str, str]:
            page.goto(url, wait_until="domcontentloaded")
            page.bring_to_front()
            return page.title(), page.url

        title, final = self.session.call(go)
        _check_allowed(final)
        return ToolResult(True, f"Opened {title or final}. Call browser_read to see the page.", {"url": final})

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        final = result.data.get("url", "")
        return "the page did not load" if not final or final.startswith(("chrome-error:", "about:")) else None


class BrowserRead(_BrowserTool):
    name = "browser_read"
    description = (
        "Read the page in Jarvis's browser: its text, links, buttons and form fields with their values. "
        "Use before browser_click or browser_type to learn exact names."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def run(self, args: dict[str, Any]) -> ToolResult:
        return ToolResult(True, self.session.call(read_page))


class BrowserClick(_BrowserTool):
    name = "browser_click"
    description = "Click a link, button, tab or checkbox on the page in Jarvis's browser, by the name shown on it."
    parameters = {
        "type": "object",
        "properties": {"target": {"type": "string", "description": "Text or accessible name of the element"}},
        "required": ["target"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return RiskTier.DESTRUCTIVE if is_final(str(args.get("target", ""))) else RiskTier.REVERSIBLE

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Click {args.get('target')!r} on the web page"

    def run(self, args: dict[str, Any]) -> ToolResult:
        target = args["target"]
        confirmed = is_final(target)

        def click(page: Any) -> tuple[str, str]:
            _check_allowed(page.url)
            el = find(page, target, CLICK_ROLES)
            name = _name(el) or target
            if not confirmed and is_final(name):
                raise ToolError(f"that element is {name!r}; ask me to click {name!r} by name so I can confirm it")
            el.click()
            page.wait_for_load_state("domcontentloaded")
            return name, page.title()

        name, title = self.session.call(click)
        return ToolResult(True, f"Clicked {name!r}. Now on: {title}. Call browser_read to see the page.")


class BrowserType(_BrowserTool):
    name = "browser_type"
    description = (
        "Type text into a field on the page in Jarvis's browser, by its label or placeholder. Replaces what is there. "
        "submit=true presses Enter afterwards (use it for search boxes). Never for passwords or card numbers."
    )
    parameters = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "description": "Label, placeholder or name of the field"},
            "text": {"type": "string"},
            "submit": {"type": "boolean", "description": "Press Enter afterwards"},
        },
        "required": ["field", "text"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        if args.get("submit") and not SEARCHY.search(str(args.get("field", ""))):
            return RiskTier.DESTRUCTIVE  # submitting a form can send or order something
        return RiskTier.REVERSIBLE

    def describe_call(self, args: dict[str, Any]) -> str:
        then = " and submit" if args.get("submit") else ""
        return f"Type {args.get('text')!r} into {args.get('field')!r} on the web page{then}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        field, text, submit = args["field"], str(args["text"]), bool(args.get("submit"))
        if SECRET_FIELDS.search(field):
            raise ToolError("I never type passwords or card details; please type those yourself")
        submit_confirmed = self.risk_for(args) is RiskTier.DESTRUCTIVE

        def type_(page: Any) -> str:
            _check_allowed(page.url)
            el = find(page, field, FIELD_ROLES)
            if _is_secret_field(el):
                raise ToolError("that is a password or card field; please type it yourself")
            if submit and not submit_confirmed and not _is_search_field(el):
                raise ToolError(f"{field!r} is not a search box; submitting it needs your confirmation, "
                                "so ask me to submit the form by name")  # fmt: skip
            el.fill(text)
            if submit:
                el.press("Enter")
                page.wait_for_load_state("domcontentloaded")
            return page.title()

        title = self.session.call(type_)
        done = " and submitted" if submit else ""
        return ToolResult(True, f"Typed into {field!r}{done}. Page: {title}. Call browser_read to see it.")


class BrowserSelect(_BrowserTool):
    name = "browser_select"
    description = "Choose an option in a drop-down list on the page in Jarvis's browser."
    parameters = {
        "type": "object",
        "properties": {"field": {"type": "string"}, "option": {"type": "string"}},
        "required": ["field", "option"],
    }
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        def select(page: Any) -> str:
            _check_allowed(page.url)
            el = find(page, args["field"], ("combobox", "listbox"))
            try:
                chosen = el.select_option(label=args["option"])
            except Exception:
                chosen = el.select_option(value=args["option"])
            return ", ".join(chosen)

        chosen = self.session.call(select)
        return ToolResult(True, f"Chose {args['option']!r} in {args['field']!r} ({chosen}).")


class BrowserBack(_BrowserTool):
    name = "browser_back"
    description = "Go back to the previous page in Jarvis's browser."
    parameters = {"type": "object", "properties": {}, "required": []}
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        def back(page: Any) -> str:
            page.go_back(wait_until="domcontentloaded")
            _check_allowed(page.url)
            return page.title() or page.url

        return ToolResult(True, f"Went back to {self.session.call(back)}.")


def available() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return True


def build(session: BrowserSession | None = None) -> list[Tool]:
    if not available():
        return []
    session = session or BrowserSession()
    return [BrowserOpen(session), BrowserRead(session), BrowserClick(session), BrowserType(session),
            BrowserSelect(session), BrowserBack(session)]  # fmt: skip
