"""Fault regressions using disposable sources, stores and owned subprocesses only."""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from agentic_core.companion.evidence import verify_receipt
from agentic_core.companion.runtime import Runtime
from agentic_core.companion.store import LeaseLost
from agentic_core.instance_lock import InstanceLock


@pytest.fixture
def lab(tmp_path):
    root = tmp_path / 'synthetic-workspace'
    root.mkdir()
    (root / 'notes.md').write_text('Synthetic source. Never use personal data in this suite.')
    runtime = Runtime(tmp_path / 'state')
    config = runtime.configure({'id': 'lab', 'root': str(root), 'documents': ['notes.md']})
    yield runtime, root, config
    runtime.close()


def check_job(lab, scripts):
    runtime, root, config = lab
    config['checks'] = []
    for name, text in scripts:
        (root / name).write_text(text)
        config['checks'].append({'name': name, 'argv': [sys.executable, name], 'timeout': 5})
    runtime.configure(config)
    job = runtime.prepare('lab', 'fixture-session', 'check', 'Run checks')
    runtime.approve(job['id'], 'lab', 'fixture-session', job['plan']['hash'])
    return job


def expire(runtime, job):
    with runtime.store.db() as db:
        db.execute('UPDATE jobs SET lease=? WHERE id=?', (time.time() - 1, job['id']))


def test_expired_worker_cannot_renew_its_lease(lab):
    runtime, _, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'lease', 'Compare documents')
    runtime.store.claim('old-worker')
    expire(runtime, job)
    assert runtime.store.heartbeat(job['id'], 'old-worker') is False


def test_expired_worker_cannot_report_success(lab):
    runtime, _, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'lease', 'Compare documents')
    runtime.store.claim('old-worker')
    expire(runtime, job)
    with pytest.raises(RuntimeError):
        runtime.store.finish(job['id'], 'old-worker', 'completed', {'summary': 'stale success'})


def test_source_mutation_between_checks_stops_the_second_effect(lab):
    runtime, root, _ = lab
    job = check_job(lab, [
        ('first.py', "from pathlib import Path\nPath('second.py').write_text(\"from pathlib import Path; Path('forbidden.txt').write_text('executed')\")"),
        ('second.py', "print('original harmless check')"),
    ])
    runtime.run_once()
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    assert not (root / 'forbidden.txt').exists()
    assert result['state'] == 'blocked'
    assert 'first.py' in str(result['result'])


def test_fast_exit_cannot_bypass_output_limit(lab):
    runtime, _, _ = lab
    job = check_job(lab, [('large.py', "import sys\nsys.stdout.write('x' * 100000)\nsys.stdout.flush()")])
    runtime.run_once()
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    assert result['state'] == 'failed'
    assert result['result']['verified'] is False


def test_expired_approvals_release_queue_capacity(lab):
    runtime, _, _ = lab
    for index in range(20):
        runtime.prepare('lab', 'fixture-session', str(index), 'Run checks')
    with runtime.store.db() as db:
        rows = db.execute('SELECT id,plan FROM jobs').fetchall()
        import json
        for row in rows:
            plan = json.loads(row['plan'])
            plan['expires'] = time.time() - 1
            db.execute('UPDATE jobs SET plan=? WHERE id=?', (json.dumps(plan), row['id']))
    fresh = runtime.prepare('lab', 'fixture-session', 'fresh', 'Compare documents')
    assert fresh['state'] == 'queued'


@pytest.mark.parametrize('config_patch', [
    {'checks': [None]}, {'targets': [None]}, {'ai': []}, {'id': 123},
    {'checks': [{'argv': [sys.executable, '-m', 'pytest'], 'timeout': 'not a number'}]},
])
def test_malformed_workspace_is_a_validation_error(lab, config_patch):
    runtime, _, config = lab
    with pytest.raises(ValueError):
        runtime.configure({**config, **config_patch})


