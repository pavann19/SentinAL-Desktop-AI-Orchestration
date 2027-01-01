"""Approval is one-use, bound to its connection, and runs exactly the reviewed plan."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentic_core.confirmation import PendingConfirmations


def test_saved_plan_is_a_snapshot_bound_to_its_requester_and_used_once():
    store = PendingConfirmations()
    steps = [{'intent': 'DictationIntent', 'target': 'original'}]
    token = store.issue('type original', steps, 'T2', owner='a', version='v1')
    steps[0]['target'] = 'mutated'
    assert store.consume_plan('type original', token, owner='b', version='v1') is None
    assert store.consume_plan('type original', token, owner='a', version='v1') == [
        {'intent': 'DictationIntent', 'target': 'original'}]
    assert store.consume_plan('type original', token, owner='a', version='v1') is None


def test_changed_authority_and_discard_invalidate_an_approval():
    store = PendingConfirmations()
    step = [{'intent': 'DictationIntent', 'target': 'x'}]
    stale = store.issue('a', step, 'T2', owner='a', version='v1')
    assert store.consume_plan('a', stale, owner='a', version='v2') is None
    dropped = store.issue('a', step, 'T2', owner='a', version='v1')
    store.discard('a')
    assert store.consume_plan('a', dropped, owner='a', version='v1') is None


def _receive(socket, kind):
    for _ in range(20):
        message = socket.receive_json()
        if message['type'] == kind:
            return message
    raise AssertionError(f'missing {kind}')


def _client(monkeypatch):
    from fastapi.testclient import TestClient

    import main
    from agentic_core import executor, processor

    extract = MagicMock(return_value=[{'intent': 'DictationIntent', 'target': 'reviewed payload'}])
    observed = MagicMock(return_value={'result': 'done', 'snapshot_diff': {}, 'step_observations': [],
                                       'failure_category': 'success', 'attempts': 1, 'replanned': False})
    monkeypatch.setattr(processor, 'extract_intent', extract)
    monkeypatch.setattr(executor, 'execute_pipeline_observed', observed)

    async def immediate(prompt, websocket, callback):
        await callback(prompt, websocket, asyncio.Event())

    monkeypatch.setattr(main.task_manager, 'submit_task', immediate)
    monkeypatch.setattr(main.task_manager, 'cancel_tasks_for_websocket', AsyncMock())

    async def finish(data, websocket, _event, *_):
        await websocket.send_json({'type': 'final_response', 'message': data['response']})

    monkeypatch.setattr(main, 'finalize_mission', finish)
    return main, TestClient(main.app), extract, observed


def _open(main, socket):
    socket.send_json({'type': 'authenticate', 'token': main.API_TOKEN})
    _receive(socket, 'authenticated')


def test_approval_runs_the_reviewed_plan_once_on_the_same_connection(monkeypatch):
    main, client, extract, observed = _client(monkeypatch)
    with client.websocket_connect('/ws/agent') as first:
        _open(main, first)
        first.send_json({'type': 'command', 'text': 'type reviewed payload'})
        challenge = _receive(first, 'confirmation_required')
        assert 'reviewed payload' in challenge['message']
        observed.assert_not_called()
        with client.websocket_connect('/ws/agent') as other:
            _open(main, other)
            other.send_json({'type': 'confirm', 'confirm_token': challenge['confirm_token']})
            assert _receive(other, 'error')
        first.send_json({'type': 'confirm', 'confirm_token': challenge['confirm_token']})
        assert _receive(first, 'final_response')['message'] == 'done'
        first.send_json({'type': 'confirm', 'confirm_token': challenge['confirm_token']})
        assert _receive(first, 'error')
    observed.assert_called_once()
    assert observed.call_args.kwargs['allow_repair'] is False
    extract.assert_called_once()
    client.close()


@pytest.mark.parametrize('retry', ['confirm', 'command'])
def test_denied_approval_cannot_be_used_afterwards(monkeypatch, retry):
    main, client, _extract, observed = _client(monkeypatch)
    with client.websocket_connect('/ws/agent') as socket:
        _open(main, socket)
        socket.send_json({'type': 'command', 'text': 'type reviewed payload'})
        token = _receive(socket, 'confirmation_required')['confirm_token']
        socket.send_json({'type': 'deny_confirmation', 'confirm_token': token})
        _receive(socket, 'confirmation_cancelled')
        socket.send_json({'type': retry, 'confirm_token': token, 'text': 'type reviewed payload'})
        _receive(socket, 'error')
    observed.assert_not_called()
    client.close()
