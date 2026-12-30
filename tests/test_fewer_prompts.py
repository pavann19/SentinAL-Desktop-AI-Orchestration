"""Opening everyday apps and listed targets needs no approval; anything riskier still does."""
import sys
import time

import pytest

from agentic_core.companion.runtime import Runtime, suggest_documents
from config.capability_tiers import tier_for


@pytest.mark.parametrize('target', ['chrome', 'explorer', 'code', 'spotify', 'notepad', 'msedge.exe', 'ms-settings:'])
def test_everyday_apps_open_without_approval(target):
    assert tier_for({'intent': 'ApplicationLaunchIntent', 'target': target}) == 'T1'


@pytest.mark.parametrize('target', ['cmd', 'powershell', 'wt', 'taskmgr', 'control', 'tool.exe', 'chrome.bat',
                                    r'C:\tools\chrome.exe', 'chrome --remote-debugging-port=1'])
def test_shells_system_tools_and_paths_still_need_approval(target):
    assert tier_for({'intent': 'ApplicationLaunchIntent', 'target': target}) == 'T3'


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / 'work'
    root.mkdir()
    (root / 'guide.md').write_text('A listed document.\n')
    (root / 'check.py').write_text("print('ok')\n")
    opened = []

    def opener(config, target):
        opened.append(target['path'])
        return {'verified': True, 'summary': 'opened'}

    runtime = Runtime(tmp_path / 'state', opener=opener, session_available=lambda: True)
    runtime.configure({'id': 'w', 'name': 'w', 'root': str(root), 'targets': [{'kind': 'file', 'path': 'guide.md'}],
                       'checks': [{'name': 'c', 'argv': [sys.executable, 'check.py']}]})
    yield runtime, opened
    runtime.close()


def test_listed_target_opens_without_approval_but_checks_wait(workspace):
    runtime, opened = workspace
    job = runtime.prepare('w', 'session-a', 'k1', 'open guide')
    assert job['state'] == 'queued'
    assert runtime.run_once()
    assert opened == ['guide.md']
    assert runtime.prepare('w', 'session-a', 'k2', 'run my checks')['state'] == 'needs_approval'


def test_a_fragment_does_not_open_anything(workspace):
    runtime, opened = workspace
    with pytest.raises(PermissionError):
        runtime.prepare('w', 'session-a', 'k1', 'open g')
    assert runtime.run_once() is False and opened == []


def test_an_old_open_request_does_not_run_later(workspace, monkeypatch):
    runtime, opened = workspace
    job = runtime.prepare('w', 'session-a', 'k1', 'open guide')
    later = time.time() + 3600
    monkeypatch.setattr(time, 'time', lambda: later)
    runtime.run_once()
    assert opened == []
    assert runtime.store.job(job['id'], 'w', 'session-a')['state'] == 'blocked'


def test_suggested_documents_skip_secrets_subfolders_and_programs(tmp_path):
    for name in ('notes.txt', 'README.md', 'passwords.txt', 'api_key.md', 'run.py', '.env'):
        (tmp_path / name).write_text('text')
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub' / 'deep.md').write_text('text')
    (tmp_path / 'broken.pdf').write_bytes(b'not a pdf')
    assert suggest_documents(str(tmp_path)) == ['README.md', 'notes.txt']


def test_a_folder_alone_makes_a_workspace(tmp_path):
    from fastapi.testclient import TestClient

    from companion_server import create_app

    (tmp_path / 'folder').mkdir()
    (tmp_path / 'folder' / 'README.md').write_text('hello')
    app = create_app(tmp_path / 'state', 'synthetic-token')
    with TestClient(app) as client:
        response = client.put('/api/companion/workspaces/folder', headers={'Authorization': 'Bearer synthetic-token'},
                              json={'id': 'folder', 'root': str(tmp_path / 'folder'), 'select_documents': True})
    assert response.status_code == 200, response.text
    assert response.json()['documents'] == ['README.md']
    assert 'select_documents' not in response.json()
