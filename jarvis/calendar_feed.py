"""Meetings from a calendar's private iCal link (new Outlook: Settings > Calendar > Shared calendars > Publish).

- CALENDAR_URL in .env. The link is a secret (anyone holding it can read the calendar): it is never printed or logged,
  and errors never contain it.
- The last good copy is kept in .jarvis/calendar.ics, so "what's on today" and meeting notices still work offline.
- Repeating meetings are expanded (recurring-ical-events). Times are shown in the laptop's local time.
- Event titles come from outside (anyone can send an invitation), so they reach the model as untrusted observations.
See docs/adr/0014.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from jarvis.tools.base import Tool, ToolError, ToolResult

REFRESH_S = 600  # fetch the link at most every 10 minutes
MAX_BYTES = 5_000_000
URL_SHAPE = re.compile(r"^(https|webcal)://[^\s\"'<>]+$", re.IGNORECASE)


def normalise_url(url: str) -> str:
    url = url.strip()
    if not URL_SHAPE.match(url):
        raise ValueError("the calendar link starts with https:// or webcal://")
    return "https://" + url.split("://", 1)[1] if url.lower().startswith("webcal://") else url


@dataclass
class Event:
    title: str
    start: datetime  # local, naive
    end: datetime
    all_day: bool = False
    location: str = ""
    uid: str = ""

    def key(self) -> str:
        return f"{self.uid}|{self.start:%Y-%m-%dT%H:%M}"


def _local(value: Any) -> tuple[datetime, bool]:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone().replace(tzinfo=None)
        return value, False
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day), True
    raise ValueError("not a date")


def parse_events(ics: bytes, start: datetime, end: datetime) -> list[Event]:
    import icalendar
    import recurring_ical_events

    calendar = icalendar.Calendar.from_ical(ics)
    found = []
    for item in recurring_ical_events.of(calendar).between(start.astimezone(), end.astimezone()):
        try:
            begin, all_day = _local(item.get("DTSTART").dt)
            finish_raw = item.get("DTEND")
            finish = _local(finish_raw.dt)[0] if finish_raw is not None else begin + timedelta(hours=1)
        except (AttributeError, ValueError):
            continue
        if str(item.get("STATUS", "")).upper() == "CANCELLED":
            continue
        title = " ".join(str(item.get("SUMMARY", "(no title)")).split())[:120]
        found.append(Event(title, begin, finish, all_day, " ".join(str(item.get("LOCATION", "")).split())[:80],
                           str(item.get("UID", ""))))  # fmt: skip
    return sorted(found, key=lambda e: (e.start, e.title))


class CalendarFeed:
    def __init__(self, url: str, cache: Path | None, fetch=None, clock=time.monotonic):
        self.url = normalise_url(url) if url else ""
        self.cache = cache
        self.fetch = fetch or self._download
        self.clock = clock
        self._fetched_at: float | None = None
        self._lock = threading.Lock()
        self.offline = False

    def _download(self, url: str) -> bytes:
        try:
            with httpx.Client(timeout=20, follow_redirects=True) as client:
                response = client.get(url)
        except httpx.HTTPError as exc:
            raise ToolError(f"couldn't reach the calendar ({type(exc).__name__})") from None  # no URL in the message
        if response.status_code != 200:
            raise ToolError(f"the calendar link answered {response.status_code}; it may have been unpublished")
        if len(response.content) > MAX_BYTES or b"BEGIN:VCALENDAR" not in response.content[:2000]:
            raise ToolError("the calendar link did not return a calendar")
        return response.content

    def data(self) -> bytes:
        """The calendar, refreshed at most every REFRESH_S; the cached copy when offline."""
        with self._lock:
            due = self._fetched_at is None or self.clock() - self._fetched_at >= REFRESH_S
            if self.url and due:
                try:
                    content = self.fetch(self.url)
                    self._save(content)
                    self.offline = False
                except ToolError:
                    self.offline = True
                self._fetched_at = self.clock()  # a failure also waits, so an offline laptop is not hammered
            if self.cache is not None and self.cache.exists():
                return self.cache.read_bytes()
        if not self.url:
            raise ToolError("no calendar is connected; add CALENDAR_URL in the settings")
        raise ToolError("the calendar could not be read and there is no saved copy yet")

    def _save(self, content: bytes) -> None:
        if self.cache is None:
            return
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache.with_suffix(".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, self.cache)

    def events(self, start: datetime, end: datetime) -> list[Event]:
        return parse_events(self.data(), start, end)


def describe(events: list[Event], now: datetime) -> str:
    rows = []
    for e in events:
        when = "all day" if e.all_day else f"{e.start:%H:%M}-{e.end:%H:%M}"
        day = "" if e.start.date() == now.date() else f"{e.start:%a %d %b} "
        where = f" at {e.location}" if e.location else ""
        rows.append(f"{day}{when} {e.title}{where}")
    return "; ".join(rows)


class UpcomingEvents(Tool):
    name = "calendar_events"
    description = (
        "Meetings and events from the user's calendar (published Outlook/Google calendar link), e.g. "
        "day='today', 'tomorrow', or hours=3 for the next few hours. Works offline from the last saved copy."
    )
    parameters = {
        "type": "object",
        "properties": {
            "day": {"type": "string", "enum": ["today", "tomorrow", "week"]},
            "hours": {"type": "integer", "minimum": 1, "maximum": 168},
        },
        "required": [],
    }

    def __init__(self, feed: CalendarFeed, clock=None):
        self.feed = feed
        self.clock = clock or datetime.now

    def run(self, args: dict[str, Any]) -> ToolResult:
        now = self.clock().replace(second=0, microsecond=0)
        midnight = now.replace(hour=0, minute=0)
        day, hours = args.get("day"), args.get("hours")
        if hours:
            start, end, label = now, now + timedelta(hours=int(hours)), f"in the next {hours} hours"
        elif day == "tomorrow":
            start, end, label = midnight + timedelta(days=1), midnight + timedelta(days=2), "tomorrow"
        elif day == "week":
            start, end, label = now, midnight + timedelta(days=7), "this week"
        else:
            start, end, label = midnight, midnight + timedelta(days=1), "today"
        events = self.feed.events(start, end)
        stale = " (from the saved copy; the calendar could not be refreshed)" if self.feed.offline else ""
        if not events:
            return ToolResult(True, f"Nothing on the calendar {label}{stale}.")
        return ToolResult(True, f"Calendar {label}{stale}: {describe(events, now)}", {"count": len(events)})


class MeetingCheck:
    """For notices: one spoken heads-up `lead_min` minutes before each timed meeting."""

    def __init__(self, feed: CalendarFeed, lead_min: int = 5, clock=None):
        self.feed = feed
        self.lead = timedelta(minutes=lead_min)
        self.clock = clock or datetime.now
        self.warned: set[str] = set()

    def __call__(self) -> str | None:
        now = self.clock()
        try:
            events = self.feed.events(now, now + self.lead + timedelta(minutes=1))
        except ToolError:
            return None
        due = [e for e in events if not e.all_day and e.start > now and e.key() not in self.warned
               and e.start - now <= self.lead + timedelta(seconds=30)]  # fmt: skip
        if not due:
            return None
        for e in due:
            self.warned.add(e.key())
        first = due[0]
        minutes = max(1, round((first.start - now).total_seconds() / 60))
        more = f" and {len(due) - 1} more" if len(due) > 1 else ""
        return f"{first.title} starts in {minutes} minute{'s' if minutes != 1 else ''}{more}."


def build(settings: Any = None) -> list[Tool]:
    if settings is None:
        from jarvis.config import Settings

        settings = Settings.from_env()
    try:
        import icalendar  # noqa: F401
        import recurring_ical_events  # noqa: F401
    except ImportError:
        return []  # the calendar extra is not installed
    url = getattr(settings, "calendar_url", "")
    cache = settings.data_dir / "calendar.ics"
    if not url and not cache.exists():
        return []
    try:
        return [UpcomingEvents(CalendarFeed(url, cache))]
    except ValueError:
        return []
