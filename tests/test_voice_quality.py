"""Command fidelity, latency and recovery regressions without audio hardware."""
import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from interfaces.voice.wake_intelligence import WakeIntelligenceEngine


@pytest.mark.parametrize('command', [
    "What's the time now?", r'open C:\Users\Example\Report.txt',
    'open https://example.com/a?q=Jarvis', 'type Hello, Jarvis!',
])
def test_wake_extraction_preserves_command(command):
    decision = WakeIntelligenceEngine().process('Hey Jarvis, ' + command)
    assert decision.is_wake
    assert decision.clean_command == command


def test_default_correction_does_not_load_or_call_a_model(monkeypatch):
    from interfaces.voice.nlp_correction import TranscriptionCorrector
    monkeypatch.delenv('SENTINAL_NEURAL_CORRECTION', raising=False)
    with patch('config.settings.BrainConfig.get_correction_llm') as factory:
        corrector = TranscriptionCorrector()
        assert corrector.correct_text('open Chrome') == 'open Chrome'
    factory.assert_not_called()


def test_optional_correction_timeout_is_bounded_and_has_no_backlog(monkeypatch):
    import langchain_core.messages  # noqa: F401  Loaded up front so its first import is not timed.

    import interfaces.voice.nlp_correction as module
    monkeypatch.setenv('SENTINAL_NEURAL_CORRECTION', '1')
    monkeypatch.setattr(module, '_CORRECTION_TIMEOUT', 0.03)
    release = threading.Event()
    llm = MagicMock()
    llm.invoke.side_effect = lambda _: (release.wait(2), MagicMock(content='late'))[1]
    with patch('config.settings.BrainConfig.get_correction_llm', return_value=llm):
        corrector = module.TranscriptionCorrector()
    try:
        started = time.monotonic()
        assert corrector.correct_text('open Chrome') == 'open Chrome'
        assert time.monotonic() - started < 0.3
        for _ in range(5):
            assert corrector.correct_text('open Chrome') == 'open Chrome'
        assert llm.invoke.call_count == 1
    finally:
        release.set()


def test_expired_session_cannot_dispatch_without_wake():
    from interfaces.voice.stt_service import STTService
    from interfaces.ui_bridge.conversation_manager import conversation_manager
    service = object.__new__(STTService)
    service._session_valid = True  # stale transport flag, not authorization
    service._dispatch = MagicMock()
    service._close_deepgram_session = AsyncMock()
    with patch.object(conversation_manager, 'is_session_valid', return_value=False):
        asyncio.run(service._process_transcript('open chrome'))
    service._dispatch.assert_not_called()


def test_active_session_strips_repeated_wake_without_changing_command():
    from interfaces.voice.stt_service import STTService
    from interfaces.ui_bridge.conversation_manager import conversation_manager
    service = object.__new__(STTService)
    service._session_valid = True
    service._silence_count = 0
    service._dispatch = MagicMock()
    with patch.object(conversation_manager, 'is_session_valid', return_value=True), \
         patch.object(conversation_manager, 'update_interaction'):
        asyncio.run(service._process_transcript("Hey Jarvis, what's the time?"))
    service._dispatch.assert_called_once_with("what's the time?")


def test_default_microphone_fast_probe_avoids_scanning_all_devices():
    from interfaces.voice.stt_service import DeviceSelector
    devices = [{'name': 'Microphone A', 'max_input_channels': 1, 'default_samplerate': 16000},
               {'name': 'Microphone B', 'max_input_channels': 1, 'default_samplerate': 16000}]
    with patch('sounddevice.query_devices', return_value=devices), \
         patch('sounddevice.default.device', [1, 0]), \
         patch.object(DeviceSelector, '_probe_rms', return_value=20) as probe:
        chosen = DeviceSelector().pick_best()
    assert chosen['idx'] == 1
    assert probe.call_count == 1


