"""Local transcript-to-response timing; no audio recording or remote upload."""
import contextvars
import json
import os
import threading
import time
from pathlib import Path

trace_id = contextvars.ContextVar('voice_trace_id', default=None)
_lock = threading.Lock()


def emit(stage: str, *, trace=None, text=None):
    if os.getenv('SENTINAL_VOICE_METRICS', 'false').lower() not in ('1', 'true', 'yes'):
        return
    target = Path(os.getenv('SENTINAL_VOICE_METRICS_PATH', 'logs/voice-events.jsonl'))
    row = {'stage': stage, 'trace_id': trace or trace_id.get(), 'time': time.time(),
           'monotonic': time.monotonic(), 'text': text}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with _lock, target.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    except OSError:
        # Diagnostics must not prevent a safe command or a confirmation gate.
        pass
