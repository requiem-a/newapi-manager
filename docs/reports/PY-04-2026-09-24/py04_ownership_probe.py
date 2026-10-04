"""PY-04 归属探针：缓存对象同一性（含加载后/重置后）、三条路由归属、反空转。

规格 §3 强制项原文：「缓存检查还须包含加载/重置后的对象一致性；只在初始化时比较对象相等，
无法发现重新赋值造成的新旧模块状态分裂」。本探针因此在**四个时点**比较同一个对象：

    import 后 → load()（有磁盘文件）后 → reset() 后 → 写入后再 load() 回头看

另外验证：入口兼容名与服务读路径指向同一 dict、落盘内容与内存一致、
三条路由 endpoint 落到服务实现、替换入口模块级名字后服务确实跟着换（反空转）。

用法（必须离线，只用虚构数据）：
    NEWAPI_DATA_DIR=<绝对临时目录> AUTH_USERNAME=fake AUTH_PASSWORD=fake \
        uv run python -X utf8 docs/reports/PY-04-2026-09-24/py04_ownership_probe.py
"""

import ast
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

# 导入前就把虚构凭据与绝对临时数据目录钉死，绝不读真实配置、绝不写真实数据目录。
DATA_DIR = Path(tempfile.mkdtemp(prefix='py04-probe-'))
os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
os.environ.setdefault('AUTH_USERNAME', 'py04-probe-user')
os.environ.setdefault('AUTH_PASSWORD', 'py04-probe-pass')

from fastapi.testclient import TestClient  # noqa: E402

import balance_server as bs  # noqa: E402
from backend.infra import http as http_infra  # noqa: E402
from backend.repositories import ref as ref_repo  # noqa: E402
from backend.services import keys as keys_service  # noqa: E402

RESULTS = []


def check(label, value, detail=''):
	RESULTS.append((label, bool(value), detail))
	print(f'{label:<58}: {value}{"  " + detail if detail else ""}')


print('== 缓存/状态对象同一性（PY-04 归属）==')
check('入口 _keys_list_cache is 服务 keys_cache.items', bs._keys_list_cache is keys_service.keys_cache.items)
check('入口 _key_value_cache is 服务 _key_value_cache', bs._key_value_cache is keys_service._key_value_cache)
check('入口 _keys_reveal_until is 服务 _keys_reveal_until', bs._keys_reveal_until is keys_service._keys_reveal_until)
check('入口 _keys_reveal_lock is 服务 _keys_reveal_lock', bs._keys_reveal_lock is keys_service._keys_reveal_lock)
check('入口 _agentrouter_key_sessions is 服务同名', bs._agentrouter_key_sessions is keys_service._agentrouter_key_sessions)
check('入口 _agentrouter_login_lock is 服务同名', bs._agentrouter_login_lock is keys_service._agentrouter_login_lock)
check('入口 _key_value_cache is 键值缓存（非列表别名）', bs._key_value_cache is not bs._keys_list_cache)

print()
print('== 加载/重置后仍同一（规格 §3 强制项）==')
live = keys_service.keys_cache.items
check('import 后 服务持有对象 is 入口别名', live is bs._keys_list_cache)
check('import 后 服务读路径 keys_list_cache_items() is 同一对象', keys_service.keys_list_cache_items() is live)

# 造一份磁盘缓存（虚构），模拟「启动时 load」
cache_path = Path(bs.KEYS_CACHE_FILE)
cache_path.write_text(
	json.dumps({'site:demo:0|st0': {'ts': 1, 'result': {'success': True, 'keys': [{'id': 1, 'key': 'FICT'}]}}}),
	encoding='utf-8',
)
keys_service.keys_cache.load()
check('load() 后 对象未被重绑（服务持有）', keys_service.keys_cache.items is live)
check('load() 后 对象未被重绑（入口别名）', bs._keys_list_cache is live)
check('load() 后 服务读路径 is 同一对象', keys_service.keys_list_cache_items() is live)
check('load() 后 磁盘条目经入口别名可见', 'site:demo:0|st0' in bs._keys_list_cache)
check('load() 后 磁盘条目经服务读路径可见', 'site:demo:0|st0' in keys_service.keys_list_cache_items())

# 写穿：服务写入必须同时出现在入口别名里（同一对象，非拷贝）
keys_service._store_cache('site:demo:1|st1', {'success': True, 'keys': []})
check('服务 _store_cache 写入后入口别名可见', 'site:demo:1|st1' in bs._keys_list_cache)
check('落盘内容与入口别名逐键一致', json.loads(cache_path.read_text(encoding='utf-8')) == bs._keys_list_cache)
check('落盘后 服务读路径仍是同一对象', keys_service.keys_list_cache_items() is live)

