"""Personal skills, conversation follow-ups, routines and alerts. No network, model or OS changes."""
import asyncio
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from agentic_core import dialogue, executor, proactive
from agentic_core.processor import deterministic_fast_path, extract_intent
from capabilities.personal import awareness, files, profile, skills, world
from capabilities.system import scheduler
from config.capability_contracts import CONTRACTS
from config.capability_tiers import ACTION_TIER_OVERRIDES, tier_for


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "PATH", str(tmp_path / "profile.json"))
    monkeypatch.setattr(files, "last_found", None)
    monkeypatch.setattr(awareness, "user_windows", lambda: [(1, "Inbox - Google Chrome", "chrome.exe")])
    dialogue.clear()
    yield
    dialogue.clear()


def model(text):
    fake = MagicMock()
    fake.invoke.return_value = MagicMock(content=text)
    return patch("agentic_core.processor._get_routing_llm", return_value=fake)


@pytest.mark.parametrize(("text", "action", "target"), [
    ("Jarvis, how's my PC doing?", "status", ""), ("run a diagnostic", "status", ""),
    ("how much battery is left", "battery", ""), ("what's on my screen?", "screen", "what's on my screen"),
    ("explain this error", "screen", "explain this error"),
    ("summarise my clipboard please", "clipboard", "summarise my clipboard"),
    ("what's the weather", "weather", ""), ("will it rain tomorrow", "weather", "|1"),
    ("what's the weather like in New Delhi tomorrow?", "weather", "New Delhi|1"),
    ("weather in Pune", "weather", "Pune"), ("do I need an umbrella today", "weather", ""),
    ("any news", "news", ""), ("news about SpaceX", "news", "SpaceX"),
    ("brief me", "briefing", ""), ("call me Pavan", "set_name", "Pavan"), ("my city is Hyderabad", "set_city", "Hyderabad"),
    ("remember that I like tea and coffee", "remember", "I like tea and coffee"),
    ("switch to chrome", "focus", "chrome"), ("set brightness to 60%", "brightness", "60"),
    ("dim the screen", "brightness", "-"), ("lock my PC", "lock", ""),
    ("find my latest resume", "find_file", "latest resume"), ("open my physics pdf", "open_file", "physics pdf"),
    ("brief me every day at 8 am", "briefing_time", "8 am"), ("don't disturb me", "quiet", "on"),
])
def test_clear_requests_need_no_model(text, action, target):
    step = skills.parse(text)
    assert step and (step["action"], step["target"]) == (action, target)


@pytest.mark.parametrize("text", [
    "open chrome", "what is the capital of France", "delete my resume", "call me tomorrow", "switch to photoshop",
    "find my resume and open notepad", "what is my purpose", "forget it", "what's the temperature of the sun",
    "search for excel tutorials", "tell me a joke", "set volume to 30",
])
def test_other_requests_are_left_alone(text):
    assert skills.parse(text) is None


def test_every_action_has_a_tier_a_contract_and_a_handler():
    tiers = ACTION_TIER_OVERRIDES["PersonalSkillIntent"]
    assert set(skills.CATALOG) <= set(tiers)
    contract = next(item for item in CONTRACTS if item.intent == "PersonalSkillIntent")
    assert set(contract.params["action"]["enum"]) == set(tiers)
    used = {action.rstrip("?") for _, action, _ in skills._RULES} | {
        "weather", "save_routine", "save_document", "calendar", "draft_email", "book_event", "start_goal", "revise_goal",
        "use_app", "app_act", "app_risky", "read_aloud", "save_answer"}
    assert used | set(skills.CATALOG) == set(tiers)
    assert tier_for({"intent": "PersonalSkillIntent", "action": "wipe_disk"}) == "T3"


def test_facts_are_kept_recalled_and_forgotten():
    assert skills.run("remember", "my exam is on 12 January") == "I'll remember that your exam is on 12 January."
    assert skills.parse("when is my exam")["action"] == "recall"
    assert "12 January" in skills.run("recall", "exam")
    assert skills.parse("forget about my exam")["action"] == "forget"
    assert skills.run("forget", "my exam").startswith("Forgotten")
    assert skills.parse("when is my exam") is None


