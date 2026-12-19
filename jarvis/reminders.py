"""Local reminders: kept on the laptop, delivered by Task Scheduler, so they work offline and while Jarvis is closed.

"remind me to call the bank tomorrow at 3pm" -> a reminder in .jarvis/reminders.json and a one-time task
Jarvis\\reminder-<id> that runs `jarvisw --remind <id>` at that minute: Jarvis says it aloud and shows a notification.
A reminder missed while the laptop slept fires when it wakes (StartWhenAvailable). Only the id is on the task's command
line; the reminder text never is, so it cannot inject anything. See docs/adr/0014.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

TASK_FOLDER = "\\Jarvis\\"
MAX_TEXT = 200
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
WORD_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15,
                "twenty": 20, "thirty": 30, "forty five": 45}  # fmt: skip

RELATIVE = re.compile(
    r"^in\s+(?P<n>\d+|a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|forty five|half an?)\s*"
    r"(?P<unit>min(?:ute)?s?|h(?:ou)?rs?|hours?|days?)?$"
)
TIME = re.compile(
    r"(?:\bat\s+)?\b(?P<h>[01]?\d|2[0-3])(?:[:.](?P<m>[0-5]\d))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?(?=\s|$)|\b(?P<word>noon|midnight)\b"
)
ISO_DATE = re.compile(r"\b(?P<y>\d{4})-(?P<mo>\d{1,2})-(?P<d>\d{1,2})\b")
DAY_MONTH = re.compile(
    r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon>[a-z]{3})[a-z]*\b"
    r"|\b(?P<mon2>[a-z]{3})[a-z]*\s+(?P<d2>\d{1,2})(?:st|nd|rd|th)?\b"
)


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """A future local time from how people say it: 'in 20 minutes', 'tomorrow at 3pm', 'friday 9:30', '15:00',
    '2026-12-24 10:00', '24 dec 6pm'. ToolError when it is unclear or in the past."""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    said = " ".join(str(text).lower().replace(",", " ").split())
    if not said:
        raise ToolError("say when, e.g. 'tomorrow at 3pm' or 'in 20 minutes'")
    rel = RELATIVE.match(said)
    if rel:
        n_text = rel["n"]
        unit = (rel["unit"] or "minutes")[0]
        if n_text.startswith("half"):
            minutes = 30 if unit in ("m", "h") else 12 * 60
            return now + timedelta(minutes=minutes)
        n = int(n_text) if n_text.isdigit() else WORD_NUMBERS[n_text]
        step = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}[unit]
        if n <= 0:
            raise ToolError("that time has already passed")
        return now + n * step

    day = _parse_day(said, now)
    clock = None
    for m in TIME.finditer(_without_dates(said)):
        clock = _clock(m)
        if clock is not None:
            break
    if clock is None:
        if "tonight" in said:
            clock = (20, 0)
        elif "morning" in said:
            clock = (9, 0)
        elif "afternoon" in said:
            clock = (15, 0)
        elif "evening" in said:
            clock = (18, 0)
        else:
            raise ToolError("say a time too, e.g. 'tomorrow at 9am'")
    hour, minute = clock
    if day is None:
        when = now.replace(hour=hour, minute=minute)
        if when <= now:
            when += timedelta(days=1)  # "at 9" after 9 means tomorrow
        return when
    when = day.replace(hour=hour, minute=minute)
    if when <= now:
        raise ToolError(f"{when:%A %d %B %H:%M} has already passed")
    return when


def _month_date(m: re.Match) -> bool:
    return (m["mon"] or m["mon2"] or "")[:3] in MONTHS


def _without_dates(said: str) -> str:
    return DAY_MONTH.sub(lambda m: " " if _month_date(m) else m.group(0), ISO_DATE.sub(" ", said))


def _clock(m: re.Match) -> tuple[int, int] | None:
    if m["word"]:
        return (12, 0) if m["word"] == "noon" else (0, 0)
    hour, minute, ap = int(m["h"]), int(m["m"] or 0), (m["ap"] or "").replace(".", "")
    if not ap and m["m"] is None and not m.group(0).strip().startswith("at"):
        return None  # a bare number ("3 things") is not a time; "at 3" is
    if ap == "pm" and hour < 12:
        hour += 12
    elif ap == "am" and hour == 12:
        hour = 0
    elif not ap and 1 <= hour <= 7 and m["m"] is None:
        hour += 12  # "at 3" means 3 pm
    return hour, minute


def _parse_day(said: str, now: datetime) -> datetime | None:
    iso = ISO_DATE.search(said)
    if iso:
        try:
            return now.replace(year=int(iso["y"]), month=int(iso["mo"]), day=int(iso["d"]), hour=0, minute=0)
        except ValueError as exc:
            raise ToolError("that date does not exist") from exc
    dm = next((m for m in DAY_MONTH.finditer(said) if _month_date(m)), None)
    if dm:
        mon = (dm["mon"] or dm["mon2"] or "")[:3]
        if mon in MONTHS:
            day_n = int(dm["d"] or dm["d2"])
            try:
                when = now.replace(month=MONTHS.index(mon) + 1, day=day_n, hour=0, minute=0)
            except ValueError as exc:
                raise ToolError("that date does not exist") from exc
            if when.date() < now.date():
                when = when.replace(year=when.year + 1)
            return when
    midnight = now.replace(hour=0, minute=0)
    if re.search(r"\b(today|tonight)\b", said):
        return midnight
    if re.search(r"\b(tomorrow|tmrw)\b", said):
        return midnight + timedelta(days=1)
    for i, name in enumerate(DAYS):
        if re.search(rf"\b{name}\b|\b{name[:3]}\b", said):
            ahead = (i - now.weekday()) % 7
            if ahead == 0 and "next" in said:
                ahead = 7
            return midnight + timedelta(days=ahead)
    return None


# ------------------------------------------------------------------ store


@dataclass
class Reminder:
    id: str
    text: str
    at: str  # local time, ISO "YYYY-MM-DDTHH:MM"
    done: bool = False

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.at)

    def spoken_time(self, now: datetime | None = None) -> str:
        now = now or datetime.now()
        when = self.when
        clock = when.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
        if when.date() == now.date():
            return f"today at {clock}"
        if when.date() == (now + timedelta(days=1)).date():
            return f"tomorrow at {clock}"
        return f"{when:%A %d %B} at {clock}"


class ReminderStore:
    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        self.items: dict[str, Reminder] = {}
        if path is not None and path.exists():
            try:
                rows = json.loads(path.read_text(encoding="utf-8"))
                self.items = {r["id"]: Reminder(**r) for r in rows}
            except (ValueError, KeyError, TypeError):
                self.items = {}  # a damaged file must not stop Jarvis; reminders start fresh

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(r) for r in self.items.values()], indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, text: str, at: datetime) -> Reminder:
        with self._lock:
            reminder = Reminder(secrets.token_hex(4), text, at.strftime("%Y-%m-%dT%H:%M"))
            self.items[reminder.id] = reminder
            self.save()
            return reminder

    def put(self, reminder: Reminder) -> None:
        with self._lock:
            self.items[reminder.id] = reminder
            self.save()

    def remove(self, rid: str) -> Reminder | None:
        with self._lock:
            reminder = self.items.pop(rid, None)
            self.save()
            return reminder

    def pending(self) -> list[Reminder]:
        return sorted((r for r in self.items.values() if not r.done), key=lambda r: r.at)

    def find(self, text: str) -> list[Reminder]:
        want = text.strip().lower()
        pending = self.pending()
        exact = [r for r in pending if r.id == want or r.text.lower() == want]
        return exact or [r for r in pending if want and want in r.text.lower()]

    def prune(self, keep_days: int = 7) -> None:
        cutoff = datetime.now() - timedelta(days=keep_days)
        with self._lock:
            self.items = {k: r for k, r in self.items.items() if not (r.done and r.when < cutoff)}
            self.save()


def store_path() -> Path:
    from jarvis.config import Settings

    return Settings.from_env().data_dir / "reminders.json"


# ------------------------------------------------------------------ Task Scheduler

REGISTER = (
    "$ErrorActionPreference='Stop';"
    "$at=[datetime]::ParseExact($env:JARVIS_AT,'yyyy-MM-ddTHH:mm',[Globalization.CultureInfo]::InvariantCulture);"
    "$a=New-ScheduledTaskAction -Execute $env:JARVIS_EXE -Argument $env:JARVIS_ARGS;"
    "$t=New-ScheduledTaskTrigger -Once -At $at;"
    "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries;"
    "Register-ScheduledTask -TaskPath '\\Jarvis\\' -TaskName $env:JARVIS_TASK -Action $a -Trigger $t -Settings $s"
    " -Force | Out-Null"
)
UNREGISTER = (
    "Unregister-ScheduledTask -TaskPath '\\Jarvis\\' -TaskName $env:JARVIS_TASK -Confirm:$false"
    " -ErrorAction SilentlyContinue"
)


def task_name(rid: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{8}", rid):
        raise ToolError("bad reminder id")
    return f"reminder-{rid}"


def _powershell(script: str, env: dict[str, str]) -> None:
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=60, env={**os.environ, **env},
    )  # fmt: skip
    if proc.returncode != 0:
        raise ToolError((proc.stderr or proc.stdout).strip().splitlines()[0][:200] if (proc.stderr or proc.stdout)
                        else "Task Scheduler refused the reminder")  # fmt: skip


class TaskScheduler:
    """Values reach PowerShell through environment variables, never by splicing them into the script."""

    def __init__(self, run=None):
        self.run = run or _powershell

    def schedule(self, reminder: Reminder) -> None:
        from jarvis.startup import launcher

        exe, _, rest = launcher().partition('" ')
        exe = exe.strip('"')
        args = (rest + " " if rest else "") + f"--remind {reminder.id}"
        self.run(REGISTER, {"JARVIS_AT": reminder.at, "JARVIS_EXE": exe, "JARVIS_ARGS": args,
                            "JARVIS_TASK": task_name(reminder.id)})  # fmt: skip

    def cancel(self, rid: str) -> None:
        self.run(UNREGISTER, {"JARVIS_TASK": task_name(rid)})


# ------------------------------------------------------------------ delivery

BALLOON = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
    "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
    "$n.Visible=$true;$n.ShowBalloonTip(15000,'Jarvis reminder',$env:JARVIS_TEXT,'Info');Start-Sleep -Seconds 16;"
    "$n.Dispose()"
)


def deliver(rid: str, store: ReminderStore, say=None, show=None, scheduler: TaskScheduler | None = None) -> str:
    """Run by the reminder's task: say it, show it, mark it done, remove the task. Returns what was said."""
    reminder = store.items.get(rid)
    if reminder is None or reminder.done:
        return ""
    message = f"Reminder: {reminder.text}"
    reminder.done = True
    store.put(reminder)
    if show is None:
        def show(text: str) -> None:
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", BALLOON],
                             env={**os.environ, "JARVIS_TEXT": text}, creationflags=0x08000000)  # fmt: skip
    if say is None:
        from jarvis.config import Settings
        from jarvis.voice.tts import SapiTTS

        settings = Settings.from_env()
        tts = SapiTTS(settings.tts_voice, settings.tts_rate)

        def say(text: str) -> None:
            tts.say(text, block=True)
    try:
        show(message)
    finally:
        say(message)
    try:
        (scheduler or TaskScheduler()).cancel(rid)
    except ToolError:
        pass  # a one-time task that already ran is harmless
    store.prune()
    return message


