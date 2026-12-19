"""Calendar link: parsing (repeats, time zones, all-day, cancelled), offline copy, meeting notices, secrecy."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from jarvis.calendar_feed import CalendarFeed, MeetingCheck, UpcomingEvents, normalise_url
from jarvis.tools.base import ToolError

NOW = datetime(2026, 12, 21, 9, 50)  # a Monday, local time
LINK = "https://outlook.office365.com/owa/calendar/abc@example.com/s3cr3tT0ken/calendar.ics"
ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:standup
DTSTART:20261214T100000
DTEND:20261214T101500
RRULE:FREQ=WEEKLY;BYDAY=MO,WE
SUMMARY:Team standup
LOCATION:Room 4
END:VEVENT
BEGIN:VEVENT
UID:review
DTSTART:20261221T150000
DTEND:20261221T160000
SUMMARY:Design review
END:VEVENT
BEGIN:VEVENT
UID:holiday
DTSTART;VALUE=DATE:20261222
DTEND;VALUE=DATE:20261223
SUMMARY:Holiday
END:VEVENT
BEGIN:VEVENT
UID:gone
DTSTART:20261221T120000
DTEND:20261221T130000
STATUS:CANCELLED
SUMMARY:Cancelled lunch
END:VEVENT
END:VCALENDAR
"""


def feed(tmp_path, fetch=None, url=LINK):
    return CalendarFeed(url, tmp_path / "calendar.ics", fetch or (lambda u: ICS), clock=lambda: 0)


def test_today_expands_repeats_and_drops_cancelled(tmp_path):
    out = UpcomingEvents(feed(tmp_path), clock=lambda: NOW).run({"day": "today"}).output
    assert out == "Calendar today: 10:00-10:15 Team standup at Room 4; 15:00-16:00 Design review"


def test_tomorrow_shows_all_day_events(tmp_path):
    out = UpcomingEvents(feed(tmp_path), clock=lambda: NOW).run({"day": "tomorrow"}).output
    assert "all day Holiday" in out


def test_offline_uses_the_saved_copy_and_says_so(tmp_path):
    feed(tmp_path).data()  # first run saves a copy

    def offline(url):
        raise ToolError("couldn't reach the calendar (ConnectError)")

    tool = UpcomingEvents(feed(tmp_path, offline), clock=lambda: NOW)
    out = tool.run({"day": "today"}).output
    assert "saved copy" in out and "Team standup" in out


def test_no_link_and_no_copy_is_a_plain_error(tmp_path):
    with pytest.raises(ToolError, match="no calendar is connected"):
        CalendarFeed("", tmp_path / "calendar.ics").data()


def test_meeting_notice_once_per_meeting(tmp_path):
    clock = [NOW + timedelta(minutes=5)]  # 09:55, standup at 10:00
    check = MeetingCheck(feed(tmp_path), lead_min=5, clock=lambda: clock[0])
    assert check() == "Team standup starts in 5 minutes."
    assert check() is None
    clock[0] = NOW
    assert MeetingCheck(feed(tmp_path), 5, clock=lambda: clock[0])() is None  # 10 minutes away: not yet


@pytest.mark.parametrize("status", [None, 404])
def test_the_link_never_appears_in_errors(tmp_path, monkeypatch, status):
    import httpx

    from jarvis import calendar_feed

    def answer(request):
        if status is None:
            raise httpx.ConnectError(f"failed to connect to {request.url}")
        return httpx.Response(status, text=f"no calendar at {request.url}")

    real_client = httpx.Client
    monkeypatch.setattr(calendar_feed.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(answer), **kw))  # fmt: skip
    f = CalendarFeed(LINK, tmp_path / "c.ics", clock=lambda: 0)
    with pytest.raises(ToolError) as caught:
        f._download(f.url)
    assert "s3cr3t" not in str(caught.value) and "abc@example.com" not in str(caught.value)


def test_link_shapes():
    assert normalise_url("webcal://calendar.google.com/x/basic.ics") == "https://calendar.google.com/x/basic.ics"
    for bad in ("file:///C:/x.ics", "javascript:alert(1)", "http://x y"):
        with pytest.raises(ValueError):
            normalise_url(bad)


def test_calendar_links_are_hidden_from_observations():
    from jarvis.security.untrusted import neutralise

    assert "s3cr3t" not in neutralise(f"CALENDAR_URL is {LINK} ok")


def test_settings_keep_the_link_secret(tmp_path):
    from jarvis.settings_file import current, update_env

    env = tmp_path / ".env"
    env.write_text(f"CALENDAR_URL={LINK}\nNOTICES=battery\n", encoding="utf-8")
    assert current(env)["CALENDAR_URL"] == "" and current(env)["NOTICES"] == "battery"
    update_env(env, {"CALENDAR_URL": "", "NOTICES": "battery,meetings"})
    text = env.read_text(encoding="utf-8")
    assert LINK in text and "NOTICES=battery,meetings" in text
    with pytest.raises(ValueError):
        update_env(env, {"CALENDAR_URL": "file:///C:/secret.ics"})
