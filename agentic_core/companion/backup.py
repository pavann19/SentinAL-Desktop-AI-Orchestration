"""SQLite-consistent backups and non-overwriting restore into a new data folder."""
import hashlib
import json
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def backup(data_root, destination):
    source = Path(data_root).resolve() / 'companion.sqlite3'
    if not source.is_file():
        raise ValueError('Companion database not found')
    out = Path(destination).resolve()
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    target = out / 'companion.sqlite3'
    with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as src, closing(sqlite3.connect(target)) as dst, dst:
        src.backup(dst)
        if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Backup integrity check failed')
    manifest = {'schema': 1, 'created': time.time(), 'seconds': time.monotonic() - started,
                'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                'scope': 'companion database only; selected files, credentials and models are not included'}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return manifest


def restore(backup_root, destination):
    source = Path(backup_root).resolve()
    manifest = json.loads((source / 'manifest.json').read_text(encoding='utf-8'))
    database = source / 'companion.sqlite3'
    if hashlib.sha256(database.read_bytes()).hexdigest() != manifest['sha256']:
        raise ValueError('Backup hash mismatch')
    out = Path(destination).resolve()
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    target = out / 'companion.sqlite3'
    shutil.copy2(database, target)
    with closing(sqlite3.connect(target)) as db, db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Restored database integrity check failed')
        db.execute("UPDATE jobs SET state='needs_review',owner=NULL,lease=NULL WHERE state IN ('queued','running','needs_approval')")
        # Backups from before the step ledger remain restorable.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_steps'").fetchone():
            db.execute("UPDATE execution_steps SET state='uncertain',finished=? WHERE state='started'", (time.time(),))
    return {'status': 'restored_for_review', 'seconds': time.monotonic() - started,
            'source_created': manifest['created'], 'path': str(out), 'automatic_replay': False}