# ------------------------------------------------------------------ tools


class AddReminder(Tool):
    name = "add_reminder"
    description = (
        "Set a reminder on this laptop, e.g. text='call the bank', when='tomorrow at 3pm' (also 'in 20 minutes', "
        "'friday 9:30', '24 dec 6pm'). Pass when as the user said it. Works offline and while Jarvis is closed."
    )
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}, "when": {"type": "string"}},
        "required": ["text", "when"],
    }
    risk = RiskTier.REVERSIBLE

    def __init__(self, store: ReminderStore, scheduler: TaskScheduler | None = None, clock=None):
        self.store = store
        self.scheduler = scheduler or TaskScheduler()
        self.clock = clock or datetime.now

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Remind you to {args.get('text')!r} ({args.get('when')})"

    def run(self, args: dict[str, Any]) -> ToolResult:
        text = " ".join(str(args["text"]).split())[:MAX_TEXT]
        if not text:
            raise ToolError("what should I remind you about?")
        at = parse_when(args["when"], self.clock())
        reminder = self.store.add(text, at)
        try:
            self.scheduler.schedule(reminder)
        except ToolError:
            self.store.remove(reminder.id)
            raise
        return ToolResult(
            True, f"I'll remind you to {text} {reminder.spoken_time(self.clock())}.",
            {"id": reminder.id, "at": reminder.at}, undo={"id": reminder.id},
        )  # fmt: skip

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        reminder = self.store.remove(undo["id"])
        self.scheduler.cancel(undo["id"])
        return ToolResult(True, f"Removed the reminder{f' to {reminder.text}' if reminder else ''}.")


