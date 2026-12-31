import threading
import time
from unittest.mock import MagicMock

from interfaces.voice import playback_state


def test_exact_echo_only_and_interrupt_still_allowed(monkeypatch):
    playback_state.begin('Hey Jarvis, the system is ready.')
    assert playback_state.is_recent_echo('hey jarvis the system is ready')
    assert not playback_state.is_recent_echo('Hey Jarvis open Chrome')
    assert not playback_state.is_recent_echo('stop')
    playback_state.end()
    monkeypatch.setattr(playback_state.time, 'monotonic', lambda: 10**20)
    assert not playback_state.is_recent_echo('hey jarvis the system is ready')


def test_tts_calls_do_not_replace_each_others_audio(monkeypatch):
    from interfaces.voice import tts_service
    entered = threading.Event()
    release = threading.Event()
    playing = []
    def speak(text, *_args, **_kwargs):
        playing.append(text)
        if text == 'first':
            entered.set()
            release.wait(2)
    monkeypatch.setattr(tts_service, '_tts_instance', MagicMock(speak=speak))
    first = threading.Thread(target=tts_service.speak, args=('first',))
    second = threading.Thread(target=tts_service.speak, args=('second',))
    first.start()
    assert entered.wait(1)
    second.start()
    try:
        time.sleep(0.02)
        assert playing == ['first']
    finally:
        release.set()
        first.join(2)
        second.join(2)
    assert playing == ['first', 'second']
