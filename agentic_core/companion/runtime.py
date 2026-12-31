"""A bounded companion orchestrator with explicit workspace-owned tools."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from agentic_core.confirmation import authority_version
from agentic_core.instance_lock import InstanceLock, WorkerBusy

from .common_apps import common_app
from .models import Models
from .observations import observe_outputs, validate_postconditions
from .processes import OwnedProcess
from .store import LeaseLost, Store, encode, time_limited


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class ConfigurationError(ValueError):
    """Malformed user input, consistently exposed as an API validation error."""


def selected_path(root, relative):
    if (not isinstance(relative, str) or not relative or Path(relative).is_absolute()
            or ':' in relative or '\x00' in relative):
        raise ValueError('Use a relative path within the selected workspace')
    root = Path(root).resolve(strict=True)
    candidate = root / relative
    # Symlinks/junctions must not silently expand the selected source boundary.
    cursor = candidate
    while cursor != root and cursor != cursor.parent:
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise PermissionError('Linked sources are not permitted')
        cursor = cursor.parent
    path = candidate.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise PermissionError('Source is outside the selected workspace or is not a file')
    if any(part.lower() in {'.git', '.venv', 'venv', 'node_modules', '.ssh'} for part in Path(relative).parts):
        raise PermissionError('Dependency, credential and repository metadata paths are excluded')
    if path.name.lower().startswith('.env') or path.suffix.lower() in {'.pem', '.key', '.pfx', '.sqlite3', '.db'}:
        raise PermissionError('Credential and database files cannot be selected')
    if path.stat().st_size > 2_000_000:
        raise ValueError('Selected file exceeds 2 MB')
    return path


_SECRET_NAME = re.compile(r'password|passwd|secret|credential|token|private|apikey|api[_-]key', re.IGNORECASE)


def suggest_documents(root, limit=20, budget=16_000_000):
    """Readable top-level text documents of a new workspace, README first.

    Subfolders and names that suggest secrets are left for the user to add."""
    folder = Path(root)
    if not folder.is_absolute() or not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        if path.suffix.lower() not in {'.txt', '.md', '.rst', '.pdf'} or _SECRET_NAME.search(path.name):
            continue
        try:
            selected_path(folder, path.name)
            stat = path.stat()
        except (OSError, ValueError, PermissionError):
            continue
        found.append((not path.stem.lower().startswith('readme'), -stat.st_mtime, path.name, stat.st_size))
    chosen, total = [], 0
    for _, _, name, size in sorted(found):
        if len(chosen) >= limit or total + size > budget:
            continue
        try:
            passages({'root': str(folder), 'documents': [name]})  # An unreadable PDF would break every question.
        except Exception:
            continue
        chosen.append(name)
        total += size
    return chosen


def child_environment():
    """What a program we start may inherit: never the companion's token or any key."""
    return {k: v for k, v in os.environ.items()
            if not any(s in k.upper() for s in ('TOKEN', 'SECRET', 'PASSWORD', 'API_KEY'))}


