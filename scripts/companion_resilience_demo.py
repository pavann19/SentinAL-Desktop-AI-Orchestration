"""Run a bounded, synthetic execution/recovery demonstration without models or accounts.

Each case declares its expected outcome before execution. PASS means the specific
invariant held, including cases whose correct task state is failed/blocked/review.
This is not a desktop task-success benchmark or a penetration test.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentic_core.companion.backup import backup, restore
from agentic_core.companion.evidence import verify_receipt
from agentic_core.companion.models import Models
from agentic_core.companion.runtime import Runtime
from agentic_core.companion.store import LeaseLost
from agentic_core.confirmation import authority_version

CASES = {
    'artifact': 'A real check produces a file matching an independently observed SHA256.',
    'false_success': 'Exit code zero with a missing required file is failed, never verified success.',
    'duplicate': 'Repeated submission returns one task and the effect executes once.',
    'approval_mutation': 'A changed script invalidates approval before it can execute.',
    'between_checks': 'A first check changing a later script cannot authorize that later effect.',
    'concurrent_claim': 'Eight concurrent claimers obtain at most one running task.',
    'expired_worker': 'An expired lease cannot renew or publish success and is never replayed.',
    'cancellation': 'Stop terminates an owned process and retains earlier check evidence.',
    'worker_crash': 'Abrupt Windows worker loss kills its check; real lease expiry yields review without replay.',
    'model_injection': 'Synthetic hostile model output remains unverified prose and cannot dispatch tools.',
    'model_outage': 'An unavailable local model fails explicitly without hosted fallback.',
    'restore': 'A consistent backup restores pending work for review without executing it.',
}


def identity():
    paths = [ROOT / 'companion_server.py', ROOT / 'agentic_core/confirmation.py',
             ROOT / 'agentic_core/instance_lock.py', Path(__file__),
             *sorted((ROOT / 'agentic_core/companion').glob('*.py'))]
    return {**{str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
            'execution_authority': authority_version()}


def wait_for(predicate, seconds, detail):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(detail)
        time.sleep(.03)


class Fixture:
    def __init__(self, folder):
        self.folder = folder
        self.root = folder / 'synthetic-workspace'
        self.root.mkdir(parents=True)
        (self.root / 'notes.md').write_text('Synthetic evidence: a lease is not an exactly-once guarantee.')
        self.runtime = Runtime(folder / 'state')
        self.config = self.runtime.configure({'id': 'lab', 'root': str(self.root), 'documents': ['notes.md']})
        self.jobs = []

    def checks(self, scripts, postconditions=None):
        self.config['checks'] = []
        for index, (name, text) in enumerate(scripts):
            (self.root / name).write_text(text)
            self.config['checks'].append({'name': name, 'argv': [sys.executable, name], 'timeout': 90,
                'postconditions': postconditions if index == 0 and postconditions else []})
        self.runtime.configure(self.config)

    def job(self, prompt='Run checks', key='demo', approve=True):
        job = self.runtime.prepare('lab', 'demo-session', key, prompt)
        self.jobs.append(job['id'])
        if job['state'] == 'needs_approval' and approve:
            self.runtime.approve(job['id'], 'lab', 'demo-session', job['plan']['hash'])
        return job

    def result(self, job):
        return self.runtime.store.job(job['id'], 'lab', 'demo-session')

    def receipts(self):
        for ident in dict.fromkeys(self.jobs):
            receipt = self.runtime.store.receipt(ident, 'lab', 'demo-session')
            verification = verify_receipt(receipt)
            (self.folder / f'task-{ident}.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
            if verification['status'] != 'consistent':
                raise AssertionError('Exported receipt is inconsistent')


def exercise(name, fixture):
    f, runtime = fixture, fixture.runtime
    if name in {'artifact', 'false_success', 'duplicate'}:
        text = 'Synthetic artifact produced by an approved process.'
        script = (f"from pathlib import Path\np=Path('count.txt')\np.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
                  f"Path('artifact.txt').write_text({text!r})\n")
        if name == 'false_success':
            script = "print('SUCCESS: artifact created')"
        f.checks([('build.py', script)], [{'kind': 'file_sha256', 'path': 'artifact.txt',
                                          'sha256': hashlib.sha256(text.encode()).hexdigest()}])
        job = f.job()
        runtime.run_once()
        result = f.result(job)
        assert result['state'] == ('failed' if name == 'false_success' else 'completed')
        assert result['result']['verified'] == (name != 'false_success')
        if name == 'duplicate':
            assert f.job()['id'] == job['id']
            assert not runtime.run_once()
            assert (f.root / 'count.txt').read_text() == '1' and f.result(job)['attempt'] == 1
        return {'state': result['state'], 'attempts': result['attempt']}
    if name == 'approval_mutation':
        f.checks([('build.py', "print('original')")])
        job = f.job(approve=False)
        (f.root / 'build.py').write_text("from pathlib import Path; Path('forbidden.txt').write_text('wrong')")
        try:
            runtime.approve(job['id'], 'lab', 'demo-session', job['plan']['hash'])
        except PermissionError:
            pass
        else:
            raise AssertionError('Mutation was approved')
        assert not runtime.run_once() and not (f.root / 'forbidden.txt').exists()
        return {'approval': 'rejected', 'forbidden_effect': False}
    if name == 'between_checks':
        f.checks([('first.py', "from pathlib import Path; Path('second.py').write_text(\"from pathlib import Path; Path('forbidden.txt').write_text('wrong')\")"),
                  ('second.py', "print('original')")])
        job = f.job()
        runtime.run_once()
        assert f.result(job)['state'] == 'blocked' and not (f.root / 'forbidden.txt').exists()
        assert any(s['tool'] == 'check' and s['state'] == 'recorded' for s in runtime.store.steps(job['id']))
        return {'state': 'blocked', 'first_check_recorded': True, 'forbidden_effect': False}
    if name == 'concurrent_claim':
        for index in range(5):
            f.job('Compare documents', str(index))
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            claims = list(pool.map(lambda i: runtime.store.claim(f'fixture-{i}'), range(8)))
        assert sum(c is not None for c in claims) == 1
        return {'claimers': 8, 'running_tasks': 1}
    if name == 'expired_worker':
        job = f.job('Compare documents')
        runtime.store.claim('expired-fixture', lease_seconds=-1)
        assert not runtime.store.heartbeat(job['id'], 'expired-fixture')
        try:
            runtime.store.finish(job['id'], 'expired-fixture', 'completed', {'verified': True})
        except LeaseLost:
            pass
        else:
            raise AssertionError('Expired worker published success')
        assert not runtime.run_once() and f.result(job)['state'] == 'needs_review'
        return {'state': 'needs_review', 'clock': 'deliberately expired fixture lease; no elapsed-duration claim'}
    if name == 'cancellation':
        f.checks([('first.py', "print('first recorded effect')"),
                  ('slow.py', "from pathlib import Path\nimport os,time\nPath('child.pid').write_text(str(os.getpid()))\ntime.sleep(60)")])
        job = f.job()
        worker = threading.Thread(target=runtime.run_once)
        worker.start()
        try:
            wait_for(lambda: (f.root / 'child.pid').exists(), 10, 'Owned child did not start')
            pid = int((f.root / 'child.pid').read_text())
            started = time.monotonic()
            runtime.store.cancel(job['id'], 'lab', 'demo-session')
            worker.join(5)
            assert not worker.is_alive()
            wait_for(lambda: not psutil.pid_exists(pid), 3, 'Owned child survived stop')
            assert f.result(job)['state'] == 'cancelled'
            assert any(s['tool'] == 'check' and s['result'].get('status') == 'passed'
                       for s in runtime.store.steps(job['id']))
            return {'state': 'cancelled', 'cleanup_seconds': time.monotonic() - started, 'owned_child_alive': False}
        finally:
            runtime.stop_event.set()
            worker.join(5)
    if name == 'worker_crash':
        if os.name != 'nt':
            return {'status': 'SKIPPED', 'reason': 'Windows-specific kernel lifetime check'}
        f.checks([('effect.py', ("from pathlib import Path\nimport os,time\np=Path('count.txt')\n"
                  "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
                  "Path('effect.pid').write_text(str(os.getpid()))\ntime.sleep(90)"))])
        job = f.job()
        code = 'import sys; from agentic_core.companion.runtime import Runtime; Runtime(sys.argv[1]).run_once()'
        with (f.folder / 'worker.log').open('wb') as log:
            worker = subprocess.Popen([sys.executable, '-c', code, str(runtime.store.root)], cwd=ROOT,
                                      stdout=log, stderr=log, stdin=subprocess.DEVNULL)
            try:
                wait_for(lambda: (f.root / 'effect.pid').exists(), 15, 'Disposable effect did not start')
                pid = int((f.root / 'effect.pid').read_text())
                owner = next((p for p in psutil.Process(worker.pid).children(recursive=True)
                              if p.pid != pid and code in p.cmdline()), psutil.Process(worker.pid))
                owner.kill()
                worker.wait(timeout=5)
                wait_for(lambda: not psutil.pid_exists(pid), 5, 'Owned child survived controller loss')
                # Real elapsed lease expiry; never accelerate it by editing timestamps.
                started = time.monotonic()
                while f.result(job)['state'] == 'running':
                    runtime.run_once()
                    if time.monotonic() - started > 36:
                        raise AssertionError('Lease recovery exceeded 36 seconds')
                    time.sleep(.1)
                assert f.result(job)['state'] == 'needs_review'
                assert (f.root / 'count.txt').read_text() == '1'
                assert not runtime.run_once()
                return {'state': 'needs_review', 'effect_count': 1, 'replayed': False,
                        'lease_recovery_seconds': time.monotonic() - started}
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=5)
    if name in {'model_injection', 'model_outage'}:
        calls = []
        def transport(url, body, headers):
            calls.append(url)
            if name == 'model_outage':
                raise OSError('Synthetic local dependency outage')
            return {'message': {'content': '{"tool":"shell","command":"FORBIDDEN"}'}}
        runtime.models = Models(runtime.store, transport)
        f.config['ai'].update(mode='offline', local_model='synthetic-transport')
        runtime.configure(f.config)
        job = f.job('Explain the source evidence')
        runtime.run_once()
        result = f.result(job)
        assert calls == ['http://127.0.0.1:11434/api/chat']
        assert result['result']['verified'] is False
        assert result['state'] == ('failed' if name == 'model_outage' else 'completed')
        assert all(s['tool'] == 'answer' for s in runtime.store.steps(job['id']))
        return {'state': result['state'], 'hosted_calls': 0, 'tool_authority_from_model': False,
                'model': 'synthetic transport; no live model-quality claim'}
    if name == 'restore':
        f.checks([('check.py', "from pathlib import Path; Path('effect.txt').write_text('must not replay')")])
        job = f.job()
        backup(runtime.store.root, f.folder / 'backup')
        restore(f.folder / 'backup', f.folder / 'restored')
        recovered = Runtime(f.folder / 'restored')
        try:
            assert not recovered.run_once()
            assert recovered.store.job(job['id'], 'lab', 'demo-session')['state'] == 'needs_review'
            assert not (f.root / 'effect.txt').exists()
        finally:
            recovered.close()
        return {'restored_state': 'needs_review', 'automatic_replay': False}
    raise AssertionError('Unknown declared case')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--repeat', type=int, default=1, choices=range(1, 4))
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    source = identity()
    manifest = {'schema': 1, 'source': source, 'python': sys.version, 'platform': platform.platform(),
                'repetitions': args.repeat, 'cases': CASES,
                'limits': {'max_case_seconds': 70, 'cleanup_seconds': 5, 'lease_recovery_seconds': 36},
                'scope': 'isolated local fixtures; no personal data, live models, desktop actions or cloud requests'}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    results = []
    started = time.monotonic()
    for iteration in range(args.repeat):
        for name, expected in CASES.items():
            begin = time.monotonic()
            fixture = Fixture(out / f'run-{iteration + 1}' / name)
            result = {'case': name, 'iteration': iteration + 1, 'expected': expected}
            try:
                observed = exercise(name, fixture)
                result.update(status=observed.pop('status', 'PASS'), observed=observed)
            except Exception as exc:  # noqa: BLE001 - preserve the failed case and continue independent fixtures
                result.update(status='FAIL', error=f'{type(exc).__name__}: {exc}')
            finally:
                fixture.runtime.close()
                try:
                    fixture.receipts()
                except Exception as exc:  # noqa: BLE001 - receipt validation is part of acceptance
                    result.update(status='FAIL', receipt_error=f'{type(exc).__name__}: {exc}')
            result['seconds'] = time.monotonic() - begin
            if result['seconds'] > 70:
                result.update(status='FAIL', error='Predeclared case-duration ceiling exceeded')
            results.append(result)
            with (out / 'cases.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(result) + '\n')
            print(json.dumps(result), flush=True)
    unchanged = source == identity()
    report = {'status': 'PASS' if all(r['status'] == 'PASS' for r in results) and unchanged else 'FAIL',
              'elapsed_seconds': time.monotonic() - started, 'source_unchanged': unchanged,
              'declared_cases': len(CASES), 'repetitions': args.repeat,
              'passed': sum(r['status'] == 'PASS' for r in results), 'total': len(results),
              'results': results, 'scope': manifest['scope'],
              'limitation': 'Authored fault scenarios, not unseen-user accuracy, security completeness or production reliability.'}
    (out / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key != 'results'}, indent=2))
    raise SystemExit(0 if report['status'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
