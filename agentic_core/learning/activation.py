"""Human-approved activation with a write-ahead recovery journal."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

from .candidates import EDITABLE, candidate, fingerprint, update
from .store import Store
from .worker import InstanceLock


def digest(changes):
    return hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()


def assistant_idle(store):
    activity = store.get('activity', {})
    return (time.time() - activity.get('at', 0) < 15 and not activity.get('busy', True)
            and time.time() >= activity.get('voice_until', 0))


def atomic_write(path, data):
    temp = path.with_name(path.name + '.learning-tmp')
    temp.write_bytes(data)
    os.replace(temp, path)
    if path.suffix == '.py':
        # Same-second, same-size replacements must not reuse stale bytecode.
        Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)


def apply_approved(store, ident, restart_and_check, *, idle=assistant_idle):
    """Caller owns lifecycle restart. Exceptions restore only our exact writes."""
    with InstanceLock(store.root / 'activation.lock'):
        row = candidate(store, ident)
        p = row['payload']
        approval = p.get('approval', {})
        root = Path(p['snapshot']['root'])
        if row['state'] != 'approved' or not idle(store):
            raise ValueError('approved candidate and idle assistant required')
        if (approval.get('patch_hash') != digest(p['changes'])
                or approval.get('source_hash') != fingerprint(root)):
            raise ValueError('source or patch changed since approval')
        if not set(p['changes']) <= set(EDITABLE):
            raise ValueError('protected path')
        previous = {name: (root / name).read_bytes().hex() for name in p['changes']}
        p['previous'] = previous
        p['journal'] = 'pending'
        update(store, ident, 'approved', p)  # durable before first write
        try:
            for name, source in p['changes'].items():
                atomic_write(root / name, source.encode())
            if not restart_and_check():
                raise RuntimeError('activation health or smoke check failed')
            p['journal'] = 'committed'
            p['activated_fingerprint'] = fingerprint(root)
            update(store, ident, 'activated', p)
        except BaseException:
            restore(store, ident)
            restart_and_check()
            raise


def restore(store, ident):
    row = candidate(store, ident)
    p = row['payload']
    if not p.get('previous'):
        raise ValueError('rollback snapshot unavailable')
    root = Path(p['snapshot']['root'])
    # Do not overwrite concurrent edits. Abort before restoring any file.
    for name, previous in p['previous'].items():
        if name not in EDITABLE:
            raise ValueError('invalid recovery journal')
        actual = (root / name).read_bytes()
        if actual not in (p['changes'][name].encode(), bytes.fromhex(previous)):
            raise ValueError('concurrent edits prevent automatic rollback')
    for name, previous in p['previous'].items():
        atomic_write(root / name, bytes.fromhex(previous))
    p['journal'] = 'rolled back'
    update(store, ident, 'rolled back', p)


def recover_pending(store):
    for row in store.rows('candidates'):
        payload = json.loads(row['payload'])
        if payload.get('journal') == 'pending':
            restore(store, row['id'])


class BackendLifecycle:
    def __init__(self, root, pid, data):
        self.root, self.pid, self.data = Path(root).resolve(), pid, Path(data)

    def __call__(self):
        try:
            process = psutil.Process(self.pid)
            command = process.cmdline()
            if Path(process.cwd()).resolve() != self.root or not any(Path(c).name == 'main.py' for c in command):
                raise ValueError('backend identity mismatch')
            children = process.children(recursive=True)
            for child in children:
                child.terminate()
            process.terminate()
            _, alive = psutil.wait_procs(children + [process], timeout=15)
            for item in alive:
                item.kill()
        except psutil.NoSuchProcess:
            pass
        with (self.data / 'activation-backend.log').open('ab') as log:
            child = subprocess.Popen([sys.executable, '-u', 'main.py'], cwd=self.root,
                                     stdout=log, stderr=log,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.pid = child.pid
        deadline = time.monotonic() + 90
        port = int(os.getenv('SENTINAL_PORT', '8000'))
        with httpx.Client(trust_env=False, timeout=2) as client:
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    return False
                try:
                    health = client.get(f'http://127.0.0.1:{port}/health')
                    # Activity heartbeat proves application lifespan is ready,
                    # not merely that a different server owns the port.
                    store = Store(self.data)
                    activity = store.get('activity', {})
                    if health.status_code == 200 and activity.get('pid') in {child.pid, *[p.pid for p in psutil.Process(child.pid).children()]}:
                        token = os.getenv('SENTINAL_API_TOKEN', '') or (self.root / '.sentinal_token').read_text().strip()
                        smoke = client.get(f'http://127.0.0.1:{port}/api/learning/smoke',
                                           headers={'Authorization': 'Bearer ' + token})
                        return health.json().get('status') == 'online' and smoke.status_code == 200 and smoke.json().get('passed') is True
                except (httpx.HTTPError, psutil.Error):
                    pass
                time.sleep(1)
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--rollback', action='store_true')
    args = parser.parse_args()
    store = Store(args.data)
    row = candidate(store, args.candidate)
    lifecycle = BackendLifecycle(row['payload']['snapshot']['root'], args.pid, args.data)
    if args.rollback:
        with InstanceLock(store.root / 'activation.lock'):
            if not assistant_idle(store):
                raise ValueError('assistant must be idle')
            restore(store, args.candidate)
            if not lifecycle():
                raise RuntimeError('rollback restored source but backend health failed')
    else:
        apply_approved(store, args.candidate, lifecycle)


if __name__ == '__main__':
    main()
