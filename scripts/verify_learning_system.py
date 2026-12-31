"""Live learning smoke: public fetch, real local summary, durable cited retrieval.

Does not approve or activate a production patch. Run from repository root.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentic_core.learning import research
from agentic_core.learning.store import Store


def main():
    directory = Path('logs/learning-verification')
    directory.mkdir(parents=True, exist_ok=True)
    report = {'passed': False, 'scope': 'real public HTTPS source and installed local Ollama; no cloud inference or production activation', 'started': time.time()}
    try:
        url, text, _ = research.fetch('https://docs.ollama.com/api/generate')
        result = research.summarize(url, text)
        store = Store(directory / 'research' / str(time.time_ns()))
        store.finding('verification', url, text, result)
        rows = store.retrieve(result['summary'])
        if not rows or rows[0]['excerpt'] not in text:
            raise RuntimeError('cited retrieval failed')
        report.update(passed=True, source=url, excerpt=result['excerpt'],
                      summary=result['summary'], uncertainty=result['uncertainty'],
                      stored_findings=len(store.rows('findings')),
                      first_pass_field_wer='unverified')
    except Exception as exc:  # noqa: BLE001 - diagnostic boundary; no private request material
        report['error_type'] = type(exc).__name__
        if isinstance(exc, (ValueError, RuntimeError)):
            report['error_reason'] = str(exc)[:250]
    report['seconds'] = round(time.time() - report['started'], 2)
    (directory / 'system.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
