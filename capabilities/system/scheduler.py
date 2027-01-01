"""
capabilities/system/scheduler.py
Real local task/reminder persistence for SchedulerIntent.

Replaces the fabricated-success stub (see git history / MERGE_LOG.md): the
previous version returned "Got it. I will remind you..." without ever
registering anything anywhere. This version genuinely persists tasks to
SQLite (agentic_core/memory_hook.py's scheduled_tasks table) and can list
and cancel them for real.

This module saves, lists and cancels. Delivery is agentic_core/event_bus.py:
while the backend runs it finds due rows, and main.py speaks them and sends
them to the interface. Nothing is delivered while the backend is stopped;
overdue reminders are delivered at the next start.

Note this is unrelated to agentic_core/scheduler.py, which is the
pipeline's internal task queue.
"""
import logging
import re
import time
import uuid

_logger = logging.getLogger(__name__)

_LIST_TRIGGERS = (
    "what's on", "what is on", "what do i have", "show my", "list my",
    "my schedule", "my tasks", "my reminders", "my to-do", "my todo",
    "what have i got planned", "what's planned",
)

_CANCEL_TRIGGERS = ("cancel", "remove", "delete", "mark done", "mark as done", "complete", "finished with")

# Stripped from the front of a description before storing it, so "remind me
# to call mom" is saved as "call mom" — the trigger words carry no
# information once the item is in the store.
_LEADIN_PATTERN = re.compile(
    r"^(please\s+)?(remind me to|set a reminder to|remember to|add|schedule|plan)\s+",
    re.IGNORECASE,
)


# Lazily-created, module-level shared instance — not one MemoryManager() per
# call. Same leak, same fix as capabilities/developer/data_modeler.py and
# academic_research.py: each instance opens its own sqlite3 connection that
# only closes at process exit, so instantiating fresh per call leaked one
# connection per add/list/cancel. Tests monkeypatch this function directly
# (see tests/test_scheduler.py's isolated_memory fixture), which still works
# fine against a singleton-returning function.
_memory_singleton = None


def _memory():
    global _memory_singleton
    if _memory_singleton is None:
        from agentic_core.memory_hook import MemoryManager
        _memory_singleton = MemoryManager()
    return _memory_singleton


_TIME_HINT_PATTERN = re.compile(
    r"(\b(?:today|tomorrow|tonight)\b(?:\s+at\s+[\d:]+\s*(?:am|pm)?)?"
    r"|\bnext\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)\b"
    r"|\b(?:in|for)\s+\d+\s+(?:minute|hour|day|week)s?\b"
    r"|\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\b"
    r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b)",
    re.IGNORECASE,
)


def _parse_due_at(text: str) -> float | None:
    """Best-effort natural-language time extraction ('tomorrow at 9am', 'in
    2 hours'). Returns None for plain to-do items with no time reference —
    that's a normal, expected outcome, not a parse failure.

    Deliberately does NOT hand the whole free-text prompt to dateparser:
    dateparser.parse() requires the ENTIRE string to be a date expression
    (a sentence like "call mom tomorrow at 9am" returns None, not the
    embedded date), and its dateparser.search.search_dates() alternative
    is too permissive for this — it misreads ordinary words like "me" and
    "to" as date references on real test input. Extracting a bounded
    time-phrase substring first, with a narrow pattern, and parsing only
    that avoids both failure modes.
    """
    if not text:
        return None
    text = _plain_numbers(text)
    match = _TIME_HINT_PATTERN.search(text)
    if not match:
        return None
    phrase = match.group(0)
    # dateparser understands bare "today"/"tomorrow" but not bare "tonight"
    # (returns None for it, unlike the other two) - map it to a concrete
    # time it does understand rather than silently losing the reminder's
    # time and degrading it to an undated task.
    if re.fullmatch(r"tonight", phrase, re.IGNORECASE):
        phrase = "today 8pm"
    # dateparser understands "in N minutes" as a relative duration but not
    # "for N minutes" (same duration, timer-style phrasing - "set a timer
    # FOR 20 minutes") - translate the preposition rather than lose the
    # duration and silently degrade a timer request to an undated task.
    phrase = re.sub(r"^for\b", "in", phrase, flags=re.IGNORECASE)
    try:
        import dateparser
    except ImportError:
        return None
    parsed = dateparser.parse(
        phrase, settings={"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": False}
    )
    return parsed.timestamp() if parsed else None


