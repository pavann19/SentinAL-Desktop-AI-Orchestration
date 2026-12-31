"""Compare reasoning on frozen synthetic tasks; no model controls any tools."""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.companion.models import Models
from agentic_core.companion.store import Store

TASKS = [
    ('desktop', 'Explain why an open request is not proof a window appeared.', 'An open request returned successfully. No matching window was observed.'),
    ('documents', 'Compare the recovery approaches using citations.', 'System A blindly retries. System B persists intent and reconciles uncertain effects before retrying.'),
    ('project', 'Explain the recorded second failure and suggest a next step without claiming to execute it.', 'First check passed. Second check failed: expected HTTP 401, received HTTP 200.'),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--local-model')
    parser.add_argument('--cloud-model')
    parser.add_argument('--allow-cloud', action='store_true')
    parser.add_argument('--budget-usd', type=float, default=0)
    parser.add_argument('--input-price', type=float, default=0)
    parser.add_argument('--output-price', type=float, default=0)
    args = parser.parse_args()
    if args.cloud_model and (not args.allow_cloud or args.budget_usd <= 0):
        parser.error('Cloud comparison requires explicit --allow-cloud and a positive --budget-usd')
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    models = Models(Store(out / 'synthetic-state'))
    rows = []
    for mode in ['offline', 'hybrid', 'cloud']:
        config = {'id': 'model-comparison', 'ai': {'mode': mode, 'local_model': args.local_model,
            'cloud_model': args.cloud_model, 'share_content': args.allow_cloud,
            'prefer_cloud': bool(args.allow_cloud and args.cloud_model),
            'daily_budget_usd': args.budget_usd, 'input_usd_per_million': args.input_price,
            'output_usd_per_million': args.output_price}}
        for domain, question, evidence in TASKS:
            begin = time.monotonic()
            row = {'mode': mode, 'domain': domain, 'status': 'BLOCKED'}
            try:
                preview = models.preview(config, question, [{'id': 'P1', 'text': evidence}])
                row.update(status='GENERATED_UNREVIEWED', provider=preview['provider'], model=preview['model'],
                           answer=models.answer(config, preview))
            except Exception as exc:  # noqa: BLE001 - boundary records failure without trusting plugin output
                row['reason'] = type(exc).__name__ + ': model unavailable or request refused'
            row['seconds'] = time.monotonic() - begin
            rows.append(row)
    report = {'tasks': TASKS, 'results': rows, 'quality': 'Manual review required: correctness, grounding, usefulness and refusal behavior.',
              'limits': 'Reasoning-only comparison; does not measure end-to-end desktop success or establish a best model.'}
    (out / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'generated': sum(r['status'] == 'GENERATED_UNREVIEWED' for r in rows),
                      'blocked': sum(r['status'] == 'BLOCKED' for r in rows), 'report': str(out / 'report.json')}))


if __name__ == '__main__':
    main()
