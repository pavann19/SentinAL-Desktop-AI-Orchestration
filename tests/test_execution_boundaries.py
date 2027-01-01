"""Legacy boundary regressions. OS calls are mocked; only synthetic text is logged."""
import io
import logging
import subprocess
from logging.handlers import RotatingFileHandler
from unittest.mock import Mock

import pytest

from agentic_core.executor import _expand_shell_paths, _sanitize_shell_cmd
from capabilities.system import postcondition_observer, process_manager
from system_services.privacy_router import PrivacyRouter, privacy_logger


@pytest.mark.parametrize('command', [
    'dir & powershell -enc synthetic', 'dir\ncalc.exe', 'dir\r\ncalc.exe',
    'notepad harmless.txt & calc.exe', 'explorer harmless & calc.exe',
    'start "" "chrome.exe" & calc.exe', 'start "" powershell.exe -enc synthetic',
    'echo synthetic > output.txt', 'dir | powershell', 'echo ^& calc.exe',
    'dir\x00calc.exe', 'echo %COMSPEC%', 'echo !VARIABLE!', '`calc.exe`',
    'format.com C: /q', 'C:\\Windows\\System32\\cmd.exe /c synthetic',
    'call powershell.exe', 'for /f x in (synthetic) do calc.exe',
])
def test_legacy_shell_cannot_use_reproduced_interpreter_or_metacharacter_bypasses(command):
    with pytest.raises(ValueError):
        _sanitize_shell_cmd(command)


def test_model_command_cannot_expand_secret_environment_variables(monkeypatch):
    monkeypatch.setenv('SYNTHETIC_API_KEY', 'must-not-enter-command-or-log')
    with pytest.raises(ValueError):
        _expand_shell_paths('echo %SYNTHETIC_API_KEY%')


def test_legacy_completion_records_use_the_selected_data_directory(monkeypatch, tmp_path):
    from agentic_core.process_supervisor import new_sentinel_path
    monkeypatch.setattr('config.paths.DATA_DIR', str(tmp_path))
    monkeypatch.setenv('TEMP', str(tmp_path / 'unavailable-parent' / 'temp'))
    from pathlib import Path
    assert Path(new_sentinel_path('synthetic')).parent == tmp_path / 'process-watches'


@pytest.mark.parametrize('rows', [[], [('', 7)], [('python.exe', 1), ('', 7)]])
def test_empty_or_incomplete_enumeration_cannot_prove_process_absence(monkeypatch, rows):
    monkeypatch.setattr(process_manager, '_running', lambda: rows)
    observation = postcondition_observer.observe_postcondition({'process_absent': 'synthetic.exe'})
    assert observation.verified is False and observation.confidence == 0


def test_process_enumeration_failure_is_unknown(monkeypatch):
    def denied():
        raise OSError('synthetic snapshot failure')
    monkeypatch.setattr(process_manager, '_running', denied)
    assert postcondition_observer.observe_postcondition({'process_absent': 'fixture.exe'}).verified is False


def test_real_enumeration_can_prove_absence_and_presence():
    import os
    snapshot = process_manager.list_processes()
    assert snapshot.available and os.getpid() in [item['pid'] for item in snapshot]
    assert postcondition_observer.observe_postcondition({'process_absent': 'no-such-program.exe'}).verified is True


def test_inaccessible_file_cannot_be_reported_as_deleted(monkeypatch):
    def denied(*a, **kw):
        raise PermissionError('synthetic inaccessible path')
    monkeypatch.setattr(postcondition_observer.os, 'stat', denied)
    result = postcondition_observer.observe_postcondition({'path_absent': 'fixture.txt'})
    assert result.verified is False and result.confidence == 0


def test_privacy_audit_retains_metadata_without_prompt_content():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    privacy_logger.addHandler(handler)
    try:
        result = PrivacyRouter().analyze('My password is SYNTHETIC-CREDENTIAL-DO-NOT-LOG')
    finally:
        privacy_logger.removeHandler(handler)
    assert result['route'] == 'local'
    assert 'SYNTHETIC-CREDENTIAL' not in stream.getvalue()
    assert 'query_chars=' in stream.getvalue()
    assert any(isinstance(h, RotatingFileHandler) and h.maxBytes == 1_000_000 and h.backupCount == 3
               for h in privacy_logger.handlers)


@pytest.mark.parametrize('value', [float('inf'), float('nan'), 'not a number'])
def test_observation_settle_window_is_bounded(value):
    assert postcondition_observer._settle_timeout_ms({'settle_timeout_ms': value}) == 0
    assert postcondition_observer._settle_timeout_ms({'settle_timeout_ms': 1e20}) == 30000


@pytest.mark.asyncio
async def test_unknown_future_tool_output_cannot_be_approved_as_an_exact_action(monkeypatch):
    from agentic_core import confirmation, executor, processor
    from capabilities.system.api_wrapper import process_command
    plan = [{'intent': 'GeneralizedOSIntent', 'actions': [{'type': 'gui', 'payload': 'type', 'value': '{{LAST_RESULT}}'}]}]
    monkeypatch.setattr(confirmation, 'REQUIRE_CONFIRMATION', True)
    monkeypatch.setattr(processor, 'extract_intent', lambda *a, **kw: plan)
    execute = Mock()
    monkeypatch.setattr(executor, 'execute_pipeline_observed', execute)
    result = await process_command('type the previous result')
    assert result['execution'] == 'Blocked' and 'concrete plan' in result['response']
    execute.assert_not_called()


@pytest.mark.asyncio
async def test_websocket_also_rejects_deferred_action_values(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    import main
    from agentic_core import executor, processor
    plan = [{'intent': 'DictationIntent', 'target': '{{step_1.result}}'}]
    monkeypatch.setattr(processor, 'extract_intent', lambda *a, **kw: plan)
    send = AsyncMock()
    execute = Mock()
    monkeypatch.setattr(main, 'safe_send_json', send)
    monkeypatch.setattr(executor, 'execute_pipeline', execute)
    await main.execute_agent_task('type the result', Mock(), asyncio.Event())
    assert any(call.args[1].get('type') == 'error' and 'concrete plan' in call.args[1].get('message', '')
               for call in send.await_args_list)
    execute.assert_not_called()