def _clean_description(target: str, prompt: str) -> str:
    raw = (target or "").strip() or (prompt or "").strip()
    cleaned = _LEADIN_PATTERN.sub("", raw).strip()
    return cleaned or raw


_NUMBER_WORDS = {word: str(value) for value, word in enumerate(
    ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"], 1)}
_NUMBER_WORDS |= {"fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40", "forty-five": "45", "sixty": "60"}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_REPEAT_PATTERN = re.compile(
    r"\b(?:every|each)\s+(day|morning|afternoon|evening|night|weekday|" + "|".join(_WEEKDAYS) + r")\b|\b(daily)\b",
    re.IGNORECASE)
_USUAL_TIME = {"morning": "8am", "afternoon": "2pm", "evening": "6pm", "night": "9pm"}


def _plain_numbers(text: str) -> str:
    """"in half an hour" -> "in 30 minutes", "in ten minutes" -> "in 10 minutes"."""
    text = re.sub(r"\bhalf an hour\b", "30 minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(in|for)\s+an?\s+(minute|hour|day|week)\b", r"\1 1 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+)[ -](minute|hour) (timer|alarm)\b", r"\3 for \1 \2s", text, flags=re.IGNORECASE)
    words = "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))

    def clock(match):
        hour = int(_NUMBER_WORDS.get(match[2].lower(), match[2]))
        part = match[1].lower()
        if part == "quarter to":
            hour = 12 if hour == 1 else hour - 1
        return f"{hour}:{ {'half past': '30', 'quarter past': '15', 'quarter to': '45'}[part]}"

    text = re.sub(rf"\b(half past|quarter past|quarter to)\s+({words}|\d{{1,2}})\b", clock, text, flags=re.IGNORECASE)
    return re.sub(rf"\b(in|for|at)\s+({words})\b(?=\s+(?:minute|hour|day|week)|\s*(?:am|pm)?\b)",
                  lambda match: f"{match[1]} {_NUMBER_WORDS[match[2].lower()]}", text, flags=re.IGNORECASE)


def _repeat(text: str) -> str | None:
    """How a reminder repeats: 'daily', 'weekdays', 'weekly', or None."""
    match = _REPEAT_PATTERN.search(text or "")
    if not match:
        return None
    word = (match[1] or "day").lower()
    return "weekdays" if word == "weekday" else "weekly" if word in _WEEKDAYS else "daily"


def _first_repeat(text: str, now: float) -> float | None:
    from datetime import datetime, timedelta
    text = _plain_numbers(text)
    word = (_REPEAT_PATTERN.search(text)[1] or "day").lower()
    at = re.search(r"\b(?:at\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2})\b|\bat\s+(\d{1,2})\b", text, re.IGNORECASE)
    clock = (at[1] or at[2]) if at else _USUAL_TIME.get(word, "9am")
    parts = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", clock.strip(), re.IGNORECASE)
    hour, minute, half = int(parts[1]), int(parts[2] or 0), (parts[3] or "").lower()
    if half:
        hour = hour % 12 + (12 if half == "pm" else 0)
    elif hour < 12 and word in {"afternoon", "evening", "night"}:
        hour += 12
    if hour > 23 or minute > 59:
        return None
    today = datetime.fromtimestamp(now)  # noqa: DTZ006 (the user's clock)
    due = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
    while (due <= today or (word == "weekday" and due.weekday() > 4)
           or (word in _WEEKDAYS and due.weekday() != _WEEKDAYS.index(word))):
        due += timedelta(days=1)
    return due.timestamp()


def reminder_subject(request: str) -> str:
    """"remind me in an hour to call my mom" -> "to call your mom"."""
    from capabilities.personal.profile import _to_second_person
    subject = re.sub(r"^(?:please\s+)?(?:remind me|(?:set|create|add) (?:a|an) (?:\w+ )?reminder)\s*", "",
                     plain_description(request), flags=re.IGNORECASE)
    return _to_second_person(re.sub(r"\s*\bat\s*$", "", subject).strip())


def _confirmation(request: str, due_at: float, kind: str | None) -> str:
    """Short enough to be spoken, with the time so a misheard one is noticed."""
    from datetime import datetime
    due = datetime.fromtimestamp(due_at)  # noqa: DTZ006 (the user's clock)
    today = datetime.now()  # noqa: DTZ005
    clock = due.strftime("%I:%M %p").lstrip("0")
    days = (due.date() - today.date()).days
    when = clock + ("" if days == 0 else " tomorrow" if days == 1 else f" on {due.strftime('%A, %B')} {due.day}")
    if kind:
        when = clock + {"daily": " every day", "weekdays": " every weekday"}.get(kind, f" every {due.strftime('%A')}")
    if re.search(r"\btimer\b", request, re.IGNORECASE):
        return f"Timer set. It ends at {when}."
    if re.search(r"\balarm\b|\bwake me\b", request, re.IGNORECASE):
        return f"Alarm set for {when}. Keep SentinAL running so you hear it."
    subject = reminder_subject(request)
    subject = subject if re.match(r"(?:to|about|that)\b", subject) else f"about {subject}"
    return f"I'll remind you {subject} at {when}, as long as SentinAL is running."


def next_occurrence(due_at: float, kind: str, now: float) -> float | None:
    """The next time after now for a repeating reminder; keeps the clock time across DST."""
    from datetime import datetime, timedelta
    if kind not in {"daily", "weekdays", "weekly"}:
        return None
    due = datetime.fromtimestamp(due_at)  # noqa: DTZ006 (the user's clock)
    while due.timestamp() <= now or (kind == "weekdays" and due.weekday() > 4):
        due += timedelta(days=7 if kind == "weekly" else 1)
    return due.timestamp()


def plain_description(description: str) -> str:
    """The reminder without its own timing words."""
    text = _REPEAT_PATTERN.sub("", _TIME_HINT_PATTERN.sub("", _plain_numbers(description or "")))
    return re.sub(r"\s{2,}", " ", text).strip(" ,.") or description


def spoken_reminder(description: str) -> str:
    """The reminder without its own timing: "drink water in 1 minute" -> "drink water"."""
    if re.search(r"\btimer\b", description or "", re.IGNORECASE):
        length = re.search(r"(\d+)\s*(minute|hour)", _plain_numbers(description), re.IGNORECASE)
        return f"Your {length[1]} {length[2]} timer is up." if length else "Your timer is up."
    if re.search(r"\bwake me\b|\balarm\b", description or "", re.IGNORECASE):
        return "This is your alarm. Time to get up."
    return f"Reminder: {plain_description(description)}."


def _format_due(due_at: float | None) -> str:
    if due_at is None:
        return ""
    return " (due " + time.strftime("%Y-%m-%d %H:%M", time.localtime(due_at)) + ")"


def _add_task(target: str, prompt: str) -> str:
    description = _clean_description(target, prompt)
    if not description:
        return "ERROR: I couldn't tell what to add — the request had no task description."

    if re.fullmatch(r"(?:please )?remind me (?:about|of|to do) (?:it|that|this|the thing|that thing|the stuff|something)(?: (?:later|again|soon))?[.!]?",
                    plain_description(prompt or description).lower()):
        return "ERROR: What should I remind you about, and when?"
    kind = _repeat(prompt)
    due_at = _first_repeat(prompt, time.time()) if kind else _parse_due_at(prompt)
    if due_at is None and re.search(r"\b(?:timer|alarm|wake me)\b", prompt or "", re.IGNORECASE):
        return "ERROR: I didn't catch the time. Try 'set a timer for 10 minutes' or 'wake me at 7 am'."
    task_id = uuid.uuid4().hex
    try:
        _memory().register_scheduled_task(task_id, description, due_at, time.time(), **({"kind": kind} if kind else {}))
    except Exception as e:
        return f"ERROR: couldn't save '{description}' — {e}"

    if due_at is not None:
        return _confirmation(prompt or description, due_at, kind)
    return f"Saved to your task list: \"{description}\"."


def _list_tasks() -> str:
    try:
        tasks = _memory().get_pending_scheduled_tasks()
    except Exception as e:
        return f"ERROR: couldn't read your task list — {e}"

    if not tasks:
        return "Your task list is empty — nothing pending."

    lines = [f"- {t['description']}{_format_due(t['due_at'])}" for t in tasks]
    return f"You have {len(tasks)} pending item(s):\n" + "\n".join(lines)


def _cancel_keyword(target: str, prompt: str) -> str:
    """Extracted so api_wrapper._derive_expected_state() can compute the exact
    same search keyword _cancel_task() will use, for its postcondition check —
    a second, independently-arrived-at cleaning could disagree with this one."""
    keyword = _clean_description(target, prompt)
    for trigger in _CANCEL_TRIGGERS:
        keyword = re.sub(re.escape(trigger), "", keyword, flags=re.IGNORECASE).strip()
    # Words like "my" and "reminder" left over from "cancel my dentist reminder"
    # carry no matching value and would only narrow the LIKE search unhelpfully.
    keyword = re.sub(r"\b(my|the|reminder|task)\b", "", keyword, flags=re.IGNORECASE).strip()
    return keyword


def _cancel_task(target: str, prompt: str) -> str:
    keyword = _cancel_keyword(target, prompt)

    if not keyword:
        return "ERROR: I couldn't tell which task to cancel — no description was given."

    try:
        matches = _memory().find_pending_tasks_by_keyword(keyword)
    except Exception as e:
        return f"ERROR: couldn't search your task list — {e}"

    if not matches:
        return f"ERROR: I couldn't find a pending task matching '{keyword}' to cancel."

    if len(matches) > 1:
        lines = [f"- {t['description']}{_format_due(t['due_at'])}" for t in matches]
        return (
            f"'{keyword}' matches {len(matches)} pending items — I won't guess which one. "
            "Be more specific:\n" + "\n".join(lines)
        )

    task = matches[0]
    try:
        _memory().complete_scheduled_task(task["task_id"], time.time())
    except Exception as e:
        return f"ERROR: found '{task['description']}' but couldn't mark it done — {e}"
    return f"Cancelled: \"{task['description']}\"."


def request_kind(prompt: str) -> str:
    """'add', 'list' or 'cancel'. "Remind me to complete the report" is an add."""
    text = (prompt or "").lower().strip()
    if re.match(r"(?:please\s+)?(?:remind me|wake me|(?:set|create|add)\s+an?\s)", text):
        return "add"
    if any(trigger in text for trigger in _LIST_TRIGGERS):
        return "list"
    return "cancel" if any(trigger in text for trigger in _CANCEL_TRIGGERS) else "add"


def handle_scheduler(target: str, prompt: str) -> str:
    """Routes to add/list/cancel based on the request's own wording — see
    module docstring for how due reminders are delivered."""
    kind = request_kind(prompt)
    if kind == "list":
        return _list_tasks()
    if kind == "cancel":
        return _cancel_task(target, prompt)

    return _add_task(target, prompt)