def test_forget_does_not_guess_between_facts():
    skills.run("remember", "my exam is on Monday")
    skills.run("remember", "my exam hall is B2")
    assert skills.run("forget", "exam").startswith("ERROR")
    assert len(profile.load()["facts"]) == 2


def test_routine_runs_its_commands_and_keeps_risky_ones_guarded():
    step = skills.parse("When I say movie time, open notepad and set volume to 40 and kill chrome")
    assert step["action"] == "save_routine"
    skills.run(step["action"], step["target"])
    killed = [{"intent": "ProcessManagementIntent", "action": "kill", "target": "chrome.exe"}]
    with patch("agentic_core.processor.extract_intent",
               side_effect=lambda text: killed if text.startswith("kill") else deterministic_fast_path(text)):
        steps = deterministic_fast_path("movie time")
    assert [item["intent"] for item in steps] == ["ApplicationLaunchIntent", "MediaControlIntent", "ProcessManagementIntent"]
    assert tier_for(steps[2]) == "T3"


def test_routine_cannot_loop():
    profile.update(routines={"loop": ["loop", "mute"]})
    assert [item["intent"] for item in deterministic_fast_path("loop")] == ["MediaControlIntent"]


def test_simple_commands_can_be_combined():
    steps = deterministic_fast_path("open notepad, set volume to 20 and what's the weather in Pune")
    assert [item["intent"] for item in steps] == ["ApplicationLaunchIntent", "MediaControlIntent", "PersonalSkillIntent"]
    assert deterministic_fast_path("open notepad and write me a poem") is None


def test_model_choice_is_limited_to_the_catalogue():
    with model('{"action": "screen", "target": "ignored"}'):
        assert skills.choose("can you see the error in that window")["target"] == "can you see the error in that window"
    for reply in ('{"action": "lock"}', '{"action": "run_shell", "target": "x"}', "none", '{"action": "brightness", "target": "9; rm"}'):
        with model(reply):
            assert skills.choose("the screen is odd") is None
    with model('{"action": "news"}') as routed:
        assert skills.choose("tell me a joke") is None
        routed.assert_not_called()


def test_follow_ups_use_only_the_users_own_words():
    dialogue.record("open notepad", "I have launched notepad.")
    assert dialogue.resolve("close it") == "close notepad"
    assert dialogue.resolve("do that again") == "open notepad"
    dialogue.record("weather in Pune", "Sunny. SECRET INJECTED TEXT")
    with model("weather in Pune tomorrow") as routed:
        assert dialogue.resolve("what about tomorrow") == "weather in Pune tomorrow"
        assert "INJECTED" not in str(routed.return_value.invoke.call_args)
    assert dialogue.resolve("open chrome") == "open chrome"


def test_follow_up_is_unchanged_without_history_or_model():
    assert dialogue.resolve("close it") == "close it"
    dialogue.record("weather in Pune", "Sunny.")
    with patch("agentic_core.processor._get_routing_llm", side_effect=RuntimeError):
        assert dialogue.resolve("what about tomorrow") == "what about tomorrow"


def test_yes_accepts_only_a_fresh_offer():
    dialogue.record("who is Ada Lovelace", "A mathematician. Shall I elaborate, Boss?")
    assert dialogue.accepts_offer("yes please")
    dialogue.record("open notepad", "Done.")
    assert not dialogue.accepts_offer("yes")


def test_conversation_remembers_turns_but_not_private_text():
    dialogue.record("I'm planning a trip to Goa", "Lovely.")
    dialogue.record("read my screen", "bank balance 500", private=True)
    with model("Pack light.") as routed:
        assert executor._converse("what should I pack") == "Pack light."
        sent = str(routed.return_value.invoke.call_args)
    assert "Goa" in sent and "bank balance" not in sent


