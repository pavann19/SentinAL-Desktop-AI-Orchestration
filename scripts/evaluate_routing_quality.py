"""Paired grammar ablation on existing frozen test indices; never executes commands."""
import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.router import router

ROOT = Path(__file__).resolve().parents[1]


def score(rows):
    correct = sum(row['expected'] == row['predicted'] for row in rows)
    accepted = [row for row in rows if row['predicted'] != 'UnknownIntent' and not row['ambiguous']]
    accepted_correct = sum(row['expected'] == row['predicted'] for row in accepted)
    per_intent = {}
    for intent in sorted({row['expected'] for row in rows}):
        actual = [row for row in rows if row['expected'] == intent]
        predicted = [row for row in rows if row['predicted'] == intent]
        hits = sum(row['predicted'] == intent for row in actual)
        per_intent[intent] = {'recall': hits / len(actual),
                             'precision': hits / len(predicted) if predicted else None,
                             'support': len(actual)}
    return {'count': len(rows), 'correct': correct, 'accuracy': correct / len(rows),
            'automatic_coverage': len(accepted) / len(rows),
            'accepted_precision': accepted_correct / len(accepted) if accepted else None,
            'per_intent': per_intent, 'rows': rows}


def measure(data):
    rows = []
    for item in data:
        prediction = router.route(item['prompt'])
        rows.append({'prompt': item['prompt'], 'expected': item['expected_intent'],
                     'predicted': prediction['intent'], 'ambiguous': prediction.get('is_ambiguous', False)})
    return score(rows)


def main():
    collections = [
        ('synthetic_test', 'eval/intent_dataset.json', '_evidence/finetuning/split_indices.json'),
        ('massive_test', 'eval/real_world_massive_ood.json', '_evidence/experiments/real_data_split_indices.json'),
        ('out_of_distribution', 'eval/intent_dataset_ood_test.json', None),
    ]
    result = {'scope': 'Existing frozen test sets; previously used in development, not a new blind evaluation',
              'intent_accuracy_target': .99, 'target_established': False, 'datasets': {}}
    for name, dataset_path, split_path in collections:
        dataset_file = ROOT / dataset_path
        data = json.loads(dataset_file.read_text())
        if split_path:
            indices = json.loads((ROOT / split_path).read_text())['test']
            data = [data[index] for index in indices]
        with patch('agentic_core.command_grammar.explicit_intent', return_value=None):
            baseline = measure(data)
        with patch.dict(os.environ, {'SENTINAL_COMMAND_GRAMMAR': 'true'}):
            candidate = measure(data)
        result['datasets'][name] = {'dataset_sha256': hashlib.sha256(dataset_file.read_bytes()).hexdigest(),
                                    'baseline': baseline, 'candidate': candidate}
        print(name, baseline['accuracy'], '->', candidate['accuracy'], flush=True)
    output = ROOT / 'logs/voice-quality-20261020/routing-quality.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
