"""Local recognition and explicitly consented Google recognition. No audio persistence."""
from __future__ import annotations

import base64
import os
import re
import threading
import time
from functools import partial

import httpx
import numpy as np

MAX_SECONDS = 15
MAX_PCM_BYTES = 48000 * 2 * MAX_SECONDS
_local_lock = threading.Lock()
_local_model = None
_credential_lock = threading.Lock()
_credentials = None


def validate_pcm(pcm: bytes, rate: int) -> None:
    if type(rate) is not int or rate not in {8000, 16000, 22050, 24000, 44100, 48000}:
        raise ValueError('Unsupported sample rate')
    if not pcm or len(pcm) % 2 or len(pcm) > rate * 2 * MAX_SECONDS:
        raise ValueError('Audio must be mono 16-bit PCM, at most 15 seconds')


def local_model():
    global _local_model
    # Caller owns _local_lock, so one model and one decode at a time.
    if _local_model is None:
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model
        model_id = os.getenv('SENTINAL_WHISPER_MODEL', 'small.en')
        try:
            cached = download_model(model_id, local_files_only=True)
            _local_model = WhisperModel(cached, device='cpu', compute_type='int8', cpu_threads=4)
        except (OSError, ValueError):
            raise RuntimeError('Local voice model unavailable. Run scripts/prepare_voice_model.py before listening.') from None
    return _local_model


def recognize_local(pcm: bytes, rate: int = 16000) -> dict:
    validate_pcm(pcm, rate)
    audio = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
    if rate != 16000:
        from math import gcd

        from scipy.signal import resample_poly
        divisor = gcd(rate, 16000)
        audio = resample_poly(audio, 16000 // divisor, rate // divisor)
    started = time.monotonic()
    with _local_lock:
        segments, _ = local_model().transcribe(audio, language='en', beam_size=5,
                                              temperature=0, condition_on_previous_text=False,
                                              vad_filter=True, no_speech_threshold=0.6,
                                              hotwords='Jarvis, SentinAL, Chrome, Notepad')
        # faster-whisper returns a lazy generator: consume it on this worker.
        accepted = [segment.text.strip() for segment in segments
                    if segment.no_speech_prob < 0.6 and segment.avg_logprob >= -1.0]
    return {'provider': 'local', 'text': ' '.join(accepted).strip(),
            'request_ms': round((time.monotonic() - started) * 1000, 1),
            'cloud_upload': False}


def _google_headers(project: str) -> dict:
    global _credentials
    import google.auth
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import Request
    with _credential_lock:
        try:
            if _credentials is None:
                _credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'],
                                                       quota_project_id=project)
            if not _credentials.valid:
                _credentials.refresh(partial(Request(), timeout=5))
        except GoogleAuthError:
            raise RuntimeError('Google credentials unavailable; sign in locally again') from None
        return {'Authorization': 'Bearer ' + _credentials.token, 'X-Goog-User-Project': project}


def recognize_google(pcm: bytes, rate: int = 16000, *, consent: bool = False) -> dict:
    # Fail closed BEFORE fetching credentials, constructing a client or uploading.
    if consent is not True:
        raise PermissionError('Explicit consent for this audio clip is required')
    if os.getenv('SENTINAL_GOOGLE_STT_ENABLED', 'false').lower() != 'true':
        raise PermissionError('Google speech recognition is disabled')
    validate_pcm(pcm, rate)
    project = os.getenv('SENTINAL_GOOGLE_PROJECT', '').strip()
    if not re.fullmatch(r'[a-z][a-z0-9-]{4,61}[a-z0-9]', project):
        raise ValueError('Google quota project is not configured')
    # Fixed endpoint: request input cannot redirect audio or bearer credentials.
    endpoint = 'https://eu-speech.googleapis.com/v1/speech:recognize'
    config = {'encoding': 'LINEAR16', 'sampleRateHertz': rate, 'languageCode': 'en-US',
              'audioChannelCount': 1, 'model': 'command_and_search',
              'enableAutomaticPunctuation': True,
              'speechContexts': [{'phrases': ['Jarvis', 'SentinAL'], 'boost': 5}]}
    body = {'config': config, 'audio': {'content': base64.b64encode(pcm).decode()}}
    model = os.getenv('SENTINAL_GOOGLE_STT_MODEL', 'chirp_3')
    if model == 'chirp_3':
        endpoint = f'https://eu-speech.googleapis.com/v2/projects/{project}/locations/eu/recognizers/_:recognize'
        body = {'config': {'explicitDecodingConfig': {'encoding': 'LINEAR16', 'sampleRateHertz': rate,
                                                     'audioChannelCount': 1},
                           'languageCodes': ['en-US'], 'model': model,
                           'features': {'enableAutomaticPunctuation': True},
                           'adaptation': {'phraseSets': [{'inlinePhraseSet': {'phrases': [
                               {'value': 'Jarvis'}, {'value': 'SentinAL'}]}}]}},
                'content': base64.b64encode(pcm).decode()}
    elif model != 'command_and_search':
        raise ValueError('Unsupported Google speech model')
    started = time.monotonic()
    try:
        response = httpx.post(endpoint, headers=_google_headers(project),
                              json=body,
                              timeout=httpx.Timeout(15, connect=5), follow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f'Google speech request failed (HTTP {response.status_code}); audio was not retried')
        results = response.json().get('results', [])
        alternatives = [item['alternatives'][0] for item in results if item.get('alternatives')]
        return {'provider': 'google', 'model': model, 'text': ' '.join(item.get('transcript', '') for item in alternatives).strip(),
                'confidence': min((item.get('confidence', 0.0) for item in alternatives), default=0.0),
                'request_ms': round((time.monotonic() - started) * 1000, 1), 'cloud_upload': True}
    except httpx.HTTPError:
        raise RuntimeError('Google speech network request failed; audio was not retried') from None
