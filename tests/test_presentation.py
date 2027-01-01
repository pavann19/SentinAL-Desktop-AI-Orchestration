"""What is said aloud and what goes on the result card."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentic_core import goals, presentation
from capabilities.personal import skills


def test_the_agents_two_parts_become_speech_and_a_card():
    said, card = presentation.build({"response": "Buy the first one.\n---\n- Price: ₹52,000\n- Battery: **12 hours**\n| Model | RAM |\n|---|---|\n| A | 16 GB |",
                                     "agent": {"log": []}}, "which laptop should I buy")
    assert said == "Buy the first one." and card["title"] == "which laptop should I buy"
    assert card["blocks"][0] == {"kind": "points", "items": [{"label": "Price", "text": "₹52,000"}, {"label": "Battery", "text": "12 hours"}]}
    assert card["blocks"][1]["items"] == [["Model", "RAM"], ["A", "16 GB"]]
    assert [action["label"] for action in card["actions"]] == ["Read it all", "Save as document"]


def test_a_long_passage_is_cut_to_its_conclusion_and_nothing_is_lost():
    passage = ("The exam covers three areas and you have five days left to prepare for it. Paging needs the most time because it has numericals. "
               "Deadlocks can be finished in one evening. Dr. Rao usually asks about the Banker's algorithm. Revise scheduling on the last day.")
    said, card = presentation.build(passage, "how do I prepare")
    assert said == "The exam covers three areas and you have five days left to prepare for it." and len(said) <= presentation.SPOKEN_CHARS
    points = [item["text"] for item in card["blocks"][0]["items"]]
    assert len(points) == 4 and points[2].startswith("Dr. Rao usually")
    assert presentation.full_text() == passage


def test_a_table_before_the_divider_stays_a_table():
    said, card = presentation.build({"response": "A deadlock is a circular wait.\nWhy it happens\n| Condition | Meaning |\n|---|---|\n| Hold and wait | keeps one, wants more |\n---\n- Fix: order the locks",
                                     "agent": {"log": []}}, "what is a deadlock")
    assert said == "A deadlock is a circular wait."
    assert [block["kind"] for block in card["blocks"]] == ["points", "table", "points"]


def test_a_spoken_list_becomes_points():
    said, card = presentation.build("You have 6 events today: Lab at 9 AM; Seminar at 11 AM; Lunch with Ravi at 1 PM; Project review at 3 PM in the seminar hall; "
                                    "Gym at 6 PM; Call home at 8 PM; and a long evening of revising operating systems.", "my day")
    assert said == "You have 6 events today." and len(card["blocks"][0]["items"]) == 7


@pytest.mark.parametrize("text", ["Volume set to 20 percent.", "Opening Chrome."])
def test_short_confirmations_get_no_card(text):
    assert presentation.build(text, "do it") == (text, None)


def test_the_word_error_is_never_said():
    assert presentation.build("ERROR: What should I remind you about?", "remind me") == ("What should I remind you about?", None)


def test_read_it_all_and_save_use_the_last_answer():
    presentation.build({"response": "Two things matter.\n---\n- Cost: low\n- Risk: high", "agent": {"log": []}}, "compare the plans")
    assert skills.parse("read it all")["action"] == "read_aloud" and skills.parse("save that as a document")["action"] == "save_answer"
    text = skills.run("read_aloud")
    assert text == "Two things matter. Cost: low. Risk: high."
    said, card = presentation.build({"response": text * 5, "steps": [{"action": "read_aloud"}]}, "read it all")
    assert said == text * 5 and card is None, "asked for in full, so said in full"
    with patch("capabilities.personal.skills.save_document", return_value="Saved.") as save:
        assert skills.run("save_answer") == "Saved."
    assert save.call_args.args[0] == "Compare the plans" and "Risk: high" in save.call_args.args[1]


def test_goals_are_shown_as_a_timeline_with_buttons():
    day = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    goals.start(goals.prepare("OS exam", "", f"{day} 09:00 | jarvis | Write notes\n{day} 17:00 | user | Revise paging"))
    said, card = presentation.build({"response": goals.report(), "steps": [{"action": "goals"}]}, "my goals")
    timeline = card["blocks"][0]
    assert timeline["kind"] == "timeline" and timeline["items"][1]["when"] == "Tomorrow, 5:00 PM" and not timeline["items"][0]["late"]
    button = card["actions"][0]
    assert button["label"] == "Done: Revise paging" and skills.parse(button["say"])["action"] == "goal_done"


def test_the_approval_window_shows_the_action_without_internals():
    raw = ("Confirmation required (T3): Delete \"C:\\a. b\\notes.txt\" (it goes to the Recycle Bin) [FileDeletionIntent]. FileDeletionIntent is T3 (irreversible) — needs explicit human "
           "confirmation. Resend the same request with the confirm token to proceed.")
    assert presentation.approval(raw) == "Delete \"C:\\a. b\\notes.txt\" (it goes to the Recycle Bin)"
    assert presentation.approval("something else") == "something else"
    raw = ('Confirmation required (T3): PersonalSkillIntent Parameters: {"action": "erase_answers", "target": "C:/x", "prompt": "erase my answers"}. '
           'PersonalSkillIntent is T3. Resend the same request with the confirm token to proceed.')
    assert presentation.approval(raw) == "Erase answers\ntarget: C:/x\nYou said: erase my answers"
    assert "not json" in presentation.approval(raw.replace('"action"', 'not json'))


def test_the_app_receives_the_card_and_speaks_only_the_sentence():
    import main
    sent, spoken = [], MagicMock()

    async def send(_, message):
        sent.append(message)
    with patch.object(main, "safe_send_json", AsyncMock(side_effect=send)), patch("interfaces.voice.tts_service.speak", spoken):
        asyncio.run(main.finalize_mission({"response": "Yes, it fits.\n---\n- Size: 12 cm", "agent": {"log": []}}, MagicMock(), asyncio.Event(), "will it fit"))
    assert spoken.call_args.args[0] == "Yes, it fits."
    assert sent[0]["card"]["headline"] == "Yes, it fits." and "---" not in sent[0]["message"]
