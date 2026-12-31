"""The WebSocket clock shortcut must not drop clauses or arbitrary actions."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('prompt', [
    "What time is it and open calculator",
    'tell me the time then open calculator',
    'create a file today',
])
async def test_compound_and_non_clock_requests_reach_router(monkeypatch, prompt):
    import main
    import agentic_core.processor as processor
    import agentic_core.validator as validator

    extract = MagicMock(return_value=[{'intent': 'UnknownIntent'}])
    monkeypatch.setattr(processor, 'extract_intent', extract)
    monkeypatch.setattr(validator, 'validate_steps', lambda _: (False, 'test rejection', False))
    monkeypatch.setattr(main, 'safe_send_json', AsyncMock())
    monkeypatch.setattr(main, 'finalize_mission', AsyncMock())
    await main.execute_agent_task(prompt, MagicMock(), asyncio.Event())
    extract.assert_called_once_with(prompt, autonomous=False)


@pytest.mark.asyncio
@pytest.mark.parametrize('prompt', ["What's the time now?", 'what is the date?', 'what day is it?'])
async def test_single_clock_question_uses_direct_answer(monkeypatch, prompt):
    import main
    import agentic_core.processor as processor

    extract = MagicMock(side_effect=AssertionError('clock question must bypass model'))
    monkeypatch.setattr(processor, 'extract_intent', extract)
    monkeypatch.setattr(main, 'safe_send_json', AsyncMock())
    finish = AsyncMock()
    monkeypatch.setattr(main, 'finalize_mission', finish)
    await main.execute_agent_task(prompt, MagicMock(), asyncio.Event())
    extract.assert_not_called()
    finish.assert_awaited_once()


@pytest.mark.asyncio
async def test_combined_clock_question_returns_both_values(monkeypatch):
    import main
    import agentic_core.processor as processor

    extract = MagicMock(side_effect=AssertionError('clock request must not generate shell commands'))
    monkeypatch.setattr(processor, 'extract_intent', extract)
    monkeypatch.setattr(main, 'safe_send_json', AsyncMock())
    finish = AsyncMock()
    monkeypatch.setattr(main, 'finalize_mission', finish)
    await main.execute_agent_task("What time is it and tell me today's date", MagicMock(), asyncio.Event())
    extract.assert_not_called()
    answer = finish.await_args.args[0]
    assert 'The time is ' in answer
    assert "Today's date is " in answer
