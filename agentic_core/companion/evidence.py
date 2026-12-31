"""Portable task receipts. Digests detect accidental alteration, not a hostile DB owner."""
import hashlib
import json


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode('utf-8')).hexdigest()


def make_receipt(job, steps, events):
    payload = {'schema': 1, 'kind': 'sentinal-task-receipt',
               'task': {key: job[key] for key in
                        ('id', 'workspace', 'prompt', 'state', 'created', 'updated', 'attempt', 'plan', 'result')},
               'steps': steps, 'events': events,
               'limits': ['Local execution evidence; no production or general task-success claim.',
                          'A digest is not a signature; an actor who can rewrite this receipt can recompute it.',
                          'Process exit and file predicates do not prove arbitrary application correctness.',
                          'Receipts can contain selected document excerpts and captured project-check output.']}
    return {**payload, 'sha256': checksum(payload)}


def verify_receipt(receipt):
    if not isinstance(receipt, dict) or receipt.get('schema') != 1 or receipt.get('kind') != 'sentinal-task-receipt':
        raise ValueError('Unsupported task receipt')
    payload = {key: value for key, value in receipt.items() if key != 'sha256'}
    if checksum(payload) != receipt.get('sha256'):
        raise ValueError('Receipt content hash mismatch')
    task = receipt['task']
    plan = task['plan']
    intact = checksum({key: value for key, value in plan.items() if key != 'hash'}) == plan['hash']
    redacted = any(step['state'] == 'redacted' for step in receipt['steps'])
    if not intact and not redacted:
        raise ValueError('Saved plan content hash mismatch')
    sequences = [step['sequence'] for step in receipt['steps']]
    if sequences != list(range(1, len(sequences) + 1)):
        raise ValueError('Execution-step sequence is incomplete or duplicated')
    if any(step['job'] != task['id'] for step in receipt['steps']):
        raise ValueError('Receipt contains a step from another task')
    return {'status': 'consistent', 'task_id': task['id'], 'state': task['state'],
            'attempts': task['attempt'], 'steps': len(sequences), 'plan_intact': intact,
            'source_content_redacted': redacted, 'execution_verified': bool(task['result'].get('verified')),
            'limitation': 'Consistency check only; not an authenticity, security or correctness attestation.'}
