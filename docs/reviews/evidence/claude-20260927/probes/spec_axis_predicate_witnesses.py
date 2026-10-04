"""Audit the submitted evidence predicates, using only extracted pure AST and fake objects.
No product import, network, app startup, subprocess pytest, or real data reads.
"""
import ast
import hashlib
import json
import textwrap
from pathlib import Path
from types import SimpleNamespace

ROOT = Path('C:/Users/ytz/AppData/Local/Temp/deepseek-python-review-20260924-7e39')
FINAL = ROOT / 'final'
OUT = ROOT / 'probes/evidence'

def source(rel):
    return (FINAL / rel).read_text(encoding='utf-8-sig')

def location(rel, lo, hi):
    return {'file': str(FINAL / rel), 'lines': [lo, hi], 'source_sha256': hashlib.sha256((FINAL / rel).read_bytes()).hexdigest()}

results = {'scope': 'evidence predicate witnesses; no product code executed'}

rel = 'docs/reports/PY-08-2026-09-24/py08_py00a_probe.py'
lines = source(rel).splitlines()
fragment = textwrap.dedent('\n'.join(lines[115:135]))
repo = ROOT / 'probes/fictional-copy'
data = ROOT / 'probes/fictional-data'
bs = SimpleNamespace(USAGE_FILE=repo / 'daily_usage.json', ESCAPED_FILE=ROOT / 'fictional-outside' / 'credentials.json', FRONTEND_DIST=repo / 'frontend/dist')
ns = {'Path': Path, 'bs': bs, 'DATA_DIR': data, 'REPO_ROOT': repo}
exec(compile(fragment, str(FINAL / rel), 'exec'), ns)
results['py00_path_guard_false_negative'] = {
    **location(rel, 116, 135),
    'fake_path_values': {k: str(v) for k, v in vars(bs).items()},
    'reported_paths': ns['paths'],
    'reported_data_names_outside_temp_dir': ns['outside'],
    'wrong_repo_data_path_mislabeled_static': ns['paths']['USAGE_FILE']['kind'] == 'static/other',
    'outside_both_roots_omitted': 'ESCAPED_FILE' not in ns['paths'],
    'why': "kind='data' iff inside; condition 'not inside and kind==data' is impossible."
}
assert ns['outside'] == [] and 'ESCAPED_FILE' not in ns['paths']

rel = 'tests/conftest.py'
tree = ast.parse(source(rel))
selected = [node for node in tree.body if 28 <= node.lineno <= 36]
fake_os = SimpleNamespace(environ={'AUTH_USERNAME': '', 'AUTH_PASSWORD': ''})
fake_tempfile = SimpleNamespace(mkdtemp=lambda **kw: str(ROOT / 'probes/fake-import-sandbox'))
ns = {'os': fake_os, 'tempfile': fake_tempfile}
exec(compile(ast.Module(body=selected, type_ignores=[]), str(FINAL / rel), 'exec'), ns)
results['py00_empty_env_import_window'] = {
    **location(rel, 28, 36),
    'input_environment': {'AUTH_USERNAME': '', 'AUTH_PASSWORD': ''},
    'after_import_stanza': fake_os.environ,
    'password_still_empty': fake_os.environ['AUTH_PASSWORD'] == '',
    'network_guard_fixture_lines': [134, 155],
    'project_root_redirect_fixture_lines': [201, 226],
    'interpretation': 'Empty values survive import-time setdefault; later autouse fixture fixes them after test-module collection. This witness does not actually import the app or write .env.'
}
assert fake_os.environ['AUTH_PASSWORD'] == ''

rel = 'docs/reports/PY-08-2026-09-24/py08_lifecycle_probe.py'
tree = ast.parse(source(rel))
expression = None
for node in ast.walk(tree):
    if isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == 'state_matches_memory':
                expression = v
assert expression is not None
fake_readback = {'state': {'accounts': {'a1': {'status': 'signed'}}}}
fake_report = {'cycle2': {'final_status': {'accounts': [{'name': 'a1', 'status': 'signed'}]}}}
result = eval(compile(ast.Expression(body=expression), str(FINAL / rel), 'eval'), {'readback': fake_readback, 'report': fake_report})
results['py08_readback_not_compared_to_memory'] = {
    **location(rel, 342, 346), 'equal_fictional_account_statuses': True,
    'computed_state_matches_memory': result,
    'gate_lines': [382, 387],
    'why': 'Comprehension iterates over (nonempty_accounts and {}) => always empty dict. Field is not part of checks; subsequent gate allows every account to be pending and checks only presence of an a1 usage key.'
}
assert result is None

rel = 'docs/reports/PY-08-2026-09-24/py08_data_probe.py'
tree = ast.parse(source(rel))
rollback_calls = []
for node in ast.walk(tree):
    if isinstance(node, ast.Call) and 494 <= node.lineno <= 515:
        rollback_calls.append({'line': node.lineno, 'call': ast.unparse(node.func)})
results['py08_rollback_claim_vs_calls'] = {
    **location(rel, 494, 515),
    'calls': sorted(rollback_calls, key=lambda x: x['line']),
    'finding': 'Golden copied onto work data; reads are read_json(Path), not app/lifespan/old-version repository reads. report.md:103 claims real app reads after rollback.'
}

coverage = []
for rel, prefixes in [
    ('tests/test_py03_upstream_resources.py', ('test_PY03E',)),
    ('tests/test_py05_checkin_orchestration.py', ('test_PY05H',)),
    ('tests/test_py06_query_monitor_usage.py', ('test_PY06D_批次取消',))
]:
    tree = ast.parse(source(rel))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(prefixes):
            calls = [{'line': c.lineno, 'function': ast.unparse(c.func)} for c in ast.walk(node) if isinstance(c, ast.Call)]
            coverage.append({'file': str(FINAL / rel), 'test': node.name, 'lines': [node.lineno, node.end_lineno],
                             'cancel_calls': [c for c in calls if c['function'].endswith('.cancel')],
                             'thread_calls': [c for c in calls if any(x in c['function'] for x in ('run_in_executor', 'threading.', 'submit', 'ThreadPoolExecutor'))],
                             'sleep_calls': [c for c in calls if c['function'].endswith('.sleep')],
                             'http_calls': [c for c in calls if any(x in c['function'] for x in ('_req', 'run_http', '.get', '.post'))]})
results['claimed_cancellation_test_structure'] = coverage

owners = []
for rel in ('backend/checkin.py', 'backend/query.py', 'backend/monitor.py', 'backend/usage_schedule.py', 'backend/upstream.py', 'backend/services/keys.py'):
    tree = ast.parse(source(rel))
    dynamic = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('_name', '_call', '_owner_attr'):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                dynamic.append({'line': node.lineno, 'resolver': node.func.id, 'name': node.args[0].value})
    owners.append({'file': str(FINAL / rel), 'dynamic_name_reads_or_calls': dynamic, 'count': len(dynamic), 'unique_names': sorted({x['name'] for x in dynamic})})
results['runtime_owner_dependencies'] = owners

(OUT / 'spec-axis-predicate-witnesses.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({k: v for k, v in results.items() if k not in ('claimed_cancellation_test_structure', 'runtime_owner_dependencies')}, ensure_ascii=False, indent=2))
print('Runtime dynamic-name references:', sum(row['count'] for row in owners))
print('No product modules imported, no network calls, no .env/data read or written.')
