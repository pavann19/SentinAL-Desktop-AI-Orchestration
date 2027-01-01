"""Load the AI connectors and speech recognition without torch and transformers.

langchain_core imports them for an optional token counter, and ctranslate2 (under faster_whisper)
for converting models. Nothing here uses either, yet they made the window wait about 14 seconds
longer to open and the first question up to 50. They must not already be loading in another
thread, or Python waits for that to finish: so whatever needs them (the intent router's
embedding model) calls load_first() before it starts.
"""
from __future__ import annotations

import sys
import threading
from contextlib import contextmanager, suppress
from importlib.abc import MetaPathFinder


class _Without(MetaPathFinder):
    """Says "not installed" to one thread only; others can still load the library meanwhile."""

    def __init__(self, name: str):
        self.name, self.thread = name, threading.get_ident()

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self.name and threading.get_ident() == self.thread:
            raise ModuleNotFoundError(f"{fullname} is not needed here", name=fullname)


@contextmanager
def without_transformers():
    finders = [_Without(name) for name in ("transformers", "torch")]
    sys.meta_path[:0] = finders
    try:
        yield
    finally:
        for finder in finders:
            sys.meta_path.remove(finder)


def chat_groq():
    with without_transformers():
        from langchain_groq import ChatGroq
    return ChatGroq


def chat_ollama():
    with without_transformers():
        from langchain_ollama import ChatOllama
    return ChatOllama


def whisper_model():
    with without_transformers():
        from faster_whisper import WhisperModel
    return WhisperModel


def load_first() -> None:
    """Load the light ones before the heavy libraries. One that is missing is reported by its own user."""
    for load in (chat_groq, whisper_model):
        with suppress(ImportError):
            load()