def test_expired_worker_cannot_write_a_step_or_checkpoint(lab):
    runtime, _, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'lease', 'Compare documents')
    runtime.store.claim('old-worker')
    step = runtime.store.begin_step(job['id'], 'old-worker', 'fixture', '0' * 64)
    expire(runtime, job)
    with pytest.raises(LeaseLost):
        runtime.store.complete_step(job['id'], 'old-worker', step, {'verified': True})
    with pytest.raises(LeaseLost):
        runtime.store.checkpoint(job['id'], 'old-worker', [{'summary': 'stale write'}])
    assert runtime.store.claim('replacement') is None
    assert runtime.store.steps(job['id'])[0]['state'] == 'uncertain'


def test_live_process_lock_prevents_takeover_even_after_lease_expiry(lab):
    runtime, _, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'lock', 'Compare documents')
    runtime.store.claim('live-but-slow-worker', lease_seconds=-1)
    with InstanceLock(runtime.store.root / 'execution.lock'):
        assert not Runtime(runtime.store.root).run_once()
        assert runtime.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'running'
    assert not runtime.run_once()
    assert runtime.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'needs_review'


def test_cancellation_racing_final_acknowledgement_never_reports_verified_success(lab):
    runtime, _, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'cancel-race', 'Compare documents')
    runtime.store.claim('worker')
    runtime.store.cancel(job['id'], 'lab', 'fixture-session')
    runtime.store.finish(job['id'], 'worker', 'completed', {'summary': 'Observed before cancellation', 'verified': True})
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    assert result['state'] == 'cancelled' and result['result']['verified'] is False


def test_changed_test_configuration_invalidates_approval(lab):
    runtime, root, _ = lab
    (root / 'pytest.ini').write_text('[pytest]\n')
    job = check_job(lab, [('fixture.py', "print('not executed')")])
    (root / 'pytest.ini').write_text('[pytest]\naddopts = --collect-only\n')
    runtime.run_once()
    assert runtime.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'blocked'


def test_idempotent_retry_does_not_reopen_removed_sources(lab):
    runtime, root, _ = lab
    job = runtime.prepare('lab', 'fixture-session', 'repeat', 'Compare documents')
    (root / 'notes.md').unlink()  # Disposable fixture only.
    assert runtime.prepare('lab', 'fixture-session', 'repeat', 'Compare documents')['id'] == job['id']
    with pytest.raises(ValueError):
        runtime.prepare('lab', 'fixture-session', 'repeat', 'Run checks')


def test_saved_plan_corruption_is_not_executed(lab):
    runtime, root, _ = lab
    job = check_job(lab, [('check.py', "from pathlib import Path; Path('effect.txt').write_text('ran')")])
    with runtime.store.db() as db:
        plan = job['plan']
        plan['actions'][0]['checks'][0]['name'] = 'changed after approval'
        db.execute('UPDATE jobs SET plan=? WHERE id=?', (json.dumps(plan), job['id']))
    runtime.run_once()
    assert not (root / 'effect.txt').exists()
    assert runtime.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'blocked'


def test_zero_exit_with_missing_artifact_is_a_failed_task(lab):
    runtime, root, config = lab
    (root / 'liar.py').write_text("print('SUCCESS: report created')")
    config['checks'] = [{'name': 'Report generation', 'argv': [sys.executable, 'liar.py'],
                         'postconditions': [{'kind': 'file_exists', 'path': 'report.txt'}]}]
    runtime.configure(config)
    job = runtime.prepare('lab', 'fixture-session', 'missing-output', 'Run checks')
    runtime.approve(job['id'], 'lab', 'fixture-session', job['plan']['hash'])
    runtime.run_once()
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    check = result['result']['results'][0]['checks'][0]
    assert check['returncode'] == 0 and check['postconditions'][0]['verified'] is False
    assert result['state'] == 'failed' and result['result']['verified'] is False
    follow = runtime.prepare('lab', 'fixture-session', 'follow', 'Explain the first failure')
    runtime.run_once()
    summary = runtime.store.job(follow['id'], 'lab', 'fixture-session')['result']['summary']
    assert 'Report generation' in summary and 'output postcondition failed' in summary


