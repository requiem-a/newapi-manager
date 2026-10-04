"""Run isolated source/tests with credentials, paths and network guard set before imports."""
import argparse
import os
from pathlib import Path
import runpy
import sys

parser = argparse.ArgumentParser()
parser.add_argument('--source', required=True)
parser.add_argument('--data', required=True)
parser.add_argument('--guard-log')
parser.add_argument('--hostile', action='store_true')
parser.add_argument('kind', choices=['pytest', 'script', 'module'])
parser.add_argument('args', nargs=argparse.REMAINDER)
ns = parser.parse_args()
source = Path(ns.source).resolve()
data = Path(ns.data).resolve()
data.mkdir(parents=True, exist_ok=True)
harness = Path(__file__).parent.resolve()
for key in list(os.environ):
    if 'PROXY' in key.upper():
        os.environ.pop(key, None)
os.environ.update(AUTH_USERNAME='independent-review-user', AUTH_PASSWORD='independent-review-password',
                  NEWAPI_DATA_DIR=str(data), LOCAL_PROXY='', AGENTROUTER_PROXY='', ANYROUTER_PROXY='',
                  PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', REVIEW_OFFLINE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
os.environ['PYTHONPATH'] = os.pathsep.join((str(harness), str(source)))
if ns.guard_log:
    os.environ['REVIEW_GUARD_LOG'] = ns.guard_log
sys.path[:0] = [str(harness), str(source)]
os.chdir(source)
from review_guard import install
install()
if ns.hostile:
    for key in ['AUTH_USERNAME', 'AUTH_PASSWORD', 'NEWAPI_DATA_DIR', 'LOCAL_PROXY', 'AGENTROUTER_PROXY', 'ANYROUTER_PROXY']:
        os.environ.pop(key, None)
if ns.kind == 'pytest':
    import pytest
    raise SystemExit(pytest.main(['-p', 'pytest_mock', '--ignore=tests/test_waf.py', *ns.args]))
if ns.kind == 'script':
    script = str(Path(ns.args[0]).resolve())
    sys.argv = [script, *ns.args[1:]]
    runpy.run_path(script, run_name='__main__')
else:
    sys.argv = [ns.args[0], *ns.args[1:]]
    runpy.run_module(ns.args[0], run_name='__main__', alter_sys=True)
