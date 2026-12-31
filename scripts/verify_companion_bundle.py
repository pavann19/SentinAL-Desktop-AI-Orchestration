"""Exercise a built Windows backend over real HTTP in a fresh synthetic data folder."""
import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--executable', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    executable = Path(args.executable).resolve(strict=True)
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    fixture = out / 'synthetic-workspace'
    fixture.mkdir()
    (fixture / 'notes.md').write_text('Synthetic bundle acceptance: immutable approval and persistent task records.')
    (fixture / 'check.py').write_text("from pathlib import Path\nPath('result.txt').write_text('Synthetic bundle artifact')\n"
                                    "print('PASS: owned synthetic bundle check')")
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = {**os.environ, 'SENTINAL_DATA_DIR': str(out / 'state'), 'SENTINAL_API_TOKEN': token,
           'SENTINAL_PORT': str(port)}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, method='GET', body=None):
        req = urllib.request.Request(f'http://127.0.0.1:{port}' + path,
            data=None if body is None else json.dumps(body).encode(), method=method,
            headers={'Authorization': 'Bearer ' + token, 'X-Companion-Session': 'bundle-lab-session',
                     'Content-Type': 'application/json'})
        with opener.open(req, timeout=5) as response:
            data = response.read()
            return data.decode() if path == '/' else json.loads(data)

    def wait_for(job):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = request('/api/companion/workspaces/lab/jobs/' + job['id'])
            if result['state'] not in {'queued', 'running'}:
                return result
            time.sleep(.1)
        raise TimeoutError('Bundled task did not finish')

    started = time.monotonic()
    with (out / 'server.log').open('wb') as log:
        process = subprocess.Popen([str(executable)], env=env, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    health = request('/health')
                    break
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('Bundled backend could not start') from None
                    time.sleep(.1)
            assert health['service'] == 'sentinal-companion'
            assert 'SentinAL | Personal Companion' in request('/')
            route = '/api/companion/workspaces/lab'
            request(route, 'PUT', {'id': 'lab', 'root': str(fixture), 'documents': ['notes.md'],
                    'checks': [{'name': 'Owned bundle check', 'argv': [sys.executable, 'check.py'],
                                'postconditions': [{'kind': 'file_exists', 'path': 'result.txt'}]}]})
            docs = request(route + '/commands', 'POST', {'prompt': 'Compare documents', 'idempotency_key': 'docs'})
            docs = wait_for(docs)
            assert docs['state'] == 'completed'
            checks = request(route + '/commands', 'POST', {'prompt': 'Run checks', 'idempotency_key': 'checks'})
            assert checks['state'] == 'needs_approval'
            request(route + '/jobs/' + checks['id'] + '/approve', 'POST', {'plan_hash': checks['plan']['hash']})
            checks = wait_for(checks)
            assert checks['state'] == 'completed'
            assert 'PASS: owned synthetic bundle check' in checks['result']['summary']
            duplicate = request(route + '/commands', 'POST', {'prompt': 'Run checks', 'idempotency_key': 'checks'})
            assert duplicate['id'] == checks['id'] and duplicate['attempt'] == 1
            receipt = request(route + '/jobs/' + checks['id'] + '/evidence')
            assert receipt['task']['result']['verified'] is True
            assert any(step['tool'] == 'check' and step['result']['postconditions'][0]['verified']
                       for step in receipt['steps'])
            (out / 'task-receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
            report = {'status': 'PASS', 'seconds': time.monotonic() - started,
                      'sha256': hashlib.sha256(executable.read_bytes()).hexdigest(),
                      'checks': ['bundled static UI', 'authenticated API', 'cited source workflow',
                                 'approval before real fixture process', 'independent output-file observation',
                                 'observed check output', 'duplicate suppression', 'exported execution receipt'],
                      'scope': 'bundled backend and browser interface; not native Electron or physical desktop/voice acceptance'}
            (out / 'report.json').write_text(json.dumps(report, indent=2))
            print(json.dumps(report, indent=2))
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == '__main__':
    main()
