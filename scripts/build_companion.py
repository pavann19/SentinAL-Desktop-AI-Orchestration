"""Bundle the companion without copying local data, credentials or model weights."""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Create a new isolated build directory; existing folders are refused')
    args = parser.parse_args()
    build_root = args.output.resolve() if args.output else ROOT / 'build'
    build_root.mkdir(parents=True, exist_ok=args.output is None)
    frontend = ROOT / 'sentinal-ui' / 'dist'
    if not (frontend / 'index.html').is_file():
        raise SystemExit('Build the frontend before bundling the companion backend.')
    inputs = [ROOT / 'companion_server.py', ROOT / 'agentic_core' / 'confirmation.py',
              ROOT / 'agentic_core' / 'instance_lock.py',
              *sorted(p for p in frontend.rglob('*') if p.is_file()),
              *sorted((ROOT / 'agentic_core' / 'companion').glob('*.py'))]
    manifest = {'python': sys.version,
                'files': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs},
                'scope': 'lightweight backend; voice dependencies and model weights are not bundled'}
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir',
        '--name', 'sentinal-companion', '--distpath', str(build_root / 'companion-dist'),
        '--workpath', str(build_root / 'companion-work'), '--specpath', str(build_root),
        '--add-data', f'{frontend};ui',
        '--collect-submodules', 'uvicorn', '--hidden-import', 'pypdf',
        '--exclude-module', 'interfaces', '--exclude-module', 'torch',
        '--exclude-module', 'transformers', '--exclude-module', 'numpy',
        str(ROOT / 'companion_server.py')], cwd=ROOT, check=True)
    (build_root / 'companion-dist' / 'sentinal-companion' / 'build-manifest.json').write_text(
        json.dumps(manifest, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
