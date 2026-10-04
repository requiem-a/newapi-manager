"""Read-only dependency reuse; build outputs are created in the independent copy."""
from pathlib import Path
import concurrent.futures
import datetime
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = Path('C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx')
WORK = Path('C:/Users/ytz/AppData/Local/Temp/deepseek-python-review-20260924-7e39')
SOURCE = WORK / 'final'
LOGS = WORK / 'evidence' / 'commands'
LOGS.mkdir(parents=True, exist_ok=True)
PY = str(ROOT / '.venv/Scripts/python.exe')
RUFF = str(ROOT / '.venv/Scripts/ruff.exe')
NODE = shutil.which('node')
RUNNER = str(WORK / 'harness/run_python.py')


def record(name, cmd, cwd=SOURCE, timeout=240):
    started = datetime.datetime.now().astimezone().isoformat()
    before = time.monotonic()
    env = os.environ.copy()
    for key in list(env):
        if 'PROXY' in key.upper():
            env.pop(key, None)
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', CI='1', NO_COLOR='1')
    try:
        run = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        rc, content = run.returncode, run.stdout
    except subprocess.TimeoutExpired as e:
        rc, content = 124, (e.stdout or b'') + b'\nREVIEW: command exceeded timeout\n'
    row = {'name': name, 'command': cmd, 'cwd': str(cwd), 'started_at': started, 'duration_seconds': round(time.monotonic()-before, 3), 'exit_code': rc}
    (LOGS / (name + '.txt')).write_bytes(content)
    (LOGS / (name + '.json')).write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding='utf-8')
    print(name, 'exit', rc, 'seconds', row['duration_seconds'], flush=True)
    return row


def python_tests(name, source, extra=()):
    return record(name, [PY, '-X', 'utf8', RUNNER, '--source', str(source), '--data', str(WORK / 'data' / name), '--guard-log', str(LOGS / (name + '-guard.json')), *extra, 'pytest', 'tests/', '-q', '-ra'], timeout=300)


def frontend():
    print('Copying installed frontend dependencies into isolated snapshot', flush=True)
    target = SOURCE / 'frontend/node_modules'
    marker = WORK / 'evidence/frontend-dependencies-copied.txt'
    if not marker.exists():
        src_long = '\\\\?\\' + str(ROOT / 'frontend/node_modules')
        dst_long = '\\\\?\\' + str(target)
        shutil.copytree(src_long, dst_long, symlinks=False, dirs_exist_ok=True)
        marker.write_text('Copied installed dependencies with Windows extended paths; no install/network.\n', encoding='utf-8')
    f = SOURCE / 'frontend'
    commands = [
        ('04-types', [NODE, str(f / 'node_modules/typescript/bin/tsc'), '-b']),
        ('05-build', [NODE, str(f / 'node_modules/vite/bin/vite.js'), 'build']),
        ('06-eslint', [NODE, str(f / 'node_modules/eslint/bin/eslint.js'), '.']),
        ('06b-eslint-json', [NODE, str(f / 'node_modules/eslint/bin/eslint.js'), '.', '-f', 'json'])
    ]
    return [record(name, cmd, cwd=f) for name,cmd in commands]

if __name__ == '__main__':
    versions = {p: importlib.metadata.version(p) for p in ['pytest','pytest-mock','fastapi','starlette','httpx','curl-cffi','python-dotenv','pydantic','uvicorn','ruff']}
    versions['python'] = sys.version
    versions['node'] = subprocess.check_output([NODE, '--version']).decode().strip()
    (LOGS / 'versions.json').write_text(json.dumps(versions, indent=2), encoding='utf-8')
    if '--frontend-only' in sys.argv:
        frontend()
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(python_tests, '01-pytest-final', SOURCE), pool.submit(frontend)]
            quick = [record('02-ruff-product', [RUFF, 'check', '--no-fix', 'backend/', 'balance_server.py']),
                     record('02b-ruff-tests', [RUFF, 'check', '--no-fix', 'tests/']),
                     record('03-node', [NODE, '--test', *[str(p) for p in sorted((SOURCE/'tests').glob('*.mjs'))]]),
                     record('07-diff-check', ['git', 'diff', '--check'], cwd=ROOT)]
            for j in jobs:
                j.result()
    results = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(LOGS.glob('*.json')) if p.name != 'summary.json' and 'exit_code' in p.read_text(encoding='utf-8')]
    (LOGS / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print('REGRESSION_COMPLETE', flush=True)
