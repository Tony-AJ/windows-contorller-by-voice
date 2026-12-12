"""Fast path: common commands mapped straight to a tool call, with no LLM round trip.

Conservative by design. A request matches only when it is one plain command; anything
compound ("and", "then"), conditional, or unclear returns None and goes to the agent.
The call still passes the same validation, policy gate, confirmation and audit as an
agent tool call: the fast path only skips the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from jarvis.tools.devices import SETTINGS_PAGES
from jarvis.tools.winutil import ALIASES

FILLER = re.compile(
    r"^(?:(?:hey|ok|okay|hi)\s+)?(?:jarvis[\s,]+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
    r"|\s+(?:please|for me|jarvis)$",
)
COMPOUND = re.compile(r"\b(and|then|after|before|if|unless|when|but|also)\b|,")
NUMBER_WORDS = {
    "zero": 0, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": 100, "one hundred": 100, "full": 100, "max": 100, "maximum": 100,
    "half": 50,
}  # fmt: skip
SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp web": "https://web.whatsapp.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
}
SETTINGS_SYNONYMS = {"wi-fi": "wifi", "wireless": "wifi", "update": "windows_update", "updates": "windows_update",
                     "windows update": "windows_update", "do not disturb": "focus", "default apps": "default_apps",
                     "wallpaper": "background", "date": "time", "volume": "sound", "audio": "sound"}  # fmt: skip


@dataclass
class FastMatch:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    intent: str = ""


def normalise(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"[.!?]+$", "", t).strip()
    t = t.replace("%", " percent").replace("’", "'")
    prev = None
    while prev != t:
        prev = t
        t = FILLER.sub("", t).strip(" ,")
    return re.sub(r"\s+", " ", t)


def _level(text: str) -> int | None:
    m = re.search(r"\b(\d{1,3})\b", text)
    if m:
        value = int(m.group(1))
        return value if 0 <= value <= 100 else None
    for word, value in sorted(NUMBER_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{word}\b", text):
            return value
    return None


def _level_intent(t: str, noun: str, tool: str) -> FastMatch | None:
    """volume / brightness: set N, up, down."""
    up = r"(?:up|higher|louder|brighter|increase|raise)"
    down = r"(?:down|lower|quieter|softer|dimmer|decrease|reduce|dim)"
    if re.fullmatch(rf"(?:set |change |put )?(?:the )?{noun} (?:to |at )?.+", t) or re.fullmatch(
        rf"(?:set |change |put )?(?:the )?{noun} .+ percent", t
    ):
        if re.search(rf"\b{up}\b", t) and not re.search(r"\bto\b", t):
            return FastMatch(tool, {"action": "up"}, f"{noun}_up")
        if re.search(rf"\b{down}\b", t) and not re.search(r"\bto\b", t):
            return FastMatch(tool, {"action": "down"}, f"{noun}_down")
        level = _level(t)
        if level is not None:
            return FastMatch(tool, {"action": "set", "level": level}, f"{noun}_set")
    if re.fullmatch(rf"(?:turn |bring |make )?(?:the )?{noun} {up}(?: a bit| a little)?", t) or re.fullmatch(
        rf"{up} (?:the )?{noun}(?: a bit| a little)?", t
    ):
        return FastMatch(tool, {"action": "up"}, f"{noun}_up")
    if re.fullmatch(rf"(?:turn |bring |make )?(?:the )?{noun} {down}(?: a bit| a little)?", t) or re.fullmatch(
        rf"{down} (?:the )?{noun}(?: a bit| a little)?", t
    ):
        return FastMatch(tool, {"action": "down"}, f"{noun}_down")
    if re.fullmatch(
        rf"(?:what(?:'s| is) (?:the )?{noun}(?: level| at)?|(?:current )?{noun} level|how (?:loud|bright) is it)", t
    ):
        return FastMatch(tool, {"action": "get"}, f"{noun}_get")
    return None


class FastPath:
    def __init__(self, app_resolver=None, routine_resolver=None):
        # app_resolver(name) -> bool: True when the name confidently matches an installed app
        self.app_resolver = app_resolver
        # routine_resolver(spoken) -> saved routine name or None
        self.routine_resolver = routine_resolver

    def match(self, text: str) -> FastMatch | None:
        t = normalise(text)
        if not t or len(t) > 60 or COMPOUND.search(t):
            return None
        for matcher in (self._routine, self._audio, self._display, self._media, self._system, self._open, self._close):
            found = matcher(t)
            if found:
                return found
        return None

    # ------------------------------------------------------------------ groups
    def _routine(self, t: str) -> FastMatch | None:
        if self.routine_resolver is None:
            return None
        # recording is a mode switch: never leave it to the model, which may claim it stopped without doing so
        if re.fullmatch(
            r"(?:stop|end|finish|done) recording(?: (?:the |this )?routine)?|that's it,? stop recording", t
        ):
            return FastMatch("stop_recording", {}, "stop_recording")
        rec = re.fullmatch(
            r"(?:start|begin) recording (?:a |the |my )?(?:new )?(?:routine )?(?:called |named )?(.+)", t
        )
        if rec and rec.group(1) not in ("routine", "a routine"):
            return FastMatch("start_recording", {"name": rec.group(1).removesuffix(" routine")}, "start_recording")
        m = re.fullmatch(r"(?:(?:run|start|do|begin|activate|switch to|go to)(?: my| the)? )?(.+?)(?: routine)?", t)
        name = self.routine_resolver(m.group(1)) if m else None
        return FastMatch("run_routine", {"name": name}, "routine") if name else None

    def _audio(self, t: str) -> FastMatch | None:
        if re.fullmatch(r"(?:mute|silence)(?: (?:the )?(?:sound|audio|volume|speakers|computer))?", t):
            return FastMatch("volume", {"action": "mute"}, "mute")
        if re.fullmatch(r"unmute(?: (?:the )?(?:sound|audio|volume|speakers|computer))?", t):
            return FastMatch("volume", {"action": "unmute"}, "unmute")
        if re.fullmatch(r"(?:turn it|make it) (?:up|louder)(?: a bit| a little)?|louder", t):
            return FastMatch("volume", {"action": "up"}, "volume_up")
        if re.fullmatch(r"(?:turn it|make it) (?:down|quieter)(?: a bit| a little)?|quieter", t):
            return FastMatch("volume", {"action": "down"}, "volume_down")
        return _level_intent(t, "volume", "volume")

    def _display(self, t: str) -> FastMatch | None:
        if re.fullmatch(r"dim (?:the )?screen(?: a bit| a little)?", t):
            return FastMatch("brightness", {"action": "down"}, "brightness_down")
        if re.fullmatch(r"(?:brighten|brighter) (?:the )?screen(?: a bit| a little)?", t):
            return FastMatch("brightness", {"action": "up"}, "brightness_up")
        return _level_intent(t, "brightness", "brightness") or _level_intent(t, "screen brightness", "brightness")

    def _media(self, t: str) -> FastMatch | None:
        song = r"(?: (?:the )?(?:music|song|track|video|playback|it))?"
        if re.fullmatch(rf"(?:pause|play|resume|unpause){song}", t):
            return FastMatch("media_control", {"action": "play_pause"}, "play_pause")
        if re.fullmatch(
            r"(?:next|skip)(?: (?:the )?(?:song|track|video|this))?|skip (?:to )?(?:the )?next(?: song| track)?|play (?:the )?next(?: song| track)?",
            t,
        ):
            return FastMatch("media_control", {"action": "next"}, "next")
        if re.fullmatch(
            r"(?:previous|last)(?: song| track| video)?|(?:play |go back to )?(?:the )?previous(?: song| track)?", t
        ):
            return FastMatch("media_control", {"action": "previous"}, "previous")
        return None

    def _system(self, t: str) -> FastMatch | None:
        device = r"(?: (?:the|my) )?(?: ?(?:computer|pc|laptop|screen|machine|workstation))?"
        if re.fullmatch(rf"lock{device}", t):
            return FastMatch("lock_screen", {}, "lock")
        if re.fullmatch(r"(?:take |grab )?(?:a )?screenshot|screen ?shot|capture (?:the )?screen", t):
            return FastMatch("screenshot", {}, "screenshot")
        if re.fullmatch(
            r"what(?:'s| is) the (?:time|date)(?: now)?|what time is it(?: now)?|(?:what(?:'s| is) )?(?:today'?s )?date(?: today)?|what day is (?:it|today)",
            t,
        ):
            return FastMatch("get_time", {}, "time")
        if re.fullmatch(
            r"(?:what(?:'s| is) (?:my |the )?)?battery(?: level| status| percentage)?|how much battery(?: do i have)?(?: left)?|am i (?:plugged in|charging)",
            t,
        ):
            return FastMatch("system_status", {}, "battery")
        if re.fullmatch(r"(?:show (?:me )?(?:the )?desktop|minimi[sz]e (?:all|everything)(?: windows)?)", t):
            return FastMatch("window_action", {"action": "minimize_all"}, "show_desktop")
        if re.fullmatch(r"undo(?: that| it| the last (?:thing|action|change))?", t):
            return FastMatch("undo_last", {}, "undo")
        if re.fullmatch(r"(?:what|which) windows are open(?: right now)?|list (?:the |open )?windows", t):
            return FastMatch("list_windows", {}, "list_windows")
        return None

    def _open(self, t: str) -> FastMatch | None:
        m = re.fullmatch(
            r"(?:open|launch|start|run|bring up|fire up)(?: up)? (the |my )?(.+?)( app| application| program)?", t
        )
        if not m:
            return None
        mine, target, app_word = m.group(1) == "my ", m.group(2).strip(), bool(m.group(3))
        if mine and app_word:
            return None  # "my music app" refers to a remembered preference: the agent has memory, the fast path not
        settings = re.fullmatch(r"(.+?) settings|settings for (.+)", target)
        if settings or target == "settings":
            name = (settings.group(1) or settings.group(2)) if settings else "home"
            page = SETTINGS_SYNONYMS.get(name, name.replace(" ", "_"))
            return FastMatch("open_settings", {"page": page}, "settings") if page in SETTINGS_PAGES else None
        if target in SITES:
            return FastMatch("open_url", {"url": SITES[target]}, "site")
        if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|in|ai|co|app|edu|gov)(?:/\S*)?", target):
            return FastMatch("open_url", {"url": target}, "url")
        folder = target.removesuffix(" folder")
        if folder in ALIASES and folder != "home" and not app_word:
            return FastMatch("open_path", {"path": folder}, "folder")
        if self.app_resolver is not None and self.app_resolver(target):
            return FastMatch("open_app", {"name": target}, "open_app")
        return None

    def _close(self, t: str) -> FastMatch | None:
        m = re.fullmatch(r"(?:close|quit|exit) (?:the |my )?(.+?)(?: app| application| window| program)?", t)
        if not m:
            return None
        target = m.group(1).strip()
        if target in ("it", "this", "that", "everything", "all", "all windows", "window"):
            return None  # needs context or is too broad: let the agent ask
        return FastMatch("close_app", {"name": target}, "close_app")
