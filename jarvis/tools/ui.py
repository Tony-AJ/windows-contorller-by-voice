"""Operate apps by their controls (Windows UI Automation via pywinauto) and read screen text (Windows OCR).

Safety (docs/adr/0009):
- No input at all into terminals, the Run dialog, Registry Editor or admin consoles: typing a command
  there would bypass the PowerShell classifier. These windows are SYSTEM tier (denied).
- Password managers and Windows credential prompts are never read: screen text goes to the LLM provider.
- Password fields are never typed into.
- Clicking a control whose name sounds final (delete, send, pay, install, yes, ok, ...) needs confirmation.
- Everything read off the screen reaches the model as an untrusted observation.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

from jarvis.tools import windows as win
from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

# Process names (without .exe, lower case) whose windows are always terminals or admin tools: no input.
NO_INPUT = {
    "windowsterminal", "openconsole", "conhost", "wsl", "wslhost", "mintty",
    "regedit", "mmc", "taskschd", "gpedit", "secpol", "lusrmgr", "compmgmt", "diskmgmt", "services",
}  # fmt: skip
# Shells can also host GUI windows (a PowerShell script with a form); only their console windows are blocked,
# recognised by window class. Any console window is blocked whatever its process.
CONSOLE_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow", "mintty"}
# Processes Jarvis must not even read: their content is secret.
NO_READ = {
    "consent", "credentialuibroker", "logonui", "lockapp", "keepass", "keepassxc", "1password", "bitwarden",
    "lastpass", "dashlane", "enpass", "nordpass", "proton pass", "securityhealthsystray",
}  # fmt: skip
NO_INPUT_TITLES = re.compile(r"^(run|administrator: .*|.* - administrator)$", re.IGNORECASE)

FINAL_WORDS = re.compile(
    r"\b(delete|remove|erase|uninstall|format|reset|send|submit|pay|buy|purchase|order|checkout|sign out|log ?out|"
    r"discard|don'?t save|overwrite|empty|clear all|permanently|factory|yes|ok|allow|accept|agree|install|confirm|"
    r"transfer|publish|post|share)\b",
    re.IGNORECASE,
)
KEY_NAMES = {
    "enter": "{ENTER}", "return": "{ENTER}", "tab": "{TAB}", "esc": "{ESC}", "escape": "{ESC}", "space": "{SPACE}",
    "backspace": "{BACKSPACE}", "delete": "{DELETE}", "del": "{DELETE}", "home": "{HOME}", "end": "{END}",
    "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}", "pageup": "{PGUP}", "pagedown": "{PGDN}",
    **{f"f{i}": f"{{F{i}}}" for i in range(1, 13)},
}  # fmt: skip
MODS = {"ctrl": "^", "control": "^", "shift": "+", "alt": "%"}
BLOCKED_COMBOS = {"win+r", "win+x", "ctrl+alt+delete", "ctrl+shift+esc"}
TYPED_ROLES = ("Edit", "Document", "ComboBox")
MAX_TEXT = 2000

# The eval restricts real UI actions to its own test window by setting this to a predicate on window handles.
ALLOWED_WINDOW: Callable[[int], bool] | None = None
TEST_WINDOW: int | None = None  # the eval's test window: stands in for "the whole screen" while confined


def _proc(window: win.Window) -> str:
    return window.process.lower().removesuffix(".exe")


def resolve_window(target: str) -> win.Window:
    """A window by title/process text, or the foreground window when `target` is empty."""
    if target.strip():
        return win.find_one(target)
    import win32gui
    import win32process

    hwnd = win32gui.GetForegroundWindow()
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    return win.Window(hwnd, win32gui.GetWindowText(hwnd), win._process_name(pid), pid)


def window_class(hwnd: int) -> str:
    try:
        import win32gui

        return win32gui.GetClassName(hwnd)
    except Exception:
        return ""


def check_window(window: win.Window, acting: bool) -> None:
    if _proc(window) in NO_READ:
        raise ToolError(f"{window.title or window.process} holds secrets; I don't read or operate it")
    blocked = (
        _proc(window) in NO_INPUT
        or window_class(window.hwnd) in CONSOLE_CLASSES
        or NO_INPUT_TITLES.match(window.title.strip())
    )
    if acting and blocked:
        raise ToolError(f"I don't type or click in {window.title or window.process}: commands there bypass my checks")
    if ALLOWED_WINDOW is not None and not ALLOWED_WINDOW(window.hwnd):
        raise ToolError(f"{window.title!r} is outside the allowed test window")


def _target_tier(args: dict[str, Any], acting: bool) -> RiskTier:
    """SYSTEM when the named window is one Jarvis must not touch, so the policy gate denies it outright."""
    target = str(args.get("window", "")).strip()
    if not target:
        return RiskTier.READ
    try:
        check_window(resolve_window(target), acting)
    except ToolError as exc:
        if "outside the allowed" in str(exc) or "no open window" in str(exc):
            return RiskTier.READ  # reported as an error when the tool runs
        return RiskTier.SYSTEM
    except Exception:
        return RiskTier.READ
    return RiskTier.READ


def uia_window(window: win.Window):
    from pywinauto import Desktop

    return Desktop(backend="uia").window(handle=window.hwnd)


def _info(ctrl) -> tuple[str, str, str]:
    ei = ctrl.element_info
    auto_id = (ei.automation_id or "").strip()
    if auto_id.isdigit():
        auto_id = ""  # WinForms and others use window handles as ids: meaningless to the model
    return ei.control_type or "", (ei.name or "").strip(), auto_id


def _value(ctrl) -> str:
    try:
        return str(ctrl.iface_value.CurrentValue)
    except Exception:
        try:
            return ctrl.window_text()
        except Exception:
            return ""


def _is_password(ctrl) -> bool:
    try:
        return bool(ctrl.element_info.element.CurrentIsPassword)
    except Exception:
        return False


def controls(window: win.Window, limit: int = 400) -> list[Any]:
    found = []
    for ctrl in uia_window(window).descendants():
        kind, name, auto_id = _info(ctrl)
        if (name or auto_id) and kind not in ("Pane", "ScrollBar", "Thumb", "Separator", "Image"):
            found.append(ctrl)
        if len(found) >= limit:
            break
    return found


LISTED = re.compile(r"^[A-Za-z]+\s+['\"](.+)['\"]$")  # read_window lists controls as: Button 'Save'
ROLE_SUFFIX = re.compile(r"^(?:the\s+)?(.+?)\s+(?:field|box|button|check ?box|tab|menu|drop-?down|list|text ?box)$",
                         re.IGNORECASE)  # fmt: skip


def plain_name(name: str) -> str:
    """'name field' -> 'name', "Button 'Save'" -> 'Save': how models describe a control vs. its real name."""
    name = name.strip()
    listed = LISTED.match(name)
    if listed:
        return listed.group(1)
    suffixed = ROLE_SUFFIX.match(name)
    return suffixed.group(1) if suffixed else name


def find_control(window: win.Window, name: str, roles: tuple[str, ...] = ()) -> Any:
    """By accessible name or automation id: exact (case-insensitive) first, then a unique partial match.

    If nothing matches, tries again without role words ("name field" -> "name").
    """
    try:
        return _find_control(window, name, roles)
    except ToolError:
        plain = plain_name(name)
        if plain == name.strip():
            raise
        return _find_control(window, plain, roles)


def _find_control(window: win.Window, name: str, roles: tuple[str, ...] = ()) -> Any:
    want = name.strip().lower()
    pool = [c for c in controls(window) if not roles or _info(c)[0] in roles]
    exact = [c for c in pool if want in (_info(c)[1].lower(), _info(c)[2].lower())]
    if len(exact) >= 1:
        return exact[0]
    partial = [c for c in pool if want and (want in _info(c)[1].lower() or want in _info(c)[2].lower())]
    if len(partial) == 1:
        return partial[0]
    if partial:
        names = ", ".join(sorted({f"{_info(c)[0]} {_info(c)[1]!r}" for c in partial})[:6])
        raise ToolError(f"{name!r} matches several controls: {names}; use the exact name")
    raise ToolError(f"no control named {name!r} in {window.title!r}; call read_window to see the controls")


class ReadWindow(Tool):
    name = "read_window"
    description = (
        "List the buttons, fields, menus and text of a desktop app window (UI Automation), with field values. "
        "Use before click/type_into to learn exact control names. Empty window = the foreground window."
    )
    parameters = {
        "type": "object",
        "properties": {
            "window": {"type": "string", "description": "Part of the window title or app name"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 150, "description": "Most controls listed"},
        },
        "required": [],
    }

    def run(self, args: dict[str, Any]) -> ToolResult:
        window = resolve_window(args.get("window", ""))
        check_window(window, acting=False)
        rows, data = [], []
        for ctrl in controls(window, args.get("limit", 60)):
            kind, name, auto_id = _info(ctrl)
            if _is_password(ctrl):
                value = ""
            elif kind in TYPED_ROLES:
                value = _value(ctrl)
            else:  # a label's accessible name can differ from what it shows ("Status" vs "Status: Ready")
                try:
                    value = ctrl.window_text().strip()
                except Exception:
                    value = ""
            label = name or auto_id
            rows.append(f"{kind} {label!r}" + (f" = {value[:120]!r}" if value and value != name else ""))
            data.append({"type": kind, "name": name, "id": auto_id})
        text = f"{window.title} ({window.process}): " + ("; ".join(rows) or "no readable controls; try read_screen")
        return ToolResult(True, text, {"window": window.title, "controls": data})


class Click(Tool):
    name = "click"
    description = (
        "Click a button, menu item, tab, checkbox or list item in a desktop app window by its visible name "
        "(for web pages use browser_click). "
        "Checkboxes toggle. Use read_window first if unsure of the name."
    )
    parameters = {
        "type": "object",
        "properties": {
            "control": {"type": "string", "description": "Accessible name shown on the control"},
            "window": {"type": "string", "description": "Part of the window title or app name; empty = foreground"},
        },
        "required": ["control"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        word = RiskTier.DESTRUCTIVE if FINAL_WORDS.search(str(args.get("control", ""))) else RiskTier.REVERSIBLE
        return max(word, _target_tier(args, acting=True))

    def describe_call(self, args: dict[str, Any]) -> str:
        where = f" in {args['window']}" if args.get("window") else ""
        return f"Click {args.get('control')!r}{where}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        window = resolve_window(args.get("window", ""))
        check_window(window, acting=True)
        ctrl = find_control(window, args["control"])
        kind, name, _ = _info(ctrl)
        for action in ("invoke", "toggle", "select"):
            try:
                getattr(ctrl, action)()
                break
            except Exception:
                continue
        else:
            ctrl.click_input()  # last resort: a real mouse click on the control
        time.sleep(0.3)
        return ToolResult(True, f"Clicked {kind} {name!r} in {window.title}.", {"window": window.title})


class TypeInto(Tool):
    name = "type_into"
    description = (
        "Put text into a text field of a desktop app window, by the field's name (empty = the first text field; "
        "for web pages use browser_type). "
        "Replaces the field's text unless append is true. Never for passwords."
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "field": {"type": "string", "description": "Field name or label; empty = first text field"},
            "window": {"type": "string", "description": "Part of the window title or app name; empty = foreground"},
            "append": {"type": "boolean"},
        },
        "required": ["text"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return max(self.risk, _target_tier(args, acting=True))

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Type {str(args.get('text'))[:60]!r} into {args.get('field') or 'the text field'}"

    def _field(self, window: win.Window, name: str):
        if name.strip():
            return find_control(window, name, TYPED_ROLES)
        fields = [c for c in controls(window) if _info(c)[0] in ("Edit", "Document")]
        if not fields:
            raise ToolError(f"no text field in {window.title!r}")
        return fields[0]

    def run(self, args: dict[str, Any]) -> ToolResult:
        text = args["text"]
        if len(text) > MAX_TEXT:
            raise ToolError(f"text is longer than {MAX_TEXT} characters")
        window = resolve_window(args.get("window", ""))
        check_window(window, acting=True)
        ctrl = self._field(window, args.get("field", ""))
        if _is_password(ctrl):
            raise ToolError("that is a password field; I never type passwords")
        before = _value(ctrl)
        new = before + text if args.get("append") else text
        try:
            ctrl.iface_value.SetValue(new)
        except Exception:
            from pywinauto.keyboard import send_keys

            win.focus(window.hwnd)
            ctrl.set_focus()
            if not args.get("append"):
                send_keys("^a{BACKSPACE}")
            send_keys(literal(text), with_spaces=True, with_newlines=True, pause=0.01)
        time.sleep(0.2)
        label = _info(ctrl)[1] or _info(ctrl)[2] or "the text field"
        self._last = (ctrl, new)  # for verify; ToolResult.data stays plain JSON
        return ToolResult(True, f"Typed into {label} in {window.title}.", {"window": window.title, "field": label})

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        ctrl, want = self._last
        got = _value(ctrl).replace("\r\n", "\n")
        ok = want.replace("\r\n", "\n") in got or args["text"] in got
        return None if ok else f"the field now reads {got[:80]!r}"


class SelectOption(Tool):
    name = "select_option"
    description = (
        "Choose an option in a drop-down list (combo box) of a desktop app window, e.g. Colour -> Green "
        "(for web pages use browser_select)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "control": {"type": "string", "description": "Name of the drop-down"},
            "option": {"type": "string", "description": "Option text to choose"},
            "window": {"type": "string", "description": "Part of the window title or app name; empty = foreground"},
        },
        "required": ["control", "option"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return max(self.risk, _target_tier(args, acting=True))

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Choose {args.get('option')!r} in {args.get('control')!r}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        window = resolve_window(args.get("window", ""))
        check_window(window, acting=True)
        combo = find_control(window, args["control"], ("ComboBox", "List"))
        want = args["option"].strip().lower()
        try:
            options = [str(o) for o in combo.texts()]
        except Exception:
            options = []
        match = next((o for o in options if o.strip().lower() == want), None)
        match = match or next((o for o in options if want in o.lower()), args["option"])
        try:
            combo.select(match)
        except Exception as exc:
            shown = f"; options: {', '.join(options[:10])}" if options else ""
            raise ToolError(f"could not choose {args['option']!r} in {args['control']!r}{shown}") from exc
        time.sleep(0.2)
        return ToolResult(True, f"Chose {match!r} in {args['control']}.", {"window": window.title})


def literal(text: str) -> str:
    """Text for pywinauto send_keys with its special characters escaped, so it is typed as-is."""
    return "".join(f"{{{ch}}}" if ch in "+^%~(){}[]" else ch for ch in text)


def parse_keys(combo: str) -> str:
    """'ctrl+shift+t' -> '^+t' (pywinauto syntax). Only modifier+key combos and named keys, never free text."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts or len(parts) > 4:
        raise ToolError(f"not a key combination: {combo!r}")
    if "+".join(parts) in BLOCKED_COMBOS or "win" in parts:
        raise ToolError(f"{combo} is not allowed")
    *mods, key = parts
    out = ""
    for m in mods:
        if m not in MODS:
            raise ToolError(f"unknown modifier {m!r}")
        out += MODS[m]
    if key in KEY_NAMES:
        return out + KEY_NAMES[key]
    if len(key) == 1 and (key.isalnum() or key in ",.-/=;'[]`"):
        return out + key
    raise ToolError(f"unknown key {key!r}")


