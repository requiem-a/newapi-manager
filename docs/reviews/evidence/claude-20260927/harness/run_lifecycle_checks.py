from pathlib import Path
import concurrent.futures
import json
import sys
sys.path.insert(0, str(Path(__file__).parent))
from run_checks import PY, RUNNER, WORK, record, python_tests

probes = WORK / 'probes/lifecycle'
script = probes / 'lifecycle_repro.py'
rows = []
for version in ('final', 'baseline'):
    for mode in ('fast-cancel', 'fast-error', 'slow-cancel', 'prepare-cancel', 'prepare-error', 'inflight-restore'):
        name = 'probe-' + version + '-' + mode
        cmd = [PY, '-X', 'utf8', RUNNER, '--source', str(WORK / version), '--data', str(probes / ('data-' + version + '-' + mode)), '--guard-log', str(probes / (name + '-guard.json')), 'script', str(script), mode, str(probes / (name + '.json'))]
        rows.append(record(name, cmd, timeout=30))
for mode in ('resources-normal','resources-timeout'):
    name = 'probe-final-' + mode
    cmd = [PY, '-X', 'utf8', RUNNER, '--source', str(WORK / 'final'), '--data', str(probes / ('data-final-' + mode)), '--guard-log', str(probes / (name + '-guard.json')), 'script', str(script), mode, str(probes / (name + '.json'))]
    rows.append(record(name, cmd, timeout=30))
(probes / 'commands.json').write_text(json.dumps(rows, indent=2), encoding='utf-8')
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
    a = executor.submit(python_tests, '08-pytest-baseline', WORK / 'baseline')
    b = executor.submit(python_tests, '09-pytest-final-hostile', WORK / 'final', ('--hostile',))
    a.result()
    b.result()
print('PROBES_AND_BASELINE_COMPLETE')
