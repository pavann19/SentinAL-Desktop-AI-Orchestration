"""Launch only a synthetic companion workspace for browser/package verification."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_core.companion.runtime import Runtime
from companion_server import create_app


def main():
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', type=int, default=8017)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if root.exists() and not (root / '.synthetic-companion-fixture').exists():
        raise SystemExit('Refusing to reuse a directory without the synthetic fixture marker')
    root.mkdir(parents=True, exist_ok=True)
    (root / '.synthetic-companion-fixture').touch()
    docs = root / 'workspace'
    docs.mkdir(exist_ok=True)
    (docs / 'project-notes.md').write_text('# Synthetic project notes\n\nWe stopped after adding durable task records. '
        'Next: verify restart recovery and immutable plan approval. No real user data is present.\n', encoding='utf-8')
    (docs / 'research.md').write_text('# Research brief\n\nA lease coordinates workers but does not guarantee exactly-once effects. '
        'An interrupted side effect needs reconciliation before retrying.\n', encoding='utf-8')
    (docs / 'check.py').write_text("from pathlib import Path\nPath('result.txt').write_text('Synthetic verified result')\n"
                                 "print('PASS: synthetic workspace check completed')\n", encoding='utf-8')
    runtime = Runtime(root / 'state')
    runtime.configure({'id': 'demo', 'name': 'SentinAL Lab', 'root': str(docs),
        'documents': ['project-notes.md', 'research.md'],
        'checks': [{'name': 'Synthetic workspace check', 'argv': [sys.executable, 'check.py'],
                    'postconditions': [{'kind': 'file_exists', 'path': 'result.txt'}]}],
        'targets': [], 'proactive': True, 'ai': {'mode': 'hybrid'}})
    runtime.scan('demo')
    runtime.store.remember('demo', 'project', 'Continue with restart recovery and approval verification.',
                           'synthetic fixture', ident='synthetic-project-note')
    uvicorn.run(create_app(root / 'state', 'synthetic-browser-token', runtime=runtime),
                host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
