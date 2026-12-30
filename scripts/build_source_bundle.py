"""Create a Windows source distribution with a verifiable manifest and no local secrets."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_TOP = {'agentic_core', 'capabilities', 'config', 'interfaces', 'system_services',
               'telemetry', 'scripts', 'sentinal-ui', 'eval', 'benchmarks', 'tests', 'docs'}
ALLOWED_FILES = {'main.py', 'README.md', 'ROADMAP.md', 'LICENSE', 'CONTAINMENT_ARCHITECTURE.md',
                 'requirements.txt', 'pyproject.toml', '.env.example', 'pytest.ini', 'conftest.py', '.coveragerc'}
EXCLUDED = {'node_modules', '__pycache__', 'dist', 'release', 'data', 'logs', '.git', 'venv',
            '_backups', '_context_packs', '.pytest_cache', 'dev-history', 'planning'}


def allowed(name: str) -> bool:
    path = Path(name)
    if not path.parts or set(path.parts) & EXCLUDED:
        return False
    if path.name.startswith('.env') and path.name != '.env.example':
        return False
    if path.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.log', '.pyc', '.pem', '.key'}:
        return False
    if path.parts[:2] == ('benchmarks', 'results'):
        return False
    return name in ALLOWED_FILES or path.parts[0] in ALLOWED_TOP


def build(output: Path):
    names = set(subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT).decode().split('\0'))
    selected = sorted(name for name in names if name and allowed(name) and (ROOT / name).is_file())
    manifest = {'kind': 'Windows source distribution; Python/Node prerequisites and dependency installation required',
                'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'dirty': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT)), 'files': {}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as bundle:
        for name in selected:
            data = (ROOT / name).read_bytes()
            manifest['files'][name] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            bundle.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
        bundle.writestr('BUNDLE-MANIFEST.json', json.dumps(manifest, indent=2))
    with zipfile.ZipFile(output) as bundle:
        assert set(bundle.namelist()) == set(selected) | {'BUNDLE-MANIFEST.json'}
        for name, item in manifest['files'].items():
            assert hashlib.sha256(bundle.read(name)).hexdigest() == item['sha256']
        assert '.env' not in bundle.namelist() and '.sentinal_token' not in bundle.namelist()
    output.with_suffix('.sha256').write_text(hashlib.sha256(output.read_bytes()).hexdigest() + '\n', encoding='utf-8')
    return {'archive': str(output.resolve()), 'files': len(selected), 'bytes': output.stat().st_size}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    print(json.dumps(build(parser.parse_args().output), indent=2))