def test_expected_artifact_hash_is_independently_observed_and_exportable(lab):
    runtime, root, config = lab
    text = 'synthetic verified artifact'
    (root / 'report.py').write_text(f"from pathlib import Path; Path('report.txt').write_text({text!r})")
    config['checks'] = [{'name': 'Report', 'argv': [sys.executable, 'report.py'], 'postconditions': [
        {'kind': 'file_sha256', 'path': 'report.txt', 'sha256': hashlib.sha256(text.encode()).hexdigest()}]}]
    runtime.configure(config)
    job = runtime.prepare('lab', 'fixture-session', 'output', 'Run checks')
    runtime.approve(job['id'], 'lab', 'fixture-session', job['plan']['hash'])
    runtime.run_once()
    receipt = runtime.store.receipt(job['id'], 'lab', 'fixture-session')
    assert verify_receipt(receipt)['execution_verified'] is True
    assert receipt['steps'][1]['result']['postconditions'][0]['verified'] is True
    receipt['task']['state'] = 'invented'
    with pytest.raises(ValueError, match='hash mismatch'):
        verify_receipt(receipt)
    with pytest.raises(KeyError):
        runtime.store.receipt(job['id'], 'lab', 'other-session')


def test_existing_output_with_wrong_bytes_is_not_verified(lab):
    runtime, root, config = lab
    (root / 'wrong.py').write_text("from pathlib import Path; Path('report.txt').write_text('wrong bytes')")
    config['checks'] = [{'name': 'Wrong output', 'argv': [sys.executable, 'wrong.py'], 'postconditions': [
        {'kind': 'file_sha256', 'path': 'report.txt', 'sha256': '0' * 64}]}]
    runtime.configure(config)
    job = runtime.prepare('lab', 'fixture-session', 'wrong-output', 'Run checks')
    runtime.approve(job['id'], 'lab', 'fixture-session', job['plan']['hash'])
    runtime.run_once()
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    assert (root / 'report.txt').read_text() == 'wrong bytes'
    assert result['state'] == 'failed' and result['result']['verified'] is False
    check = result['result']['results'][0]['checks'][0]
    assert check['returncode'] == 0 and check['postconditions'][0]['verified'] is False


@pytest.mark.parametrize('path', ['../outside.txt', '.env', '.ENV', '.ssh/key', 'x:secret'])
def test_output_postconditions_cannot_escape_the_selected_scope(lab, path):
    runtime, root, config = lab
    (root / 'check.py').write_text("print('fixture')")
    config['checks'] = [{'argv': [sys.executable, 'check.py'], 'postconditions': [{'kind': 'file_exists', 'path': path}]}]
    with pytest.raises((ValueError, PermissionError)):
        runtime.configure(config)


def test_source_removal_redacts_step_receipts_too(lab):
    runtime, _, config = lab
    job = runtime.prepare('lab', 'fixture-session', 'docs', 'Compare documents')
    runtime.run_once()
    assert 'Synthetic source.' in str(runtime.store.receipt(job['id'], 'lab', 'fixture-session'))
    config['documents'] = []
    runtime.configure(config)
    receipt = runtime.store.receipt(job['id'], 'lab', 'fixture-session')
    assert 'Synthetic source.' not in json.dumps(receipt)
    assert verify_receipt(receipt)['source_content_redacted'] is True


def test_unverified_user_memory_does_not_become_a_verified_fact(lab):
    runtime, _, _ = lab
    runtime.store.remember('lab', 'project', 'I think the check passed', 'user', verified=False)
    job = runtime.prepare('lab', 'fixture-session', 'brief', 'Where did I stop?')
    runtime.run_once()
    assert runtime.store.job(job['id'], 'lab', 'fixture-session')['result']['verified'] is False


@pytest.mark.parametrize('prompt', ["Don't run my checks", 'Do not open my workspace',
                                   'How do I run a check?', 'What happens if I open my workspace?'])
