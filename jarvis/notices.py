"""Proactive notices (opt-in, NOTICES in .env): Jarvis speaks up without being asked.

`battery`: one warning when the battery drops to BATTERY_WARN % while unplugged, and not again until it has
charged back above the threshold. `meetings`: a heads-up MEETING_WARN minutes before each meeting in the calendar
link (CALENDAR_URL), from the saved copy when offline.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class BatteryCheck:
    def __init__(self, threshold: int = 20, read: Callable[[], Any] | None = None):
        self.threshold = threshold
        self.read = read or _battery
        self.warned = False

    def __call__(self) -> str | None:
        battery = self.read()
        if battery is None:
            return None  # desktop, or the sensor is unavailable
        percent, plugged = round(battery.percent), bool(battery.power_plugged)
        if plugged or percent > self.threshold + 5:
            self.warned = False  # charged again: warn next time it runs low
            return None
        if percent <= self.threshold and not self.warned:
            self.warned = True
            return f"Battery is at {percent} percent. You may want to plug in."
        return None


def _battery():
    import psutil

    return psutil.sensors_battery()


class Notifier:
    """Runs checks every `interval_s` on a daemon thread and passes any message to `say`."""

    def __init__(self, checks: list[Callable[[], str | None]], say: Callable[[str], None], interval_s: float = 60.0):
        self.checks = checks
        self.say = say
        self.interval_s = interval_s
        self._stop = threading.Event()

    def tick(self) -> list[str]:
        said = []
        for check in self.checks:
            try:
                message = check()
            except Exception:  # a broken sensor must not stop the other checks
                message = None
            if message:
                self.say(message)
                said.append(message)
        return said

    def start(self) -> Notifier:
        def loop() -> None:
            while not self._stop.wait(self.interval_s):
                self.tick()

        threading.Thread(target=loop, name="notices", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()


def build(
    names: str, say: Callable[[str], None], battery_warn: int = 20, feed: Any = None, meeting_warn: int = 5
) -> Notifier | None:
    wanted = {n.strip().lower() for n in names.split(",") if n.strip()}
    checks: list[Callable[[], str | None]] = []
    if "battery" in wanted:
        checks.append(BatteryCheck(battery_warn))
    if "meetings" in wanted and feed is not None:
        from jarvis.calendar_feed import MeetingCheck

        checks.append(MeetingCheck(feed, meeting_warn))
    return Notifier(checks, say) if checks else None
