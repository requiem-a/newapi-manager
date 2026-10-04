"""生成 PY00-C 的 routes-baseline.json / .md（一次性脚本）。

输入：
  - route-reconcile.json：隔离 TestClient 实际注册集合（route_reconcile.py 产出）
  - balance_server.py：静态枚举带行号，用于交叉核对

按验收规格 §2 的迁移批次分组，并核对每组计数。
"""

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SRC = REPO / 'balance_server.py'

# ── 批次归属：按验收规格 §2 表格（path 规则，不走 spec 表格里的 ... 缩写）──────
PY_BATCH = {
	'PY-01': [
		('POST', '/api/login'),
		('POST', '/api/logout'),
		('GET', '/api/check-auth'),
	],
	'PY-02': [
		('GET', '/api/config'), ('POST', '/api/config'),
		('GET', '/api/token/accounts'), ('POST', '/api/token/accounts'),
		('GET', '/api/login-accounts/accounts'), ('POST', '/api/login-accounts/accounts'),
		('GET', '/api/site/{site_id}/accounts'), ('POST', '/api/site/{site_id}/accounts'),
		('GET', '/api/sites'), ('POST', '/api/sites'), ('POST', '/api/sites/probe'),
	],
	'PY-03': [
		('GET', '/api/waf/warmup'),
	],
	'PY-04': [
		('POST', '/api/keys/list'), ('POST', '/api/keys/create'), ('POST', '/api/keys/delete'),
	],
	'PY-05': [
		('POST', '/api/checkin'), ('POST', '/api/token/checkin'),
		('POST', '/api/login-accounts/checkin/fast'),
		('POST', '/api/login-accounts/checkin/start'),
		('POST', '/api/login-accounts/checkin/stop'),
		('GET', '/api/login-accounts/checkin/status'),
		('GET', '/api/checkin/settings'), ('POST', '/api/checkin/settings'),
		('POST', '/api/anyrouter/checkin/start'), ('GET', '/api/anyrouter/checkin/status'),
		('GET', '/api/anyrouter/cookie-status'), ('POST', '/api/anyrouter/renew'),
		('POST', '/api/site/{site_id}/checkin/start'),
		('GET', '/api/site/{site_id}/turnstile'),
		('GET', '/api/site/{site_id}/checkin/status'),
		('POST', '/api/site/{site_id}/checkin/confirm'),
		('POST', '/api/site/{site_id}/checkin/cookie'),
		('POST', '/api/site/{site_id}/checkin/sync'),
		('GET', '/api/site/{site_id}/checkin/info'),
	],
	'PY-06': [
		('POST', '/api/query'), ('POST', '/api/token/query'),
		('POST', '/api/login-accounts/query'), ('GET', '/api/login-accounts/balances'),
		('POST', '/api/site/{site_id}/query'), ('GET', '/api/sites/health'),
		('POST', '/api/monitor/start'), ('POST', '/api/monitor/stop'), ('GET', '/api/monitor/status'),
		('GET', '/api/usage/today'), ('GET', '/api/usage/history'), ('POST', '/api/usage/snapshot'),
	],
	'PY-07': [
		('GET', '/api/system/proxy-info'),
		('GET', '/'), ('GET', '/{full_path:path}'),
	],
}

EXPECTED_PER_BATCH = {'PY-01': 3, 'PY-02': 11, 'PY-03': 1, 'PY-04': 3, 'PY-05': 19, 'PY-06': 12, 'PY-07': 3}
EXPECTED_TOTAL = 52

# ── 静态枚举（正则抓 @app.<method>('path') 及紧随其后的 def 名 + 行号）────────
static = []
lines = SRC.read_text(encoding='utf-8').splitlines()
decor_re = re.compile(r"^@app\.(get|post|put|delete|patch)\('([^']+)'")
def_re = re.compile(r'^(?:async )?def (\w+)\(')
for i, line in enumerate(lines):
	m = decor_re.match(line)
	if not m:
		continue
	method, path = m.group(1).upper(), m.group(2)
	handler, def_line = None, None
	for j in range(i + 1, min(i + 12, len(lines))):
		dm = def_re.match(lines[j])
		if dm:
			handler, def_line = dm.group(1), j + 1
			break
	static.append({'method': method, 'path': path, 'handler': handler, 'source_line': i + 1, 'def_line': def_line})

# ── 实际注册集合（隔离 TestClient）────────────────────────────────────────── */
registered = json.loads((HERE / 'route-reconcile.json').read_text(encoding='utf-8'))
actual = [(r['method'], r['path']) for r in registered['explicit']]

static_pairs = [(r['method'], r['path']) for r in static]

# ── 对账 ────────────────────────────────────────────────────────────────────
dup_static = sorted({p for p in static_pairs if static_pairs.count(p) > 1})
dup_actual = sorted({p for p in actual if actual.count(p) > 1})
missing_in_actual = sorted(set(static_pairs) - set(actual))
extra_in_actual = sorted(set(actual) - set(static_pairs))

batch_of = {}
for batch, pairs in PY_BATCH.items():
	for p in pairs:
		batch_of[p] = batch

unassigned = sorted(p for p in static_pairs if p not in batch_of)
batch_mismatch = []
for batch, pairs in PY_BATCH.items():
	got = len(pairs)
	if got != EXPECTED_PER_BATCH[batch]:
		batch_mismatch.append(f'{batch}: 规格 {EXPECTED_PER_BATCH[batch]}，实际列出 {got}')

