"""The home screen's summary and the voice setting."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentic_core import goals, home, waiting
from capabilities.personal import awareness, calendar_feed, profile, skills

CALM = {"battery": 80, "plugged": True, "disk_used": 50, "disk_free_gb": 100}


@pytest.fixture(autouse=True)
def quiet_pc():
    memory = MagicMock()
    memory.get_pending_scheduled_tasks.return_value = []
    with patch.object(awareness, "snapshot", return_value=CALM), patch.object(calendar_feed, "configured", return_value=False), \
            patch("capabilities.system.scheduler._memory", return_value=memory):
        yield memory


def test_an_empty_day_shows_nothing_but_the_name():
    profile.update(name="Asha")
    shown = home.summary()
    assert (shown["name"], shown["items"], shown["voice"]) == ("Asha", [], True)


def test_the_day_at_a_glance(quiet_pc):
    now = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)  # noqa: DTZ005 (the user's clock)
    event = calendar_feed.Event((now + timedelta(hours=2)).astimezone(), (now + timedelta(hours=3)).astimezone(), "Lab")
    quiet_pc.get_pending_scheduled_tasks.return_value = [{"due_at": (now + timedelta(hours=1)).timestamp(), "description": "remind me to call home at 10 am"}]
    day = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    goals.start(goals.prepare("Exam", "", f"{day} 17:00 | user | Revise paging"))
    with patch.object(calendar_feed, "configured", return_value=True), patch.object(calendar_feed, "events", return_value=[event]):
        items = home.summary(now)["items"]
    assert [item["kind"] for item in items] == ["Next event", "Reminder", "Your next step"]
    assert items[0]["when"] == "11:00 AM" and "call home" in items[1]["text"] and items[2]["when"].endswith("5:00 PM")
    for item in items:
        assert skills.parse(item["say"]) or "reminders" in item["say"], "pressing it must do something"


def test_one_broken_part_does_not_hide_the_rest():
    with patch.object(awareness, "snapshot", return_value={**CALM, "battery": 12, "plugged": False}), patch.object(calendar_feed, "configured", return_value=True), \
            patch.object(calendar_feed, "events", side_effect=OSError("no network")), patch.object(waiting, "load", return_value=[1, 2]):
        assert [item["kind"] for item in home.summary()["items"]] == ["Waiting", "Battery"]


@pytest.mark.parametrize(("text", "target"), [("turn off your voice", "off"), ("just show the answers", "off"), ("voice on", "on"), ("unmute your voice", "on")])
def test_the_voice_can_be_switched_by_words(text, target):
    step = skills.parse(text)
    assert (step["action"], step["target"]) == ("voice", target)
    skills.run("voice", target)
    assert home.summary()["voice"] == (target == "on")


def test_with_the_voice_off_answers_are_shown_but_not_spoken():
    import main
    sent, spoken = [], MagicMock()

    async def send(_, message):
        sent.append(message)
    profile.update(voice="off")
    with patch.object(main, "safe_send_json", AsyncMock(side_effect=send)), patch("interfaces.voice.tts_service.speak", spoken):
        asyncio.run(main.finalize_mission("The answer is 4.", MagicMock(), asyncio.Event(), "2+2"))
        asyncio.run(main._say("Let me work on that.", asyncio.Event()))
    assert not spoken.called and [message["type"] for message in sent] == ["final_response", "speech_end"]


def test_the_settings_panel_saves_and_explains_what_it_could_not():
    with patch.object(skills, "_set_city", return_value="ERROR: I couldn't find that city."):
        problems = home.change({"name": "  Asha  Rao ", "briefing_time": "07:30", "voice": False, "suggestions": False, "city": "Qwxyz"})
    settings = home.summary()["settings"]
    assert problems == ["I couldn't find that city."]
    assert settings == {"name": "Asha Rao", "city": "", "briefing_time": "07:30", "voice": False, "suggestions": False}
    assert home.change({"briefing_time": "99:99"}) and home.summary()["settings"]["briefing_time"] == "07:30"
    assert home.change({"name": "", "briefing_time": "", "voice": True, "suggestions": True}) == []
    assert home.summary()["settings"] == {"name": "", "city": "", "briefing_time": "", "voice": True, "suggestions": True}


def test_the_app_can_ask_for_the_home_screen(monkeypatch):
    from starlette.testclient import TestClient

    import main
    with patch.object(home, "summary", side_effect=lambda: {"name": "", "items": [], "voice": main._voice_on()}), patch("interfaces.voice.tts_service.stop") as stop:
        with TestClient(main.app).websocket_connect("/ws/agent") as socket:
            socket.send_json({"type": "authenticate", "token": main.API_TOKEN})
            assert socket.receive_json()["type"] == "authenticated"
            socket.send_json({"type": "home"})
            assert socket.receive_json() == {"type": "home", "problems": [], "name": "", "items": [], "voice": True}
            socket.send_json({"type": "settings", "values": {"voice": False}})
            assert socket.receive_json()["voice"] is False and stop.called


@pytest.mark.parametrize("text", ["What is using my storage", "Battery", "My goals", "What can you do", "Which questions are waiting"])
def test_the_home_screen_buttons_run(text):
    step = skills.parse(text)
    with patch.object(awareness, "storage", return_value="Downloads uses 40 GB."):
        assert not skills.run(step["action"], step["target"]).startswith("ERROR")


def test_reminders_are_listed_without_the_model():
    from agentic_core.quick_commands import quick_steps
    assert quick_steps("Show my reminders")[0]["action"] == "list"
