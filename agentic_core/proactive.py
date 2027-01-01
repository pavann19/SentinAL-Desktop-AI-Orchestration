"""Speaks up without being asked, but only about things worth interrupting for."""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime

ENABLED = os.getenv("SENTINAL_PROACTIVE", "true").strip().lower() not in ("0", "false", "no")
INTERVAL = 30.0
THINK_INTERVAL = 60.0
_tasks: list[asyncio.Task] = []


class Monitor:
    """Turns a series of readings into alerts. Each is said once until its cause has cleared."""

    def __init__(self):
        self._said: set[str] = set()
        self._busy_since: float | None = None
        self._last_disk_alert = ""

    def _once(self, key: str, active: bool, cleared: bool) -> bool:
        if active and key not in self._said:
            self._said.add(key)
            return True
        if cleared:
            self._said.discard(key)
        return False

    def check(self, reading: dict, now: float, busy_apps=list) -> list[str]:
        alerts = []
        level, plugged = reading.get("battery"), reading.get("plugged")
        if level is not None:
            if self._once("critical", not plugged and level <= 10, bool(plugged)):
                self._said.add("low")
                alerts.append(f"Battery is critical at {level:.0f} percent. Please plug in now.")
            elif self._once("low", not plugged and level <= 20, bool(plugged)):
                alerts.append(f"Battery is down to {level:.0f} percent. You may want to plug in.")
        today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")  # noqa: DTZ006 (the user's day)
        if reading.get("disk_free_gb", 99) < 5 and self._last_disk_alert != today:
            self._last_disk_alert = today
            alerts.append(f"Your system drive has only {reading['disk_free_gb']:.1f} gigabytes left.")
        if reading.get("cpu", 0) >= 95:
            self._busy_since = self._busy_since or now
        else:
            self._busy_since = None
        if self._once("cpu", self._busy_since is not None and now - self._busy_since >= 180, reading.get("cpu", 0) < 70):
            names = " and ".join(busy_apps())
            alerts.append("The processor has been at full load for three minutes" + (f", mostly {names}." if names else "."))
        return alerts


class EventAlerts:
    """One heads-up shortly before each calendar event."""

    def __init__(self):
        self._said: set[tuple] = set()
        self._failed = False

    def check(self, now: datetime) -> list[str]:
        from capabilities.personal import calendar_feed
        if not calendar_feed.configured():
            return []
        try:
            soon = calendar_feed.starting_soon(now)
            self._failed = False
        except calendar_feed.CalendarError as exc:
            if not self._failed:  # being offline is not worth interrupting for; a log line is enough
                print(f"[Proactive] Calendar unavailable: {exc}")
            self._failed = True
            return []
        messages = []
        for event in soon:
            key = (event.title, event.start)
            if key not in self._said:
                self._said.add(key)
                minutes = max(1, round((event.start - now).total_seconds() / 60))
                messages.append(f"{event.title} starts in {minutes} minute{'s' if minutes > 1 else ''}.")
        return messages


def briefing_due(data: dict, now: datetime) -> bool:
    """At the chosen time, or up to an hour later if the PC was off then; once a day."""
    if not data.get("briefing_time") or data.get("last_briefing") == now.strftime("%Y-%m-%d"):
        return False
    hour, minute = map(int, data["briefing_time"].split(":"))
    return 0 <= (now.hour * 60 + now.minute) - (hour * 60 + minute) < 60


async def _loop(deliver) -> None:
    from capabilities.personal import awareness, profile, skills
    monitor, calendar = Monitor(), EventAlerts()
    while True:
        await asyncio.sleep(INTERVAL)
        try:
            data = profile.load()
            messages = monitor.check(await asyncio.to_thread(awareness.snapshot), time.time(), awareness.busiest_apps)
            messages += await asyncio.to_thread(calendar.check, datetime.now().astimezone())
            if briefing_due(data, datetime.now()):  # noqa: DTZ005 (the user's clock)
                messages.append(await asyncio.to_thread(skills.briefing))
            for message in messages:
                await deliver(message, not data.get("quiet"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Proactive] Check failed (continuing): {type(exc).__name__}: {exc}")


def _card(item: dict) -> dict:
    """What to show with something said unasked, and the buttons that answer it."""
    from agentic_core import goals
    if item.get("request"):
        return {"title": "A suggestion", "headline": item["message"], "blocks": [], "text": item["message"],
                "actions": [{"label": "Yes, do it", "say": "yes"}, {"label": "Not now", "say": "not now"}]}
    return {"title": "Your goals", "headline": item["message"], "blocks": goals.card_blocks(), "text": item["message"], "actions": goals.card_actions()}


async def _thinking_loop(deliver) -> None:
    """Long-running goals and suggestions. Kept apart from _loop: a goal's step can take minutes,
    and a battery warning must not wait for it."""
    from agentic_core import dialogue, goals, initiative, presentation, waiting
    from capabilities.personal import profile
    while True:
        await asyncio.sleep(THINK_INTERVAL)
        try:
            answered = await waiting.tick()
            if answered:
                # Remembered as an ordinary turn, so "tell me more" is understood.
                dialogue.record(answered["question"], answered["message"], personal=answered["private"])
                said, card = presentation.build(answered["result"] or answered["message"], answered["question"])
                await deliver(f"About your earlier question: {said}", not profile.load().get("quiet"),
                              card or {"title": answered["question"], "headline": said, "blocks": [], "text": said, "actions": []})
                continue
            items = await goals.tick()
            if not items:
                offer = await initiative.consider()
                items = [offer] if offer else []
            for item in items:
                # Remembered, so "tell me more" or "yes" straight afterwards is understood.
                dialogue.record("(You told the user this without being asked.)", item["message"], personal=item["private"],
                                proposal=item.get("request", ""))
                await deliver(item["message"], not profile.load().get("quiet"), _card(item))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Proactive] Goals check failed (continuing): {type(exc).__name__}: {exc}")


def start(deliver) -> None:
    """deliver(message, speak_aloud, card=None) is awaited for each alert."""
    if ENABLED and not any(not task.done() for task in _tasks):
        _tasks[:] = [asyncio.create_task(_loop(deliver)), asyncio.create_task(_thinking_loop(deliver))]


async def stop() -> None:
    for task in _tasks:
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    _tasks.clear()