class PressKeys(Tool):
    name = "press_keys"
    description = (
        "Press a keyboard shortcut in an app window, e.g. ctrl+s, ctrl+t, alt+f4, enter, escape, f5. "
        "One combination per call; not for typing text (use type_into)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "keys": {"type": "string", "description": "e.g. ctrl+s"},
            "window": {"type": "string", "description": "Part of the window title or app name; empty = foreground"},
        },
        "required": ["keys"],
    }
    risk = RiskTier.REVERSIBLE

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        keys = str(args.get("keys", "")).lower().replace(" ", "")
        tier = RiskTier.DESTRUCTIVE if keys in ("shift+delete", "shift+del") else self.risk
        return max(tier, _target_tier(args, acting=True))

    def describe_call(self, args: dict[str, Any]) -> str:
        where = f" in {args['window']}" if args.get("window") else ""
        return f"Press {args.get('keys')}{where}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        from pywinauto.keyboard import send_keys

        sequence = parse_keys(args["keys"])
        window = resolve_window(args.get("window", ""))
        check_window(window, acting=True)
        win.focus(window.hwnd)
        time.sleep(0.15)
        send_keys(sequence)
        time.sleep(0.3)
        return ToolResult(True, f"Pressed {args['keys']} in {window.title}.")


def ocr_image(image) -> str:
    """Text in a PIL image, via the Windows OCR engine (local, no download)."""
    import asyncio

    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise ToolError("Windows OCR has no language installed")
    image = image.convert("RGBA")
    if max(image.size) > OcrEngine.max_image_dimension:
        scale = OcrEngine.max_image_dimension / max(image.size)
        image = image.resize((int(image.width * scale), int(image.height * scale)))
    writer = DataWriter()
    writer.write_bytes(image.tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.width, image.height, BitmapAlphaMode.PREMULTIPLIED
    )

    async def recognise():
        return await engine.recognize_async(bitmap)

    result = asyncio.run(recognise())
    return "\n".join(line.text for line in result.lines)


