"""Regressions from the live Chrome/voice failures; no microphone or network."""
import asyncio
import json
from unittest.mock import AsyncMock
from unittest.mock import MagicMock, patch

import pytest

from agentic_core.processor import deterministic_fast_path
from interfaces.voice.stt_service import STTService


def test_explicit_dictation_preserves_literal_case():
    assert deterministic_fast_path('type the words SentinAL Probe')[0]['target'] == 'SentinAL Probe'
    assert deterministic_fast_path('type hello then open chrome') is None


@pytest.mark.parametrize("prompt", [
    "What's the time now?", "What is the time now?", "what time is it",
    "tell me the time", "current time", "What’s the time?",
])
def test_time_question_is_not_a_reminder(prompt):
    steps = deterministic_fast_path(prompt)
    assert steps and steps[0]["intent"] == "ConversationalIntent"
    assert "time is" in steps[0]["message"]


@pytest.mark.parametrize("prompt", [
    "tell me the time then delete a file", "what time is it and write a poem",
])
def test_time_rule_does_not_swallow_other_actions(prompt):
    assert deterministic_fast_path(prompt) is None


def test_time_words_inside_another_request():
    reminder = deterministic_fast_path("remind me to ask what time it is")
    assert [step["intent"] for step in reminder] == ["SchedulerIntent"]
    both = deterministic_fast_path("what time is it and open chrome")
    assert [step["intent"] for step in both] == ["ConversationalIntent", "ApplicationLaunchIntent"]


def result(text, final=True, end=False):
    return {"type": "Results", "is_final": final, "speech_final": end,
            "channel": {"alternatives": [{"transcript": text}]}}


@pytest.mark.parametrize("messages,expected", [
    ([result("Open Chrome and search for"), result("YouTube.", end=True)],
     ["Open Chrome and search for YouTube."]),
    ([result("wrong interim", final=False), result("hello", end=True)], ["hello"]),
    ([result("hello"), result("", end=True)], ["hello"]),
    ([result("hello"), {"type": "UtteranceEnd"}, {"type": "UtteranceEnd"}], ["hello"]),
    ([result("hello"), {"type": "UtteranceEnd", "channel": [0, 1]},
      result("next command", end=True)], ["hello", "next command"]),
    ([result("um", end=True), result("hello", end=True)], ["hello"]),
    ([result("open chrome")], []),  # Never execute an incomplete utterance on disconnect.
])
def test_deepgram_dispatches_complete_utterances(messages, expected):
    async def stream():
        for message in messages:
            yield json.dumps(message)

    service = object.__new__(STTService)
    service._dg_connection = stream()
    service._is_shutting_down = False
    service._process_transcript = AsyncMock()
    asyncio.run(service._listen_deepgram_results())
    assert [call.args[0] for call in service._process_transcript.await_args_list] == expected


def test_stopped_microphone_is_closed_and_reselected():
    """An input stream with no callbacks must not spin forever on queue.Empty."""
    import queue
    from interfaces.voice.stt_service import DeviceSelector

    service = object.__new__(STTService)
    service._porcupine = None
    service._local_task = None
    service._running = True
    service._is_shutting_down = False
    service._vad = MagicMock()
    service._vad.noise_floor = 1.0
    service._loop = MagicMock()
    service._loop.run_in_executor = AsyncMock(side_effect=queue.Empty)
    service._close_deepgram_session = AsyncMock()

    async def choose():
        # The second selection proves the stalled stream was retired.
        if selector.await_count > 1:
            service._running = False
            return None
        return {"idx": 1, "sr": 16000, "name": "test headset"}

    async def run():
        service._dg_lock = asyncio.Lock()
        await service._main_orchestrator()

    with patch.object(DeviceSelector, "pick_best_async", new_callable=AsyncMock) as selector, \
         patch("sounddevice.InputStream"), \
         patch("interfaces.voice.stt_service.asyncio.sleep", new_callable=AsyncMock):
        selector.side_effect = choose
        asyncio.run(run())
    assert selector.await_count == 2
    service._close_deepgram_session.assert_awaited_once()
