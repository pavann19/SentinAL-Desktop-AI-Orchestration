"""Disposable end-to-end review fixture; never activates production source.

prepare launches the real offline Sandbox. finish consumes its test evidence
and exercises approval/activation/rollback against a disposable backend.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentic_core.learning import activation, candidates
from agentic_core.learning.store import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['prepare', 'finish'])
    parser.add_argument('--directory', default='learning-review-verification')
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    if not args.directory.replace('-', '').isalnum():
        raise SystemExit('Use a simple evidence directory name.')
    root = project / 'logs' / args.directory
    store = Store(root / 'state')
    report = {'scope': 'disposable regression fixture; scripted approval is NOT human production approval', 'passed': False}
    if args.phase == 'prepare':
        if store.get('fixture_candidate'):
            raise SystemExit('Fixture already prepared; preserve evidence and use finish.')
        source = root / 'source'
        for name in candidates.EDITABLE:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'VALUE = 1\n')
        tests = source / 'tests'
        tests.mkdir()
        (source / 'pytest.ini').write_text('[pytest]\n')
        (tests / 'test_voice_command_regressions.py').write_text(
            'from agentic_core.command_grammar import VALUE\ndef test_reproduced_development_failure():\n    assert VALUE == 2\n')
        (tests / 'test_command_grammar.py').write_text('def test_existing_regression():\n    assert 1 == 1\n')
        # Only fixture-specific code executes on the host after scripted approval.
        fixture_main = '''import asyncio, os, sys, time, importlib.util
from contextlib import asynccontextmanager
from fastapi import FastAPI
import uvicorn
sys.path.insert(0, PROJECT)
from agentic_core.learning.store import Store
spec=importlib.util.spec_from_file_location('fixture_grammar', 'agentic_core/command_grammar.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
VALUE=module.VALUE
store = Store(DATA)
async def heartbeat():
    while True:
        store.set('activity', {'at':time.time(), 'busy':False, 'pid':os.getpid()})
        await asyncio.sleep(1)
@asynccontextmanager
async def lifespan(app):
    task=asyncio.create_task(heartbeat())
    yield
    task.cancel()
app=FastAPI(lifespan=lifespan)
@app.get('/health')
def health(): return {'status':'online'}
@app.get('/api/learning/smoke')
def smoke(): return {'passed':VALUE in (1,2)}
uvicorn.run(app,host='127.0.0.1',port=int(os.environ['SENTINAL_PORT']))
'''.replace('PROJECT', repr(str(project))).replace('DATA', repr(str(store.root)))
        (source / 'main.py').write_text(fixture_main)
        (source / '.sentinal_token').write_text('disposable-fixture-only')
        candidates.snapshot(store, source)
        # Keep fixture history entirely separate from the live memory database.
        from agentic_core.improvement_store import improvement_store
        from agentic_core.memory_hook import MemoryManager
        improvement_store._mem = MemoryManager(db_path=str(root / 'fixture-history.db'))
        ident = candidates.save_candidate(store, {'rationale': 'Fix a deliberately reproduced development failure in a disposable fixture',
            'metric': 'fixed voice/routing regression pass rate', 'changes': {candidates.EDITABLE[0]: 'VALUE = 2\n'}})
        store.set('fixture_candidate', ident)
        # Explicit runtime copy location only; no host profile/venv mappings.
        runtime = store.root / 'sandbox-runtime'
        runtime.mkdir(exist_ok=True)
        # Sandbox package accepts a real directory, not a junction to host venv.
        # Use the already prepared runtime by copying the generated configuration
        # mapping through a store setting rather than exposing private paths.
        store.set('sandbox_runtime', str(project / 'data/learning/sandbox-runtime'))
        print(candidates.launch_sandbox(store, ident))
        return 0
    ident = store.get('fixture_candidate')
    row = candidates.collect_evidence(store, ident)
    if row['state'] != 'ready for review':
        raise SystemExit('Sandbox evidence failed; no scripted fixture activation performed.')
    p = row['payload']
    candidates.approve(store, ident, p['patch_hash'], p['snapshot']['fingerprint'])
    source = Path(p['snapshot']['root'])
    previous_port = os.environ.get('SENTINAL_PORT')
    os.environ['SENTINAL_PORT'] = '18001'
    with (root / 'initial-backend.log').open('ab') as log:
        process = subprocess.Popen([sys.executable, '-u', 'main.py'], cwd=source,
                                   stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    lifecycle = activation.BackendLifecycle(source, process.pid, store.root)
    try:
        for _ in range(30):
            if process.poll() is not None:
                raise RuntimeError('disposable backend failed; inspect initial-backend.log')
            if activation.assistant_idle(store): break
            time.sleep(1)
        activation.apply_approved(store, ident, lifecycle)
        report['activated'] = candidates.candidate(store, ident)['state'] == 'activated'
        activation.restore(store, ident)
        report['rollback_backend_healthy'] = lifecycle()
        report['rolled_back'] = candidates.candidate(store, ident)['state'] == 'rolled back'
        report['passed'] = all(report[k] for k in ('activated', 'rollback_backend_healthy', 'rolled_back'))
    finally:
        import psutil
        try:
            parent = psutil.Process(lifecycle.pid)
            for child in parent.children(recursive=True): child.kill()
            parent.kill()
        except psutil.NoSuchProcess:
            pass
        if previous_port is None: os.environ.pop('SENTINAL_PORT', None)
        else: os.environ['SENTINAL_PORT'] = previous_port
    (root / 'result.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
