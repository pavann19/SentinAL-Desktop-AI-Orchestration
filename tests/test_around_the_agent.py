"""What surrounds the reasoning model: exact answers without it, kept answers, and questions that wait for it."""
import asyncio
import time
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from agentic_core import agent, answers, dialogue, instant, presentation, proactive, waiting
from capabilities.personal import skills
from capabilities.system.api_wrapper import process_command


def answered(text="Because of scattering.", tools=(), **flags):
    return {"input": "", "steps": [], "validation": "Approved", "execution": "Success", "response": text, "failure_category": "success",
            "capability_tier": "T0", "agent": {"turns": 1, "log": [{"tool": tool, "what": "", "ok": True, "result": ""} for tool in tools],
                                               "personal": False, "private": False, **flags}}


@pytest.mark.parametrize(("question", "expected"), [
    ("I borrow 500000 rupees at 9 percent a year for 5 years. What is my monthly EMI?", "10,379"), ("EMI on 5 lakh at 9% for 60 months", "10,379"),
    ("My assignment is due 45 days from today. What date and weekday is that?", "Sunday, 14 February 2027"), ("what is 3 weeks from today?", "21 January 2027"),
    ("what was the date 31 days ago", "30 November 2026"), ("What is 2 months from today", "28 February 2027"),
    ("How many days until 5 January?", "5 days until Tuesday"), ("weeks until 21 january", "3 weeks until"), ("days until Christmas", "359 days"),
    ("What day is 14 February 2027?", "Sunday"), ("How long will a 3.5 GB download take on a 20 Mbps connection?", "23 minutes"),
    ("convert 5 miles to km", "8.05 kilometres"), ("what is 98.6 F in C", "37 degrees Celsius"), ("how many feet are in a mile", "1 mile is 5,280 feet"),
    ("what is 20% off 1500", "1,200"), ("18% tip on 850", "1,003"), ("split 2400 between 5 people", "480"), ("what percent is 45 of 60", "75 percent"),
])
def test_everyday_sums_are_exact_and_need_no_model(question, expected):
    with patch.object(instant, "_today", return_value=date(2026, 12, 31)):
        assert expected in instant.answer(question)


@pytest.mark.parametrize("question", [
    "what date is 45 working days from today", "EMI on 5 lakh at 1% a month for 5 years", "EMI on 5 lakh at 9% for 5 years with 2 lakh down", "what is 5 in python",
    "how many days until my exam", "what day is 30 February", "5 g to m", "how long will 2 people take to download 3 files", "is 3 days from today a holiday",
    "split the work between 3 people", "what is 10% off", "convert 5 miles to km and open chrome", "how many days until 5 January and what should I pack",
])
def test_anything_unclear_is_left_to_the_agent(question):
    assert instant.answer(question) is None


def test_an_exact_answer_reaches_the_user_without_a_model(monkeypatch):
    monkeypatch.setenv("SENTINAL_AGENT", "true")
    with patch.object(agent, "pursue", side_effect=AssertionError("no model needed")):
        result = asyncio.run(process_command("EMI on 5 lakh at 9% for 5 years"))
    said, card = presentation.build(result, "EMI on 5 lakh at 9% for 5 years")
    assert said == "Your monthly instalment is 10,379." and {"label": "Payments", "text": "60"} in card["blocks"][0]["items"]


# ── Kept answers ─────────────────────────────────────────────────────────────

@pytest.fixture
def thinking(monkeypatch):
    monkeypatch.setenv("SENTINAL_AGENT", "true")
    with patch.object(agent, "wants", return_value=True), patch.object(agent.models, "available", return_value=True), \
            patch.object(agent, "pursue", AsyncMock(return_value=answered())) as pursue:
        yield pursue


def test_the_same_question_is_answered_once(thinking):
    question = "Why is the sky blue?"
    asyncio.run(process_command(question))
    dialogue.clear()
    again = asyncio.run(process_command("why is the sky blue"))
    assert thinking.await_count == 1 and again["response"] == "Because of scattering." and again["agent"]["reused"] == "just now"
    _, card = presentation.build(again, question)
    button = next(action for action in card["actions"] if action["label"] == "Ask afresh")
    assert "From my answer" in card["note"]
    asyncio.run(process_command(button["say"]))
    assert thinking.await_count == 2 and thinking.await_args.args[0] == question


@pytest.mark.parametrize(("question", "output", "depends"), [
    ("What is my plan?", answered(), False), ("Who won the latest match?", answered(), False), ("How hot is it in Pune?", answered(tools=["weather"]), False),
    ("Why does it happen?", answered(), True), ("Write a report on tides", answered(tools=["save_document"]), False), ("Which laptop is best?", answered("For what use?"), False),
    ("What happened today in history?", answered(), False),
])
def test_answers_that_can_change_are_not_reused(question, output, depends):
    answers.record(question, output, depends=depends)
    assert len(answers.load()) == 1 and answers.reuse(question) is None


