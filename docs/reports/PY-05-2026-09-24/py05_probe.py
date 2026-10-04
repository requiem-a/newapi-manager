r"""PY-05 证据探针：19 条签到路由对账 + 三套状态机/任务句柄的归属同一性。

这是**证据生成脚本**，不是测试：它只做只读 introspection，不发任何上游请求、
不写真实数据目录（状态文件路径指向临时目录）。用法（工作目录=仓库根）：

    set AUTH_USERNAME=py05-probe / AUTH_PASSWORD=py05-probe
    set NEWAPI_DATA_DIR=%TEMP%\py05-probe-data
    uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_probe.py routes
    uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_probe.py ownership

输出即报告证据 `cmd-05-py05-routes.txt` / `cmd-06-py05-ownership.txt` 的正文。
"""

import asyncio
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / 'tests'))

from fastapi.routing import APIRoute  # noqa: E402

import backend.checkin as checkin_domain  # noqa: E402
import balance_server as bs  # noqa: E402

# 规格 §2 的 PY-05 清单（19 条）
EXPECTED = [
	('POST', '/api/checkin', 'checkin'),
	('POST', '/api/token/checkin', 'checkin_with_token'),
	('POST', '/api/login-accounts/checkin/fast', 'login_checkin_fast'),
	('POST', '/api/login-accounts/checkin/start', 'login_checkin_start'),
	('POST', '/api/login-accounts/checkin/stop', 'login_checkin_stop'),
	('GET', '/api/login-accounts/checkin/status', 'login_checkin_status'),
	('GET', '/api/checkin/settings', 'get_checkin_settings'),
	('POST', '/api/checkin/settings', 'update_checkin_settings'),
	('POST', '/api/anyrouter/checkin/start', 'anyrouter_checkin_start'),
	('GET', '/api/anyrouter/checkin/status', 'anyrouter_checkin_status'),
	('GET', '/api/anyrouter/cookie-status', 'anyrouter_cookie_status'),
	('POST', '/api/anyrouter/renew', 'anyrouter_renew'),
	('POST', '/api/site/{site_id}/checkin/start', 'site_checkin_start'),
	('GET', '/api/site/{site_id}/turnstile', 'site_turnstile'),
	('GET', '/api/site/{site_id}/checkin/status', 'site_checkin_status'),
	('POST', '/api/site/{site_id}/checkin/confirm', 'site_checkin_confirm'),
	('POST', '/api/site/{site_id}/checkin/cookie', 'site_cookie_checkin'),
	('POST', '/api/site/{site_id}/checkin/sync', 'site_checkin_sync'),
	('GET', '/api/site/{site_id}/checkin/info', 'site_checkin_info_all'),
]

PREFIXES = (
	'/api/checkin', '/api/token/checkin', '/api/login-accounts/checkin',
	'/api/anyrouter/', '/api/site/{site_id}/checkin', '/api/site/{site_id}/turnstile',
)

# 这两条旧桶路由的编排仍写在入口（依赖按调用方显式传入），但底层原语
# （run_batch_checkin / checkin_summary）已在 backend.checkin。
LEGACY_ENTRY_HANDLERS = {'checkin', 'checkin_with_token'}


def routes_report() -> None:
	api_routes = [r for r in bs.app.routes if isinstance(r, APIRoute)]
	by_key = {}
	order = []
	for r in api_routes:
		for m in r.methods:
			by_key[(r.path, m)] = r
			order.append(f'{r.path} {m}')

	print(f'== 实际注册的 API 路由总数（APIRoute，含鉴权 3 条）: {len(api_routes)} ==')
	print(f'== 页面/框架路由（非 APIRoute）: {[getattr(r, "path", "?") for r in bs.app.routes if not isinstance(r, APIRoute)]} ==')
	print()
	print('== 19 条签到路由对账（method / path / 注册 endpoint / 实现归属）==')
	missing, wrong = [], []
	for method, path, handler in EXPECTED:
		route = by_key.get((path, method))
		if route is None:
			missing.append((method, path))
			print(f'{method:4} {path:46} 未注册')
			continue
		entry = getattr(bs, handler, None)
		port = getattr(checkin_domain, handler, None)
		is_entry = route.endpoint is entry
		if not is_entry:
			wrong.append((method, path, route.endpoint.__qualname__))
		owner = (
			'入口薄转发 → backend.checkin'
			if handler not in LEGACY_ENTRY_HANDLERS
			else '入口实现（编排用 backend.checkin 原语）'
		)
		print(f'{method:4} {path:46} endpoint={route.endpoint.__name__:26} is bs.{handler}={is_entry}  {owner}')
	print()
	print(f'缺失: {missing or "无"}')
	print(f'endpoint 与入口名不一致: {wrong or "无"}')

	# 前缀下的路由 ⊆ 清单
	extra = sorted({r.path for r in api_routes if r.path.startswith(PREFIXES)} - {p for _m, p, _n in EXPECTED})
	print(f'清单外的签到路由: {extra or "无"}')

	# 顺序
	expected_order = [f'{p} {m}' for m, p, _n in EXPECTED]
	got = [k for k in order if k in set(expected_order)]
	print(f'相对注册顺序与规格 §2 一致: {got == expected_order}')
	if got != expected_order:
		print(f'  期望: {expected_order}')
		print(f'  实际: {got}')


