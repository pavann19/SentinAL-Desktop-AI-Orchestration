from scripts.build_source_bundle import allowed


def test_bundle_excludes_local_secrets_and_runtime_data():
    for path in ['.env', '.sentinal_token', 'data/private.csv', 'logs/voice-events.jsonl',
                 'sentinal-ui/node_modules/private.js', 'interfaces/__pycache__/a.pyc',
                 'benchmarks/results/private.json', 'docs/planning/private.md']:
        assert not allowed(path), path
    for path in ['.env.example', 'main.py', 'interfaces/voice/stt_service.py',
                 'scripts/install-local.ps1', 'sentinal-ui/package-lock.json']:
        assert allowed(path), path
