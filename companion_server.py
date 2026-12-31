"""Lightweight companion service. No wake listeners, model downloads or legacy imports."""
from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from agentic_core.companion.api import make_router
from agentic_core.companion.runtime import Runtime


def create_app(root=None, token=None, *, runtime=None):
    root = Path(root or os.getenv('SENTINAL_DATA_DIR') or
                Path(os.getenv('APPDATA', str(Path.home()))) / 'SentinAL' / 'companion')
    root.mkdir(parents=True, exist_ok=True)
    token_path = root / '.companion_token'
    token = token or os.getenv('SENTINAL_API_TOKEN')
    if not token:
        try:
            token = token_path.read_text().strip()
        except FileNotFoundError:
            token = secrets.token_urlsafe(32)
            try:
                with token_path.open('x') as stream:
                    stream.write(token)
            except FileExistsError:
                token = token_path.read_text().strip()
    if not token:
        raise RuntimeError('Empty companion credential')
    runtime = runtime or Runtime(root)

    @asynccontextmanager
    async def lifespan(app):
        runtime.start()
        try:
            yield
        finally:
            runtime.close()

    app = FastAPI(title='SentinAL Companion', lifespan=lifespan)
    app.state.runtime = runtime
    app.add_middleware(CORSMiddleware, allow_origins=['http://127.0.0.1:5173', 'http://localhost:5173', 'null'],
                       allow_methods=['GET', 'POST', 'PUT', 'DELETE'],
                       allow_headers=['Authorization', 'Content-Type', 'X-Companion-Session'])

    def authenticate(authorization: str = Header(default='')):
        if not secrets.compare_digest(authorization, 'Bearer ' + token):
            raise HTTPException(401, 'Valid bearer token required')

    app.include_router(make_router(runtime, authenticate))

    @app.get('/health')
    def health():
        return {'status': 'online', 'service': 'sentinal-companion', 'version': '0.1.0'}

    frontend = Path(__file__).parent / 'sentinal-ui' / 'dist'
    packaged = Path(__file__).parent / 'ui'
    if packaged.is_dir():
        frontend = packaged
    if frontend.is_dir():
        app.mount('/', StaticFiles(directory=frontend, html=True), name='command-center')
    return app


def main():
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=int(os.getenv('SENTINAL_PORT', '8000')), access_log=False)


if __name__ == '__main__':
    main()
