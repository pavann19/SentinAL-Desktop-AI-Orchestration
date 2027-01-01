"""A new request stops the voice, but never the work that is still running."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import main
from agentic_core.scheduler import TaskManager


def run(first_is_speaking):
    async def scenario():
        manager, order = TaskManager(), []
        started, release = asyncio.Event(), asyncio.Event()

        async def first(prompt, socket, cancel):
            manager.speaking = first_is_speaking
            started.set()
            waits = [asyncio.create_task(event.wait()) for event in (cancel, release)]
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            order.append("stopped" if cancel.is_set() else "finished")
            [wait.cancel() for wait in waits]

        async def second(prompt, socket, cancel):
            order.append("second cancelled" if cancel.is_set() else "second ran")

        await manager.submit_task("a", MagicMock(), first)
        await started.wait()
        await manager.submit_task("b", MagicMock(), second)
        await asyncio.sleep(0.05)
        release.set()
        await asyncio.wait_for(manager.queue.join(), 2)
        manager._worker_task.cancel()
        return order
    return asyncio.run(scenario())


def test_new_request_stops_the_voice_and_runs():
    assert run(first_is_speaking=True) == ["stopped", "second ran"]


def test_new_request_waits_for_unfinished_work():
    assert run(first_is_speaking=False) == ["finished", "second ran"]


def test_answer_is_marked_as_speech_only_while_spoken():
    seen = []
    with patch("interfaces.voice.tts_service.speak", side_effect=lambda *_: seen.append(main.task_manager.speaking)), \
            patch.object(main, "safe_send_json", AsyncMock()):
        asyncio.run(main.finalize_mission("Hello", MagicMock(), asyncio.Event()))
    assert seen == [True] and main.task_manager.speaking is False


def test_answer_is_shown_but_not_read_out_when_another_request_waits():
    send = AsyncMock()
    with patch("interfaces.voice.tts_service.speak") as speak, patch.object(main, "safe_send_json", send), \
            patch.object(main.task_manager, "has_waiting", return_value=True):
        asyncio.run(main.finalize_mission("Hello", MagicMock(), asyncio.Event()))
    speak.assert_not_called()
    assert send.await_args_list[0].args[1]["message"] == "Hello"
