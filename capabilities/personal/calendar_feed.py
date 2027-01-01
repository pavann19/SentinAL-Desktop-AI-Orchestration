"""Read-only calendar, from the private iCal address a calendar service gives its owner.

The address is a secret: anyone holding it can read the calendar. It is read from
SENTINAL_CALENDAR_URL and never logged, returned or included in an error."""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

import httpx
from dateutil.rrule import rrulestr
from dateutil.tz import tzlocal

# httpx logs every full address at INFO level.
logging.getLogger("httpx").setLevel(logging.WARNING)

CACHE_SECONDS = 300
MAX_BYTES = 20_000_000
SETUP = ("Your calendar isn't connected yet. In Google Calendar on the web, open Settings, choose your calendar, "
         "copy the 'Secret address in iCal format', and put it in the .env file as SENTINAL_CALENDAR_URL. "
         "Then restart SentinAL.")
_cache: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


@dataclass(frozen=True)
class Event:
    start: datetime
    end: datetime
    title: str
    all_day: bool = False
    place: str = ""


class CalendarError(Exception):
    """Its message is safe to show: it never contains the address."""


def _addresses() -> list[str]:
    values = [value.strip(" '\"") for value in os.getenv("SENTINAL_CALENDAR_URL", "").split(",")]
    return [re.sub(r"^webcal://", "https://", value) for value in values if value]


def configured() -> bool:
    return bool(_addresses())


def _fetch(address: str) -> str:
    if not address.startswith("https://"):
        raise CalendarError("The calendar address in .env must start with https.")
    with _lock:
        saved = _cache.get(address)
        if saved and time.monotonic() - saved[0] < CACHE_SECONDS:
            return saved[1]
        try:
            reply = httpx.get(address, timeout=15, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise CalendarError(f"I couldn't reach your calendar: {type(exc).__name__}.") from None
        if reply.status_code != 200:
            raise CalendarError(f"Your calendar refused the request with code {reply.status_code}. "
                                "Check the secret address in .env.")
        if len(reply.content) > MAX_BYTES or "BEGIN:VCALENDAR" not in reply.text[:1000]:
            raise CalendarError("That address doesn't contain a calendar. Use the secret address in iCal format.")
        _cache[address] = (time.monotonic(), reply.text)
        return reply.text


# ── iCalendar format (RFC 5545), the parts that decide when something happens ──

def _zone(name: str, default: tzinfo) -> tzinfo:
    try:
        return ZoneInfo(name.strip('"')) if name else default
    except Exception:
        return default


def _moment(value: str, parameters: dict[str, str], default: tzinfo) -> tuple[datetime, bool]:
    """(start in its own time zone, whether it is a whole day)."""
    if parameters.get("VALUE") == "DATE" or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=tzlocal()), True
    zone = ZoneInfo("UTC") if value.endswith("Z") else _zone(parameters.get("TZID", ""), default)
    return datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=zone), False


def _length(value: str) -> timedelta:
    match = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups()) if match else (0,) * 5
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def _plain(text: str) -> str:
    text = re.sub(r"\\([\\,;nN])", lambda match: " " if match[1] in "nN" else match[1], text)
    return re.sub(r"\s+", " ", text).strip()[:120]


def _blocks(text: str):
    """The properties of each event as {name: [(parameters, value), ...]}."""
    current, nested = None, 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == "BEGIN:VEVENT":
            current, nested = {}, 0
        elif line == "END:VEVENT":
            if current is not None:
                yield current
            current = None
        elif current is not None and line.startswith("BEGIN:"):
            nested += 1  # an alarm inside the event has its own properties
        elif current is not None and line.startswith("END:"):
            nested -= 1
        elif current is not None and not nested:
            match = re.match(r'([A-Z-]+)((?:;[A-Z0-9-]+=(?:"[^"]*"|[^;:"]*))*):(.*)', line, re.IGNORECASE)
            if match:
                parameters = dict(part.split("=", 1) for part in re.findall(r';([^;="]+=(?:"[^"]*"|[^;:"]*))', match[2]))
                current.setdefault(match[1].upper(), []).append((parameters, match[3]))


def _occurrences(first: datetime, rule: str, start: datetime, end: datetime) -> list[datetime]:
    """Repeats are counted in the event's own clock time, so 9 o'clock stays 9 across DST."""
    zone = first.tzinfo

    def until(match):
        value = match[1]
        if value.endswith("Z"):
            moment = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=ZoneInfo("UTC")).astimezone(zone)
            value = moment.strftime("%Y%m%dT%H%M%S")
        elif len(value) == 8:
            value += "T235959"
        return "UNTIL=" + value

    rule = re.sub(r"UNTIL=([0-9TZ]+)", until, rule)
    repeats = rrulestr(rule, dtstart=first.replace(tzinfo=None))
    found = repeats.between(start.astimezone(zone).replace(tzinfo=None), end.astimezone(zone).replace(tzinfo=None), inc=True)
    return [moment.replace(tzinfo=zone) for moment in found]


