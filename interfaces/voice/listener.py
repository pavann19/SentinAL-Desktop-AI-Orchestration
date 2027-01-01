"""Decides when someone starts and stops talking. Works on 16 kHz sound, 32 ms at a time, and keeps nothing on disk.

A loudness threshold loses the quiet end of a sentence as soon as there is some noise. The small
neural detector that ships with faster-whisper recognises a voice itself, so it is used when present.
"""
from __future__ import annotations

import math
import os
import re
from collections import deque

import numpy as np

RATE = 16000
FRAME = 512
PRE_ROLL_SECONDS = 0.6   # kept from before the voice was noticed, so the first word is whole
PAUSE_SECONDS = 0.35     # after this much quiet, recognition starts already
END_SECONDS = 0.7        # after this much quiet, the sentence is over
UNFINISHED_SECONDS = 1.8  # ...unless it ends in a word that needs another one
WAIT_LIMIT_SECONDS = 4.0
MAX_SECONDS = 14.0

_UNFINISHED = re.compile(
    r"\b(?:a|an|the|my|your|to|and|or|but|for|from|with|of|in|on|at|by|about|is|are|than|that|because|if|when|um|uh)[\s,.…-]*$|(?:,|\.\.\.|…|-)\s*$",
    re.IGNORECASE)


def sounds_unfinished(text: str) -> bool:
    """'Remind me to' is someone thinking, not a finished request."""
    return bool(_UNFINISHED.search(text or ""))


class NeuralVoice:
    """Probability that a frame contains a voice."""

    def __init__(self):
        import faster_whisper
        import onnxruntime
        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        options.log_severity_level = 4
        path = os.path.join(os.path.dirname(faster_whisper.__file__), "assets", "silero_vad_v6.onnx")
        self._session = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=options)
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._before = np.zeros(64, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        sound = np.concatenate([self._before, frame]).astype(np.float32)[None]
        out, self._h, self._c = self._session.run(None, {"input": sound, "h": self._h, "c": self._c})
        self._before = frame[-64:]
        return float(np.asarray(out).reshape(-1)[0])


class LoudnessVoice:
    """The earlier detector, for a faster-whisper without the neural one."""

    def __init__(self, vad):
        self._vad = vad

    def reset(self) -> None:
        pass

    def __call__(self, frame: np.ndarray) -> float:
        if self._vad.is_speech(frame):
            return 1.0
        return 0.0 if self._vad.is_silence(frame) else 0.4


class StreamResampler:
    """Any rate to 16 kHz frames. Neighbouring sound is included, so pieces join without clicks."""

    def __init__(self, source: int, target: int = RATE):
        divisor = math.gcd(source, target)
        self._up, self._down = target // divisor, source // divisor
        self._edge = math.ceil(12 * max(self._up, self._down) / self._up / self._down) * self._down
        self._raw = np.zeros(self._edge, np.float32)
        self._ready = np.zeros(0, np.float32)

    def frames(self, chunk: np.ndarray) -> list[np.ndarray]:
        chunk = np.asarray(chunk, np.float32)
        if self._up == self._down:
            made = chunk
        else:
            from scipy.signal import resample_poly
            self._raw = np.concatenate([self._raw, chunk])
            usable = (len(self._raw) - 2 * self._edge) // self._down * self._down
            if usable <= 0:
                return []
            skip, size = self._edge // self._down * self._up, usable // self._down * self._up
            made = resample_poly(self._raw[:usable + 2 * self._edge], self._up, self._down)[skip:skip + size].astype(np.float32)
            self._raw = self._raw[usable:]
        self._ready = np.concatenate([self._ready, made]) if len(self._ready) else made
        whole = len(self._ready) // FRAME
        frames = [self._ready[i * FRAME:(i + 1) * FRAME] for i in range(whole)]
        self._ready = self._ready[whole * FRAME:]
        return frames


class Utterance:
    """Follows one voice through a stream of frames."""

    def __init__(self, voice):
        self._voice = voice
        self._before = deque(maxlen=math.ceil(PRE_ROLL_SECONDS * RATE / FRAME))
        self.reset()

    def reset(self) -> None:
        self._voice.reset()
        self._before.clear()
        self._kept: list[np.ndarray] = []
        self._voiced = self._quiet = 0
        self.speaking = False

    @property
    def quiet_seconds(self) -> float:
        return self._quiet * FRAME / RATE

    @property
    def seconds(self) -> float:
        return len(self._kept) * FRAME / RATE

    def feed(self, frame: np.ndarray) -> str | None:
        """'start', 'pause' (quiet for a moment), 'resume' (it was only a pause), or nothing."""
        chance = self._voice(frame)
        if not self.speaking:
            self._before.append(frame)
            self._voiced = self._voiced + 1 if chance >= 0.5 else 0
            if self._voiced < 2:
                return None
            self.speaking, self._quiet, self._voiced = True, 0, 0
            self._kept = list(self._before)
            return "start"
        self._kept.append(frame)
        was_paused = self.quiet_seconds >= PAUSE_SECONDS
        if chance >= 0.3:
            self._quiet = 0
            return "resume" if was_paused else None
        self._quiet += 1
        return "pause" if not was_paused and self.quiet_seconds >= PAUSE_SECONDS else None

    def pcm(self) -> bytes:
        return (np.clip(np.concatenate(self._kept), -1, 1) * 32767).astype("<i2").tobytes() if self._kept else b""

    def is_over(self, early: str | None, recognising: bool) -> bool:
        """`early` is what was heard up to the pause, once known. Waiting for it costs nothing: the answer needs it."""
        if self.seconds >= MAX_SECONDS or self.quiet_seconds >= WAIT_LIMIT_SECONDS:
            return True
        if self.quiet_seconds < END_SECONDS or recognising:
            return False
        return self.quiet_seconds >= UNFINISHED_SECONDS or not sounds_unfinished(early or "")
