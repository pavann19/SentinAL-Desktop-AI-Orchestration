# services/tts_service.py
# Modular Text-to-Speech Service using the Kokoro-ONNX model.
# Features: Natural-sounding offline voice, low-latency playback, and auto-sanitization.
#
# V2.0 Fixes:
#   Fix 2.2 — FAST_PHRASE_CACHE is now LRUCache(maxsize=50) — prevents unbounded memory leak.
#   Fix 2.3 — sd.get_stream().active polling wrapped in try/except RuntimeError.
#              Prevents crash when stream finishes before polling loop starts.
#   Fix 2.4 — Removed `sd.default.device[1] = None` global mutation (thread-unsafe no-op).

import os
import re
import time

import sounddevice as sd
from cachetools import LRUCache
from kokoro_onnx import Kokoro

# ── Configuration ────────────────────────────────────────────────────────────
MODEL_PATH  = os.path.join(os.getcwd(), "data", "models", "kokoro-v1.0.onnx")
VOICES_PATH = os.path.join(os.getcwd(), "data", "models", "voices-v1.0.bin")
# A calm British male voice. Any Kokoro voice works, for example af_heart (US, female).
# The first letter of a voice name is its accent: b is British, a is American.
VOICE_NAME  = os.getenv('SENTINAL_VOICE', 'bm_george')
LANG_CODE   = 'en-gb' if VOICE_NAME.startswith('b') else 'en-us'

# ── Singleton & Cache ─────────────────────────────────────────────────────────
import threading

_tts_instance = None
_tts_init_lock = threading.Lock()  # FIX 5: Prevents race-condition re-init from asyncio.to_thread
_tts_playback_lock = threading.Lock()

# Fix 2.2: Bounded LRU cache (max 50 entries) — replaces unbounded `{}` dict
FAST_PHRASE_CACHE: LRUCache = LRUCache(maxsize=50)
FIRST_PHRASE, LONGEST_PHRASE = 32, 90   # letters


def speak(text: str, speed: float = 1.0, cancel_event=None,
          mode: str = "HQ", pause_duration: float = 0.0):
    """
    Global entry point for the TTS service.
    Initializes the engine ONCE on cold start, then reuses the singleton.
    FIX 5: Lock ensures only one thread initializes — prevents duplicate
    '[SRE] Initializing Kokoro-ONNX TTS' log spam on concurrent calls.
    """
    global _tts_instance
    if _tts_instance is None:
        with _tts_init_lock:
            if _tts_instance is None:  # Double-check inside lock
                _tts_instance = TTSService()
    # sounddevice.play replaces the current stream. Serialize acknowledgement
    # and response playback so one cannot silently cut off the other.
    with _tts_playback_lock:
        if cancel_event is not None and cancel_event.is_set():
            return
        from interfaces.voice import playback_state
        playback_state.begin(text)
        try:
            _tts_instance.speak(text, speed, cancel_event, mode=mode, pause_duration=pause_duration)
        finally:
            playback_state.end()


def warm() -> None:
    """Load the voice and use it once: its first sentence is slow."""
    global _tts_instance
    with _tts_init_lock:
        if _tts_instance is None:
            _tts_instance = TTSService()
    if _tts_instance.kokoro:
        _tts_instance.kokoro.create("Everything is ready.", voice=_tts_instance.voice, speed=1.0, lang=_tts_instance.lang_code)


def keep(phrase: str) -> None:
    """Make a fixed phrase ahead of time, so it plays at once."""
    if _tts_instance is not None and _tts_instance.kokoro:
        _tts_instance.fixed(_tts_instance._sanitize_text(phrase), 1.0)


def stop():
    """Immediately halts any active TTS playback."""
    if _tts_instance is not None:
        _tts_instance.stop()


