"""Source-bound candidate preparation. Generated code is never imported here."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

# First increment: deliberately small data-plane surface. Controllers, privacy,
# activation code, config, frozen evaluations and tests are never model-writable.
EDITABLE = ('agentic_core/command_grammar.py', 'interfaces/voice/nlp_correction.py')
SOURCE_DIRS = ('agentic_core', 'capabilities', 'config', 'interfaces', 'system_services', 'telemetry',
               'benchmarks', 'tests', 'eval', 'scripts', 'sentinal-ui/src', 'sentinal-ui/public')
SOURCE_FILES = ('main.py', 'requirements.txt', 'pytest.ini', 'conftest.py', 'pyproject.toml',
                'sentinal-ui/package.json', 'sentinal-ui/package-lock.json')


def source_files(root):
    root = Path(root).resolve()
    paths = []
    for name in SOURCE_DIRS:
        folder = root / name
        if folder.exists():
            paths.extend(p for p in folder.rglob('*') if p.is_file()
                         and '__pycache__' not in p.parts and p.suffix in {'.py', '.json', '.jsx', '.js', '.css', '.html', '.ps1'}
                         and (name not in {'telemetry', 'benchmarks'} or p.suffix == '.py'))
    paths.extend(root / p for p in SOURCE_FILES if (root / p).is_file())
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('source links are not supported')
        # Windows junctions must not introduce private files into a snapshot.
        if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in [path, *path.parents] if p != root.parent):
            raise ValueError('source reparse points refused')
        if path.stat().st_size > 4_000_000:
            raise ValueError(f'source file exceeds snapshot limit: {path.relative_to(root)}')
    if sum(p.stat().st_size for p in paths) > 50_000_000:
        raise ValueError('source snapshot exceeds 50 MB limit')
    return sorted(set(paths))


def fingerprint(root):
    root = Path(root).resolve()
    h = hashlib.sha256()
    for path in source_files(root):
        h.update(path.relative_to(root).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return h.hexdigest()


def snapshot(store, root):
    root = Path(root).resolve()
    before = fingerprint(root)
    destination = store.root / 'snapshots' / uuid.uuid4().hex
    destination.mkdir(parents=True)
    for path in source_files(root):
        target = destination / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    if fingerprint(root) != before or fingerprint(destination) != before:
        shutil.rmtree(destination)
        raise ValueError('source changed during snapshot')
    store.set('snapshot', {'path': str(destination), 'fingerprint': before, 'root': str(root), 'selected': time.time()})
    store.event('snapshot_selected', before)
    return store.get('snapshot')


def save_candidate(store, proposal):
    selected = store.get('snapshot')
    if not selected:
        raise ValueError('select a source snapshot first')
    if not isinstance(proposal, dict) or set(proposal) != {'rationale', 'metric', 'changes'}:
        raise ValueError('invalid candidate schema')
    if not all(isinstance(proposal[k], str) and 1 <= len(proposal[k]) <= 4000 for k in ('rationale', 'metric')):
        raise ValueError('invalid candidate description')
    changes = proposal['changes']
    if not isinstance(changes, dict) or not 1 <= len(changes) <= len(EDITABLE):
        raise ValueError('invalid changes')
    baseline = Path(selected['path'])
    diff = []
    for name, text in changes.items():
        if name not in EDITABLE or not isinstance(text, str) or len(text.encode()) > 100_000 or '\x00' in text:
            raise ValueError('protected or invalid candidate file')
        # Syntax checking compiles to an in-memory code object; never executes it.
        compile(text, name, 'exec')
        old = (baseline / name).read_text(encoding='utf-8')
        diff.extend(difflib.unified_diff(old.splitlines(True), text.splitlines(True), fromfile='a/' + name, tofile='b/' + name))
    if not diff:
        raise ValueError('empty patch')
    ident = uuid.uuid4().hex
    digest = hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()
    payload = {**proposal, 'snapshot': selected, 'patch_hash': digest, 'diff': ''.join(diff), 'evidence': None}
    with store.db() as db:
        db.execute('INSERT INTO candidates VALUES(?,?,?,?)', (ident, 'proposed', time.time(), json.dumps(payload)))
    # Mirror the proposal in the existing version history; activation is NEVER
    # delegated to its older automatic parameter-promotion mechanism.
    try:
        from agentic_core.improvement_store import improvement_store
        vid = improvement_store.propose('prompt:code-candidate:' + ident, selected['fingerprint'], digest,
                                       proposed_by='local-learning-worker', rationale=proposal['rationale'])
        payload['history_id'] = vid
        update(store, ident, 'proposed', payload)
    except Exception:
        store.event('history_mirror_unavailable', ident)
    return ident


def candidate(store, ident):
    with store.db() as db:
        row = db.execute('SELECT * FROM candidates WHERE id=?', (ident,)).fetchone()
    if not row:
        raise ValueError('candidate not found')
    return {**dict(row), 'payload': json.loads(row['payload'])}


def update(store, ident, state, payload):
    with store.db() as db:
        db.execute('UPDATE candidates SET state=?,payload=? WHERE id=?', (state, json.dumps(payload), ident))
    store.event('candidate_' + state, ident)
    if payload.get('history_id'):
        try:
            from agentic_core.improvement_store import improvement_store
            improvement_store._memory().set_tuning_version_state(
                payload['history_id'], state, evidence_json=json.dumps(payload.get('evidence')),
                decided_ts=time.time())
        except Exception:
            store.event('history_mirror_unavailable', ident)


def sandbox_package(store, ident):
    row = candidate(store, ident)
    if row['state'] not in {'proposed', 'failed'}:
        raise ValueError('candidate is not eligible for testing')
    payload = row['payload']
    if payload.get('metric') != 'fixed voice/routing regression pass rate':
        raise ValueError('unsupported metric')
    directory = store.root / 'candidates' / ident
    directory.mkdir(parents=True, exist_ok=True)
    for kind in ('baseline', 'candidate'):
        destination = directory / kind
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(payload['snapshot']['path'], destination)
    for name, text in payload['changes'].items():
        (directory / 'candidate' / name).write_text(text, encoding='utf-8')
    output = directory / 'results'
    if output.exists():
        archived = directory / ('results-' + uuid.uuid4().hex)
        if not output.resolve().is_relative_to(directory.resolve()) or not archived.resolve().is_relative_to(directory.resolve()):
            raise ValueError('invalid result directory')
        output.rename(archived)
    output.mkdir(exist_ok=True)
    # Runtime must be a separately prepared, relocatable Python distribution
    # with project dependencies; do not map the host venv or user profile.
    runtime = Path(store.get('sandbox_runtime', str(store.root / 'sandbox-runtime'))).resolve()
    if not (runtime / 'python.exe').is_file():
        payload['blocked'] = 'sandbox runtime unavailable: prepare a credential-free portable Python runtime'
        update(store, ident, 'proposed', payload)
        return {'blocked': payload['blocked']}
    runner = Path(__file__).resolve().parents[2] / 'scripts' / 'learning_sandbox_runner.py'
    shutil.copyfile(runner, directory / 'runner.py')
    mappings = [(directory / 'baseline', r'C:\Baseline', True),
                (directory / 'candidate', r'C:\Candidate', True),
                (runtime, r'C:\Runtime', True), (output, r'C:\Results', False)]
    # Only a copy of the fixed runner is mapped, not its parent containing copies.
    trusted = directory / 'runner'
    trusted.mkdir(exist_ok=True)
    shutil.copyfile(runner, trusted / 'runner.py')
    mappings.append((trusted, r'C:\Runner', True))
    xml = '<Configuration><Networking>Disable</Networking><vGPU>Disable</vGPU>'
    xml += '<AudioInput>Disable</AudioInput><VideoInput>Disable</VideoInput>'
    xml += '<ClipboardRedirection>Disable</ClipboardRedirection><PrinterRedirection>Disable</PrinterRedirection>'
    xml += '<MemoryInMB>4096</MemoryInMB><MappedFolders>'
    for host, guest, readonly in mappings:
        xml += f'<MappedFolder><HostFolder>{escape(str(host.resolve()))}</HostFolder><SandboxFolder>{guest}</SandboxFolder><ReadOnly>{str(readonly).lower()}</ReadOnly></MappedFolder>'
    xml += r'</MappedFolders><LogonCommand><Command>C:\Runtime\python.exe C:\Runner\runner.py</Command></LogonCommand></Configuration>'
    wsb = directory / 'verify.wsb'
    wsb.write_text(xml, encoding='utf-8')
    payload['sandbox_path'] = str(wsb)
    payload.pop('blocked', None)
    update(store, ident, 'testing', payload)
    return {'configuration': str(wsb), 'results': str(output)}


def collect_evidence(store, ident):
    row = candidate(store, ident)
    if row['state'] != 'testing':
        raise ValueError('candidate is not testing')
    path = store.root / 'candidates' / ident / 'results' / 'result.json'
    if path.is_symlink() or not path.resolve().is_relative_to((store.root / 'candidates' / ident / 'results').resolve()):
        raise ValueError('linked sandbox evidence refused')
    if not path.is_file() or path.stat().st_size > 100_000:
        raise ValueError('sandbox evidence unavailable')
    evidence = json.loads(path.read_text(encoding='utf-8'))
    required = {'baseline_passed', 'candidate_passed', 'baseline_total', 'candidate_total', 'regressions', 'full_regression', 'metric'}
    if set(evidence) != required or evidence['metric'] != 'fixed voice/routing regression pass rate':
        raise ValueError('invalid evidence schema')
    for k in ('baseline_passed', 'candidate_passed', 'baseline_total', 'candidate_total'):
        if type(evidence[k]) is not int or evidence[k] < 0:
            raise ValueError('invalid evidence counts')
    good = (evidence['baseline_total'] == evidence['candidate_total'] > 0
            and evidence['baseline_passed'] < evidence['candidate_passed'] <= evidence['candidate_total']
            and evidence['regressions'] == [] and evidence['full_regression'] is True)
    payload = row['payload']
    payload['evidence'] = evidence
    payload['evidence_warning'] = 'Guest-produced evidence is review material, not a tamper-proof attestation.'
    update(store, ident, 'ready for review' if good else 'failed', payload)
    return candidate(store, ident)


def approve(store, ident, patch_hash, source_hash):
    row = candidate(store, ident)
    payload = row['payload']
    if row['state'] != 'ready for review' or payload['evidence'] is None:
        raise ValueError('candidate has not passed its evaluation')
    if patch_hash != payload['patch_hash'] or source_hash != payload['snapshot']['fingerprint']:
        raise ValueError('approval fingerprints do not match')
    if fingerprint(payload['snapshot']['root']) != source_hash:
        raise ValueError('source changed; select a new snapshot and re-evaluate')
    payload['approval'] = {'patch_hash': patch_hash, 'source_hash': source_hash, 'at': time.time()}
    update(store, ident, 'approved', payload)
    return candidate(store, ident)


def launch_sandbox(store, ident, *, automatic=False):
    result = sandbox_package(store, ident)
    if 'blocked' in result:
        return result
    executable = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'System32' / 'WindowsSandbox.exe'
    if os.name != 'nt' or not executable.exists():
        row = candidate(store, ident)
        row['payload']['blocked'] = 'Windows Sandbox unavailable'
        update(store, ident, 'proposed', row['payload'])
        return {'blocked': row['payload']['blocked']}
    process = subprocess.Popen([str(executable), result['configuration']])
    row = candidate(store, ident)
    row['payload']['sandbox_process'] = {'pid': process.pid, 'started': time.time(), 'automatic': automatic}
    update(store, ident, 'testing', row['payload'])
    return result