class ListReminders(Tool):
    name = "list_reminders"
    description = "List the reminders still to come."
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, store: ReminderStore, clock=None):
        self.store = store
        self.clock = clock or datetime.now

    def run(self, args: dict[str, Any]) -> ToolResult:
        now = self.clock()
        pending = [r for r in self.store.pending() if r.when >= now - timedelta(minutes=1)]
        if not pending:
            return ToolResult(True, "No reminders set.")
        return ToolResult(True, "; ".join(f"{r.text} ({r.spoken_time(now)})" for r in pending[:20]))


class CancelReminder(Tool):
    name = "cancel_reminder"
    description = "Cancel a reminder by (part of) its text."
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    risk = RiskTier.REVERSIBLE

    def __init__(self, store: ReminderStore, scheduler: TaskScheduler | None = None):
        self.store = store
        self.scheduler = scheduler or TaskScheduler()

    def run(self, args: dict[str, Any]) -> ToolResult:
        found = self.store.find(str(args["text"]))
        if not found:
            raise ToolError(f"no reminder matching {args['text']!r}; call list_reminders")
        if len(found) > 1:
            raise ToolError("several reminders match: " + ", ".join(repr(r.text) for r in found[:5]))
        reminder = found[0]
        self.scheduler.cancel(reminder.id)
        self.store.remove(reminder.id)
        return ToolResult(True, f"Cancelled the reminder to {reminder.text}.", undo=asdict(reminder))

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        reminder = Reminder(**undo)
        if reminder.when <= datetime.now():
            return ToolResult(False, "That reminder's time has passed, so I did not put it back.")
        self.store.put(reminder)
        self.scheduler.schedule(reminder)
        return ToolResult(True, f"Put back the reminder to {reminder.text}.")


def build(store: ReminderStore | None = None, scheduler: TaskScheduler | None = None) -> list[Tool]:
    store = store or ReminderStore(store_path())
    scheduler = scheduler or TaskScheduler()
    return [AddReminder(store, scheduler), ListReminders(store), CancelReminder(store, scheduler)]