def test_old_answers_are_not_reused():
    answers.record("Why is the sky blue?", answered())
    with patch.object(time, "time", return_value=time.time() + 25 * 3600):
        assert answers.reuse("Why is the sky blue?") is None


@pytest.mark.parametrize("output", [answered(personal=True), answered(private=True), answered("The password is hunter2"), {**answered(), "execution": "Failed"}])
def test_private_and_failed_answers_are_never_kept(output):
    answers.record("What does my file say?", output)
    assert answers.load() == []


def test_past_answers_can_be_found_and_erased():
    answers.record("How do black holes form?", answered("They form when massive stars collapse.\n---\n- Mass: over 20 suns"))
    answers.record("Best way to learn guitar?", answered("Practise chords daily."))
    step = skills.parse("What did you tell me about black holes?")
    assert step["action"] == "past_answers"
    found = skills.run(step["action"], step["target"])
    assert "massive stars collapse" in found and "over 20 suns" in found and "guitar" not in found
    assert "guitar" in skills.run(**{key: skills.parse("show my past answers")[key] for key in ("action", "target")})
    assert "don't have" in answers.find("tax law")
    assert skills.parse("what did I tell you about black holes") is None, "that asks for the user's own facts"
    erasing = asyncio.run(process_command("erase my past answers"))
    assert erasing["execution"] == "PendingConfirmation" and len(answers.load()) == 2
    assert "2 saved answers" in answers.clear() and answers.load() == []


# ── Questions that wait ──────────────────────────────────────────────────────

@pytest.fixture
def used_up(monkeypatch):
    monkeypatch.setenv("SENTINAL_AGENT", "true")
    with patch.object(proactive, "ENABLED", True), patch.object(agent.models, "wait_minutes", return_value=14) as minutes, \
            patch.object(agent.models, "available", return_value=False) as available:
        yield minutes, available


def test_a_question_waits_for_the_allowance_and_is_answered(used_up):
    question = "Explain how tides work"
    result = asyncio.run(process_command(question))
    assert "in about 14 minutes" in result["response"] and [item["q"] for item in waiting.load()] == [question]
    _, card = presentation.build(result, question)
    assert skills.parse(card["actions"][0]["say"])["action"] == "drop_waiting"
    asyncio.run(process_command(question))
    assert len(waiting.load()) == 1, "asked twice, kept once"
    minutes, available = used_up
    with patch.object(agent, "work_unattended", AsyncMock(return_value=answered("The moon pulls the sea.\n---\n**What I made:** a short explanation."))) as work:
        assert asyncio.run(waiting.tick()) is None and not work.called
        minutes.return_value, available.return_value = None, True
        done = asyncio.run(waiting.tick())
    assert done["message"] == "The moon pulls the sea." and waiting.load() == []
    assert "moon" in answers.find("tides")


def test_a_question_is_kept_when_the_allowance_runs_out_again_but_not_forever(used_up):
    minutes, available = used_up
    waiting.keep("Explain how tides work", 5)
    available.return_value = True
    with patch.object(agent, "work_unattended", AsyncMock(return_value=None)):
        minutes.side_effect = [None, 14]
        assert asyncio.run(waiting.tick()) is None and waiting.load()[0]["tries"] == 0
        minutes.side_effect, minutes.return_value = None, None
        results = [asyncio.run(waiting.tick()) for _ in range(waiting.MAX_TRIES)]
    assert results[:-1] == [None, None] and "couldn't" in results[-1]["message"] and waiting.load() == []


@pytest.mark.parametrize("request_", ["What does this error mean?", "Can you delete my notes", "Book it for Friday", "Open Chrome", "Can you send it to Ravi"])
def test_only_questions_wait(request_, used_up):
    assert waiting.keep(request_, 5) is None and waiting.load() == []


def test_the_user_can_see_and_drop_waiting_questions(used_up):
    waiting.keep("Explain how tides work", 5)
    assert "tides" in skills.run("waiting") and "14 minutes. 1 question is waiting" in skills.run("ai_status")
    assert "dropped 1" in skills.run("drop_waiting") and waiting.load() == []
    for text, action in (("which questions are waiting", "waiting"), ("AI status", "ai_status"), ("how many AI requests are left", "ai_status")):
        assert skills.parse(text)["action"] == action


def test_the_app_is_told_when_the_model_is_available(used_up):
    import main
    waiting.keep("Explain how tides work", 5)
    assert main._ai_status() == {"wait_minutes": 14, "waiting": 1}
