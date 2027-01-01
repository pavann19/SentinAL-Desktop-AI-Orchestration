"""Hearing whole sentences, and answering without a needless wait."""
import asyncio
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from interfaces.voice import listener, tts_service
from interfaces.voice import recognition as rec

FRAMES_PER_SECOND = listener.RATE / listener.FRAME


class Script:
    """Stands in for the neural detector: a list of probabilities, then silence."""

    def __init__(self, *spans):
        self.values = [chance for chance, seconds in spans for _ in range(round(seconds * FRAMES_PER_SECOND))]

    def reset(self):
        pass

    def __call__(self, frame):
        return self.values.pop(0) if self.values else 0.0


def frame(value=0.1):
    return np.full(listener.FRAME, value, np.float32)


def follow(spans, seconds):
    heard = listener.Utterance(Script(*spans))
    return heard, [event for _ in range(round(seconds * FRAMES_PER_SECOND)) if (event := heard.feed(frame()))]


def test_the_first_word_and_a_quiet_ending_are_kept():
    heard, events = follow([(0, 1), (0.9, 1), (0.35, 1)], 3)
    assert events == ["start"]
    assert heard.seconds == pytest.approx(2.6, abs=0.1), "0.6 s before the voice, and all of the quiet ending"


def test_recognition_starts_at_a_pause_and_a_resumed_sentence_continues():
    _, events = follow([(0.9, 1), (0, 0.5), (0.9, 1), (0, 0.5)], 3)
    assert events == ["start", "pause", "resume", "pause"]


@pytest.mark.parametrize(("quiet", "early", "recognising", "over"), [
    (0.5, "open chrome", False, False), (0.8, "open chrome", False, True), (0.8, None, True, False), (0.8, None, False, True),
    (0.8, "remind me to", False, False), (1.9, "remind me to", False, True), (4.1, None, True, True)])
def test_when_a_sentence_is_over(quiet, early, recognising, over):
    heard, _ = follow([(0.9, 1)], 1 + quiet)
    assert heard.is_over(early, recognising) is over


@pytest.mark.parametrize(("text", "unfinished"), [("Remind me to", True), ("Plan my day, um...", True), ("What's the", True), ("Open Chrome.", False), ("Stop", False), ("", False)])
def test_unfinished_sentences(text, unfinished):
    assert listener.sounds_unfinished(text) is unfinished


@pytest.mark.parametrize("rate", [16000, 44100, 48000, 8000])
def test_converted_sound_has_no_clicks_between_pieces(rate):
    moments = np.arange(rate) / rate
    resampler = listener.StreamResampler(rate)
    tone = np.sin(2 * np.pi * 440 * moments).astype(np.float32)
    made = np.concatenate([piece for at in range(0, rate, 512) for piece in resampler.frames(tone[at:at + 512])])
    assert len(made) > 15000
    spectrum = np.abs(np.fft.rfft(made[1000:13800] * np.hanning(12800)))
    peak = int(np.argmax(spectrum))
    others = np.delete(spectrum, range(max(0, peak - 5), peak + 6))
    assert abs(peak * 16000 / 12800 - 440) < 2 and others.max() < spectrum[peak] / 1000


def test_the_neural_detector_ignores_silence_and_noise():
    voice = listener.NeuralVoice()
    rng = np.random.default_rng(1)
    assert max(voice(rng.normal(0, 0.002, listener.FRAME).astype(np.float32)) for _ in range(40)) < 0.5


def service(recognised):
    from interfaces.voice.stt_service import STTService
    made = object.__new__(STTService)
    made._running, made._local_task, made._early, made._manual_until = True, None, None, 0
    made._task_manager = SimpleNamespace(current_task_id=None)
    made.said = []

    async def take(text):
        made.said.append(text)
    made._process_transcript = take
    made.recognised = recognised
    return made


def run(made, spans, seconds, session=False):
    state = SimpleNamespace(get_snapshot=lambda: {"session_active": session})

    async def go():
        with patch.object(rec, "recognize_local", side_effect=made.recognised):
            for _ in range(round(seconds * FRAMES_PER_SECOND)):
                made._follow_voice(frame(), state)
                await asyncio.sleep(0.001)
            if made._local_task:
                await made._local_task
    made._utterance = listener.Utterance(Script(*spans))
    asyncio.run(go())


def test_two_sentences_in_a_row_are_both_heard_in_order():
    answers = iter(["open chrome", "set the volume to 40"])
    made = service(lambda *_: {"text": next(answers)})
    run(made, [(0.9, 1), (0, 1), (0.9, 1)], 4.5)
    assert made.said == ["open chrome", "set the volume to 40"]


