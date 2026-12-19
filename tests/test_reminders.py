"""Local reminders: time parsing, the store, tools and delivery (Task Scheduler and speech are faked)."""

from __future__ import annotations

from datetime import datetime

import pytest

from jarvis import reminders
from jarvis.reminders import AddReminder, CancelReminder, ListReminders, ReminderStore, deliver, parse_when
from jarvis.tools.base import ToolError

NOW = datetime(2026, 12, 19, 16, 30)  # a Saturday


@pytest.mark.parametrize(
    "said, expected",
    [
        ("in 20 minutes", "2026-12-19 16:50"),
        ("in half an hour", "2026-12-19 17:00"),
        ("in an hour", "2026-12-19 17:30"),
        ("tomorrow at 3pm", "2026-12-20 15:00"),
        ("at 9", "2026-12-20 09:00"),  # 9 o'clock has passed today
        ("15:00", "2026-12-20 15:00"),
        ("friday 9:30 am", "2026-12-25 09:30"),
        ("saturday 18:00", "2026-12-19 18:00"),
        ("next saturday at 10", "2026-12-26 10:00"),
        ("24 dec 6pm", "2026-12-24 18:00"),
        ("dec 24 at 6 pm", "2026-12-24 18:00"),
        ("2026-12-24 10:00", "2026-12-24 10:00"),
        ("tonight", "2026-12-19 20:00"),
        ("tomorrow morning", "2026-12-20 09:00"),
        ("noon tomorrow", "2026-12-20 12:00"),
    ],
)
def test_parse_when(said, expected):
    assert f"{parse_when(said, NOW):%Y-%m-%d %H:%M}" == expected


@pytest.mark.parametrize("said", ["today 3pm", "tomorrow", "", "2026-02-30 10:00", "in 0 minutes"])
def test_parse_when_refuses_unclear_or_past(said):
    with pytest.raises(ToolError):
        parse_when(said, NOW)


class FakeScheduler:
    def __init__(self, fail=False):
        self.scheduled, self.cancelled, self.fail = [], [], fail

    def schedule(self, reminder):
        if self.fail:
            raise ToolError("Task Scheduler refused")
        self.scheduled.append(reminder.id)

    def cancel(self, rid):
        self.cancelled.append(rid)


def tools(tmp_path, scheduler=None):
    store = ReminderStore(tmp_path / "reminders.json")
    sched = scheduler or FakeScheduler()
    clock = lambda: NOW  # noqa: E731
    return store, sched, AddReminder(store, sched, clock), ListReminders(store, clock), CancelReminder(store, sched)


def test_add_list_cancel_and_undo(tmp_path):
    store, sched, add, listing, cancel = tools(tmp_path)
    result = add.run({"text": "call the bank", "when": "tomorrow at 3pm"})
    assert result.output == "I'll remind you to call the bank tomorrow at 3 PM."
    rid = result.data["id"]
    assert sched.scheduled == [rid] and ReminderStore(tmp_path / "reminders.json").items[rid].at == "2026-12-20T15:00"
    assert "call the bank (tomorrow at 3 PM)" in listing.run({}).output
    cancelled = cancel.run({"text": "bank"})
    assert sched.cancelled == [rid] and "No reminders" in listing.run({}).output
    add.undo(result.undo)  # undo of an add after it was cancelled is harmless
    assert cancelled.undo["text"] == "call the bank"


def test_a_failed_schedule_leaves_no_reminder(tmp_path):
    store, _, add, _, _ = tools(tmp_path, FakeScheduler(fail=True))
    with pytest.raises(ToolError):
        add.run({"text": "x", "when": "in 5 minutes"})
    assert store.items == {}


def test_delivery_says_and_shows_once_then_removes_the_task(tmp_path):
    store, sched, add, _, _ = tools(tmp_path)
    rid = add.run({"text": "stretch", "when": "in 5 minutes"}).data["id"]
    said, shown = [], []
    assert deliver(rid, store, said.append, shown.append, sched) == "Reminder: stretch"
    assert said == shown == ["Reminder: stretch"] and sched.cancelled == [rid]
    assert deliver(rid, store, said.append, shown.append, sched) == ""  # a second run says nothing
    assert said == ["Reminder: stretch"]


def test_the_task_command_line_holds_only_the_id(tmp_path, monkeypatch):
    seen = []
    scheduler = reminders.TaskScheduler(run=lambda script, env: seen.append((script, env)))
    store = ReminderStore(tmp_path / "r.json")
    reminder = store.add('evil"; Remove-Item -Recurse C:\\ #', datetime(2030, 1, 2, 15, 4))
    scheduler.schedule(reminder)
    script, env = seen[0]
    assert env["JARVIS_ARGS"].endswith(f"--remind {reminder.id}") and "evil" not in str(env) + script
    assert env["JARVIS_AT"] == "2030-01-02T15:04" and env["JARVIS_TASK"] == f"reminder-{reminder.id}"
    with pytest.raises(ToolError):
        reminders.task_name("x; whoami")


def test_damaged_store_starts_fresh(tmp_path):
    path = tmp_path / "reminders.json"
    path.write_text("{not json", encoding="utf-8")
    assert ReminderStore(path).items == {}
