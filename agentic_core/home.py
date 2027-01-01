"""Today at a glance for the home screen. Read from this PC only: no AI request, and nothing is sent anywhere."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

MAX_ITEMS = 5


def _clock(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def _event(now: datetime) -> dict | None:
    from capabilities.personal import calendar_feed
    if not calendar_feed.configured():
        return None
    local = now.astimezone()
    found = [event for event in calendar_feed.events(local, local + timedelta(hours=36)) if event.start > local]
    if not found:
        return None
    event = min(found, key=lambda item: item.start)
    day = "" if event.start.astimezone().date() == local.date() else "Tomorrow, "
    if event.start.astimezone().date() > local.date() + timedelta(days=1):
        return None
    return {"kind": "Next event", "text": event.title, "when": day + _clock(event.start.astimezone()), "say": "What's on my calendar today" if not day else "What's on my calendar tomorrow"}


def _reminder(now: datetime) -> dict | None:
    from capabilities.system.scheduler import _memory, reminder_subject
    due = [task for task in _memory().get_pending_scheduled_tasks() if task["due_at"] and now.timestamp() < task["due_at"] < now.timestamp() + 86400]
    if not due:
        return None
    first = min(due, key=lambda task: task["due_at"])
    return {"kind": "Reminder", "text": reminder_subject(first["description"]) + (f" (+{len(due) - 1} more)" if len(due) > 1 else ""),
            "when": _clock(datetime.fromtimestamp(first["due_at"])), "say": "Show my reminders"}  # noqa: DTZ006 (the user's clock)


def _goal(_now: datetime) -> dict | None:
    from agentic_core import goals
    mine = [(step["due"], step) for goal in goals.active() for step in goal["steps"] if step["who"] == "user" and step["status"] != "done"]
    if not mine:
        return None
    _, step = min(mine, key=lambda item: item[0])
    return {"kind": "Your next step", "text": step["what"], "when": ("Late: " if goals._late(step) else "") + goals._when(step["due"]), "say": "My goals"}


def _waiting(_now: datetime) -> dict | None:
    from agentic_core import waiting
    count = len(waiting.load())
    return {"kind": "Waiting", "text": f"{count} question{'s' if count != 1 else ''} for when my AI requests return", "when": "", "say": "Which questions are waiting"} if count else None


def _pc(_now: datetime) -> dict | None:
    from capabilities.personal import awareness
    system = awareness.snapshot()
    if system["battery"] is not None and system["battery"] <= 20 and not system["plugged"]:
        return {"kind": "Battery", "text": f"{system['battery']:.0f} percent left, not charging", "when": "", "say": "Battery"}
    if system["disk_used"] > 92:
        return {"kind": "Storage", "text": f"The system drive has {system['disk_free_gb']:.0f} GB left", "when": "", "say": "What is using my storage"}
    return None


def summary(now: datetime | None = None) -> dict:
    """One part failing, such as a calendar that cannot be reached, never hides the others."""
    from capabilities.personal import profile
    now, items = now or datetime.now(), []  # noqa: DTZ005 (the user's clock)
    for part in (_event, _reminder, _goal, _waiting, _pc):
        try:
            item = part(now)
        except Exception as exc:
            print(f"[Home] {part.__name__} skipped: {type(exc).__name__}")
            item = None
        if item:
            items.append(item)
    data = profile.load()
    return {"name": data.get("name") or "", "items": items[:MAX_ITEMS], "voice": data.get("voice") != "off",
            "settings": {"name": data.get("name") or "", "city": data.get("city") or "", "briefing_time": data.get("briefing_time") or "",
                         "voice": data.get("voice") != "off", "suggestions": data.get("suggestions") != "off"}}


def change(values: dict) -> list[str]:
    """Save what the settings panel sent. Returns what could not be saved, in words for the user."""
    from capabilities.personal import profile, skills
    problems = []
    for key in ("voice", "suggestions"):
        if isinstance(values.get(key), bool):
            profile.update(**{key: None if values[key] else "off"})
    name, city, time = (values.get(key) for key in ("name", "city", "briefing_time"))
    if isinstance(name, str):
        profile.update(name=" ".join(name.split())[:40] or None)
    if isinstance(time, str):
        if not time:
            profile.update(briefing_time=None)
        elif re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time):
            profile.update(briefing_time=time)
        else:
            problems.append("That briefing time isn't valid.")
    if isinstance(city, str) and city.strip().lower() != (profile.load().get("city") or "").lower():
        if not city.strip():
            profile.update(city=None, country_code=None)
        else:
            try:
                reply = skills._set_city(" ".join(city.split())[:80])
            except Exception:
                reply = "ERROR: I couldn't look up that city just now."
            if reply.startswith("ERROR"):
                problems.append(reply.removeprefix("ERROR:").strip())
    return problems