# handler 一致性核对
handler_by_pair = {(r['method'], r['path']): r['handler'] for r in static}
reg_handler = {(r['method'], r['path']): r['handler'] for r in registered['explicit']}
handler_mismatch = [
	f'{m} {p}: 静态={handler_by_pair.get((m, p))} 注册={reg_handler.get((m, p))}'
	for (m, p) in actual if (m, p) in handler_by_pair and handler_by_pair[(m, p)] != reg_handler[(m, p)]
]

routes_json = {
	'source': 'balance_server.py',
	'generated_by': 'docs/reports/PY-00-2026-09-24/gen_routes_baseline.py',
	'baseline_commit': '29226ab6d5c825f36fcccb580891850797a4fb3a',
	'counts': {
		'explicit_total': len(static_pairs),
		'api': sum(1 for m, p in static_pairs if p.startswith('/api/')),
		'pages': sum(1 for m, p in static_pairs if not p.startswith('/api/')),
		'registered_total': len(actual),
		'framework': registered['framework_count'],
	},
	'reconciliation': {
		'duplicates_static': dup_static,
		'duplicates_registered': dup_actual,
		'missing_in_registered': missing_in_actual,
		'extra_in_registered': extra_in_actual,
		'handler_mismatch': handler_mismatch,
		'unassigned_to_batch': unassigned,
		'batch_count_mismatch': batch_mismatch,
		'expected_total': EXPECTED_TOTAL,
	},
	'per_py_counts': {b: len(v) for b, v in PY_BATCH.items()},
	'framework_routes': registered['framework'],
	'routes': [
		{
			'method': r['method'],
			'path': r['path'],
			'handler': r['handler'],
			'py_batch': batch_of.get((r['method'], r['path'])),
			'source_line': r['source_line'],
			'registered': (r['method'], r['path']) in set(actual),
			'is_page': not r['path'].startswith('/api/'),
		}
		for r in static
	],
}

(HERE / 'routes-baseline.json').write_text(json.dumps(routes_json, ensure_ascii=False, indent=2), encoding='utf-8')

# ── Markdown ──────────────────────────────────────────────────────────────── */
api_n = routes_json['counts']['api']
page_n = routes_json['counts']['pages']
md = []
md.append('# PY-00 路由基线（静态枚举 + 隔离 TestClient 对账）\n')
md.append(f'- 源码：`balance_server.py`（基线提交 `29226ab6d5c825f36fcccb580891850797a4fb3a`）')
md.append(f'- 显式路由合计：**{len(static_pairs)}** 条（API {api_n} + 页面 {page_n}）')
md.append(f'- 隔离 TestClient 实际注册：**{len(actual)}** 条；框架自动路由：**{registered["framework_count"]}** 条（单列，不计入 52）\n')
md.append('## 对账结论\n')
md.append(f'- 静态 / 实际集合差异：缺失 {len(missing_in_actual)}，多余 {len(extra_in_actual)}')
md.append(f'- 重复路由：静态 {len(dup_static)}，注册 {len(dup_actual)}')
md.append(f'- handler 名不一致：{len(handler_mismatch)}')
md.append(f'- 未归入任一 PY 批次：{len(unassigned)}')
md.append(f'- 批次计数不符：{len(batch_mismatch)}\n')
if missing_in_actual or extra_in_actual or dup_static or dup_actual or handler_mismatch or unassigned or batch_mismatch:
	md.append('```')
	for label, vals in [
		('missing_in_registered', missing_in_actual),
		('extra_in_registered', extra_in_actual),
		('duplicates_static', dup_static),
		('duplicates_registered', dup_actual),
		('handler_mismatch', handler_mismatch),
		('unassigned_to_batch', unassigned),
		('batch_count_mismatch', batch_mismatch),
	]:
		if vals:
			md.append(f'{label}: {vals}')
	md.append('```\n')

md.append('## 框架自动路由（不混进 52 条基线）\n')
md.append('| 方法 | 路径 | 说明 |')
md.append('| --- | --- | --- |')
for f in registered['framework']:
	md.append(f'| {"、".join(f["methods"])} | `{f["path"]}` | FastAPI 内置文档/OpenAPI，非业务路由 |')
md.append('')

for batch in ['PY-01', 'PY-02', 'PY-03', 'PY-04', 'PY-05', 'PY-06', 'PY-07']:
	pairs = PY_BATCH[batch]
	md.append(f'## {batch}（{len(pairs)} 条）\n')
	md.append('| 方法 | 路径 | handler | 源行 | 注册 |')
	md.append('| --- | --- | --- | --- | --- |')
	for method, path in pairs:
		r = next((x for x in static if x['method'] == method and x['path'] == path), None)
		if r is None:
			md.append(f'| {method} | `{path}` | （静态未找到） | - | ✗ |')
			continue
		reg = '✓' if (method, path) in set(actual) else '✗'
		md.append(f"| {method} | `{path}` | `{r['handler']}` | {r['source_line']} | {reg} |")
	md.append('')

(HERE / 'routes-baseline.md').write_text('\n'.join(md) + '\n', encoding='utf-8')

print('counts:', routes_json['counts'])
print('per_py:', routes_json['per_py_counts'])
print('reconciliation:', json.dumps(routes_json['reconciliation'], ensure_ascii=False))