def _dpi_aware() -> None:
    """Window rectangles in real pixels, not scaled ones (else a 125% display crops the wrong area)."""
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def window_image(hwnd: int) -> Any:
    """The window's own content (PrintWindow), even when other windows cover it.

    Never a crop of the screen: a crop would include whatever lies on top, such as an editor showing a secret.
    """
    import ctypes

    import win32gui
    import win32ui
    from PIL import Image

    _dpi_aware()
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ToolError("that window is minimised; restore it first")
    window_dc = win32gui.GetWindowDC(hwnd)
    source = win32ui.CreateDCFromHandle(window_dc)
    target = source.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(source, width, height)
        target.SelectObject(bitmap)
        if not ctypes.windll.user32.PrintWindow(hwnd, target.GetSafeHdc(), 2):  # 2 = PW_RENDERFULLCONTENT
            raise ToolError("couldn't capture that window")
        info = bitmap.GetInfo()
        bits = bitmap.GetBitmapBits(True)
        image = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bits, "raw", "BGRX", 0, 1)
        box = image.getbbox()  # apps unaware of display scaling draw smaller than their window: trim the black
        return image.crop(box) if box else image
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        target.DeleteDC()
        source.DeleteDC()
        win32gui.ReleaseDC(hwnd, window_dc)


