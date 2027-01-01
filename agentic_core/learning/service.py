"""Backend lifecycle bridge. The background process never executes UI commands."""
import asyncio
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psutil

from .store import Store
from .worker import CONTROLLER_VERSION, LIMITS, terminate_tree

_store = None
_task = None
_process = None


def get_store():
    global _store
    if _store is None:
        from config.paths import DATA_DIR
        _store = Store(Path(DATA_DIR) / 'learning')
    return _store


def voice_activity(seconds=35):
    get_store().set('voice_until', time.time() + seconds)


def learned_answer(prompt):
    """Explicit read-only retrieval, never inject learned text into action planning."""
    match = re.fullmatch(r'(?:from learned knowledge:|what have you learned about)\s*(.{1,500})',
                         prompt.strip(), flags=re.IGNORECASE)
    if not match:
        return None
    rows = get_store().retrieve(match.group(1).strip(' ?'), limit=3)
    if not rows:
        return 'I have no matching cited findings in the local learning store yet.'
    pieces = []
    for row in rows:
        date = datetime.fromtimestamp(row['retrieved'], UTC).strftime('%Y-%m-%d UTC')
        pieces.append(f"Source-derived summary (not independently verified): {row['summary']}\n"
                      f"Supporting excerpt: {row['excerpt']}\nUncertainty: {row['uncertainty']}\n"
                      f"Source: {row['url']} (retrieved {date}).")
    return '\n\n'.join(pieces)


def status():
    store = get_store()
    state = store.get('worker', {})
    if time.time() - state.get('at', 0) > 90:
        state = {**state, 'status': 'worker not connected'}
    trial = store.get('trial', {'state': 'not started'})
    if trial.get('started'):
        jobs = [j for j in store.rows('jobs') if j['created'] >= trial['started']]
        trial = {**trial, 'elapsed_seconds': max(0, time.time() - trial['started']),
                 'completed_jobs': sum(j['state'] == 'completed' for j in jobs),
                 'failed_jobs': sum(j['state'] == 'failed' for j in jobs),
                 'unwanted_actions': 'requires independent review; not inferred from uptime'}
    return {'mode': store.get('mode', 'paused'), 'worker': state, 'usage': store.usage(),
            'limits': LIMITS, 'snapshot': store.get('snapshot'),
            'storage_bytes': store.path.stat().st_size,
            'trial': trial}


async def supervise(task_manager):
    global _process
    store = get_store()
    while True:
        try:
            from interfaces.voice import playback_state, stt_service
            stt = getattr(stt_service, '_stt_instance', None)
            decode = getattr(stt, '_local_task', None)
            capture = bool(stt and (getattr(stt, '_activated', False) or getattr(stt, '_local_pcm', []) or (decode and not decode.done())))
            busy = bool(task_manager.current_task_id or task_manager.active_tasks or capture
                        or getattr(playback_state, '_active', False))
            store.set('activity', {'at': time.time(), 'busy': busy, 'pid': os.getpid(),
                                   'voice_until': store.get('voice_until', 0)})
            trial = store.get('trial', {})
            if trial.get('started'):
                now = time.time()
                last = trial.get('last_observed', now)
                trial['observed_seconds'] = trial.get('observed_seconds', 0) + min(3, max(0, now - last))
                trial['last_observed'] = now
                store.set('trial', trial)
            # Collect only schema-checked reports. Guest output can never approve
            # or activate a candidate; an authenticated human still must review.
            for row in store.rows('candidates'):
                if row['state'] == 'testing':
                    report = store.root / 'candidates' / row['id'] / 'results' / 'result.json'
                    if report.is_file():
                        from .candidates import collect_evidence
                        try:
                            await asyncio.to_thread(collect_evidence, store, row['id'])
                        except (ValueError, OSError):
                            from .candidates import candidate, update
                            invalid = candidate(store, row['id'])
                            if invalid['state'] == 'testing':
                                invalid['payload']['blocked'] = 'invalid Sandbox evidence; review or retest required'
                                update(store, row['id'], 'failed', invalid['payload'])
                    else:
                        from .candidates import candidate, update
                        pending = candidate(store, row['id'])
                        started = pending['payload'].get('sandbox_process', {}).get('started', pending['created'])
                        if pending['state'] == 'testing' and time.time() - started > 600:
                            pending['payload']['blocked'] = 'Sandbox verification timed out'
                            update(store, row['id'], 'failed', pending['payload'])
            if store.get('mode') != 'stopped' and (_process is None or _process.poll() is not None):
                resident = store.get('worker', {})
                try:
                    resident_process = psutil.Process(resident.get('pid', -1))
                    command = resident_process.cmdline()
                    if (time.time() - resident.get('at', 0) < 90
                            and 'agentic_core.learning.worker' in command and str(store.root) in command
                            and '--job' not in command):
                        if resident.get('version') == CONTROLLER_VERSION:
                            await asyncio.sleep(3)
                            continue
                        await asyncio.to_thread(terminate_tree, resident_process)
                except (psutil.Error, ValueError):
                    pass
                root = Path(__file__).resolve().parents[2]
                _process = await asyncio.to_thread(subprocess.Popen, [sys.executable, '-m', 'agentic_core.learning.worker', '--data', str(store.root),
                                              '--parent', str(os.getpid())],
                                             cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                store.event('worker_started', _process.pid)
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(10)


def start(task_manager):
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(supervise(task_manager))


async def stop():
    if _task:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    # Fail closed on stale heartbeat; any current job stops within seconds.
    get_store().set('activity', {'at': 0, 'busy': True})