def validate_workspace(value):
    if not isinstance(value, dict):
        raise ConfigurationError('Workspace configuration must be an object')
    config = json.loads(encode(value))
    ident = config.get('id', '')
    if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', ident):
        raise ValueError('Workspace ID must contain letters, numbers, underscores or dashes')
    if not isinstance(config.get('root'), str):
        raise ConfigurationError('Workspace root must be an absolute folder path')
    root = Path(config.get('root', ''))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('Select an existing absolute workspace folder')
    config['root'] = str(root.resolve())
    config['name'] = str(config.get('name', ident))[:100]
    documents = config.setdefault('documents', [])
    checks = config.setdefault('checks', [])
    targets = config.setdefault('targets', [])
    if not all(isinstance(items, list) for items in (documents, checks, targets)):
        raise ValueError('Documents, checks and targets must be lists')
    if len(documents) > 20 or len(checks) > 5 or len(targets) > 8:
        raise ValueError('Workspace selection exceeds limits')
    for document in documents:
        path = selected_path(root, document)
        if path.suffix.lower() not in {'.txt', '.md', '.pdf', '.rst'}:
            raise ValueError('Documents must be text, Markdown, RST or PDF')
    for check in checks:
        if not isinstance(check, dict):
            raise ConfigurationError('Each check must be an object')
        argv = check.get('argv')
        if not isinstance(argv, list) or not 2 <= len(argv) <= 20 or not all(isinstance(a, str) and len(a) <= 1000 for a in argv):
            raise ValueError('Checks need a bounded argument list')
        exe = Path(argv[0])
        if not exe.is_absolute() or not exe.is_file() or not re.fullmatch(r'python(?:3(?:\.\d+)?)?(?:\.exe)?', exe.name.lower()):
            raise ValueError('Checks currently support an explicitly selected Python interpreter')
        if argv[1] == '-m':
            if len(argv) < 3 or argv[2] not in {'pytest', 'compileall', 'unittest'}:
                raise ValueError('Only pytest, unittest and compileall modules are supported')
        else:
            script = selected_path(root, argv[1])
            if script.suffix.lower() != '.py':
                raise ValueError('Check scripts must be selected Python files')
        timeout = check.get('timeout', 30)
        if type(timeout) not in {int, float} or not math.isfinite(timeout) or not 1 <= timeout <= 120:
            raise ValueError('Check timeout must be a finite number between 1 and 120 seconds')
        check['timeout'] = float(timeout)
        check['name'] = str(check.get('name', 'Project check'))[:100]
        validate_postconditions(root, check.setdefault('postconditions', []))
    for target in targets:
        if not isinstance(target, dict):
            raise ConfigurationError('Each target must be an object')
        kind = target.get('kind')
        if kind == 'file':
            file = selected_path(root, target.get('path'))
            if file.suffix.lower() not in {'.txt', '.md', '.rst', '.pdf', '.csv', '.json', '.png', '.jpg', '.jpeg',
                                           '.docx', '.xlsx', '.pptx', '.odt', '.ods'}:
                raise ValueError('File targets must be supported documents or images, not scripts or shortcuts')
        elif kind == 'url':
            if not isinstance(target.get('url'), str) or len(target['url']) > 2000:
                raise ValueError('Workspace page URL must be a bounded string')
            url = urlparse(target.get('url', ''))
            if url.scheme != 'https' or not url.hostname or url.username or url.password:
                raise ValueError('Workspace pages must be credential-free HTTPS URLs')
        elif kind == 'app':
            if not isinstance(target.get('path'), str):
                raise ValueError('Application path must be a string')
            exe = Path(target.get('path', ''))
            if not exe.is_absolute() or not exe.is_file() or exe.suffix.lower() != '.exe':
                raise ValueError('Select an application executable explicitly')
            if exe.stem.lower() in {'cmd', 'powershell', 'pwsh', 'wscript', 'cscript', 'mshta', 'rundll32', 'reg', 'python', 'pythonw'}:
                raise ValueError('Command interpreters are not application targets')
        else:
            raise ValueError('Target kind must be app, file or url')
    ai = config.setdefault('ai', {})
    if not isinstance(ai, dict):
        raise ConfigurationError('AI configuration must be an object')
    mode = ai.setdefault('mode', 'hybrid')
    if not isinstance(mode, str) or mode not in {'offline', 'hybrid', 'cloud'}:
        raise ValueError('AI mode must be offline, hybrid or cloud')
    for key in ('share_content', 'prefer_cloud'):
        if type(ai.setdefault(key, False)) is not bool:
            raise ValueError('Model sharing settings must be booleans')
    for key in ('local_model', 'cloud_model'):
        if not isinstance(ai.setdefault(key, ''), str) or len(ai[key]) > 200:
            raise ValueError('Model names must be strings of at most 200 characters')
    for key in ('daily_budget_usd', 'input_usd_per_million', 'output_usd_per_million'):
        amount = ai.setdefault(key, 0)
        if type(amount) not in {int, float} or not 0 <= amount <= 1000:
            raise ValueError('Invalid model budget or price')
    config.setdefault('proactive', False)
    if type(config['proactive']) is not bool:
        raise ValueError('Proactive selection must be a boolean')
    return config


