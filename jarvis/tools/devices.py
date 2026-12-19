"""Audio, display, media keys, lock, screenshots, Settings pages and web links."""

from __future__ import annotations

import ctypes
import datetime as dt
import os
import re
import webbrowser
from typing import Any
from urllib.parse import urlparse

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.winutil import known_folder, run_powershell

STEP = 10


def _clamp(value: float) -> int:
    return int(max(0, min(100, round(value))))


# ------------------------------------------------------------------ volume


def _endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()  # safe to call repeatedly; needed off the main thread
    return AudioUtilities.GetSpeakers().EndpointVolume


class Volume(Tool):
    name = "volume"
    description = "Read or change the speaker volume: get, set (level 0-100), up, down, mute, unmute."
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["get", "set", "up", "down", "mute", "unmute"]},
            "level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "For set, or step for up/down"},
        },
        "required": ["action"],
    }
    risk = RiskTier.READ

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return RiskTier.READ if args.get("action") == "get" else RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        ev = _endpoint()
        before = _clamp(ev.GetMasterVolumeLevelScalar() * 100)
        muted = bool(ev.GetMute())
        action = args["action"]
        undo = {"level": before, "muted": muted}
        if action == "get":
            return ToolResult(
                True, f"Volume {before}%{' (muted)' if muted else ''}.", {"level": before, "muted": muted}
            )
        if action == "mute":
            ev.SetMute(1, None)
            return ToolResult(True, "Muted.", undo=undo)
        if action == "unmute":
            ev.SetMute(0, None)
            return ToolResult(True, f"Unmuted, volume {before}%.", undo=undo)
        if action == "set":
            if "level" not in args:
                raise ToolError("set needs a level")
            target = args["level"]
        else:
            step = args.get("level") or STEP
            target = before + step if action == "up" else before - step
        target = _clamp(target)
        ev.SetMasterVolumeLevelScalar(target / 100, None)
        if muted and target > 0:
            ev.SetMute(0, None)
        return ToolResult(True, f"Volume {target}%.", {"level": target}, undo=undo)

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        ev = _endpoint()
        if args["action"] == "mute" and not ev.GetMute():
            return "the sound is still not muted"
        if args["action"] in ("set", "up", "down"):
            now = _clamp(ev.GetMasterVolumeLevelScalar() * 100)
            if abs(now - result.data["level"]) > 1:
                return f"volume reads {now}%, not {result.data['level']}%"
        return None

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        ev = _endpoint()
        ev.SetMasterVolumeLevelScalar(undo["level"] / 100, None)
        ev.SetMute(1 if undo["muted"] else 0, None)
        return ToolResult(True, f"Volume back to {undo['level']}%.")


# ---------------------------------------------------------------- brightness


def get_brightness() -> int:
    proc = run_powershell("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness")
    try:
        return int(proc.stdout.split()[0])
    except (IndexError, ValueError) as exc:
        raise ToolError("this display does not report brightness (external monitor?)") from exc


def set_brightness(level: int) -> None:
    proc = run_powershell(
        "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
        f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=0;Brightness={int(level)}}} | Out-Null"
    )
    if proc.returncode != 0:
        raise ToolError("could not set brightness on this display")


class Brightness(Tool):
    name = "brightness"
    description = "Read or change the laptop screen brightness: get, set (level 0-100), up, down."
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["get", "set", "up", "down"]},
            "level": {"type": "integer", "minimum": 0, "maximum": 100},
        },
        "required": ["action"],
    }
    risk = RiskTier.READ

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return RiskTier.READ if args.get("action") == "get" else RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        before = get_brightness()
        action = args["action"]
        if action == "get":
            return ToolResult(True, f"Brightness {before}%.", {"level": before})
        if action == "set":
            if "level" not in args:
                raise ToolError("set needs a level")
            target = args["level"]
        else:
            step = args.get("level") or STEP
            target = before + step if action == "up" else before - step
        target = _clamp(target)
        set_brightness(target)
        return ToolResult(True, f"Brightness {target}%.", {"level": target}, undo={"level": before})

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        set_brightness(undo["level"])
        return ToolResult(True, f"Brightness back to {undo['level']}%.")