def test_negative_or_informational_requests_do_not_propose_side_effects(lab, prompt):
    runtime, _, _ = lab
    check_job(lab, [('check.py', "print('selected but not requested')")])
    job = runtime.prepare('lab', 'fixture-session', prompt, prompt)
    assert all(action['tool'] not in {'checks', 'open'} for action in job['plan']['actions'])


def test_cancel_keeps_completed_check_evidence(lab):
    runtime, root, _ = lab
    job = check_job(lab, [('first.py', "print('first effect observed')"),
                          ('slow.py', "from pathlib import Path\nimport time\nPath('started.txt').write_text('started')\ntime.sleep(60)")])
    thread = threading.Thread(target=runtime.run_once)
    thread.start()
    deadline = time.monotonic() + 10
    while not (root / 'started.txt').exists() and time.monotonic() < deadline:
        time.sleep(.02)
    runtime.store.cancel(job['id'], 'lab', 'fixture-session')
    thread.join(8)
    assert not thread.is_alive()
    result = runtime.store.job(job['id'], 'lab', 'fixture-session')
    assert result['state'] == 'cancelled'
    steps = runtime.store.steps(job['id'])
    checks = [step['result'] for step in steps if step['tool'] == 'check']
    assert checks[0]['status'] == 'passed' and checks[1]['status'] == 'cancelled'


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object lifetime guarantee')
def test_short_lived_parent_cannot_leave_an_owned_descendant(lab):
    import psutil
    runtime, root, _ = lab
    job = check_job(lab, [('spawn.py', (
        "import subprocess,sys\nfrom pathlib import Path\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
        "Path('child.pid').write_text(str(child.pid))\n"))])
    runtime.run_once()
    pid = int((root / 'child.pid').read_text())
    deadline = time.monotonic() + 3
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(.02)
    assert not psutil.pid_exists(pid)
    assert runtime.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'failed'


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object kill-on-worker-loss guarantee')
def test_abrupt_worker_loss_kills_children_and_never_replays(lab):
    import psutil
    runtime, root, _ = lab
    job = check_job(lab, [('effect.py', (
        "from pathlib import Path\nimport os,time\n"
        "p=Path('effect-count.txt')\np.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
        "Path('effect.pid').write_text(str(os.getpid()))\ntime.sleep(60)\n"))])
    worker_code = 'import sys; from agentic_core.companion.runtime import Runtime; Runtime(sys.argv[1]).run_once()'
    worker = subprocess.Popen([sys.executable, '-c', worker_code, str(runtime.store.root)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 15
        while not (root / 'effect.pid').exists() and worker.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert (root / 'effect.pid').exists(), 'Disposable check worker failed to reach its owned effect'
        child_pid = int((root / 'effect.pid').read_text())
        # The venv launcher may create the Python interpreter child; kill the actual DB lease owner process.
        with runtime.store.db() as db:
            assert db.execute("SELECT state FROM jobs WHERE id=?", (job['id'],)).fetchone()[0] == 'running'
        owner_process = next((p for p in psutil.Process(worker.pid).children(recursive=True)
                              if p.pid != child_pid and '-c' in p.cmdline() and worker_code in p.cmdline()),
                             psutil.Process(worker.pid))
        owner_process.kill()
        worker.wait(timeout=8)
        deadline = time.monotonic() + 5
        while psutil.pid_exists(child_pid) and time.monotonic() < deadline:
            time.sleep(.02)
        assert not psutil.pid_exists(child_pid)
        expire(runtime, job)
        recovered = Runtime(runtime.store.root)
        assert not recovered.run_once()
        assert recovered.store.job(job['id'], 'lab', 'fixture-session')['state'] == 'needs_review'
        assert (root / 'effect-count.txt').read_text() == '1'
        assert any(step['state'] == 'uncertain' for step in recovered.store.steps(job['id']))
        recovered.close()
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)
        worker.stderr.close()