def source_version(config):
    files = {}
    started = time.monotonic()
    project_bytes = 0

    def fingerprint(path, *, executable=False):
        nonlocal project_bytes
        size = path.stat().st_size
        if executable and size > 256_000_000:
            raise ValueError('Selected executable exceeds the 256 MB snapshot limit')
        if not executable:
            project_bytes += size
            if project_bytes > 32_000_000:
                raise ValueError('Project source snapshot exceeds 32 MB')
        checksum = hashlib.sha256()
        total = 0
        with path.open('rb') as stream:
            while block := stream.read(1_048_576):
                total += len(block)
                if time.monotonic() - started > 5 or total > (256_000_000 if executable else 2_000_000):
                    raise ValueError('Source snapshot exceeded its size or five-second preparation budget')
                checksum.update(block)
        return checksum.hexdigest()

    names = set(config['documents']) | {t['path'] for t in config['targets'] if t['kind'] == 'file'}
    for check in config['checks']:
        executable = Path(check['argv'][0])
        files[str(executable)] = fingerprint(executable, executable=True)
        if check['argv'][1] != '-m':
            names.add(check['argv'][1])
    for target in config['targets']:
        if target['kind'] == 'app':
            files[target['path']] = fingerprint(Path(target['path']), executable=True)
    for name in sorted(names):
        files[name] = fingerprint(selected_path(config['root'], name))
    # Check execution can import project files; pin the bounded source tree as well.
    if config['checks']:
        for base, directories, filenames in os.walk(config['root'], followlinks=False):
            if time.monotonic() - started > 5:
                raise ValueError('Project source discovery exceeded its five-second budget')
            directories[:] = [d for d in directories if d.lower() not in {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '_evidence', 'data', 'logs', 'memory', 'release', 'dist', 'build', 'tmp', 'output', 'release-companion', '.cache'}
                              and not Path(base, d).is_symlink() and not (hasattr(Path(base, d), 'is_junction') and Path(base, d).is_junction())]
            for name in filenames:
                if Path(name).suffix.lower() in {'.py', '.toml', '.ini', '.cfg'}:
                    relative = str(Path(base, name).relative_to(config['root']))
                    files[relative] = fingerprint(selected_path(config['root'], relative))
                    if len(files) > 2000:
                        raise ValueError('Project source snapshot exceeds 2000 files')
    return digest({'config': config, 'files': files, 'authority': authority_version()})


def passages(config):
    result = []
    total = 0
    for name in config['documents']:
        path = selected_path(config['root'], name)
        raw = path.read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        if path.suffix.lower() == '.pdf':
            from pypdf import PdfReader
            reader = PdfReader(path)
            if reader.is_encrypted or len(reader.pages) > 100:
                raise ValueError('PDF must be unencrypted and at most 100 pages')
            sections = [(number + 1, (page.extract_text() or '')[:20000]) for number, page in enumerate(reader.pages)]
        else:
            sections = [(None, raw.decode('utf-8', errors='replace'))]
        for page, text in sections:
            for start in range(0, len(text), 1600):
                chunk = text[start:start + 1600]
                if not chunk.strip():
                    continue
                total += len(chunk)
                if len(result) >= 50 or total > 60000:
                    return result
                result.append({'id': f'P{len(result) + 1}', 'source': name, 'page': page,
                               'line': text[:start].count('\n') + 1, 'text': chunk, 'sha256': checksum})
    return result


def desktop_available():
    if os.name != 'nt':
        return False
    import ctypes
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    user32.SwitchDesktop.argtypes = [ctypes.c_void_p]
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    handle = user32.OpenInputDesktop(0, False, 0x0100)
    if not handle:
        return False
    try:
        return bool(user32.SwitchDesktop(handle))
    finally:
        user32.CloseDesktop(handle)


