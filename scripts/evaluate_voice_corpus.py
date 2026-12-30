"""Recognition-only corpus check. Cloud requires a separate explicit flag; no OS actions."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from interfaces.voice.recognition import recognize_google, recognize_local
from scripts.voice_field_eval import word_errors


def words(text):
    return re.findall(r"\w+(?:['’]\w+)?", text.casefold())


def evaluate(manifest: Path, provider: str, allow_cloud: bool, output: Path) -> dict:
    if provider != 'local' and not allow_cloud:
        raise PermissionError('Cloud evaluation requires --allow-cloud for this corpus')
    corpus = json.loads(manifest.read_text(encoding='utf-8'))
    if not corpus.get('trials'):
        raise ValueError('Corpus has no trials')
    rows = []
    for trial in corpus['trials']:
        audio_path = (manifest.parent / trial['audio']).resolve()
        with wave.open(str(audio_path), 'rb') as audio:
            if audio.getsampwidth() != 2 or audio.getnchannels() != 1:
                raise ValueError('Corpus audio must be mono 16-bit WAV')
            pcm, rate = audio.readframes(audio.getnframes()), audio.getframerate()
        try:
            result = recognize_local(pcm, rate) if provider == 'local' else recognize_google(pcm, rate, consent=True)
        except (RuntimeError, ValueError) as error:
            result = {'text': '', 'error': type(error).__name__}
        errors, count = word_errors(trial['reference'], result['text'])
        if not count:
            raise ValueError('Reference transcript is empty')
        rows.append({'id': trial['id'], 'reference': trial['reference'], 'condition': trial.get('condition'),
                     'audio_sha256': hashlib.sha256(audio_path.read_bytes()).hexdigest(),
                     'word_errors': errors, 'reference_words': count,
                     'exact_match': words(result['text']) == words(trial['reference']), **result})
        output.parent.mkdir(parents=True, exist_ok=True)
        # Persist partial evidence so an interrupted run cannot become a pass.
        output.write_text(json.dumps({'complete': False, 'rows': rows}, indent=2), encoding='utf-8')
    denominator = sum(row['reference_words'] for row in rows)
    wer = sum(row['word_errors'] for row in rows) / denominator
    report = {'complete': True, 'provider': provider, 'synthetic': corpus.get('synthetic', False),
              'recognizer_model': os.getenv('SENTINAL_WHISPER_MODEL', 'small.en') if provider == 'local'
                  else os.getenv('SENTINAL_GOOGLE_STT_MODEL', 'chirp_3'),
              'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
              'trials': len(rows), 'reference_words': denominator, 'wer': wer,
              'exact_command_accuracy': sum(row['exact_match'] for row in rows) / len(rows),
              'target_wer': 0.001, 'target_established': False,
              'limitation': 'A synthetic or small convenience corpus cannot establish field accuracy.', 'rows': rows}
    latencies = [row['request_ms'] for row in rows if 'request_ms' in row]
    report['median_request_ms'] = statistics.median(latencies) if latencies else None
    output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    return {key: value for key, value in report.items() if key != 'rows'}


def main():
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--provider', choices=['local', 'google'], default='local')
    parser.add_argument('--google-model', choices=['chirp_3', 'command_and_search'], default='chirp_3')
    parser.add_argument('--local-model', choices=['base.en', 'small.en'], default='base.en')
    parser.add_argument('--allow-cloud', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.environ['SENTINAL_GOOGLE_STT_MODEL'] = args.google_model
    os.environ['SENTINAL_WHISPER_MODEL'] = args.local_model
    print(json.dumps(evaluate(args.manifest, args.provider, args.allow_cloud, args.output), indent=2))


if __name__ == '__main__':
    main()