# 重置：对象仍不变，内容清空
keys_service.keys_cache.reset()
check('reset() 后 对象未被重绑（服务持有）', keys_service.keys_cache.items is live)
check('reset() 后 对象未被重绑（入口别名）', bs._keys_list_cache is live)
check('reset() 后 内容清空', live == {} and bs._keys_list_cache == {})

# 模拟进程重启：再 load 一次，对象仍不变
keys_service.keys_cache.load()
check('二次 load() 后 对象仍同一', keys_service.keys_cache.items is live and keys_service.keys_list_cache_items() is live)
keys_service.keys_cache.reset()

print()
print('== AST 扫描：服务模块不存在整体重绑 ==')
src = (REPO / 'backend' / 'services' / 'keys.py').read_text(encoding='utf-8')
tree = ast.parse(src)
rebinds = []
for node in ast.walk(tree):
	if isinstance(node, (ast.Assign, ast.AnnAssign)):
		targets = node.targets if isinstance(node, ast.Assign) else [node.target]
		for tgt in targets:
			# self.items = ... 形式：只允许出现在 __init__ 里一次
			if isinstance(tgt, ast.Attribute) and tgt.attr == 'items':
				rebinds.append((node.lineno, ast.unparse(tgt)))
			if isinstance(tgt, ast.Name) and tgt.id == '_keys_list_cache':
				rebinds.append((node.lineno, ast.unparse(tgt)))
check('服务模块无 _keys_list_cache 名字重绑', not any(n == '_keys_list_cache' for _, n in rebinds), f'rebinds={rebinds}')
check('服务模块 self.items 仅绑定一次', len([1 for _, n in rebinds if n == 'self.items']) == 1, f'rebinds={rebinds}')
# 仅缓存名相关：`configure()` 里的 `global _deps, _owner` 是依赖注入点，属预期
global_names = [n for n in ast.walk(tree) if isinstance(n, ast.Global)]
check('服务模块无 global 指向缓存对象', not any('_keys_list_cache' in (g.names or []) for g in global_names),
      f'globals={[g.names for g in global_names]}')
entry_rebinds = [
	n.lineno for n in ast.walk(ast.parse((REPO / 'balance_server.py').read_text(encoding='utf-8')))
	if isinstance(n, ast.Global) and '_keys_list_cache' in (n.names or [])
]
check('入口无 global _keys_list_cache（旧重绑点已消失）', not entry_rebinds, f'lines={entry_rebinds}')

print()
print('== 三条路由 endpoint 归属 ==')
table = {(r.method, r.registered_path): r.endpoint for r in bs._ROUTE_TABLE}
for method, path, wrapper, impl in (
	('POST', '/api/keys/list', bs.keys_list, keys_service.keys_list),
	('POST', '/api/keys/create', bs.keys_create, keys_service.keys_create),
	('POST', '/api/keys/delete', bs.keys_delete, keys_service.keys_delete),
):
	check(f'{method} {path} endpoint is 入口包装', table[(method, path)] is wrapper)
	check(f'{method} {path} 入口保存的服务原始实现可用', callable(impl))
check('入口 KeyCtx is 服务 KeyCtx', bs.KeyCtx is keys_service.KeyCtx)
check('provider 标签常量与基线一致', (ref_repo.PROVIDER_ANYROUTER, ref_repo.PROVIDER_AGENTROUTER) == ('AnyRouter', 'AgentRouter'))

print()
print('== 反空转：替换入口名字后服务跟随 ==')
bs.AUTH_USERNAME = 'py04-probe-user'
bs.AUTH_PASSWORD = 'py04-probe-pass'
_real_spawn = bs._spawn


def _no_spawn(coro):
	coro.close()
	return None


bs._spawn = _no_spawn
seen = []
# 注意：不能 spy `keys_service.resolve_key_ctx` —— 入口包装每次请求都会
# `_install_entry_hooks()` 把它重设成代理，spy 会被覆盖。改 spy 服务内部被
# `keys_list` 直接调用的 `list_account_keys` / `_reveal_accounts`（入口不重设这两个名字）。
_orig_list = keys_service.list_account_keys
_orig_reveal = keys_service._reveal_accounts


async def _spy_list(ctx, refresh=False, reveal=True):
	seen.append(('list_account_keys', ctx.ref))
	return await _orig_list(ctx, refresh=refresh, reveal=reveal)


async def _spy_reveal(pairs):
	seen.append(('_reveal_accounts', len(pairs)))
	return await _orig_reveal(pairs)


keys_service.list_account_keys = _spy_list
keys_service._reveal_accounts = _spy_reveal
# 四类桶与上游发送点全部换成虚构替身（离线）；名字由入口按名现读，patch 生效。
_orig_token = bs.load_token_accounts
_orig_waf = bs._get_waf_cookies_if_needed
_orig_anyrouter_request = bs.anyrouter_request
_orig_block = bs.anyrouter_block_reason