class Runtime:
    def __init__(self, root, *, models=None, opener=None, session_available=None):
        self.store = Store(root)
        self.models = models or Models(self.store)
        self.opener = opener or self.open_target
        self.session_available = session_available or desktop_available
        self.owner = uuid.uuid4().hex
        self.stop_event = threading.Event()
        self.thread = None
        self.deadline = None
        self.execution_lock = threading.Lock()
        self.supervisor_errors = 0
        self.last_error_class = None

    def configure(self, config):
        config = validate_workspace(config)
        try:
            old = self.store.workspace(config['id'])
        except KeyError:
            old = None
        if old:
            removed = set(old['documents']) if old['root'] != config['root'] else set(old['documents']) - set(config['documents'])
            for source in removed:
                self.store.forget_source(config['id'], source)
        self.store.save_workspace(config)
        return config

    def prepare(self, workspace, session, key, prompt):
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 2000:
            raise ValueError('Command must be between 1 and 2000 characters')
        if not isinstance(session, str) or not 8 <= len(session) <= 100:
            raise ValueError('Conversation identifier must be between 8 and 100 characters')
        if not isinstance(key, str) or not 1 <= len(key) <= 100:
            raise ValueError('Idempotency key must be between 1 and 100 characters')
        request_hash = digest({'prompt': prompt, 'workspace': workspace})
        existing = self.store.existing_request(workspace, session, key, request_hash)
        if existing:
            return existing
        config = self.store.workspace(workspace)
        version = source_version(config)
        lower = prompt.lower().strip()
        request = re.sub(r'^(?:(?:please|can you|could you|would you)\s+)+', '', lower)
        actions = []
        if re.search(r"\b(?:don't|do not|never)\b", lower):
            actions = [{'tool': 'clarify', 'summary': 'No action was authorized from this negative or qualified request. '
                        'Use a clear request for selected checks, documents or workspace targets.'}]
        elif re.search(r'\b(explain|show)\b.*\b(failure|failures|error)\b', lower):
            actions = [{'tool': 'followup', 'query': prompt}]
        elif re.search(r'\b(where did|where i|where we|last session|where.*stop)\b', lower):
            actions = [{'tool': 'brief'}]
        elif re.match(r'(resume|continue)\b', request):
            actions = [{'tool': 'brief'}]
            if config['targets']:
                actions.append({'tool': 'open', 'targets': config['targets']})
            if config['documents']:
                actions.append({'tool': 'documents', 'query': prompt})
            if config['checks']:
                actions.append({'tool': 'checks', 'checks': config['checks']})
        elif re.search(r'\b(compare|papers|documents|research note|find.*notes|find.*files)\b', lower):
            actions = [{'tool': 'documents', 'query': prompt}]
        elif re.match(r'(run|check|test)\b', request):
            actions = [{'tool': 'checks', 'checks': config['checks']}]
        elif re.match(r'(open|prepare)\b.*\b(workspace|apps|project)\b', request):
            actions = [{'tool': 'open', 'targets': config['targets']}]
        elif re.match(r'open\s+', request):
            query = re.sub(r'^open\s+', '', request).strip(' .!?')
            # Nothing reviews this before it opens, so a match needs the whole name or
            # at least three characters of it.
            names = [((Path(t['path']).stem if t['kind'] != 'url' else urlparse(t['url']).netloc).lower(), t)
                     for t in config['targets']]
            # A listed target named exactly wins, then a common app, then part of a listed name.
            targets = [target for name, target in names if query and query == name]
            if not targets and (common := common_app(query)):
                targets = [common]
            if not targets and len(query) >= 3:
                targets = [target for name, target in names if query in name]
            if not targets:
                raise PermissionError('No listed application, file or page matches, and it is not a common app '
                                      'installed here. Add it in workspace settings first.')
            actions = [{'tool': 'open', 'targets': targets}]
        else:
            # Open-ended conversation/reasoning has no tool-authority channel.
            if not config['ai'].get('local_model') and not config['ai'].get('cloud_model'):
                actions = [{'tool': 'clarify', 'summary': 'No action was executed. I can compare selected documents, '
                            'prepare your workspace, resume your project or run selected checks after approval. '
                            'Select a model in workspace settings for other questions.'}]
            else:
                context = passages(config)[:6]
                for entry in self.store.memories(workspace)[:4]:
                    context.append({'id': f'P{len(context) + 1}', 'source': 'memory:' + entry['id'],
                                    'page': None, 'line': 1, 'text': entry['content'][:2000],
                                    'sha256': digest(entry['content'])})
                preview = self.models.preview(config, prompt, context)
                actions = [{'tool': 'answer', 'preview': preview, 'passages': context}]
        if any(a['tool'] == 'documents' for a in actions) and (
                config['ai'].get('local_model') or config['ai'].get('cloud_model')):
            evidence = passages(config)
            chosen = []
            for name in config['documents']:
                chosen.extend(next(([p] for p in evidence if p['source'] == name), []))
            chosen += [p for p in evidence if p not in chosen][:max(0, 8 - len(chosen))]
            preview = self.models.preview(config, prompt, chosen)
            index = next(i for i, a in enumerate(actions) if a['tool'] == 'documents')
            actions.insert(index + 1, {'tool': 'answer', 'preview': preview, 'passages': chosen})
        now = time.time()
        if source_version(self.store.workspace(workspace)) != version:
            raise PermissionError('Workspace/source changed during preparation; prepare again')
        plan = {'actions': actions, 'version': version, 'expires': now + 300,
                # Opening a listed target needs no review: the user chose it in the
                # workspace, and it can only be a program, document or https page.
                'requires_approval': any(a['tool'] == 'checks' or
                                         (a['tool'] == 'answer' and a['preview']['cloud']) for a in actions),
                'scope': workspace, 'schema': 1}
        plan['hash'] = digest(plan)
        return self.store.submit(workspace, session, key, prompt, plan, request_hash)

    def approve(self, ident, workspace, session, plan_hash):
        job = self.store.job(ident, workspace, session)
        if job['plan']['version'] != source_version(self.store.workspace(workspace)):
            raise PermissionError('Workspace or source changed; prepare a new task')
        self.store.approve(ident, workspace, session, plan_hash)
        return self.store.job(ident, workspace, session)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.loop, name='SentinAL-companion', daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)

    def loop(self):
        next_scan = time.monotonic() + 60
        while not self.stop_event.is_set():
            try:
                if not self.run_once():
                    self.stop_event.wait(.25)
                if time.monotonic() >= next_scan:
                    next_scan = time.monotonic() + 60
                    for config in self.store.workspaces():
                        if config['proactive']:
                            try:
                                self.scan(config['id'])
                            except Exception as exc:
                                self.supervisor_errors += 1
                                self.last_error_class = type(exc).__name__
            except Exception as exc:
                self.supervisor_errors += 1
                self.last_error_class = type(exc).__name__
                # A bad workspace must not kill the supervisor or trigger rapid retries.
                self.stop_event.wait(1)

    def run_once(self):
        # API tests and supervisors must not share mutable deadlines or an owner concurrently.
        if not self.execution_lock.acquire(blocking=False):
            return False
        try:
            try:
                with InstanceLock(self.store.root / 'execution.lock'):
                    return self._run_once()
            except WorkerBusy:
                return False
        finally:
            self.execution_lock.release()

    def validate_plan(self, job):
        plan = job['plan']
        if digest({key: value for key, value in plan.items() if key != 'hash'}) != plan['hash']:
            raise PermissionError('Saved plan integrity check failed; prepare a fresh task')
        config = self.store.workspace(job['workspace'])
        if source_version(config) != plan['version']:
            raise PermissionError('Workspace/source changed; prepare a fresh task')
        return config

    def _run_once(self):
        job = self.store.claim(self.owner)
        if not job:
            return False
        results = []
        self.deadline = time.monotonic() + 180
        state = 'completed'
        try:
            config = self.validate_plan(job)
            if time_limited(job['plan']) and time.time() >= job['plan']['expires']:
                raise PermissionError('This request expired before it ran; ask again')
            for action in job['plan']['actions']:
                self.guard(job)
                self.validate_plan(job)
                sequence = self.store.begin_step(job['id'], self.owner, action['tool'], digest(action))
                result = self.execute(job, config, action)
                results.append(result)
                self.store.complete_step(job['id'], self.owner, sequence, result)
                self.store.checkpoint(job['id'], self.owner, results)
                if result.get('status') == 'needs_review':
                    state = 'needs_review'
                if result.get('status') in {'failed', 'blocked', 'cancelled'}:
                    state = result['status']
                    break
            if state != 'cancelled':
                self.guard(job)
        except LeaseLost:
            # A stale worker never overwrites the successor/reconciliation record.
            self.store.reconcile()
            return True
        except InterruptedError:
            state = 'cancelled'
        except PermissionError as exc:
            state = 'blocked'
            results.append({'tool': 'policy', 'summary': str(exc), 'verified': False})
        except Exception as exc:
            state = 'failed'
            results.append({'tool': 'runtime', 'summary': f'{type(exc).__name__}: task could not finish; inspect configuration.', 'verified': False})
        recorded = [step['result'] for step in self.store.steps(job['id'])
                    if step['tool'] == 'check' and step['state'] == 'recorded']
        if recorded and not any(result.get('checks') for result in results):
            results.append({'tool': 'checks', 'status': 'partial', 'verified': False, 'checks': recorded,
                            'summary': 'Checks recorded before interruption:\n' +
                            '\n'.join(f"{item['name']}: {item['status']}" for item in recorded)})
        summary = '\n\n'.join(r.get('summary', '') for r in results) or 'Task stopped before completion.'
        outcome = {'summary': summary, 'results': results, 'verified': state == 'completed' and
                   all(r.get('verified', False) for r in results)}
        # Subcheck receipts remain available even when their enclosing action was interrupted.
        try:
            self.store.finish(job['id'], self.owner, state, outcome)
        except LeaseLost:
            self.store.reconcile()
        return True

    def guard(self, job):
        if self.stop_event.is_set() or self.store.cancelled(job['id']):
            raise InterruptedError('Task cancelled')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError('Task exceeded its three-minute execution budget')
        if not self.store.heartbeat(job['id'], self.owner):
            raise LeaseLost('Task lease lost')

    def execute(self, job, config, action):
        tool = action['tool']
        if tool == 'clarify':
            return {'tool': tool, 'summary': action['summary'], 'status': 'needs_review',
                    'verified': False, 'method': 'deterministic clarification; no execution authority'}
        if tool == 'brief':
            memory = [m for m in self.store.memories(config['id']) if m['category'] in {'task', 'project'}][:5]
            return {'tool': tool, 'summary': '\n'.join(m['content'] for m in memory) or 'This workspace has no recorded work sessions yet.',
                    'verified': bool(memory) and all(m['verified'] for m in memory),
                    'evidence': [m['id'] for m in memory], 'method': 'recorded context; user corrections remain unverified'}
        if tool == 'followup':
            history = self.store.jobs(job['workspace'], job['session'])
            def recorded_checks(candidate):
                receipts = [s['result'] for s in self.store.steps(candidate['id'])
                            if s['tool'] == 'check' and s['state'] == 'recorded']
                return receipts or [c for r in candidate['result'].get('results', []) for c in r.get('checks', [])]
            previous = next((j for j in history if j['id'] != job['id'] and recorded_checks(j)), None)
            checks = [c for c in recorded_checks(previous) if c.get('status', '') == 'failed' or c['returncode'] != 0] if previous else []
            words = {'first': 0, 'second': 1, 'third': 2}
            index = next((i for word, i in words.items() if word in action['query'].lower()), 0)
            if index >= len(checks):
                return {'tool': tool, 'summary': 'No matching recorded failure in this conversation. Run the selected checks first.', 'verified': False}
            item = checks[index]
            reason = item.get('reason') or 'Recorded nonzero process exit'
            return {'tool': tool, 'summary': f"{item['name']} exited with code {item['returncode']}.\n"
                    f"Recorded failure: {reason}\n{item['output']}",
                    'verified': True, 'source_job': previous['id'], 'method': 'retrieved check evidence; not a new execution'}
        if tool == 'documents':
            items = passages(config)
            terms = set(re.findall(r'\w{3,}', action['query'].lower()))
            ranked = sorted(items, key=lambda p: -len(terms & set(re.findall(r'\w+', p['text'].lower()))))
            # Preserve breadth across documents before adding further excerpts.
            chosen = []
            for source in config['documents']:
                match = next((p for p in ranked if p['source'] == source), None)
                if match:
                    chosen.append(match)
            chosen += [p for p in ranked if p not in chosen][:max(0, 8 - len(chosen))]
            summary = '\n\n'.join(f"[{p['id']}] {p['source']} · " +
                                  (f"page {p['page']}" if p['page'] else f"line {p['line']}") + '\n' + p['text'] for p in chosen)
            return {'tool': tool, 'summary': summary or 'No readable passages in the selected documents.',
                    'passages': chosen, 'verified': bool(chosen), 'method': 'source excerpts; no model synthesis'}
        if tool == 'answer':
            text = self.models.answer(config, action['preview'])
            cited = set(re.findall(r'\[(P\d+)\]', text))
            available = {p['id'] for p in action['passages']}
            if cited - available:
                raise ValueError('Model invented a passage identifier')
            return {'tool': tool, 'summary': text, 'verified': False, 'method': 'model-generated; claims unverified',
                    'provider': action['preview']['provider'], 'model': action['preview']['model'],
                    'passages': [p for p in action['passages'] if p['id'] in cited]}
        if tool == 'checks':
            if not action['checks']:
                return {'tool': tool, 'status': 'blocked', 'summary': 'Select a bounded project check in workspace setup.', 'verified': False}
            checks = []
            for check in action['checks']:
                self.guard(job)
                self.validate_plan(job)
                sequence = self.store.begin_step(job['id'], self.owner, 'check', digest(check))
                receipt = self.run_check(job, config, check)
                self.store.complete_step(job['id'], self.owner, sequence, receipt)
                checks.append(receipt)
                if receipt['status'] == 'cancelled':
                    break
            state = 'cancelled' if any(c['status'] == 'cancelled' for c in checks) else (
                'failed' if any(c['status'] != 'passed' for c in checks) else 'completed')
            return {'tool': tool, 'checks': checks, 'verified': state == 'completed', 'status': state,
                    'summary': '\n'.join(f"{c['name']}: {c['status']} (exit {c['returncode']})\n{c['output']}" +
                                         (f"\n{c['reason']}" if c['reason'] else '') for c in checks)}
        if tool == 'open':
            if not action['targets']:
                return {'tool': tool, 'status': 'blocked', 'summary': 'Select applications, files or pages in workspace setup.', 'verified': False}
            if not self.session_available():
                raise PermissionError('An unlocked interactive desktop session is required')
            opened = []
            for target in action['targets']:
                self.guard(job)
                self.validate_plan(job)
                if not self.session_available():
                    raise PermissionError('Interactive desktop became unavailable')
                sequence = self.store.begin_step(job['id'], self.owner, 'open_target', digest(target))
                receipt = self.opener(config, target)
                self.store.complete_step(job['id'], self.owner, sequence, receipt)
                opened.append(receipt)
            verified = all(r.get('verified') for r in opened)
            return {'tool': tool, 'verified': verified, 'targets': opened,
                    'status': 'completed' if verified else 'needs_review',
                    'summary': '\n'.join(r['summary'] for r in opened)}
        raise PermissionError('Tool not allowed')

    def run_check(self, job, config, check):
        # The user selected project code executes with their account, not an OS sandbox.
        # Only launch this approved child; cancellation never targets unrelated processes.
        env = child_environment()
        env.update(SENTINAL_OFFLINE='1', SENTINAL_DATA_DIR=str(self.store.root / 'check-data'), PYTHONUTF8='1')
        output = bytearray()
        overflow = threading.Event()
        reader_failed = threading.Event()
        started = time.monotonic()
        status, reason = 'passed', ''
        with OwnedProcess(check['argv'], cwd=config['root'], env=env) as owned:
            process = owned.process

            def drain():
                try:
                    while True:
                        block = os.read(process.stdout.fileno(), 8192)
                        if not block:
                            break
                        remaining = 65536 - len(output)
                        output.extend(block[:remaining])
                        if len(block) > remaining:
                            overflow.set()
                            break  # Bounded pipe backpressure until the controller terminates the job.
                except (OSError, ValueError):
                    reader_failed.set()

            reader = threading.Thread(target=drain, name='SentinAL-check-output', daemon=True)
            reader.start()
            deadline = time.monotonic() + check['timeout']
            try:
                # Completion belongs to the owned tree, not just a launcher PID.
                # Windows console/launcher descendants may still be shutting down.
                while process.poll() is None or owned.remaining_children():
                    self.guard(job)
                    if time.monotonic() >= deadline or overflow.is_set():
                        status, reason = 'failed', 'Check exceeded time or output limit'
                        break
                    time.sleep(.02)
            except InterruptedError:
                status, reason = 'cancelled', 'Stop requested; owned processes were terminated; prior effects are not undone'
            except TimeoutError:
                status, reason = 'failed', 'Task execution budget exceeded; owned processes were terminated'
            finally:
                owned.close()
                reader.join(timeout=3)
                process.stdout.close()
            if reader.is_alive() or reader_failed.is_set():
                status, reason = 'failed', 'Captured output could not be completely observed'
            elif overflow.is_set():
                status, reason = 'failed', 'Check exceeded the 64 KiB captured-output limit'
            elif process.returncode != 0 and status == 'passed':
                status, reason = 'failed', 'Check process exited with a nonzero code'
            observations = observe_outputs(config['root'], check.get('postconditions', [])) if status == 'passed' else []
            if status == 'passed' and any(not item['verified'] for item in observations):
                status, reason = 'failed', 'Process exited successfully but an independent output postcondition failed'
            return {'name': check['name'], 'returncode': process.returncode,
                    'output': bytes(output).decode('utf-8', errors='replace'), 'status': status, 'reason': reason,
                    'output_bytes': len(output), 'output_truncated': overflow.is_set(),
                    'duration_seconds': time.monotonic() - started,
                    'argv_hash': digest(check['argv']), 'verified': status == 'passed',
                    'postconditions': observations,
                    'containment': 'windows-job-kill-on-close' if os.name == 'nt' else 'posix-process-group',
                    'observed': 'child process exit and bounded captured output; not application-level correctness'}

    @staticmethod
    def open_target(config, target):
        if target['kind'] == 'app':
            process = subprocess.Popen([target['path']], shell=False, env=child_environment())
            time.sleep(.3)
            verified = process.poll() is None
            return {'verified': verified, 'summary': f"{Path(target['path']).name}: " +
                    ('running process observed' if verified else 'launch not independently verified'), 'pid': process.pid}
        target_path = str(selected_path(config['root'], target['path'])) if target['kind'] == 'file' else target['url']
        os.startfile(target_path)
        # A successful launch request is not proof a page/file appeared.
        return {'verified': False, 'summary': f'Open requested: {target_path}. Window/page verification needs review.'}

    def scan(self, workspace):
        config = self.store.workspace(workspace)
        if not config['proactive']:
            return []
        for name in config['documents']:
            try:
                path = selected_path(config['root'], name)
                checksum = hashlib.sha256(path.read_bytes()).hexdigest()
                excerpts = passages({**config, 'documents': [name]})
                preview = excerpts[0]['text'][:450] if excerpts else 'No extractable text is available.'
                self.store.notice(workspace, name, checksum,
                                  f'{name} is available or changed. Source excerpt:\n{preview}\n'
                                  'Suggested next step: compare this source with your selected project notes.')
            except (OSError, ValueError, PermissionError):
                self.store.forget_source(workspace, name)
        return self.store.inbox(workspace)