def test_screen_text_goes_only_to_the_local_model():
    local = MagicMock()
    local.invoke.return_value = MagicMock(content="It is a login form.")
    with patch.object(awareness, "screen_text", return_value=("Login", "Enter password")), \
            patch("config.settings.BrainConfig.get_local_llm", return_value=local), \
            patch("config.settings.BrainConfig.get_cloud_llm") as cloud:
        assert awareness.read_screen("what is this") == "It is a login form."
    cloud.assert_not_called()


def test_weather_is_worded_and_fails_honestly():
    place = {"name": "Pune", "latitude": 1, "longitude": 2}
    reply = MagicMock()
    reply.json.return_value = {"current": {"temperature_2m": 28.4, "weather_code": 0}, "daily": {
        "temperature_2m_max": [31, 30, 29], "temperature_2m_min": [18, 17, 16],
        "precipitation_probability_max": [0, 80, None], "weather_code": [0, 61, 3]}}
    with patch.object(world, "locate", return_value=place), patch.object(world.httpx, "get", return_value=reply):
        assert world.weather("Pune").startswith("It's 28 degrees and clear in Pune")
        assert "umbrella" in world.weather("Pune", 1)
    with patch.object(world, "locate", side_effect=world.httpx.ConnectError("x")):
        assert world.weather("Pune").startswith("ERROR")
    assert world.weather().startswith("ERROR: I don't know your city")


def test_file_search_ranks_and_only_opens_documents(tmp_path):
    (tmp_path / "node_modules").mkdir()
    for name in ("My Resume 2026.pdf", "notes.txt", "resume.exe", "node_modules/resume.pdf"):
        (tmp_path / name).write_text("x")
    with patch.object(files, "_roots", return_value=[str(tmp_path)]), patch("os.startfile", create=True) as start:
        assert "My Resume 2026.pdf" in files.find("latest resume")
        assert files.open_file("it") == "Opening My Resume 2026.pdf."
        start.assert_called_once()
        assert files.open_file("budget").startswith("ERROR")


def test_alerts_are_said_once_until_the_cause_clears():
    monitor = proactive.Monitor()
    low = {"battery": 18, "plugged": False, "disk_free_gb": 50, "cpu": 5}
    assert len(monitor.check(low, 0)) == 1
    assert monitor.check(low, 30) == []
    assert "critical" in monitor.check({**low, "battery": 9}, 60)[0]
    monitor.check({**low, "plugged": True}, 90)
    assert len(monitor.check(low, 120)) == 1


def test_busy_processor_is_reported_only_when_it_lasts():
    monitor = proactive.Monitor()
    busy = {"battery": None, "plugged": None, "disk_free_gb": 50, "cpu": 99}
    assert monitor.check(busy, 1000) == [] and monitor.check(busy, 1100) == []
    assert "game" in monitor.check(busy, 1190, lambda: ["game"])[0]


def test_briefing_time_is_once_a_day_and_catches_up_for_an_hour():
    data = {"briefing_time": "08:00"}
    assert proactive.briefing_due(data, datetime(2027, 1, 1, 8, 20))
    assert not proactive.briefing_due(data, datetime(2027, 1, 1, 7, 59))
    assert not proactive.briefing_due(data, datetime(2027, 1, 1, 9, 30))
    assert not proactive.briefing_due({**data, "last_briefing": "2027-01-01"}, datetime(2027, 1, 1, 8, 20))
    assert skills.run("briefing_time", "7:30 pm").count("19:30") == 1
    assert skills.run("briefing_time", "25").startswith("ERROR")


@pytest.mark.parametrize(("text", "minutes"), [
    ("remind me to stretch in half an hour", 30), ("set a timer for ten minutes", 10), ("set a 5 minute timer", 5),
    ("remind me in an hour to call mom", 60),
])
def test_spoken_durations(text, minutes):
    due = scheduler._parse_due_at(text)
    assert abs(due - datetime.now().timestamp() - minutes * 60) < 5