def ownership_report() -> None:
	tmp = Path(tempfile.mkdtemp(prefix='py05-probe-'))
	print(f'== 临时状态目录（不碰真实数据）: {tmp} ==')
	print()
	print('== 1. 三套状态机与任务句柄的持有方 ==')
	state_attrs = ['checkin_state', 'anyrouter_checkin_state', 'newapi_checkin_states', 'checkin_settings']
	for name in state_attrs:
		entry_obj = getattr(bs, name)
		port_obj = getattr(checkin_domain, name)
		print(f'入口 bs.{name:26} 类型={type(entry_obj).__name__:6} '
			f'backend.checkin.{name} 是访问器={callable(port_obj) and port_obj() is entry_obj}')
	print(f'三套状态互不混同: checkin_state is not anyrouter_checkin_state = '
		f'{bs.checkin_state is not bs.anyrouter_checkin_state}；'
		f'newapi_checkin_states 是 {type(bs.newapi_checkin_states).__name__}（站点 → 独立状态）')
	print(f'任务登记表唯一持有方: bs._background_tasks is bs._task_registry.tasks = '
		f'{bs._background_tasks is bs._task_registry.tasks}')
	print('backend.checkin 没有自建状态字典（模块属性里 %s）: %s' % (
		', '.join(state_attrs),
		all(not isinstance(getattr(checkin_domain, n), dict) for n in state_attrs),
	))
	print()

	print('== 2. 访问器按组合层名现读（反空转：重绑入口名字后实现跟着换）==')
	old = bs.checkin_state
	bs.checkin_state = dict(old)
	try:
		followed = checkin_domain.checkin_state() is bs.checkin_state
		print(f'重绑 bs.checkin_state 后 backend.checkin.checkin_state() 指向新对象: {followed}')
	finally:
		bs.checkin_state = old
	spawned = set()
	old_tasks = bs._background_tasks
	bs._background_tasks = spawned
	try:
		async def _noop():
			return None

		async def _drive():
			t = bs._spawn(_noop())
			registered = t in spawned
			await t
			await asyncio.sleep(0)
			return registered, t in spawned

		registered, still_there = asyncio.run(_drive())
		print(f'重绑 bs._background_tasks 后 _spawn 写进新集合: {registered}')
		print(f'任务结束后自动从集合清理（done_callback）: {not still_there}')
	finally:
		bs._background_tasks = old_tasks
	print()

	print('== 3. 历史结果与运行句柄分离（文件无 task；load 复位运行标记）==')
	state_file = tmp / 'checkin_state.json'
	state_file.write_text(
		'{"running": true, "task": "stale", "current": "s1", "next_at": "2026-01-01 00:00:00",'
		' "signed": 7, "date": "2026-01-01", "total": 2,'
		' "accounts": {"s1": {"status": "signed"}}, "logs": []}',
		encoding='utf-8',
	)
	real_file = bs.CHECKIN_STATE_FILE
	bs.CHECKIN_STATE_FILE = state_file
	try:
		bs.load_checkin_state()
	finally:
		bs.CHECKIN_STATE_FILE = real_file
	print(f'load 后 running={bs.checkin_state["running"]} task={bs.checkin_state["task"]} '
		f'current={bs.checkin_state["current"]} next_at={bs.checkin_state["next_at"]}')
	print(f'load 后历史保留: total={bs.checkin_state["total"]} date={bs.checkin_state["date"]} '
		f'accounts={bs.checkin_state["accounts"]}')
	probe_state = checkin_domain._blank_checkin_state()
	save_probe = tmp / 'save_probe.json'
	probe_state.update({'running': True, 'task': 'handle-object', 'signed': 3})
	checkin_domain._checkin_save(probe_state, save_probe, 'PROBE')
	import json as _json

	on_disk = _json.loads(save_probe.read_text(encoding='utf-8'))
	print(f'落盘时剔除 task（不可序列化句柄）: {"task" not in on_disk}；磁盘 signed={on_disk.get("signed")}')


if __name__ == '__main__':
	which = sys.argv[1] if len(sys.argv) > 1 else 'all'
	if which in ('routes', 'all'):
		routes_report()
	if which in ('ownership', 'all'):
		if which == 'all':
			print()
		ownership_report()
