"""Bounded exact-text echo suppression, not acoustic echo cancellation."""
import re
import threading
import time

_lock = threading.Lock()
_text = ''
_active = False
_until = 0.0


def _words(text):
    return re.findall(r"\w+", text.casefold())


def begin(text: str) -> None:
    global _text, _active
    with _lock:
        _text = text
        _active = True


def end() -> None:
    global _active, _until
    with _lock:
        _active = False
        _until = time.monotonic() + 0.5


def is_recent_echo(transcript: str) -> bool:
    words = _words(transcript)
    with _lock:
        return len(words) >= 3 and words == _words(_text) and (_active or time.monotonic() < _until)