def test_a_failed_recognition_does_not_stop_the_listener():
    results = iter([RuntimeError("no model"), {"text": "hello there"}])

    def recognise(*_):
        if isinstance(result := next(results), Exception):
            raise result
        return result
    made = service(recognise)
    run(made, [(0.9, 1), (0, 1), (0.9, 1)], 4.5)
    assert made.said == ["hello there"]


def test_a_voice_is_ignored_while_a_task_runs_outside_a_conversation():
    made = service(lambda *_: {"text": "open chrome"})
    made._task_manager.current_task_id = "busy"
    run(made, [(0.9, 1)], 3)
    assert made.said == []


def test_a_repeating_result_is_recognised_again_with_the_full_window():
    windows = []

    def decode(audio, window):
        windows.append(window)
        repeats = window < 3000
        return [SimpleNamespace(text="Hey Jarvis, " * (30 if repeats else 1), no_speech_prob=0, avg_logprob=-0.1, compression_ratio=20 if repeats else 1)]
    with patch.object(rec, "_decode", side_effect=decode):
        assert rec.recognize_local(b"\1\0" * 16000)["text"] == "Hey Jarvis,"
    assert windows == [1000, 3000]


def test_long_clips_are_not_cut_by_the_short_window():
    with patch.object(rec, "_decode", return_value=[]) as decode:
        rec.recognize_local(b"\1\0" * 16000 * 14)
    assert decode.call_args.args[1] >= 1400


def test_a_long_sentence_starts_with_a_short_phrase_and_loses_no_words():
    text = "Virtual memory lets each program use more space than the PC has, by keeping some of it on disk."
    parts = tts_service.TTSService._sentences(text)
    assert " ".join(parts) == text and len(parts) > 1 and len(parts[0]) <= 50
    assert tts_service.TTSService._sentences("Your monthly instalment is 10,379.") == ["Your monthly instalment is", "10,379."]
    assert tts_service.TTSService._sentences("Opening Chrome.") == ["Opening Chrome."]
    unbroken = "Supercalifragilisticexpialidocious antidisestablishmentarianism everywhere"
    assert tts_service.TTSService._sentences(unbroken) == [unbroken]


def test_a_fixed_phrase_is_made_once_and_kept(tmp_path):
    made = tts_service.TTSService.__new__(tts_service.TTSService)
    made.voice, made.lang_code, made.kokoro = "test", "en-gb", MagicMock()
    made.kokoro.create.return_value = (np.zeros(10, np.float32), 24000)
    with patch("config.paths.DATA_DIR", str(tmp_path)):
        for _ in range(2):
            tts_service.FAST_PHRASE_CACHE.clear()
            samples, rate = made.fixed("One moment.", 1.0)
            assert (len(samples), rate) == (10, 24000)
    tts_service.FAST_PHRASE_CACHE.clear()
    assert made.kokoro.create.call_count == 1


def test_connectors_and_recognition_load_without_the_heavy_libraries():
    code = ("import sys; from config.light_imports import load_first; load_first(); "
            "sys.exit('torch' in sys.modules or 'transformers' in sys.modules or not {'langchain_groq', 'faster_whisper'} <= set(sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], timeout=60, check=False).returncode == 0


def test_the_router_lets_the_connector_load_first():
    from agentic_core import embedding_backend
    order = []
    heavy = SimpleNamespace(SentenceTransformer=lambda *_, **__: order.append("heavy"))
    with patch("config.light_imports.load_first", side_effect=lambda: order.append("light")), patch.dict(sys.modules, {"sentence_transformers": heavy}):
        embedding_backend._TorchBackend()
    assert order == ["light", "heavy"]


def test_every_ai_client_shares_one_connection_pool():
    from agentic_core.agent import _Models
    made = []
    with patch("config.light_imports.chat_groq", return_value=lambda **options: made.append(options) or object()):
        models = _Models()
        for key in ("one", "two"):
            models._client((key, "model"))
    assert made[0]["http_client"] is made[1]["http_client"]


def test_only_the_loading_thread_is_told_the_library_is_missing():
    from config.light_imports import _Without
    finder = _Without("transformers")
    with pytest.raises(ModuleNotFoundError):
        finder.find_spec("transformers")
    other = []
    thread = threading.Thread(target=lambda: other.append(finder.find_spec("transformers")))
    thread.start()
    thread.join()
    assert other == [None]
