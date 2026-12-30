"""Prepare a relocatable, credential-free copy of installed Python for Sandbox.

Copies interpreter/stdlib and installed dependencies, never user profiles,
application configuration, model caches or the project venv configuration.
No downloads or package installation occur.
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    target = args.output.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise SystemExit('Use a new empty runtime directory; existing files are preserved.')
    base, env = Path(sys.base_prefix), Path(sys.prefix)
    roots = [(base / 'Lib', target / 'Lib'), (base / 'DLLs', target / 'DLLs'),
             (env / 'Lib' / 'site-packages', target / 'Lib' / 'site-packages')]
    entries = []
    for source, destination in roots:
        if not source.exists():
            continue
        for p in source.rglob('*'):
            rel = p.relative_to(source)
            if '__pycache__' in rel.parts or (source == base / 'Lib' and 'site-packages' in rel.parts):
                continue
            if p.is_symlink() or getattr(p, 'is_junction', lambda: False)():
                raise SystemExit('Runtime reparse points are not supported.')
            if p.is_file() and p.name != '.env' and p.suffix.lower() not in {'.key', '.pem', '.db', '.sqlite3'}:
                entries.append((p, destination / rel))
    entries.extend((p, target / p.name) for p in base.iterdir() if p.is_file() and p.suffix.lower() in {'.exe', '.dll', '.zip'})
    size = sum(p.stat().st_size for p, _ in entries)
    if shutil.disk_usage(target).free < size + 2 * 1024**3:
        raise SystemExit('Insufficient free disk for a portable runtime plus 2 GB headroom.')
    manifest = {}
    for source, destination in entries:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        digest = hashlib.sha256()
        with destination.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        manifest[destination.relative_to(target).as_posix()] = digest.hexdigest()
    (target / 'runtime-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    print(json.dumps({'runtime': str(target), 'files': len(manifest), 'bytes': size}))


if __name__ == '__main__':
    main()