def test_repeating_reminders():
    now = datetime(2027, 1, 1, 10, 0).timestamp()  # a Friday
    first = datetime.fromtimestamp(scheduler._first_repeat("remind me to take medicine every day at 9 am", now))
    assert (first.day, first.hour) == (2, 9)
    weekday = datetime.fromtimestamp(scheduler._first_repeat("every weekday at 8:30 am", now))
    assert (weekday.day, weekday.hour, weekday.minute) == (4, 8, 30)
    assert datetime.fromtimestamp(scheduler._first_repeat("every sunday evening", now)).weekday() == 6
    again = scheduler.next_occurrence(first.timestamp(), "daily", now + 5 * 86400)
    assert datetime.fromtimestamp(again).hour == 9 and again > now + 5 * 86400
    assert scheduler.next_occurrence(now, "reminder", now) is None


def test_repeating_reminder_is_scheduled_again_when_it_fires():
    from agentic_core import event_bus
    memory = MagicMock()
    memory.get_due_scheduled_tasks.return_value = [
        {"task_id": "a", "description": "water every day at 9am", "due_at": 1_790_000_000.0, "kind": "daily"}]
    event_bus._poll_once(memory)
    assert memory.register_scheduled_task.call_args.kwargs["kind"] == "daily"
    memory.complete_scheduled_task.assert_called_once()


def test_reminder_wording():
    assert scheduler.request_kind("remind me to complete my homework at 5pm") == "add"
    assert scheduler.request_kind("cancel my dentist reminder") == "cancel"
    assert scheduler.spoken_reminder("set a timer for ten minutes") == "Your 10 minute timer is up."
    assert scheduler.spoken_reminder("take medicine every day at 9 am") == "Reminder: take medicine."
    assert scheduler.handle_scheduler("", "set a timer").startswith("ERROR")


def test_dictation_types_into_the_users_window_or_says_it_cannot():
    from capabilities.system import dictation
    with model("hello"), patch.object(dictation, "pyautogui") as keys, \
            patch.object(awareness, "front_window", return_value=(5, "notes - Notepad", "notepad.exe")), \
            patch.object(awareness, "bring_forward", return_value=True) as forward:
        assert "notes - Notepad" in dictation.handle_dictation("", "type hello")
        forward.assert_called_once_with(5)
        keys.write.assert_called_once()
    with model("hello"), patch.object(dictation, "pyautogui") as keys, patch.object(awareness, "front_window", return_value=None):
        assert dictation.handle_dictation("", "type hello").startswith("ERROR")
        keys.write.assert_not_called()


def test_pipeline_runs_a_skill_and_understands_the_follow_up():
    from capabilities.system.api_wrapper import process_command
    with patch.object(world, "weather", side_effect=lambda city, day=0: f"{city}:{day}"):
        first = asyncio.run(process_command("what's the weather in Pune"))
        with model("what's the weather in Pune tomorrow"):
            second = asyncio.run(process_command("and tomorrow?"))
    assert (first["execution"], first["response"]) == ("Success", "Pune:0")
    assert second["response"] == "Pune:1"


def test_good_morning_briefs_once_then_greets():
    assert extract_intent("good morning")[0].get("action") == "briefing"
    profile.update(last_briefing=datetime.now().strftime("%Y-%m-%d"))
    assert extract_intent("good morning")[0]["intent"] == "ConversationalIntent"


@pytest.mark.parametrize(("text", "expected"), [
    ("I'm thinking of learning the guitar", True), ("how long would it take me to get good at the guitar", True),
    ("thank you", True), ("I want to hear some jazz", False), ("I'm done with chrome, close it", False),
    ("I think you should open notepad and type hello", False), ("play some jazz", False),
])
def test_remarks_are_not_commands(text, expected):
    from agentic_core.processor import _is_small_talk
    assert _is_small_talk(text) is expected


def test_headlines_are_titles_without_the_source():
    reply = MagicMock(text="<channel><title>Top stories</title><item><title>Rocket reaches the Moon &amp; back - BBC</title></item></channel>")
    with patch.object(world.httpx, "get", return_value=reply):
        assert world.headlines("space") == "In the news: Rocket reaches the Moon & back."


def test_complete_requests_are_not_rewritten():
    dialogue.record("weather in Pune", "Sunny.")
    with model("something else") as routed:
        assert dialogue.resolve("remember that my exam is on 12 January") == "remember that my exam is on 12 January"
        routed.assert_not_called()


