"""Real read-only benchmark shadow control; no production tuning is activated."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from agentic_core import improvement_engine
    from agentic_core.improvement_store import ImprovementStore
    from agentic_core.memory_hook import MemoryManager
    memory = MemoryManager(db_path=str(args.output / 'shadow.sqlite'))
    store = ImprovementStore(memory)
    # Isolate only feature enable/store. Acceptance criteria remain unchanged.
    improvement_engine.SELF_IMPROVEMENT_ENABLED = True
    improvement_engine._store = lambda: store
    version = store.propose('param:EXECUTOR_MAX_REPLANS', 1, 2,
                            proposed_by='human-requested-shadow-check',
                            rationale='Read-only no-gain control; do not promote without measured improvement.')
    runs = []

    def runner():
        label = 'baseline' if not runs else 'candidate'
        report = args.output / f'{label}.json'
        env = os.environ.copy()
        env['EXECUTOR_MAX_REPLANS'] = '1' if not runs else env['EXECUTOR_MAX_REPLANS']
        result = subprocess.run([sys.executable, '-m', 'benchmarks.run_benchmark', '--task', 'proc_list_plain',
                                 '--repeat', '1', '--output', str(report)], env=env,
                                capture_output=True, text=True, timeout=180, check=False)
        (args.output / f'{label}.log').write_text(result.stdout + result.stderr, encoding='utf-8')
        if result.returncode or not report.exists():
            raise RuntimeError(f'{label} benchmark failed; no promotion evidence')
        data = json.loads(report.read_text(encoding='utf-8'))
        rows = data['results']
        passed = {row['task_id'] for row in rows if row['passed']}
        runs.append({'label': label, 'passed': sorted(passed), 'tasks': len(rows)})
        return len(passed) / len(rows), passed

    evidence = improvement_engine.shadow_eval(version, benchmark_runner=runner)
    decision = improvement_engine.review(version)
    (args.output / 'review.json').write_text(json.dumps({'scope': 'one real read-only process-list benchmark; no-gain control',
        'version': version, 'runs': runs, 'evidence': evidence, 'decision': decision,
        'live_tuning_activated': False}, indent=2), encoding='utf-8')
    memory.close()
    print(decision)
    return 0 if evidence and decision == 'rejected' else 1


if __name__ == '__main__':
    raise SystemExit(main())
