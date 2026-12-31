"""Fixed offline runner, copied read-only into Windows Sandbox.

Only synthetic development tests are the improvement metric. Full regressions
are a separate gate. Guest output is review evidence, not remote attestation.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path


def run(source, name, tests, deadline):
    work = Path('C:/Work') / name
    shutil.copytree(source, work, dirs_exist_ok=True)
    xml = Path('C:/Results') / (name + '.xml')
    env = {'SYSTEMROOT': os.environ['SYSTEMROOT'], 'PATH': 'C:\\Runtime;C:\\Windows\\System32',
           'TEMP': 'C:\\Work', 'TMP': 'C:\\Work', 'SENTINAL_OFFLINE': 'true',
           'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1', 'PYTHONNOUSERSITE': '1'}
    with (Path('C:/Results') / (name + '.log')).open('w') as log:
        result = subprocess.run([sys.executable, '-m', 'pytest', *tests, '-q', '--no-cov',
                                 '--timeout=60', '--junitxml=' + str(xml)],
                                cwd=work, env=env, stdout=log, stderr=log,
                                timeout=max(1, deadline - time.monotonic()), check=False)
    if not xml.exists():
        raise RuntimeError('test report missing')
    root = ET.parse(xml).getroot()
    passed, all_ids = set(), set()
    for test in root.iter('testcase'):
        ident = test.get('classname', '') + '::' + test.get('name', '')
        all_ids.add(ident)
        if not any(test.find(tag) is not None for tag in ('failure', 'error', 'skipped')):
            passed.add(ident)
    return result.returncode, passed, all_ids


def main():
    metric = ['tests/test_voice_command_regressions.py', 'tests/test_command_grammar.py']
    deadline = time.monotonic() + 480
    try:
        _, baseline, baseline_all = run('C:/Baseline', 'baseline', metric, deadline)
        _, candidate, candidate_all = run('C:/Candidate', 'candidate', metric, deadline)
        full, _, _ = run('C:/Candidate', 'full', ['tests/', '--ignore=tests/test_stress.py'], deadline)
        result = {'baseline_passed': len(baseline), 'candidate_passed': len(candidate),
                  'baseline_total': len(baseline_all), 'candidate_total': len(candidate_all),
                  'regressions': sorted(baseline - candidate),
                  'full_regression': full == 0 and baseline_all == candidate_all,
                  'metric': 'fixed voice/routing regression pass rate'}
        Path('C:/Results/result.json').write_text(json.dumps(result), encoding='utf-8')
    finally:
        # Terminate the disposable guest, not the host.
        subprocess.run(['shutdown.exe', '/s', '/t', '0'], check=False)


if __name__ == '__main__':
    main()
