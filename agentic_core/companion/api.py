"""Authenticated companion API; no implicit collection or tool execution."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import threading
import urllib.request
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field


class Command(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=100)


class Approval(BaseModel):
    plan_hash: str = Field(min_length=64, max_length=64)


class Memory(BaseModel):
    content: str = Field(min_length=1, max_length=12000)
    category: str = 'project'
    id: str | None = None


class Audio(BaseModel):
    audio: str = Field(min_length=1, max_length=1_920_004)
    sample_rate: int = 16000


class Feedback(BaseModel):
    useful: bool


def make_router(runtime, authenticate):
    router = APIRouter(prefix='/api/companion', dependencies=[Depends(authenticate)])
    voice_lock = threading.Lock()

    def session(x_companion_session: Annotated[str, Header(min_length=8, max_length=100)]):
        return x_companion_session

    session_dependency = Depends(session)

    def call(func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except KeyError:
            raise HTTPException(404, 'Workspace, task or memory not found') from None
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

    @router.get('/status')
    def status():
        return {'status': 'ready', 'worker': bool(runtime.thread and runtime.thread.is_alive()),
                'modes': ['offline', 'hybrid', 'cloud'], 'cloud_adapter': 'groq',
                'microphone': 'off until requested', 'recordings_retained': False,
                'approval': 'immutable, single use, 5 minute expiry',
                'checks': 'approved project code runs as current user; not an OS sandbox',
                'execution': runtime.store.metrics(),
                'supervisor_errors': runtime.supervisor_errors, 'last_error_class': runtime.last_error_class}

    @router.get('/workspaces')
    def workspaces():
        return runtime.store.workspaces()

    @router.get('/dependencies')
    def dependencies():
        result = {'local_models': [], 'local_model_service': 'unavailable',
                  'cloud_credential_configured': bool(os.getenv('COMPANION_GROQ_API_KEY')),
                  'voice_runtime': importlib.util.find_spec('faster_whisper') is not None,
                  'voice_model': 'not checked; recognition requires existing cached weights',
                  'downloads_started': False}
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open('http://127.0.0.1:11434/api/tags', timeout=1.5) as response:
                raw = response.read(262145)
                if len(raw) > 262144:
                    raise ValueError('Model inventory too large')
                result['local_models'] = [item['name'] for item in json.loads(raw).get('models', [])][:50]
                result['local_model_service'] = 'available'
        except (OSError, ValueError, KeyError):
            pass  # Availability is reported explicitly; never start or download a model.
        return result

    @router.put('/workspaces/{workspace}')
    def configure(workspace: str, config: dict):
        if config.get('id') != workspace:
            raise HTTPException(400, 'Workspace ID mismatch')
        from .runtime import suggest_documents
        from .store import encode
        # A new workspace may give just its folder; fill in the documents to read.
        if config.pop('select_documents', False) is True and not config.get('documents') \
                and isinstance(config.get('root'), str):
            config['documents'] = suggest_documents(config['root'])
        if len(encode(config)) > 32000:
            raise HTTPException(413, 'Workspace configuration too large')
        return call(runtime.configure, config)

    @router.post('/workspaces/{workspace}/commands')
    def command(workspace: str, value: Command, owner=session_dependency):
        return call(runtime.prepare, workspace, owner, value.idempotency_key, value.prompt)

    @router.get('/workspaces/{workspace}/jobs')
    def jobs(workspace: str, owner=session_dependency):
        call(runtime.store.workspace, workspace)
        return runtime.store.jobs(workspace, owner)

    @router.get('/workspaces/{workspace}/jobs/{ident}')
    def job(workspace: str, ident: str, owner=session_dependency):
        return call(runtime.store.job, ident, workspace, owner)

    @router.get('/workspaces/{workspace}/jobs/{ident}/evidence')
    def evidence(workspace: str, ident: str, owner=session_dependency):
        return call(runtime.store.receipt, ident, workspace, owner)

    @router.post('/workspaces/{workspace}/jobs/{ident}/approve')
    def approve(workspace: str, ident: str, value: Approval, owner=session_dependency):
        return call(runtime.approve, ident, workspace, owner, value.plan_hash)

    @router.post('/workspaces/{workspace}/jobs/{ident}/cancel')
    def cancel(workspace: str, ident: str, owner=session_dependency):
        call(runtime.store.cancel, ident, workspace, owner)
        return {'status': 'cancel_requested'}

    @router.get('/workspaces/{workspace}/memory')
    def memories(workspace: str):
        call(runtime.store.workspace, workspace)
        return runtime.store.memories(workspace)

    @router.put('/workspaces/{workspace}/memory')
    def remember(workspace: str, value: Memory):
        call(runtime.store.workspace, workspace)
        ident = call(runtime.store.remember, workspace, value.category, value.content,
                     'user correction', verified=False, ident=value.id)
        return {'id': ident}

    @router.delete('/workspaces/{workspace}/memory/{ident}')
    def forget(workspace: str, ident: str):
        return {'deleted': runtime.store.forget(workspace, ident)}

    @router.get('/workspaces/{workspace}/inbox')
    def inbox(workspace: str):
        call(runtime.store.workspace, workspace)
        return runtime.store.inbox(workspace)

    @router.post('/workspaces/{workspace}/scan')
    def scan(workspace: str):
        return call(runtime.scan, workspace)

    @router.post('/workspaces/{workspace}/inbox/{ident}/{action}')
    def inbox_action(workspace: str, ident: str, action: str):
        call(runtime.store.inbox_action, workspace, ident, action)
        return {'status': action}

    @router.post('/voice/transcribe')
    def voice(value: Audio):
        if not voice_lock.acquire(blocking=False):
            raise HTTPException(429, 'Recognition busy')
        try:
            from interfaces.voice.recognition import recognize_local
            pcm = base64.b64decode(value.audio, validate=True)
            return call(recognize_local, pcm, value.sample_rate)
        except (ImportError, ValueError):
            raise HTTPException(409, 'Local recognition unavailable or invalid audio') from None
        finally:
            voice_lock.release()

    @router.post('/workspaces/{workspace}/pilot/start')
    def start_pilot(workspace: str):
        return call(runtime.store.start_pilot, workspace)

    @router.get('/workspaces/{workspace}/pilot')
    def pilot(workspace: str):
        call(runtime.store.workspace, workspace)
        return runtime.store.pilot_report(workspace)

    @router.post('/workspaces/{workspace}/jobs/{ident}/feedback')
    def feedback(workspace: str, ident: str, value: Feedback, owner=session_dependency):
        call(runtime.store.feedback, workspace, owner, ident, value.useful)
        return {'recorded': True}

    return router