def parse(text: str, start: datetime, end: datetime) -> list[Event]:
    """Events overlapping the period from start to end, in order."""
    named = re.search(r"^X-WR-TIMEZONE:(.+?)\r?$", text, re.MULTILINE)
    default = _zone(named[1].strip() if named else "", tzlocal())
    blocks = list(_blocks(text))
    # A changed occurrence of a repeating event is its own block and replaces the original.
    moved: dict[str, set[float]] = {}
    for block in blocks:
        for parameters, value in block.get("RECURRENCE-ID", []):
            moved.setdefault(block.get("UID", [({}, "")])[0][1], set()).add(_moment(value, parameters, default)[0].timestamp())
    events = []
    for block in blocks:
        try:
            if block.get("STATUS", [({}, "")])[0][1] == "CANCELLED" or "DTSTART" not in block:
                continue
            first, all_day = _moment(block["DTSTART"][0][1], block["DTSTART"][0][0], default)
            if "DTEND" in block:
                length = _moment(block["DTEND"][0][1], block["DTEND"][0][0], default)[0] - first
            elif "DURATION" in block:
                length = _length(block["DURATION"][0][1])
            else:
                length = timedelta(days=1) if all_day else timedelta(0)
            starts = [first]
            if "RRULE" in block:
                skipped = set() if "RECURRENCE-ID" in block else set(moved.get(block.get("UID", [({}, "")])[0][1], ()))
                for parameters, values in block.get("EXDATE", []):
                    skipped |= {_moment(value, parameters, default)[0].timestamp() for value in values.split(",")}
                starts = [moment for moment in _occurrences(first, block["RRULE"][0][1], start - length, end)
                          if moment.timestamp() not in skipped]
            title = _plain(block.get("SUMMARY", [({}, "")])[0][1]) or "Untitled event"
            place = _plain(block.get("LOCATION", [({}, "")])[0][1])
            for moment in starts:
                if moment < end and (moment + length > start or (not length and moment >= start)):
                    events.append(Event(moment.astimezone(), (moment + length).astimezone(), title, all_day, place))
        except (ValueError, KeyError, IndexError, OverflowError) as exc:
            print(f"[Calendar] One event could not be read: {type(exc).__name__}")
    return sorted(events, key=lambda event: (event.start, not event.all_day, event.title))


def events(start: datetime, end: datetime) -> list[Event]:
    found = [event for address in _addresses() for event in parse(_fetch(address), start, end)]
    return sorted(set(found), key=lambda event: (event.start, not event.all_day, event.title))


# ── Answers ──────────────────────────────────────────────────────────────────

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _clock(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _describe(event: Event, day: date) -> str:
    place = "" if not event.place or event.place.startswith("http") else f" at {event.place.split(',')[0]}"
    if event.all_day:
        return f"{event.title}, all day"
    if event.start.date() < day:
        return f"{event.title}{place}, until {_clock(event.end)}"
    return f"{event.title}{place} at {_clock(event.start)}"


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    # Attach the zone to each midnight separately: a day is not always 24 hours.
    midnight = datetime.min.time()
    return (datetime.combine(day, midnight).astimezone(),
            datetime.combine(day + timedelta(days=1), midnight).astimezone())


def day_text(day: date, now: datetime | None = None) -> str:
    """The day's events in a sentence; for today, only what is still ahead or under way."""
    now = now or datetime.now().astimezone()
    start, end = _day_bounds(day)
    offset = (day - now.date()).days
    name = {0: "today", 1: "tomorrow"}.get(offset, f"on {day.strftime('%A')}")
    found = events(max(start, now) if offset == 0 else start, end)
    if not found:
        return f"You have nothing {'else ' if offset == 0 and events(start, end) else ''}on your calendar {name}."
    items = [_describe(event, day) for event in found]
    more = f", and {len(items) - 6} more" if len(items) > 6 else ""
    return f"You have {len(items)} event{'s' if len(items) > 1 else ''} {name}: " + "; ".join(items[:6]) + more + "."


def answer(when: str = "today", now: datetime | None = None) -> str:
    """when: today, tomorrow, week, next, or a weekday."""
    if not configured():
        return "ERROR: " + SETUP
    now = now or datetime.now().astimezone()
    when = when.lower().strip() or "today"
    try:
        if when == "next":
            upcoming = [event for event in events(now, now + timedelta(days=60)) if not event.all_day and event.start > now]
            if not upcoming:
                return "You have no upcoming events in the next two months."
            event = upcoming[0]
            days = (event.start.date() - now.date()).days
            day = "today" if days == 0 else "tomorrow" if days == 1 else f"on {event.start.strftime('%A, %B')} {event.start.day}"
            return f"Your next event is {_describe(event, event.start.date())} {day}."
        if when == "week":
            found = events(now, _day_bounds(now.date() + timedelta(days=6))[1])
            if not found:
                return "Your calendar is clear for the next seven days."
            items = [f"{event.start.strftime('%A')} {event.start.day} {event.start.strftime('%B')}, {_describe(event, event.start.date())}" for event in found]
            return (f"You have {len(items)} event{'s' if len(items) > 1 else ''} in the next seven days: "
                    + "; ".join(items[:8]) + (f", and {len(items) - 8} more" if len(items) > 8 else "") + ".")
        ahead = {"today": 0, "tomorrow": 1}.get(when)
        if ahead is None:
            if when not in _DAYS:
                return "ERROR: Ask me about today, tomorrow, this week, a weekday, or your next event."
            ahead = (_DAYS.index(when) - now.weekday()) % 7
        return day_text(now.date() + timedelta(days=ahead), now)
    except CalendarError as exc:
        return f"ERROR: {exc}"


def starting_soon(now: datetime, minutes: int = 10) -> list[Event]:
    return [event for event in events(now, now + timedelta(minutes=minutes)) if not event.all_day and event.start > now]
