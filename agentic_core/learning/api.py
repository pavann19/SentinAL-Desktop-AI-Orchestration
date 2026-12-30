"""Authenticated review/control API; no control functions exposed to the LLM."""
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import candidates
from .service import get_store, status


class Topic(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=2048)
    category: Literal['project', 'user', 'general'] = 'user'
    priority: int = Field(default=0, ge=0, le=10)
    paused: bool = False


class Control(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['running', 'paused', 'stopped']


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    patch_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    source_hash: str = Field(pattern=r'^[a-f0-9]{64}$')


class Outcome(BaseModel):
    model_config = ConfigDict(extra='forbid')
    capability: Literal['voice', 'routing', 'parameter_extraction']
    passed: int = Field(ge=0, le=1000000)
    total: int = Field(ge=1, le=1000000)


def make_router(require_token, root=None):
    router = APIRouter(prefix='/api/learning', dependencies=[Depends(require_token)])
    source_root = Path(root or Path(__file__).resolve().parents[2]).resolve()

    def safe(action):
        try:
            return action()
        except (ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)[:250]) from None

    @router.get('/status')
    def get_status():
        return status()

    @router.post('/control')
    def control(body: Control):
        store = get_store()
        store.set('mode', body.mode)
        store.event('mode', body.mode)
        return status()

    @router.get('/topics')
    def topics():
        return get_store().rows('topics')

    @router.post('/topics')
    def add_topic(body: Topic):
        from .research import public_url
        safe(lambda: public_url(body.url))
        store = get_store()
        if len(store.rows('topics')) >= 100:
            raise HTTPException(409, 'topic limit reached')
        ident = uuid.uuid4().hex
        with store.db() as db:
            db.execute('INSERT INTO topics VALUES(?,?,?,?,?,?,0)',
                       (ident, body.category, body.title, body.url, body.priority, int(body.paused)))
        return {'id': ident}

    @router.put('/topics/{ident}')
    def edit_topic(ident: str, body: Topic):
        from .research import public_url
        safe(lambda: public_url(body.url))
        with get_store().db() as db:
            row = db.execute('UPDATE topics SET category=?,title=?,url=?,priority=?,paused=? WHERE id=?',
                             (body.category, body.title, body.url, body.priority, int(body.paused), ident))
            if not row.rowcount:
                raise HTTPException(404, 'topic not found')
        return {'updated': True}

    @router.delete('/topics/{ident}')
    def delete_topic(ident: str):
        with get_store().db() as db:
            db.execute('DELETE FROM topics WHERE id=?', (ident,))
            db.execute("UPDATE jobs SET state='cancelled' WHERE topic_id=? AND state='queued'", (ident,))
        return {'deleted': True}

    @router.get('/findings')
    def findings(q: str = ''):
        return get_store().retrieve(q[:500]) if q else get_store().rows('findings')

    @router.get('/jobs')
    def jobs():
        return get_store().rows('jobs')

    @router.get('/observations')
    def observations():
        return get_store().rows('observations')

    @router.post('/outcomes')
    def outcomes(body: list[Outcome]):
        if len(body) > 30 or any(x.passed > x.total for x in body):
            raise HTTPException(422, 'invalid development outcome counts')
        get_store().set('development_outcomes', [x.model_dump() for x in body])
        return {'saved': len(body)}

    @router.post('/snapshot')
    def select_snapshot():
        return safe(lambda: candidates.snapshot(get_store(), source_root))

    @router.get('/candidates')
    def list_candidates():
        return [candidates.candidate(get_store(), r['id']) for r in get_store().rows('candidates')]

    @router.get('/candidates/{ident}')
    def get_candidate(ident: str):
        return safe(lambda: candidates.candidate(get_store(), ident))

    @router.post('/candidates/{ident}/test')
    def test_candidate(ident: str):
        return safe(lambda: candidates.launch_sandbox(get_store(), ident))

    @router.post('/candidates/{ident}/evidence')
    def evidence(ident: str):
        return safe(lambda: candidates.collect_evidence(get_store(), ident))

    @router.post('/candidates/{ident}/approve')
    def approve(ident: str, body: Approval):
        return safe(lambda: candidates.approve(get_store(), ident, body.patch_hash, body.source_hash))

    @router.post('/candidates/{ident}/reject')
    def reject(ident: str):
        row = safe(lambda: candidates.candidate(get_store(), ident))
        if row['state'] in {'activated', 'rolled back'}:
            raise HTTPException(409, 'candidate already activated')
        candidates.update(get_store(), ident, 'rejected', row['payload'])
        return {'rejected': True}

    def lifecycle(ident, rollback=False):
        from .activation import assistant_idle
        row = candidates.candidate(get_store(), ident)
        if row['state'] != ('activated' if rollback else 'approved') or not assistant_idle(get_store()):
            raise ValueError('candidate state or assistant activity prevents this action')
        args = [sys.executable, '-m', 'agentic_core.learning.activation', '--data', str(get_store().root),
                '--candidate', ident, '--pid', str(os.getpid())]
        if rollback:
            args.append('--rollback')
        # Response returns before the backend is restarted by the external helper.
        with (get_store().root / 'activation.log').open('ab') as log:
            subprocess.Popen(args, cwd=source_root, stdout=log, stderr=log,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return {'scheduled': True}

    @router.post('/candidates/{ident}/activate')
    def activate(ident: str):
        return safe(lambda: lifecycle(ident))

    @router.post('/candidates/{ident}/rollback')
    def rollback(ident: str):
        return safe(lambda: lifecycle(ident, True))

    @router.post('/trial')
    def trial():
        trial = {'state': 'observing; seven-day acceptance pending', 'started': time.time(),
                 'required_seconds': 7 * 86400}
        get_store().set('trial', trial)
        return trial

    @router.get('/smoke')
    def smoke():
        from agentic_core.command_grammar import explicit_intent
        ok = (explicit_intent('open chrome') == 'ApplicationLaunchIntent'
              and explicit_intent('do not open chrome') is None)
        if not ok:
            raise HTTPException(503, 'fixed read-only routing smoke failed')
        return {'passed': True}

    return router