def test_preferred_headset_compares_duplicate_endpoints(monkeypatch):
    from interfaces.voice.stt_service import DeviceSelector
    monkeypatch.setenv('SENTINAL_INPUT_DEVICE', 'WH-CH720N')
    devices = [
        {'name': 'WH-CH720N', 'max_input_channels': 1, 'default_samplerate': 44100},
        {'name': 'WH-CH720N', 'max_input_channels': 1, 'default_samplerate': 16000},
        {'name': 'Other input', 'max_input_channels': 1, 'default_samplerate': 16000},
    ]
    with patch('sounddevice.query_devices', return_value=devices), \
         patch('sounddevice.default.device', [0, 0]), \
         patch.object(DeviceSelector, '_probe_rms', side_effect=[1.6, 96]) as probe:
        selected = DeviceSelector().pick_best()
    assert selected['idx'] == 1
    assert probe.call_count == 2


@pytest.mark.parametrize('rate', [16000, 44100, 48000])
def test_silence_timeout_has_same_duration_at_each_capture_rate(rate):
    from interfaces.voice.stt_service import STTService
    count = STTService._silence_frame_limit(rate, 512)
    assert 3.2 <= count * 512 / rate < 3.2 + 512 / rate


def test_bad_transcription_packet_does_not_end_the_connection():
    from interfaces.voice.stt_service import STTService
    async def packets():
        for packet in ['not json', '[]', json.dumps({'channel': {'alternatives': [None]}}),
                       json.dumps({'is_final': True, 'speech_final': True,
                                   'channel': {'alternatives': [{'transcript': 'hello'}]}})]:
            yield packet
    service = object.__new__(STTService)
    service._dg_connection = packets()
    service._is_shutting_down = False
    service._process_transcript = AsyncMock()
    asyncio.run(service._listen_deepgram_results())
    service._process_transcript.assert_awaited_once_with('hello')


@pytest.mark.parametrize('command', [
    'open https://example.com/CaseSensitive', r'open C:\Report.txt',
    'type Mixed Case Text',
])
def test_optional_model_never_rewrites_sensitive_payloads(monkeypatch, command):
    from interfaces.voice.nlp_correction import TranscriptionCorrector
    monkeypatch.setenv('SENTINAL_NEURAL_CORRECTION', '1')
    llm = MagicMock()
    with patch('config.settings.BrainConfig.get_correction_llm', return_value=llm):
        corrector = TranscriptionCorrector()
    assert corrector.correct_text(command) == command
    llm.invoke.assert_not_called()


def test_digital_silence_does_not_force_microphone_rescan():
    from collections import deque
    import numpy as np
    from interfaces.voice.stt_service import DeviceSelector, STTService

    service = object.__new__(STTService)
    service._porcupine = None
    service._local_task = None
    service._manual_until = 0.0
    service._running = True
    service._is_shutting_down = False
    service._vad = MagicMock()
    service._vad.noise_floor = 10.0
    service._vad.is_speech.return_value = False
    service._loop = MagicMock()
    service._task_manager = MagicMock(current_task_id=None)
    service._pre_roll = deque(maxlen=10)
    service._activated = False
    service._speech_count = 0
    service._close_deepgram_session = AsyncMock()
    service._dg_lock = asyncio.Lock()
    service._dg_connection = None
    frames = 0

    async def audio(*_):
        nonlocal frames
        frames += 1
        if frames >= 305:
            service._running = False
        return np.zeros(512, dtype=np.float32)

    async def choose():
        if selector.await_count > 1:
            service._running = False
            return None
        return {'idx': 1, 'sr': 16000, 'name': 'quiet Bluetooth input'}

    service._loop.run_in_executor = AsyncMock(side_effect=audio)
    with patch.object(DeviceSelector, 'pick_best_async', new_callable=AsyncMock) as selector, \
         patch('sounddevice.InputStream'), \
         patch('interfaces.voice.stt_service.asyncio.sleep', new_callable=AsyncMock):
        selector.side_effect = choose
        asyncio.run(service._main_orchestrator())
    assert frames == 305
    assert selector.await_count == 1
