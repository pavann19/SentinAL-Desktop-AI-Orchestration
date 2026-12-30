"""Independent, read-only file postconditions for approved project checks."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path


def artifact_path(root, relative):
    if (not isinstance(relative, str) or not relative or len(relative) > 500
            or Path(relative).is_absolute() or ':' in relative or '\x00' in relative
            or '..' in Path(relative).parts):
        raise ValueError('Expected outputs must use relative paths inside the workspace')
    root = Path(root).resolve(strict=True)
    candidate = root / relative
    if any(part.lower() in {'.git', '.venv', 'venv', 'node_modules', '.ssh'} for part in Path(relative).parts):
        raise PermissionError('Output observation cannot access metadata, dependencies or credentials')
    if candidate.name.lower().startswith('.env') or candidate.suffix.lower() in {'.pem', '.key', '.pfx', '.db', '.sqlite3'}:
        raise PermissionError('Output observation cannot access credentials or databases')
    cursor = candidate
    while cursor != root:
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise PermissionError('Linked output paths are not permitted')
        cursor = cursor.parent
    path = candidate.resolve()
    if not path.is_relative_to(root):
        raise PermissionError('Output is outside the workspace')
    return path


def validate_postconditions(root, conditions):
    if not isinstance(conditions, list) or len(conditions) > 8:
        raise ValueError('At most eight output postconditions are allowed per check')
    for condition in conditions:
        if not isinstance(condition, dict) or condition.get('kind') not in {'file_exists', 'file_absent', 'file_sha256'}:
            raise ValueError('Output postcondition must be file_exists, file_absent or file_sha256')
        artifact_path(root, condition.get('path'))
        if condition['kind'] == 'file_sha256' and (
                not isinstance(condition.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', condition['sha256'])):
            raise ValueError('Expected file hash must be a lowercase SHA256 digest')


def observe_outputs(root, conditions):
    observations = []
    for condition in conditions:
        observation = {'expected': condition, 'verified': False, 'method': 'independent filesystem observation'}
        try:
            path = artifact_path(root, condition['path'])
            try:
                path.stat(follow_symlinks=False)
                exists = True
            except FileNotFoundError:
                exists = False
            observation['exists'] = exists
            if condition['kind'] == 'file_absent':
                observation['verified'] = not exists
            elif path.is_file():
                observation['size_bytes'] = path.stat().st_size
                if condition['kind'] == 'file_exists':
                    observation['verified'] = True
                elif observation['size_bytes'] <= 2_000_000:
                    # Read at most the limit plus one byte even if a file grows during observation.
                    with path.open('rb') as stream:
                        raw = stream.read(2_000_001)
                    if len(raw) <= 2_000_000:
                        observation['sha256'] = hashlib.sha256(raw).hexdigest()
                        observation['verified'] = observation['sha256'] == condition['sha256']
            observation['summary'] = 'Expected output observed' if observation['verified'] else 'Expected output not verified'
        except (ValueError, OSError) as exc:
            observation['summary'] = f'Output observation unavailable: {type(exc).__name__}'
        observations.append(observation)
    return observations