def _fake_accounts():
	return [bs.TokenAccountItem(name='probe0', access_token='PAT-FICT', user_id='1')]


async def _fake_waf():
	return {}


class _UpstreamResp:
	status_code = 200

	def json(self):
		return {'success': True, 'data': {'total': 0, 'items': []}, 'message': ''}


async def _fake_anyrouter_request(method, url, headers, cookies=None, json_body=None):
	return _UpstreamResp()


bs.load_token_accounts = _fake_accounts
bs._get_waf_cookies_if_needed = _fake_waf
bs.anyrouter_request = _fake_anyrouter_request
bs.anyrouter_block_reason = lambda resp: None
try:
	with TestClient(bs.app) as c:
		r = c.post('/api/login', json={'username': bs.AUTH_USERNAME, 'password': bs.AUTH_PASSWORD})
		c.headers.update({'Authorization': f'Bearer {r.json()["token"]}'})
		ok_body = c.post('/api/keys/list', json={'refs': ['token:0']}).json()
		seen_ok = list(seen)
		seen.clear()
		bad_body = c.post('/api/keys/list', json={'refs': ['nope']}).json()
		seen_bad = list(seen)
	check('HTTP /api/keys/list 实际进入服务（服务 list_account_keys 被调用）',
	      seen_ok == [('list_account_keys', 'token:0'), ('_reveal_accounts', 1)], f'seen_ok={seen_ok}')
	check('解析失败的账号不调用服务 list_account_keys（基线形状：占位错误）',
	      seen_bad == [('_reveal_accounts', 1)], f'seen_bad={seen_bad}')
	check('HTTP 成功路径的账号引用/标签/字段来自服务', ok_body == {
		'success': True,
		'accounts': [{'ref': 'token:0', 'name': 'probe0', 'provider': 'AnyRouter', 'success': True,
		              'keys': [], 'total': 0, 'truncated': False, 'warning': None}],
	}, f'body={ok_body}')
	check('HTTP 失败形状与基线一致', bad_body == {
		'success': True,
		'accounts': [{'ref': 'nope', 'name': 'nope', 'provider': '', 'success': False, 'error': '未知的账号类型：nope'}],
	}, f'body={bad_body}')
finally:
	keys_service.list_account_keys = _orig_list
	keys_service._reveal_accounts = _orig_reveal
	bs.load_token_accounts = _orig_token
	bs._get_waf_cookies_if_needed = _orig_waf
	bs.anyrouter_request = _orig_anyrouter_request
	bs.anyrouter_block_reason = _orig_block
	bs._spawn = _real_spawn
	bs.active_tokens.clear()

print()
print('== agentrouter 登录 session key 是否带出口代数（_ar_session_key 语义）==')
# 基线（HEAD 入口）在登录路径上显式套了 `_ar_session_key`；用它作为「未被新名字顶替」的证据。
head_src = subprocess.run(
	['git', 'show', 'HEAD:balance_server.py'], cwd=str(REPO), capture_output=True, text=True, encoding='utf-8',
).stdout
check('基线登录路径使用 _ar_session_key（HEAD 源码逐字核对）',
      "sess = _get_cffi_session(_ar_session_key('agentrouter-keys'), proxies)" in head_src)
check('基线 _ar_session_key 就是 http.session_key', "return http.session_key(base)" in head_src)

captured = []


class _FakeSession:
	def __init__(self):
		self.cookies = {}

	def post(self, url, json=None, timeout=None):
		class R:
			status_code = 200

			def json(self_inner):
				return {'success': True, 'data': {'id': 7}}
		return R()


def _fake_get_session(key, proxies=None):
	captured.append(key)
	return _FakeSession()


bs._get_cffi_session = _fake_get_session
account = bs.LoginAccountItem(name='ar-probe', username='u', password='p')
gen_before = http_infra.exit_generation()
keys_service._agentrouter_key_sessions.clear()
asyncio.run(bs._agentrouter_session(account))
http_infra.bump_exit_generation()
gen_after = http_infra.exit_generation()
keys_service._agentrouter_key_sessions.clear()
asyncio.run(bs._agentrouter_session(account))
expect = [f'agentrouter-keys:g{gen_before}', f'agentrouter-keys:g{gen_after}']
check('登录 session key 带出口代数（基线 _ar_session_key 语义）', captured == expect, f'captured={captured} expect={expect}')
check('换出口后代数变化 ⇒ session key 变化', len(captured) == 2 and captured[0] != captured[1], f'captured={captured}')

print()
failed = [label for label, ok, _ in RESULTS if not ok]
print(f'== 探针结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 项符合预期 ==')
if failed:
	print('未符合预期：')
	for label in failed:
		print(f'  · {label}')
	sys.exit(1)
print('全部符合预期')
