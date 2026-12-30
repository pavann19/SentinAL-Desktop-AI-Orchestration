"""Repeated live voice trials; measures recognized-text accuracy and backend latency.

Run in a visible terminal while the backend has SENTINAL_VOICE_METRICS=true.
No audio is recorded. Missed wakes become timeouts, not silently dropped trials.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from pathlib import Path

PROMPTS = ["What's the time now?", 'What is the date?', 'What day is it?',
           'hello', 'open Chrome']


def word_errors(reference: str, hypothesis: str) -> tuple[int, int]:
    words = lambda text: re.findall(r"\w+(?:['’]\w+)?", text.casefold())
    ref, hyp = words(reference), words(hypothesis)
    row = list(range(len(hyp) + 1))
    for i, left in enumerate(ref, 1):
        prev, row[0] = row[0], i
        for j, right in enumerate(hyp, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (left != right))
    return row[-1], len(ref)


def summarize(trials: list) -> dict:
    errors = words = 0
    latencies = []
    for trial in trials:
        count, total = word_errors(trial['reference'], trial.get('recognized') or '')
        errors += count
        words += total
        if trial.get('latency_ms') is not None:
            latencies.append(trial['latency_ms'])
    latencies.sort()
    return {'trials': len(trials), 'misses': sum(not t.get('recognized') for t in trials),
            'word_error_rate': errors / words if words else None,
            'response_median_ms': statistics.median(latencies) if latencies else None,
            'response_p95_ms': latencies[max(0, int(0.95 * len(latencies) + 0.999) - 1)] if latencies else None,
            'scope': 'Recognized transcript to response-ready; excludes acoustic onset/STT delay. User reports audibility separately.'}


def read_events(path: Path) -> list:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=Path, default=Path('logs/voice-events.jsonl'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--timeout', type=float, default=45)
    parser.add_argument('--condition', choices=['quiet', 'background-noise', 'reconnect'], required=True)
    parser.add_argument('--device', required=True, help='Human-readable microphone/headset name')
    args = parser.parse_args()
    if args.rounds < 1 or args.timeout <= 0:
        parser.error('rounds and timeout must be positive')
    trials = []
    for _ in range(args.rounds):
        for reference in PROMPTS:
            input(f'Press Enter when ready, then say: Hey Jarvis, {reference}\n')
            start, deadline = time.time(), time.monotonic() + args.timeout
            trial = {'reference': reference, 'recognized': None, 'latency_ms': None}
            while time.monotonic() < deadline:
                events = [r for r in read_events(args.events) if r.get('time', 0) >= start]
                recognized = next((r for r in events if r['stage'] == 'recognized'), None)
                if recognized:
                    trial['recognized'] = recognized['text']
                    response = next((r for r in events if r['stage'] == 'response_ready' and r['trace_id'] == recognized['trace_id']), None)
                    if response:
                        trial['latency_ms'] = (response['monotonic'] - recognized['monotonic']) * 1000
                        break
                time.sleep(0.1)
            trial['audible'] = input('Did you hear the response? [y/n] ').strip().lower() == 'y'
            trials.append(trial)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps({'condition': args.condition, 'device': args.device,
                'summary': summarize(trials), 'trials': trials}, indent=2), encoding='utf-8')
    print(json.dumps(summarize(trials), indent=2))


if __name__ == '__main__':
    main()