# --------------------------------------------------------------------- media

VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


class MediaControl(Tool):
    name = "media_control"
    description = "Media keys for whatever is playing (Spotify, YouTube, etc.): play_pause, next, previous, stop."
    parameters = {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": list(VK)}},
        "required": ["action"],
    }
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        code = VK[args["action"]]
        user32 = ctypes.windll.user32
        user32.keybd_event(code, 0, 0, 0)
        user32.keybd_event(code, 0, 2, 0)  # 2: KEYEVENTF_KEYUP
        return ToolResult(True, f"Sent {args['action'].replace('_', '/')}.")


# ---------------------------------------------------------------- lock, shot


class LockScreen(Tool):
    name = "lock_screen"
    description = "Lock the computer (the user signs back in)."
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        if not ctypes.windll.user32.LockWorkStation():
            raise ToolError("Windows refused to lock")
        return ToolResult(True, "Locked.")


class Screenshot(Tool):
    name = "screenshot"
    description = "Take a screenshot of all screens and save it as PNG in Pictures/Screenshots. Returns the file path."
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        from PIL import ImageGrab

        folder = known_folder("pictures") / "Screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Jarvis {dt.datetime.now():%Y-%m-%d %H%M%S}.png"
        ImageGrab.grab(all_screens=True).save(path)
        return ToolResult(True, f"Saved screenshot to {path}.", {"path": str(path)})


# ------------------------------------------------------------ settings, URLs

SETTINGS_PAGES = {
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "bluetooth": "ms-settings:bluetooth",
    "wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network",
    "battery": "ms-settings:batterysaver",
    "power": "ms-settings:powersleep",
    "notifications": "ms-settings:notifications",
    "focus": "ms-settings:quiethours",
    "apps": "ms-settings:appsfeatures",
    "default_apps": "ms-settings:defaultapps",
    "storage": "ms-settings:storagesense",
    "windows_update": "ms-settings:windowsupdate",
    "personalization": "ms-settings:personalization",
    "background": "ms-settings:personalization-background",
    "colors": "ms-settings:colors",
    "mouse": "ms-settings:mousetouchpad",
    "touchpad": "ms-settings:devices-touchpad",
    "keyboard": "ms-settings:keyboard",
    "printers": "ms-settings:printers",
    "privacy": "ms-settings:privacy",
    "accounts": "ms-settings:yourinfo",
    "time": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "about": "ms-settings:about",
    "home": "ms-settings:",
}


class OpenSettings(Tool):
    name = "open_settings"
    description = "Open a Windows Settings page so the user can see or change it."
    parameters = {
        "type": "object",
        "properties": {"page": {"type": "string", "enum": sorted(SETTINGS_PAGES)}},
        "required": ["page"],
    }
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        os.startfile(SETTINGS_PAGES[args["page"]])
        return ToolResult(True, f"Opened {args['page'].replace('_', ' ')} settings.")


SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(?!\d)")  # "host:8080" is a port, not a scheme
HOST = re.compile(r"^[A-Za-z0-9.-]+(:\d{1,5})?$")


def check_url(raw: str) -> str:
    """An http(s) address with a plain host, "https://" added when no scheme is given; ToolError otherwise."""
    url = str(raw).strip()
    scheme = SCHEME.match(url)
    if scheme and scheme.group(1).lower() not in ("http", "https"):
        raise ToolError("only http and https web addresses can be opened")
    if not scheme:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not HOST.match(parsed.netloc):
        raise ToolError("only http and https web addresses can be opened")
    return url


class OpenUrl(Tool):
    name = "open_url"
    description = (
        "Show a web page to the user in their own default browser. Jarvis cannot read or operate it there: "
        "to look something up or use a website, use browser_open instead."
    )
    parameters = {
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
    }
    risk = RiskTier.REVERSIBLE

    def run(self, args: dict[str, Any]) -> ToolResult:
        url = check_url(args["url"])
        parsed = urlparse(url)
        webbrowser.open(url)
        return ToolResult(True, f"Opened {parsed.netloc}.", {"url": url})


TOOLS = [Volume(), Brightness(), MediaControl(), LockScreen(), Screenshot(), OpenSettings(), OpenUrl()]