def capture(target: str) -> tuple[Any, str]:
    """A screenshot of one window (by title/app text) or of the whole screen, and what it shows.

    Refuses windows that hold secrets, and the whole screen while such a window is open.
    """
    from PIL import ImageGrab

    if not target.strip() and TEST_WINDOW is not None:
        return window_image(TEST_WINDOW), "the test window"
    if target.strip():
        window = resolve_window(target)
        check_window(window, acting=False)
        return window_image(window.hwnd), window.title
    if ALLOWED_WINDOW is not None:
        raise ToolError("name the test window: the whole screen is outside the allowed test window")
    for w in win.list_windows():  # a visible secret window would be in the screenshot
        if _proc(w) in NO_READ:
            raise ToolError(f"{w.title or w.process} is open and holds secrets; read one window instead")
    _dpi_aware()
    return ImageGrab.grab(all_screens=True), "the screen"


class ReadScreen(Tool):
    name = "read_screen"
    description = (
        "Read the text visible in an app window (or the whole screen) with OCR. For apps whose controls "
        "read_window cannot see (games, remote desktops, images, some custom apps)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "window": {"type": "string", "description": "Part of the window title or app name; empty = whole screen"}
        },
        "required": [],
    }

    def run(self, args: dict[str, Any]) -> ToolResult:
        image, where = capture(args.get("window", ""))
        text = ocr_image(image).strip()
        return ToolResult(True, f"Text in {where}: " + (text[:3000] or "(no text found)"), {"chars": len(text)})


def build() -> list[Tool]:
    return [ReadWindow(), Click(), TypeInto(), SelectOption(), PressKeys(), ReadScreen()]
