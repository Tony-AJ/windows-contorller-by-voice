"""Read and change settings in .env without losing its comments or order. Used by the settings window.

Only the keys in FIELDS can be changed here, each validated. The API key is write-only: it is never read back
into the window, and an empty entry leaves it unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # choice | bool | float | int | text | secret
    default: str
    choices: tuple[str, ...] = ()
    low: float | None = None
    high: float | None = None


FIELDS = [
    Field("LLM_MODEL", "Language model", "choice", "openai/gpt-oss-120b",
          ("openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b")),
    Field("LOCAL_ONLY", "Privacy: local only (Ollama, no cloud)", "bool", "0"),
    Field("CONFIRM_FROM", "Ask before", "choice", "destructive", ("destructive", "reversible")),
    Field("VISION_MODEL", "Local vision model (off disables)", "text", "gemma4:e2b"),
    Field("STT_MODEL", "Speech-to-text size", "choice", "base", ("tiny", "base", "small")),
    Field("WAKE_THRESHOLD", "Wake word sensitivity (lower = easier)", "float", "0.5", low=0.1, high=0.95),
    Field("HOTKEY", "Push-to-talk hotkey", "text", "ctrl+alt+j"),
    Field("TTS_VOICE", "Voice", "choice", "zira", ("zira", "hazel", "david")),
    Field("TTS_RATE", "Speaking speed (-10 to 10)", "int", "1", low=-10, high=10),
    Field("FOLLOW_UP_S", "Keep listening after a reply (seconds)", "float", "0", low=0, high=30),
    Field("NOTICES", "Spoken notices", "choice", "", ("", "battery", "meetings", "battery,meetings")),
    Field("BATTERY_WARN", "Warn at battery %", "int", "20", low=5, high=95),
    Field("MEETING_WARN", "Warn minutes before a meeting", "int", "5", low=1, high=60),
    Field("GROQ_API_KEY", "Groq API key (leave empty to keep)", "secret", ""),
    Field("CALENDAR_URL", "Calendar iCal link (leave empty to keep)", "secret", ""),
]  # fmt: skip
BY_KEY = {f.key: f for f in FIELDS}
LINE = re.compile(r"^(\s*)([A-Z][A-Z0-9_]*)(\s*=\s*)([^#\n]*?)(\s*#.*)?$")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = LINE.match(line)
            if m:
                values[m[2]] = m[4].strip()
    return values


def current(path: Path) -> dict[str, str]:
    """Values for the window: defaults filled in, the API key blanked."""
    env = read_env(path)
    out = {f.key: env.get(f.key, f.default) for f in FIELDS}
    for field in FIELDS:
        if field.kind == "secret":
            out[field.key] = ""  # write-only: never shown
    wanted = {n.strip() for n in out["NOTICES"].split(",") if n.strip()}
    out["NOTICES"] = ",".join(n for n in ("battery", "meetings") if n in wanted)
    return out


def validate(key: str, value: str) -> str:
    """The value to store, or ValueError with a message for the user."""
    field = BY_KEY.get(key)
    if field is None:
        raise ValueError(f"{key} cannot be changed here")
    value = value.strip()
    if "\n" in value or "\r" in value or "#" in value:
        raise ValueError(f"{field.label}: invalid characters")
    if field.kind == "choice" and value not in field.choices:
        raise ValueError(f"{field.label}: choose one of {', '.join(field.choices)}")
    if field.kind == "bool":
        on = value.lower() in ("1", "true", "yes", "on")
        return "1" if on else "0"
    if field.kind in ("float", "int"):
        try:
            number = float(value) if field.kind == "float" else int(value)
        except ValueError:
            raise ValueError(f"{field.label}: must be a number") from None
        if not field.low <= number <= field.high:
            raise ValueError(f"{field.label}: between {field.low:g} and {field.high:g}")
        return str(number)
    if key == "HOTKEY" and value:
        from jarvis.voice.hotkey import parse

        parse(value)  # raises ValueError with a readable message
    if key == "VISION_MODEL" and not re.fullmatch(r"off|[\w.\-/]+(:[\w.\-]+)?", value):
        raise ValueError("Local vision model: an Ollama model name like gemma4:e2b, or off")
    if key == "CALENDAR_URL":
        from jarvis.calendar_feed import normalise_url

        return normalise_url(value) if value else ""
    if field.kind == "secret" and value and not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", value):
        raise ValueError("that does not look like an API key")
    return value


def update_env(path: Path, changes: dict[str, str]) -> list[str]:
    """Write validated changes in place (comments and order kept), append new keys. Returns the changed keys."""
    clean = {k: validate(k, v) for k, v in changes.items()}
    for field in FIELDS:
        if field.kind == "secret" and clean.get(field.key, "x") == "":
            clean.pop(field.key)  # empty = keep the existing value
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    old = read_env(path)
    changed, seen = [], set()
    for i, line in enumerate(lines):
        m = LINE.match(line)
        if m and m[2] in clean:
            seen.add(m[2])
            if m[4].strip() != clean[m[2]]:
                lines[i] = f"{m[1]}{m[2]}{m[3]}{clean[m[2]]}{m[5] or ''}"
                changed.append(m[2])
    for key, value in clean.items():
        if key not in seen and old.get(key) != value:
            lines.append(f"{key}={value}")
            changed.append(key)
    if changed:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed
