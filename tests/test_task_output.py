import json
from unittest.mock import patch

from agentic_core.process_supervisor import get_task_output


def test_incremental_output_is_bounded_and_restricted_to_task_directory(tmp_path):
    root = tmp_path / 'SentinAL_CodeAct' / 'run_test'
    root.mkdir(parents=True)
    output = root / 'output.log'
    output.write_bytes(b'first\nsecond\n')
    state = {'output_path': str(output), 'script_path': str(root / 'script.ps1')}
    watch = {'expected_state': json.dumps(state), 'status': 'pending'}
    with patch('tempfile.gettempdir', return_value=str(tmp_path)), \
         patch('agentic_core.process_supervisor.get_task_status', return_value=watch):
        first = get_task_output('id', limit=6)
        assert first['text'] == 'first\n'
        assert get_task_output('id', offset=first['next_offset'])['text'] == 'second\n'
        assert get_task_output('id', limit=65537) is None
        outside = tmp_path / 'private.txt'
        outside.write_text('secret')
        watch['expected_state'] = json.dumps({**state, 'output_path': str(outside)})
        assert get_task_output('id') is None


def test_output_requires_a_known_watch():
    with patch('agentic_core.process_supervisor.get_task_status', return_value=None):
        assert get_task_output('missing') is None
