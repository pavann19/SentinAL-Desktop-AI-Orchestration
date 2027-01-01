"""The read-only calendar, against text in the form Google Calendar sends. No network."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from agentic_core import dialogue, proactive
from capabilities.personal import calendar_feed as cal
from capabilities.personal import skills

INDIA = ZoneInfo("Asia/Kolkata")
SECRET = "https://calendar.google.com/calendar/ical/me/private-TOPSECRET/basic.ics"


def feed(*events):
    body = "".join(f"BEGIN:VEVENT\r\n{chr(10).join(lines)}\r\nEND:VEVENT\r\n" for lines in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-WR-TIMEZONE:Asia/Kolkata\r\n{body}END:VCALENDAR\r\n"


def on(text, day, days=1, zone=INDIA):
    start = datetime(*day, tzinfo=zone)
    return cal.parse(text, start, start + timedelta(days=days))


@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setenv("SENTINAL_CALENDAR_URL", SECRET)
    cal._cache.clear()
    yield
    cal._cache.clear()


def local(day_offset, hour, minute=0):
    now = datetime.now()
    return (now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=day_offset)).astimezone(ZoneInfo("UTC"))


def stamp(moment):
    return moment.strftime("%Y%m%dT%H%M%SZ")


def test_plain_timed_and_all_day_events():
    text = feed(["DTSTART:20270105T043000Z", "DTEND:20270105T053000Z", "SUMMARY:Project review\\, final", "LOCATION:Lab 2\\, Block A"],
                ["DTSTART;VALUE=DATE:20270105", "DTEND;VALUE=DATE:20270106", "SUMMARY:Holiday"])
    timed = next(event for event in on(text, (2027, 1, 5)) if not event.all_day)
    assert timed.title == "Project review, final" and timed.place == "Lab 2, Block A"
    assert timed.start.astimezone(INDIA).hour == 10
    assert {event.title for event in on(text, (2027, 1, 5))} == {"Project review, final", "Holiday"}


def test_long_lines_are_joined_and_alarm_text_is_not_the_title():
    text = feed(["DTSTART:20270105T043000Z", "SUMMARY:Meet", " ing with guide", "BEGIN:VALARM", "SUMMARY:Alarm", "END:VALARM"])
    assert [event.title for event in on(text, (2027, 1, 5))] == ["Meeting with guide"]


def test_weekly_class_with_a_cancelled_and_a_moved_week():
    text = feed(
        ["UID:a", "DTSTART;TZID=Asia/Kolkata:20270104T090000", "DTEND;TZID=Asia/Kolkata:20270104T100000",
         "RRULE:FREQ=WEEKLY;UNTIL=20270201T182959Z;BYDAY=MO", "EXDATE;TZID=Asia/Kolkata:20270111T090000", "SUMMARY:Class"],
        ["UID:a", "RECURRENCE-ID;TZID=Asia/Kolkata:20270118T090000", "DTSTART;TZID=Asia/Kolkata:20270119T140000",
         "DTEND;TZID=Asia/Kolkata:20270119T150000", "SUMMARY:Class (moved)"])
    found = [(event.start.astimezone(INDIA).strftime("%d %H"), event.title) for event in on(text, (2027, 1, 1), 60)]
    assert found == [("04 09", "Class"), ("19 14", "Class (moved)"), ("25 09", "Class"), ("01 09", "Class")]


def test_repeat_keeps_its_clock_time_when_the_clocks_change():
    text = feed(["DTSTART;TZID=America/New_York:20270301T090000", "DURATION:PT30M", "RRULE:FREQ=DAILY", "SUMMARY:Standup"])
    zone = ZoneInfo("America/New_York")
    assert {event.start.astimezone(zone).hour for event in on(text, (2027, 3, 10), 10, zone)} == {9}


def test_cancelled_broken_and_running_events():
    text = feed(["DTSTART:20270105T043000Z", "STATUS:CANCELLED", "SUMMARY:Gone"], ["DTSTART:nonsense", "SUMMARY:Broken"],
                ["DTSTART:20270104T200000Z", "DTEND:20270104T230000Z", "SUMMARY:Overnight"])
    assert [event.title for event in on(text, (2027, 1, 5))] == ["Overnight"]


@pytest.mark.parametrize(("text", "when"), [
    ("what's on my calendar", "today"), ("what's on my calendar tomorrow?", "tomorrow"), ("my agenda for this week", "week"),
    ("do I have any meetings tomorrow", "tomorrow"), ("what's my next meeting", "next"), ("when is my next class", "next"),
    ("anything on my calendar this week", "week"), ("do I have anything on my schedule tomorrow", "tomorrow"),
    ("do I have any events on Friday", "friday"), ("am I free tomorrow", "tomorrow"), ("Jarvis, what's my schedule today", "today"),
])
def test_calendar_questions(connected, text, when):
    step = skills.parse(text)
    assert (step["action"], step["target"]) == ("calendar", when)


@pytest.mark.parametrize("text", ["add lunch to my calendar", "what events led to world war one", "delete my calendar"])
def test_other_requests_are_not_calendar_questions(connected, text):
    assert skills.parse(text) is None


def test_without_a_calendar_schedule_still_means_reminders(monkeypatch):
    monkeypatch.delenv("SENTINAL_CALENDAR_URL", raising=False)
    assert skills.parse("what's my schedule") is None
    assert "Secret address" in skills.run("calendar", "today")


def reply(text, status=200):
    return MagicMock(status_code=status, text=text, content=text.encode())


def test_answers(connected):
    text = feed([f"DTSTART:{stamp(local(1, 10))}", f"DTEND:{stamp(local(1, 11))}", "SUMMARY:Viva", "LOCATION:Room 5, Main block"],
                [f"DTSTART:{stamp(local(1, 15, 30))}", "SUMMARY:Call", "LOCATION:https://meet.example/x"])
    with patch.object(cal.httpx, "get", return_value=reply(text)) as get:
        assert cal.answer("tomorrow") == "You have 2 events tomorrow: Viva at Room 5 at 10 AM; Call at 3:30 PM."
        assert cal.answer("next") == "Your next event is Viva at Room 5 at 10 AM tomorrow."
        assert cal.answer("week").startswith("You have 2 events in the next seven days")
        assert cal.answer("today") == "You have nothing on your calendar today."
        assert get.call_count == 1, "the feed is cached between questions"


def test_the_secret_address_never_leaves(connected, capsys, caplog):
    failures = [cal.httpx.ConnectError(f"failed for {SECRET}"), reply("no", 404), reply("<html>sign in</html>")]
    for failure in failures:
        with patch.object(cal.httpx, "get", side_effect=[failure]):
            answer = cal.answer("today")
            assert answer.startswith("ERROR") and "TOPSECRET" not in answer
        with patch.object(cal.httpx, "get", side_effect=[failure]):
            assert proactive.EventAlerts().check(datetime.now().astimezone()) == []
    printed = capsys.readouterr()
    assert "TOPSECRET" not in printed.out + printed.err + caplog.text


def test_address_must_be_https(monkeypatch):
    monkeypatch.setenv("SENTINAL_CALENDAR_URL", "http://example.com/a.ics")
    with patch.object(cal.httpx, "get") as get:
        assert "https" in cal.answer("today")
        get.assert_not_called()


def test_one_heads_up_before_an_event(connected):
    now = datetime.now().astimezone().replace(microsecond=0)
    soon = (now + timedelta(minutes=8)).astimezone(ZoneInfo("UTC"))
    alerts = proactive.EventAlerts()
    with patch.object(cal.httpx, "get", return_value=reply(feed([f"DTSTART:{stamp(soon)}", "SUMMARY:Viva"]))):
        assert alerts.check(now) == ["Viva starts in 8 minutes."]
        assert alerts.check(now + timedelta(seconds=30)) == []


def test_events_are_not_sent_to_a_model_later(connected):
    from capabilities.system.api_wrapper import process_command
    text = feed([f"DTSTART:{stamp(local(1, 10))}", "SUMMARY:Doctor visit"])
    with patch.object(cal.httpx, "get", return_value=reply(text)):
        output = asyncio.run(process_command("what's on my calendar tomorrow"))
    assert "Doctor visit" in output["response"]
    assert "Doctor" not in str(dialogue.recent())
