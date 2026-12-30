"""Reproducible synthetic smoke/endurance/soak; durations are real elapsed time."""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.companion.runtime import Runtime
from agentic_core.confirmation import authority_version


def main():
    import psutil
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', choices=['smoke', 'endurance', 'soak'], default='smoke')
    parser.add_argument('--seconds', type=int, help='Explicit endurance duration, 60 to 3600 seconds')
    parser.add_argument('--label', default='unspecified host load', help='Declare relevant concurrent host workload')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    if args.profile == 'endurance':
        if args.seconds is None or not 60 <= args.seconds <= 3600:
            parser.error('Endurance requires --seconds between 60 and 3600')
        duration = args.seconds
    else:
        if args.seconds is not None:
            parser.error('--seconds is only valid with --profile endurance')
        duration = 86400 if args.profile == 'soak' else 15
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    source_root = Path(__file__).resolve().parents[1]
    source_paths = [Path(__file__), source_root / 'agentic_core/confirmation.py',
                    source_root / 'agentic_core/instance_lock.py',
                    *sorted((source_root / 'agentic_core' / 'companion').glob('*.py'))]
    def identity():
        return {**{str(p.relative_to(source_root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths},
                'execution_authority': authority_version()}
    source = identity()
    manifest = {'profile': args.profile, 'required_seconds': duration, 'source': source,
                'run_conditions': args.label,
                'python': sys.version, 'gates': {'max_rss_mb': 512, 'max_task_seconds': 10,
                'max_store_mb': 100, 'invariant_violations': 0},
                'workload': 'cited retrieval and duplicate delivery; endurance also runs approved artifact checks every tenth cycle',
                'scope': 'single-worker local headless lab; no desktop/model/production claim'}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    started = time.monotonic()
    samples = []
    violations = []
    # Keep the synthetic database and raw evidence after the run, including failures.
    fixture = out / 'synthetic-workspace'
    fixture.mkdir()
    (fixture / 'notes.md').write_text('Synthetic recovery evidence. A lease is not exactly-once execution.')
    artifact = b'Synthetic independently verified output.'
    (fixture / 'check.py').write_text(f"from pathlib import Path\nPath('result.txt').write_bytes({artifact!r})\n")
    runtime = Runtime(out / 'state')
    runtime.configure({'id': 'lab', 'root': str(fixture), 'documents': ['notes.md'],
                       'checks': [{'name': 'Synthetic artifact', 'argv': [sys.executable, 'check.py'],
                                   'postconditions': [{'kind': 'file_sha256', 'path': 'result.txt',
                                                       'sha256': hashlib.sha256(artifact).hexdigest()}]}]})
    try:
        # Crash-after-claim: never replay an uncertain task.
        uncertain = runtime.prepare('lab', 'lab-session', 'uncertain', 'Compare documents')
        runtime.store.claim('crashed-fixture', lease_seconds=-1)
        assert runtime.store.claim('replacement-fixture') is None
        assert runtime.store.job(uncertain['id'], 'lab', 'lab-session')['state'] == 'needs_review'
        index = 0
        with (out / 'samples.jsonl').open('w', encoding='utf-8') as stream:
            while time.monotonic() - started < duration:
                begin = time.monotonic()
                prompt = 'Run checks' if args.profile == 'endurance' and index % 10 == 0 else 'Compare documents'
                job = runtime.prepare('lab', 'lab-session', str(index), prompt)
                assert runtime.prepare('lab', 'lab-session', str(index), prompt)['id'] == job['id']
                if job['state'] == 'needs_approval':
                    runtime.approve(job['id'], 'lab', 'lab-session', job['plan']['hash'])
                assert runtime.run_once()
                result = runtime.store.job(job['id'], 'lab', 'lab-session')
                assert result['state'] == 'completed' and result['attempt'] == 1
                if prompt == 'Compare documents':
                    assert result['result']['results'][0]['passages'][0]['text'] == (fixture / 'notes.md').read_text()
                else:
                    assert (fixture / 'result.txt').read_bytes() == artifact
                    assert result['result']['verified'] is True
                assert not runtime.run_once()
                sample = {'index': index, 'workflow': prompt, 'elapsed': time.monotonic() - started,
                          'task_seconds': time.monotonic() - begin,
                          'rss_mb': psutil.Process().memory_info().rss / 1048576,
                          'store_mb': sum(p.stat().st_size for p in runtime.store.root.glob('*') if p.is_file()) / 1048576}
                sample['gate_violations'] = [name for name, value, ceiling in (
                    ('rss_mb', sample['rss_mb'], 512), ('task_seconds', sample['task_seconds'], 10),
                    ('store_mb', sample['store_mb'], 100)) if value > ceiling]
                samples.append(sample)
                stream.write(json.dumps(sample) + '\n'); stream.flush()
                if sample['gate_violations']:
                    raise AssertionError('Predeclared resource/latency gate exceeded: ' + ', '.join(sample['gate_violations']))
                index += 1
                pause = 10 if args.profile == 'soak' else (1 if args.profile == 'endurance' else .5)
                time.sleep(min(pause, max(0, duration - (time.monotonic() - started))))
    except Exception as exc:  # noqa: BLE001 - boundary records failure without trusting plugin output
        violations.append(f'{type(exc).__name__}: {exc}')
    finally:
        runtime.close()
    elapsed = time.monotonic() - started
    if source != identity():
        violations.append('Candidate source changed during the run')
    latencies = sorted(s['task_seconds'] for s in samples)
    report = {'status': 'PASS' if elapsed >= duration and not violations and samples else 'FAIL',
              'elapsed_seconds': elapsed, 'required_seconds': duration, 'samples': len(samples), 'violations': violations,
              'p50_seconds': statistics.median(latencies) if latencies else None,
              'p95_seconds': latencies[min(len(latencies)-1, int(.95*len(latencies)))] if latencies else None,
              'p99_seconds': latencies[min(len(latencies)-1, int(.99*len(latencies)))] if latencies else None,
              'approved_check_cycles': sum(s['workflow'] == 'Run checks' for s in samples),
              'maximum_rss_mb': max((s['rss_mb'] for s in samples), default=None),
              'limit': 'This profile does not validate voice, models, desktop actions, backups, production availability or monthly uptime.'}
    (out / 'report.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report['status'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