class TTSService:
    """
    State-of-the-art Text-to-Speech service using the Kokoro-ONNX engine.
    Implements a clean voice output layer with automatic text filtering.
    """

    def __init__(self, model_path=MODEL_PATH, voices_path=VOICES_PATH,
                 lang_code=LANG_CODE, voice=VOICE_NAME):
        """Initializes the Kokoro-ONNX TTS engine."""
        print(f"[SRE] Initializing Kokoro-ONNX TTS (voice='{voice}')...")
        try:
            if not os.path.exists(model_path) or not os.path.exists(voices_path):
                raise FileNotFoundError("Model or voices file not found in data/models/.")
            self.kokoro    = Kokoro(model_path, voices_path)
            self.lang_code = lang_code
            self.voice     = voice
        except Exception as e:
            print(f"[SRE] TTS init failed: {e}")
            self.kokoro = None

    def _sanitize_text(self, text: str) -> str:
        """
        Strips JSON blocks, terminal commands, and Markdown formatting.
        Ensures the assistant only speaks the natural language part.
        """
        # 1. Remove Markdown code blocks
        clean = re.sub(r'```[\s\S]*?```', '', text)

        # 2. Remove JSON arrays/objects
        clean = re.sub(r'\[\s*\{.*\}\s*\]', '', clean, flags=re.DOTALL)
        clean = re.sub(r'\{\s*".*":.*\s*\}', '', clean, flags=re.DOTALL)

        # 3. Remove shell command lines
        lines = clean.split('\n')
        filtered_lines = []
        for line in lines:
            trimmed = line.strip()
            if re.match(r'^(mkdir|cd|npx|npm|pip|python|dir|ls|cls|cmd|copy|move|del|rd)\b',
                        trimmed, re.IGNORECASE):
                continue
            if re.match(r'^[a-zA-Z]:\\|^%USERPROFILE%|^[./\\]', trimmed):
                continue
            filtered_lines.append(line)

        clean = "\n".join(filtered_lines).strip()
        clean = re.sub(r'\n+', ' ', clean)
        return clean

    def speak(self, text: str, speed: float = 1.0, cancel_event=None,
              mode: str = "HQ", pause_duration: float = 0.0):
        """
        Converts text to speech and plays it immediately.
        Filters out system commands and JSON structures before speaking.
        If a cancel_event is provided, actively polls it to interrupt playback.
        """
        if not self.kokoro:
            print("[SRE] TTS speak failed: Engine not initialized.")
            return

        clean_text = self._sanitize_text(text)
        if not clean_text:
            print("[SRE] TTS skipped: natural language part is empty.")
            return

        mode = (mode or "HQ").upper()
        if mode == "FAST":
            clean_text = clean_text.split(".")[0].strip() or clean_text
            speed = max(speed, 1.1)

        print(f"[AUDIT] TTS speaking [{mode}]: \"{clean_text[:80]}...\"")

        sentences = self._sentences(clean_text) if mode not in ("FAST", "FIXED") else [clean_text]
        if len(sentences) > 1:
            self._speak_in_parts(sentences, speed, cancel_event)
            return

        try:
            if mode in ("FAST", "FIXED"):
                samples, sample_rate = self.fixed(clean_text, speed)
            else:
                samples, sample_rate = self.kokoro.create(clean_text, voice=self.voice, speed=speed, lang=self.lang_code)

            if samples is not None and len(samples) > 0:
                print(f"[AUDIT] TTS playing at {sample_rate}Hz")
                try:
                    # Fix 2.4: Removed `sd.default.device[1] = None` — it was a
                    # thread-unsafe global mutation. sd.play() uses system default automatically.
                    sd.play(samples, sample_rate)

                    if cancel_event:
                        # Fix 2.3: Wrapped in try/except RuntimeError — sd.get_stream()
                        # raises RuntimeError if stream already finished before polling starts.
                        try:
                            while sd.get_stream().active:
                                if cancel_event.is_set():
                                    print("[SRE] TTS UI Interrupt received! Aborting hardware stream.")
                                    sd.stop()
                                    break
                                time.sleep(0.05)
                        except RuntimeError:
                            pass  # Stream already finished — normal on short phrases
                    else:
                        sd.wait()

                    if pause_duration > 0:
                        time.sleep(pause_duration)

                except sd.PortAudioError as pa_err:
                    print(f"[SRE] TTS audio device error: {pa_err}")
                    print("[SRE] Ensure speakers/headphones are connected.")
                except Exception as play_err:
                    print(f"[SRE] TTS playback failed: {play_err}")

        except Exception as e:
            print(f"[SRE] TTS generation failed: {e}")

    @staticmethod
    def _sentences(text: str) -> list[str]:
        """Whole sentences, joining very short ones so the voice does not sound clipped."""
        parts: list[str] = []
        for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
            if parts and len(parts[-1]) < 25:
                parts[-1] += " " + sentence
            elif sentence:
                parts.append(sentence)
        # The first sound can only come once its whole piece is made, so the first piece is short. The
        # next one is made while it plays, which takes about 0.7 of its length, so each may be longer.
        pieces, limit = [], FIRST_PHRASE
        for part in parts:
            for piece in TTSService._phrases(part, limit):
                pieces.append(piece)
                limit = max(FIRST_PHRASE, min(LONGEST_PHRASE, TTSService._spoken(piece) * 1.35))
        return pieces

    @staticmethod
    def _spoken(text: str) -> int:
        """Roughly how long it is to say, in letters: "10,379" is a long word."""
        return len(text) + 4 * len(re.findall(r"\d", text))

    @staticmethod
    def _phrases(sentence: str, limit: float) -> list[str]:
        """Break a long sentence where a speaker could breathe."""
        pieces, rest = [], sentence
        while TTSService._spoken(rest) > limit * 1.3:
            marks = [m.end() for m in re.finditer(r"[,;:]\s+", rest)]
            words = [m.start() + 1 for m in re.finditer(
                r"\s(?=(?:and|but|or|because|which|while|when|if|so|than|that|by|with|for|from|to|in|on|at|until|before|after)\s)", rest)]
            words += [m.end() for m in re.finditer(r"\b(?:is|are|was|were|will be|has|have)\s", rest)]
            places = [at for at in (*marks, *words) if at >= 12 and len(rest) - at >= 6]
            near = [at for at in places if TTSService._spoken(rest[:at]) <= limit]
            if not places:
                break
            at = max((m for m in near if m in marks), default=0) or (max(near) if near else min(places))
            pieces.append(rest[:at].strip())
            rest = rest[at:].strip()
            limit = min(LONGEST_PHRASE, TTSService._spoken(pieces[-1]) * 1.35)
        return [*pieces, rest]

    def fixed(self, text: str, speed: float):
        """A phrase that never changes: made once, then kept on this PC."""
        key = (text, speed, self.voice, self.lang_code)
        if key in FAST_PHRASE_CACHE:
            return FAST_PHRASE_CACHE[key]
        import hashlib

        import numpy as np

        from config.paths import DATA_DIR
        path = os.path.join(DATA_DIR, "voice_phrases", hashlib.sha256(repr(key).encode()).hexdigest()[:24] + ".npz")
        try:
            with np.load(path) as saved:
                made = saved["samples"], int(saved["rate"])
        except (OSError, ValueError, KeyError):
            made = self.kokoro.create(text, voice=self.voice, speed=speed, lang=self.lang_code)
            if isinstance(made[0], np.ndarray):
                try:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    np.savez(path, samples=made[0], rate=made[1])
                except OSError as exc:
                    print(f"[SRE] Voice phrase not kept: {type(exc).__name__}")
        FAST_PHRASE_CACHE[key] = made
        return made

    def _speak_in_parts(self, sentences: list[str], speed: float, cancel_event) -> None:
        """Start speaking after the first sentence is ready, preparing the next one meanwhile."""
        from concurrent.futures import ThreadPoolExecutor

        def cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def create(sentence):
            return self.kokoro.create(sentence, voice=self.voice, speed=speed, lang=self.lang_code)

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                upcoming = pool.submit(create, sentences[0])
                for index in range(len(sentences)):
                    samples, sample_rate = upcoming.result()
                    if cancelled():
                        return
                    if index + 1 < len(sentences):
                        upcoming = pool.submit(create, sentences[index + 1])
                    sd.play(samples, sample_rate)
                    ends = time.monotonic() + len(samples) / sample_rate + 0.05
                    while time.monotonic() < ends:
                        if cancelled():
                            sd.stop()
                            return
                        time.sleep(0.03)
        except Exception as e:
            print(f"[SRE] TTS playback failed: {e}")

    def stop(self):
        """Mechanically stops the sounddevice audio playback."""
        print("[SRE] Mechanically aborting TTS playback.")
        sd.stop()


if __name__ == "__main__":
    tts = TTSService()
    test_input = """
    Certainly! I'll set up that React project for you now.
    [{"intent": "WorkspaceAutomationIntent", "target": "mkdir project && cd project && npx create-react-app ."}]
    This process might take a minute depending on your network speed.
    """
    print("\n[Test] Running sanitization & speech verification...")
    tts.speak(test_input)
    print("\n[Test Complete]")