def test_reminder_confirmations_are_short():
    noon = datetime.now().replace(hour=12, minute=0).timestamp()
    assert scheduler._confirmation("remind me to drink water every day at 9 am", noon, "daily") == \
        "I'll remind you to drink water at 12:00 PM every day, as long as SentinAL is running."
    assert scheduler._confirmation("set a timer for ten minutes", noon, None) == "Timer set. It ends at 12:00 PM."
    assert scheduler._confirmation("remind me in 5 minutes to call my mom", noon, None).startswith("I'll remind you to call your mom at")


@pytest.mark.parametrize(("text", "clock"), [
    ("every weekday at half past nine", (9, 30)), ("every day at quarter to one pm", (12, 45)),
    ("every evening at quarter past 7", (19, 15)), ("every day at 6:20 am", (6, 20)),
])
def test_spoken_clock_times(text, clock):
    due = datetime.fromtimestamp(scheduler._first_repeat("remind me to stretch " + text, datetime(2027, 1, 1, 10).timestamp()))
    assert (due.hour, due.minute) == clock


def test_time_elsewhere_comes_from_the_time_zone():
    from zoneinfo import ZoneInfo
    step = skills.parse("what is the time in Tokyo")
    assert (step["action"], step["target"]) == ("clock", "Tokyo")
    with patch.object(world, "locate", return_value={"name": "Tokyo", "timezone": "Asia/Tokyo"}):
        assert datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%I:%M").lstrip("0") in skills.run("clock", "Tokyo")


def test_every_step_of_a_combined_command_is_answered():
    from capabilities.system.api_wrapper import _joined_reply, process_command
    profile.update(routines={"check mode": ["what is 2 plus 2", "tell me the battery level"]})
    with patch.object(awareness, "battery", return_value="The battery is at 80 percent."):
        output = asyncio.run(process_command("check mode"))
    assert output["response"] == "The answer is 4. The battery is at 80 percent."
    assert _joined_reply([{"result": "x" * 500}, {"result": "Saved it."}]) == "Saved it."


def test_agenda_leaves_out_timers():
    now = datetime(2027, 1, 1, 9)
    tasks = [{"description": text, "due_at": now.timestamp() + 3600} for text in
             ("remind me in an hour to call my mom", "set a timer for ten minutes")]
    with patch.object(scheduler, "_memory") as memory:
        memory.return_value.get_pending_scheduled_tasks.return_value = tasks
        assert skills._agenda(now) == "You have 1 reminder today: to call your mom at 10:00 AM."


def test_long_replies_are_spoken_sentence_by_sentence_and_can_be_stopped():
    import threading

    from interfaces.voice import tts_service
    service = tts_service.TTSService.__new__(tts_service.TTSService)
    service.voice, service.lang_code, service.kokoro = "bm_george", "en-gb", MagicMock()
    service.kokoro.create.side_effect = lambda text, **_: ([0.0] * 24, 24000)
    text = "Good morning, it is 9.30 in the morning. The weather in Pune is clear today. You have no reminders left."
    with patch.object(tts_service, "sd") as audio:
        service.speak(text)
        pieces = [call.args[0] for call in service.kokoro.create.call_args_list]
        assert " ".join(pieces) == text and audio.play.call_count == len(pieces) >= 3
        stop = threading.Event()
        audio.play.side_effect = lambda *_: stop.set()
        audio.play.reset_mock()
        service.speak(text, cancel_event=stop)
        assert audio.play.call_count == 1
        audio.stop.assert_called_once()


@pytest.mark.parametrize("text, action", [
    ("tell me the battery level", "battery"), ("check my battery", "battery"), ("show me my battery percentage", "battery"),
    ("tell me what time it is in Tokyo", None), ("tell me what's the time in Tokyo", "clock"),
    ("give me the news", "news"), ("tell me how much battery is left", "battery"),
    ("tell me about batteries", None), ("show me how to lock my computer", None), ("check that my name is Sam", None),
])
def test_everyday_questions_need_no_model(text, action):
    step = skills.parse(text)
    assert (step and step["action"]) == action
