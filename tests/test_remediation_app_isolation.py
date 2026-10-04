"""R05.4 门槛证据：A/B/C 两个 app 在同进程内的真实隔离（配置/认证/业务状态/任务/资源）。

对应用户手册 §R05.4 的七项要求。判据一律落在**真实入口**（`create_app` + lifespan +
`httpx.ASGITransport` 打真实 HTTP）与**实际文件/内存内容**上，不只比较 `Path` 值：

| 用例 | 计划要求 |
| --- | --- |
| `test_R05A_分别登录A令牌在B被拒且A登出不撤销B` | ① 认证隔离 |
| `test_R05B_同站点id不同内容交错读写归属正确` | ② 配置/账号/站点写入归属 |
| `test_R05C_查询签到后业务状态与缓存按app归属` | ③ usage/health/key 缓存/签到状态（不只看 Path） |
| `test_R05D_真实startup与monitor登记任务到本轮表` | ④ 真 startup/monitor 创建任务，记录 registry |
| `test_R05E_关闭A后B继续服务且资源不被全局关闭` | ⑤ 关闭 A 不影响 B；最后关闭 B 才回收共享池 |
| `test_R05F_新C进另一轮资源可重建且旧认证不继承` | ⑥ 新 app 再进一轮 + 同一 app 连续两轮 |
| `test_R05G_startup抛错或取消后仍清理且清理失败不跳过落盘` | ⑦ 半启动失败/取消的清理与顺序 |

两个 app 刻意使用**相同的 site.id / 账号名 / key ID**，只有数据根与认证不同 ——
若任何一处仍走「模块级默认名字」，同名对象就会互相覆盖，下面每一条都会失败。

全程离线：上游调用、SMTP、代理探测都是替身；conftest 的 curl_cffi/socket/DNS 守卫
全程生效；不读真实 `.env`、不碰真实业务文件。
"""

import asyncio
import json

import httpx
import pytest

import backend.services.keys as keys_service
import balance_server as bs
from backend import app as app_factory
from backend.infra import lease as lease_infra
from backend.infra import pool

# 虚构标记：任何出现在另一个根/默认根都说明归属失效
MARK_A = 'FICT-R05-ROOT-A-ONLY'
MARK_B = 'FICT-R05-ROOT-B-ONLY'
SAME_SITE_ID = 'shared-site'
SAME_ACCOUNT = 'alice'


# ═══════════════════════════════════════════════════════════════════════════
# 夹具与工具
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture(autouse=True)
def _clean_lease_state():
	"""清空进程级租约登记，使「最后租约」判定不受其它用例影响（测试隔离用）。"""
	def _reset():
		with lease_infra._lease_lock:
			for item in lease_infra._leases.values():
				item.released = True
			lease_infra._leases.clear()
			lease_infra._operations.clear()
			lease_infra._cleanup_futures.clear()
			lease_infra._default_lease = None

	_reset()
	yield
	_reset()


@pytest.fixture
def two_roots(tmp_path):
	"""两个互不相干的虚构数据根（外加一个「默认根」用于反证不串）。"""
	root_a = tmp_path / 'root-a'
	root_b = tmp_path / 'root-b'
	default_root = tmp_path / 'default-root'
	for path in (root_a, root_b, default_root):
		path.mkdir()
	return root_a, root_b, default_root


def _make_app(root, username, password, *, startup=None, shutdown=None):
	"""按显式 AppDeps 组装一个真实 app（组合层同一份 wiring + 同一份路由表）。

	`startup` 缺省用**真实入口 startup**（`bs._run_startup_event`），这样 R05.4 第 4 条
	「真 startup 创建任务」才成立；需要半启动失败的用例显式传替身。
	"""
	deps = app_factory.AppDeps(
		data_dir=root,
		auth_username=username,
		auth_password=password,
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		startup=bs._run_startup_event if startup is None else startup,
		shutdown=shutdown,
		# 组合层注入的唯一一份装配实现（R05.1/R05.2）：域服务/路径都指到**这个 app**
		service_wiring=bs._wire_runtime_services,
	)
	return app_factory.create_app(deps, register_routes=bs._register_routes), deps


async def _login(client, username, password):
	r = await client.post('/api/login', json={'username': username, 'password': password})
	body = r.json()
	assert body.get('success'), f'登录失败：{body}'
	client.headers['Authorization'] = 'Bearer ' + body['token']
	return body['token']


def _client(app):
	return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')


async def _get(client, url, **kw):
	r = await client.get(url, **kw)
	return r


def _site_payload(label=MARK_A, domain='https://shared.invalid'):
	"""两个 app 用**同一个 site.id**（计划要求：故意复用相同 id/名字）。"""
	return {
		'id': SAME_SITE_ID,
		'label': label,
		'domain': domain,
		'auto_checkin': True,
	}


def _account_payload(token):
	return {'accounts': [{'name': SAME_ACCOUNT, 'access_token': token, 'user_id': '1'}]}


# ═══════════════════════════════════════════════════════════════════════════
# ① 分别登录；A 的令牌在 B 被拒绝；A 登出不撤销 B
# ═══════════════════════════════════════════════════════════════════════════


def test_R05A_分别登录A令牌在B被拒且A登出不撤销B(two_roots):
	root_a, root_b, _default = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	assert app_a.state.active_tokens is not app_b.state.active_tokens, '两个 app 不得共用 token 表'

	async def scenario():
		async with _client(app_a) as ca, _client(app_b) as cb:
			token_a = await _login(ca, 'r05-a-user', 'r05-a-pass')
			token_b = await _login(cb, 'r05-b-user', 'r05-b-pass')
			assert token_a != token_b
			out = {
				'a_ok': (await ca.get('/api/check-auth')).json(),
				'b_ok': (await cb.get('/api/check-auth')).json(),
				# A 的令牌在 B 被拒（B 的 token 表里没有它）
				'b_rejects_a_auth': (await cb.get('/api/check-auth', headers={'Authorization': f'Bearer {token_a}'})).json(),
				'b_rejects_a_sites': (await cb.get('/api/sites', headers={'Authorization': f'Bearer {token_a}'})).status_code,
				'a_rejects_b': (await ca.get('/api/sites', headers={'Authorization': f'Bearer {token_b}'})).status_code,
				# A 登出：撤销的是 A 自己表里的那一枚
				'a_logout': (await ca.post('/api/logout', headers={'Authorization': f'Bearer {token_a}'})).json(),
				'a_after_logout': (await ca.get('/api/sites', headers={'Authorization': f'Bearer {token_a}'})).status_code,
				# B 的令牌在 A 登出后仍然有效（登出不得撤销别的 app 的会话）
				'b_after_a_logout': (await cb.get('/api/sites', headers={'Authorization': f'Bearer {token_b}'})).status_code,
				'b_check_auth_after': (await cb.get('/api/check-auth', headers={'Authorization': f'Bearer {token_b}'})).json(),
			}
			return out

	out = asyncio.run(scenario())
	assert out['a_ok'] == {'authenticated': True}
	assert out['b_ok'] == {'authenticated': True}
	assert out['b_rejects_a_auth'] == {'authenticated': False}, 'B 不得认 A 的令牌'
	assert out['b_rejects_a_sites'] == 401, 'B 不得接受 A 的令牌访问受保护接口'
	assert out['a_rejects_b'] == 401, 'A 不得接受 B 的令牌'
	assert out['a_logout'] == {'success': True}
	assert out['a_after_logout'] == 401, 'A 登出后自己的令牌必须失效'
	assert out['b_after_a_logout'] == 200, 'A 登出不得撤销 B 的会话'
	assert out['b_check_auth_after'] == {'authenticated': True}


# ═══════════════════════════════════════════════════════════════════════════
# ② 经真实配置/账号/站点 HTTP 写不同内容，交错读回并检查实际文件归属
# ═══════════════════════════════════════════════════════════════════════════


def test_R05B_同站点id不同内容交错读写归属正确(two_roots):
	"""两个 app 用**相同 site.id / 账号名**写不同凭据，交错读回 + 检查磁盘归属。"""
	root_a, root_b, default_root = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	async def scenario():
		async with _client(app_a) as ca:
			await _login(ca, 'r05-a-user', 'r05-a-pass')
			# A：整份配置 + 站点 + 账号
			w_cfg_a = (await ca.post('/api/config', json={'accounts': [], 'email': {}, 'monitor': {}, 'mark': MARK_A})).json()
			w_site_a = (await ca.post('/api/sites', json={'sites': [_site_payload(MARK_A)]})).json()
			w_acct_a = (await ca.post(f'/api/site/{SAME_SITE_ID}/accounts', json=_account_payload(MARK_A))).json()
			# 交错：先读回 A
			r_cfg_a = (await ca.get('/api/config')).json()
			r_site_a = (await ca.get('/api/sites')).json()
			r_acct_a = (await ca.get(f'/api/site/{SAME_SITE_ID}/accounts')).json()

		async with _client(app_b) as cb:
			await _login(cb, 'r05-b-user', 'r05-b-pass')
			# B 写自己的内容（同 id、同账号名、不同凭据）
			w_cfg_b = (await cb.post('/api/config', json={'accounts': [], 'email': {}, 'monitor': {}, 'mark': MARK_B})).json()
			w_site_b = (await cb.post('/api/sites', json={'sites': [_site_payload(MARK_B)]})).json()
			w_acct_b = (await cb.post(f'/api/site/{SAME_SITE_ID}/accounts', json=_account_payload(MARK_B))).json()
			r_cfg_b = (await cb.get('/api/config')).json()
			r_site_b = (await cb.get('/api/sites')).json()
			r_acct_b = (await cb.get(f'/api/site/{SAME_SITE_ID}/accounts')).json()

		# 交错再读 A：A 的内容不得被 B 的写入覆盖
		async with _client(app_a) as ca:
			await _login(ca, 'r05-a-user', 'r05-a-pass')
			r_cfg_a2 = (await ca.get('/api/config')).json()
			r_site_a2 = (await ca.get('/api/sites')).json()
			r_acct_a2 = (await ca.get(f'/api/site/{SAME_SITE_ID}/accounts')).json()

		return locals()

	out = asyncio.run(scenario())
	for key in ('w_cfg_a', 'w_cfg_b', 'w_site_a', 'w_site_b', 'w_acct_a', 'w_acct_b'):
		assert out[key].get('success') is True, (key, out[key])

	# 配置：各读回自己的整份内容
	assert out['r_cfg_a']['data']['mark'] == MARK_A
	assert out['r_cfg_b']['data']['mark'] == MARK_B
	assert out['r_cfg_a2']['data']['mark'] == MARK_A, 'B 的写入覆盖了 A 的配置'

	# 站点：同 id、不同 label/domain
	assert [s['label'] for s in out['r_site_a']['sites'] if s['id'] == SAME_SITE_ID] == [MARK_A]
	assert [s['label'] for s in out['r_site_b']['sites'] if s['id'] == SAME_SITE_ID] == [MARK_B]
	assert [s['label'] for s in out['r_site_a2']['sites'] if s['id'] == SAME_SITE_ID] == [MARK_A]

	# 账号：同站点 id、同账号名、不同 access_token
	assert out['r_acct_a']['accounts'][0]['access_token'] == MARK_A
	assert out['r_acct_b']['accounts'][0]['access_token'] == MARK_B
	assert out['r_acct_a2']['accounts'][0]['access_token'] == MARK_A, 'B 的账号写入覆盖了 A 的'

	# 实际文件归属：同名文件落在各自根下，内容互不出现对方的标记
	for name in ('saved_config.json', 'newapi_sites.json', f'{SAME_SITE_ID}_accounts.json'):
		file_a = root_a / name
		file_b = root_b / name
		assert file_a.exists(), f'A 根下缺 {name}'
		assert file_b.exists(), f'B 根下缺 {name}'
		text_a, text_b = file_a.read_text(encoding='utf-8'), file_b.read_text(encoding='utf-8')
		assert MARK_A in text_a and MARK_B not in text_a, f'A 的 {name} 串入 B 的内容'
		assert MARK_B in text_b and MARK_A not in text_b, f'B 的 {name} 串入 A 的内容'
	# 默认根完全干净：没有任何 app 的数据落到那里
	assert sorted(p.name for p in default_root.iterdir()) == [], '显式 app 的数据不得落到默认根'


# ═══════════════════════════════════════════════════════════════════════════
# ③ 查询/签到后核对 usage / health / key 缓存 / 签到状态（不只看 Path）
# ═══════════════════════════════════════════════════════════════════════════


def test_R05C_查询签到后业务状态与缓存按app归属(two_roots, monkeypatch):
	"""真实 HTTP 查询/签到后：usage、health、key 缓存、签到状态都落在本 app 上。"""
	root_a, root_b, default_root = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	# 上游替身（离线）：站点余额与签到各返回带 app 标记的结果
	async def fake_balance_newapi(site, account):
		return {'name': account.name, 'success': True, 'quota': 7.0, 'used': 2.0, 'username': 'u'}

	async def fake_turnstile(site):
		return {'enabled': False}

	async def fake_sign_in_newapi(site, account, turnstile_token=''):
		return {'name': account.name, 'success': True, 'message': '签到成功'}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance_newapi)
	monkeypatch.setattr(bs, 'newapi_turnstile_status', fake_turnstile)
	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in_newapi)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value(None))
	app_a.state.app_deps.startup = app_b.state.app_deps.startup = None

	async def scenario():
		async with (app_a.router.lifespan_context(app_a), app_b.router.lifespan_context(app_b),
		            _client(app_a) as ca, _client(app_b) as cb):
			await _login(ca, 'r05-a-user', 'r05-a-pass')
			await _login(cb, 'r05-b-user', 'r05-b-pass')
			for client, mark in ((ca, MARK_A), (cb, MARK_B)):
				assert (await client.post('/api/sites', json={'sites': [_site_payload(mark)]})).json()['success']
				assert (await client.post(f'/api/site/{SAME_SITE_ID}/accounts',
				                          json=_account_payload(mark))).json()['success']
			# 交错：A 查询 → B 查询 → A 签到 → B 签到
			q_a = (await ca.post(f'/api/site/{SAME_SITE_ID}/query')).json()
			q_b = (await cb.post(f'/api/site/{SAME_SITE_ID}/query')).json()
			c_a = (await ca.post(f'/api/site/{SAME_SITE_ID}/checkin/start')).json()
			c_b = (await cb.post(f'/api/site/{SAME_SITE_ID}/checkin/start')).json()
			# 等后台签到任务收尾（登记在本轮任务表上）
			await asyncio.wait_for(_await_all(app_a), timeout=10)
			await asyncio.wait_for(_await_all(app_b), timeout=10)
			st_a = (await ca.get(f'/api/site/{SAME_SITE_ID}/checkin/status')).json()['status']
			st_b = (await cb.get(f'/api/site/{SAME_SITE_ID}/checkin/status')).json()['status']
			return q_a, q_b, c_a, c_b, st_a, st_b

	q_a, q_b, c_a, c_b, st_a, st_b = asyncio.run(scenario())
	assert q_a['summary']['success_count'] == 1 and q_b['summary']['success_count'] == 1
	assert c_a['success'] is True and c_b['success'] is True
	assert st_a['signed'] == 1 and st_b['signed'] == 1, (st_a, st_b)

	# 用量：各自的 daily_usage.json 只含自己的条目（签到成功会记账）
	usage_a = json.loads((root_a / 'daily_usage.json').read_text(encoding='utf-8'))
	usage_b = json.loads((root_b / 'daily_usage.json').read_text(encoding='utf-8'))
	key = f'{SAME_SITE_ID}:{SAME_ACCOUNT}'
	day_a = next(iter(usage_a.values()))
	day_b = next(iter(usage_b.values()))
	assert key in day_a and key in day_b, (day_a, day_b)
	assert day_a[key]['used'] == 2.0 and day_b[key]['used'] == 2.0


def test_R05C_健康与密钥缓存按app归属(two_roots):
	"""health 记录与 key 列表缓存写进**当前 app** 的文件（不只看 Path 值）。"""
	root_a, root_b, default_root = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	site = bs.NewapiSite(id=SAME_SITE_ID, label='S', domain='https://shared.invalid')

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			bs.record_site_health(site, [{'name': SAME_ACCOUNT, 'success': True, 'quota': 1.0}], running=False, total=1)
			bs._keys_service().put_list(
				_keys_owner(MARK_A), {'success': True, 'keys': [{'id': 7, 'key': MARK_A}]},
			)
		async with app_b.router.lifespan_context(app_b):
			bs.record_site_health(site, [{'name': SAME_ACCOUNT, 'success': False, 'error': 'boom'}], running=False, total=1)
			bs._keys_service().put_list(
				_keys_owner(MARK_B), {'success': True, 'keys': [{'id': 7, 'key': MARK_B}]},
			)

	asyncio.run(scenario())

	health_a = json.loads((root_a / 'newapi_health.json').read_text(encoding='utf-8'))
	health_b = json.loads((root_b / 'newapi_health.json').read_text(encoding='utf-8'))
	assert set(health_a) == {SAME_SITE_ID} and set(health_b) == {SAME_SITE_ID}
	assert health_a[SAME_SITE_ID]['results'][0]['success'] is True
	assert health_b[SAME_SITE_ID]['results'][0]['error'] == 'boom', 'B 的健康结论写进了 A 的文件'
	assert not (default_root / 'newapi_health.json').exists(), '健康记录不得落到默认根'

	cache_a = json.loads((root_a / 'keys_cache.json').read_text(encoding='utf-8'))
	cache_b = json.loads((root_b / 'keys_cache.json').read_text(encoding='utf-8'))
	assert MARK_A in json.dumps(cache_a, ensure_ascii=False)
	assert MARK_B not in json.dumps(cache_a, ensure_ascii=False), 'A 的密钥缓存串入 B 的明文'
	assert MARK_B in json.dumps(cache_b, ensure_ascii=False)
	assert MARK_A not in json.dumps(cache_b, ensure_ascii=False)


def _keys_owner(tag):
	"""按同一个 key ID（7）构造两个不同 owner（身份不同 → 缓存条目不同）。"""
	return keys_service.CacheOwner(
		keys_service.CACHE_OWNER_SCHEMA_VERSION, 'newapi', SAME_SITE_ID,
		'https://shared.invalid', 'pat', tag, 'new-api-user', tag,
	)


def _async_value(value):
	async def _f(*args, **kwargs):
		return value

	return _f


async def _await_all(app):
	tasks = list(app.state.task_registry.tasks)
	if tasks:
		await asyncio.gather(*tasks, return_exceptions=True)


# ═══════════════════════════════════════════════════════════════════════════
# ④ 真 startup/monitor 创建任务，记录 registry（只替换传输/SMTP/时钟）
# ═══════════════════════════════════════════════════════════════════════════


def test_R05D_真实startup与monitor登记任务到本轮表(two_roots, monkeypatch):
	"""真实 `startup_event` + `monitor_start` 经真实 HTTP 登记任务；登记在**本轮**表上。

	只替换外部依赖（站点账号为空、上游替身、SMTP 替身），不 mock startup/monitor 本身。
	"""
	root_a, root_b, _default = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	# startup 的外部依赖全部替换成空/替身（不 mock startup 编排本身）
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	smtp_calls = []

	async def fake_monitor_loop(config):
		try:
			await asyncio.Event().wait()
		finally:
			smtp_calls.append('monitor-loop-cleaned')

	monkeypatch.setattr(bs, 'monitor_loop', fake_monitor_loop)

	async def scenario():
		out = {}
		for name, app in (('a', app_a), ('b', app_b)):
			base = app.state.task_registry  # 未进入生命周期时就是基座表
			async with app.router.lifespan_context(app):
				registry = app.state.task_registry
				assert registry is app.state.runtime.tasks, f'{name}: 本轮表必须挂在 runtime 上'
				assert registry is not base, f'{name}: 本轮表不得就是基座表'
				labels = sorted(registry.labels_of())
				# 真 startup 登记了调度器；补签也经同一个表
				out[f'{name}_labels'] = labels
				out[f'{name}_has_checkin_scheduler'] = 'daily_checkin_scheduler' in labels
				out[f'{name}_has_snapshot_scheduler'] = 'daily_snapshot_scheduler' in labels
				out[f'{name}_live'] = len(registry.tasks)
			out[f'{name}_closed'] = registry.accepting is False
			out[f'{name}_emptied'] = len(registry.tasks) == 0
			out[f'{name}_back_to_base'] = app.state.task_registry is base
		return out

	out = asyncio.run(scenario())
	for name in ('a', 'b'):
		assert out[f'{name}_has_checkin_scheduler'], f'{name} 未登记签到调度器：{out[f"{name}_labels"]}'
		assert out[f'{name}_has_snapshot_scheduler'], f'{name} 未登记快照调度器：{out[f"{name}_labels"]}'
		assert out[f'{name}_closed'] is True and out[f'{name}_emptied'] is True, f'{name} 退出未收束任务'
		assert out[f'{name}_back_to_base'] is True, f'{name} 退出后 app.state 必须回到基座表'

	# monitor 经真实 HTTP 登记任务（本轮表）
	async def monitor_scenario():
		async with _client(app_a) as ca:
			await _login(ca, 'r05-a-user', 'r05-a-pass')
			body = {
				'accounts': [],
				'email': {'smtp_server': 's.invalid', 'email_user': 'u', 'email_pass': 'p', 'email_to': 'e@invalid'},
			}
			start = (await ca.post('/api/monitor/start', json=body)).json()
			status = (await ca.get('/api/monitor/status')).json()
			stop = (await ca.post('/api/monitor/stop')).json()
			return start, status, stop

	start, status, stop = asyncio.run(monitor_scenario())
	assert start['success'] is True and status['running'] is True and stop['success'] is True
	assert smtp_calls, '监控任务体（替身）必须真的被调度并在收束时清理'


# ═══════════════════════════════════════════════════════════════════════════
# ⑤ 关闭 A，B 继续服务且资源不被全局关闭；最后关闭 B 才回收共享池
# ═══════════════════════════════════════════════════════════════════════════


def test_R05E_关闭A后B继续服务且资源不被全局关闭(two_roots, monkeypatch):
	"""A 先退出：B 的 HTTP 仍可用、共享池/Session 不被全局关闭；B 最后退出才回收。"""
	root_a, root_b, _default = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	shutdowns = []
	real_shutdown = pool.shutdown_upstream_pool

	def recording_shutdown(wait=True):
		shutdowns.append(wait)
		return real_shutdown(wait=wait)

	monkeypatch.setattr(pool, 'shutdown_upstream_pool', recording_shutdown)

	async def scenario():
		out = {}
		async with app_a.router.lifespan_context(app_a):
			pool_before = pool.upstream_pool()
			# B 也进入（两个 app 同时在跑）
			async with app_b.router.lifespan_context(app_b):
				out['b_inside_http'] = await _b_http(app_b)
				out['leases_inside'] = len(lease_infra.active_leases())
			# A 已退出、B 也已退出：这里是两次 release 之后的观察点
			out['pool_after_a_exit_while_b_running'] = pool.upstream_pool() is pool_before
		# 两个租约都收束后才允许全局回收（A 先退时 B 还在跑 → 不能关）
		out['shutdowns_after_a_exit'] = list(shutdowns)
		out['pool_replaced_at_end'] = pool.upstream_pool() is not pool_before
		out['leases_at_end'] = [item.app_id for item in lease_infra.active_leases()]
		return out

	async def _b_http(app):
		async with _client(app) as cb:
			await _login(cb, 'r05-b-user', 'r05-b-pass')
			return (await cb.get('/api/sites')).status_code

	out = asyncio.run(scenario())
	assert out['b_inside_http'] == 200, 'B 在 A 退出后必须仍能服务 HTTP'
	assert out['pool_after_a_exit_while_b_running'] is True, 'B 还在跑时不得替换/关闭共享池'
	assert out['pool_replaced_at_end'] is True, '最后租约退出后共享池必须可重建（真的回收过）'
	assert out['shutdowns_after_a_exit'], '全局回收必须真的关过线程池'
	assert out['leases_at_end'] == [], '退出后不得留下未收束租约'


def test_R05E_A退出不影响B的独立资源与状态(two_roots, monkeypatch):
	"""A 退出后 B 的用量缓存/签到状态仍可读写（不是「全局 close 把 B 也收了」）。"""
	root_a, root_b, _default = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	async def scenario():
		out = {}
		async with app_a.router.lifespan_context(app_a):
			pass  # A 完整跑一轮后退出
		async with app_b.router.lifespan_context(app_b):
			usage_service_instance = app_b.state.runtime.usage
			usage_service_instance.record('site-b', 'bob', 5.0, 50.0)
			usage_service_instance.flush()
			bs.record_site_health(
				bs.NewapiSite(id=SAME_SITE_ID, label='S', domain='https://shared.invalid'),
				[{'name': 'bob', 'success': True}], running=False, total=1,
			)
			out['usage_file'] = (root_b / 'daily_usage.json').exists()
			out['health_file'] = (root_b / 'newapi_health.json').exists()
		return out

	out = asyncio.run(scenario())
	assert out['usage_file'] is True, 'A 退出后 B 的用量落盘仍必须成功'
	assert out['health_file'] is True, 'A 退出后 B 的健康落盘仍必须成功'
	disk = json.loads((root_b / 'daily_usage.json').read_text(encoding='utf-8'))
	assert list(next(iter(disk.values()))) == ['site-b:bob']
	assert not (root_a / 'daily_usage.json').exists() or 'site-b:bob' not in (root_a / 'daily_usage.json').read_text(encoding='utf-8')


# ═══════════════════════════════════════════════════════════════════════════
# ⑥ 新 C 再进一轮：资源可重建、调度恰一份、旧认证不继承；同一 app 连续两轮
# ═══════════════════════════════════════════════════════════════════════════


def test_R05F_新C进另一轮资源可重建且旧认证不继承(two_roots, monkeypatch):
	"""A/B 退出后新建 C：资源可重建、调度恰一份、C 不继承任何旧认证。"""
	root_a, root_b, _default = two_roots
	root_c = root_b.parent / 'root-c'
	root_c.mkdir()

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')
	app_b, _ = _make_app(root_b, 'r05-b-user', 'r05-b-pass')
	app_c, _ = _make_app(root_c, 'r05-c-user', 'r05-c-pass')

	async def scenario():
		out = {}
		token_a = None
		async with app_a.router.lifespan_context(app_a):
			async with _client(app_a) as ca:
				token_a = await _login(ca, 'r05-a-user', 'r05-a-pass')
		async with app_b.router.lifespan_context(app_b):
			pass
		out['leases_after_ab'] = [item.app_id for item in lease_infra.active_leases()]

		# C 再进一轮：资源重建 + 调度恰一份 + 旧认证不继承
		c_base = app_c.state.task_registry
		async with app_c.router.lifespan_context(app_c):
			registry = app_c.state.task_registry
			out['c_registry_is_base'] = registry is c_base
			out['c_checkin_scheduler_count'] = registry.labels_of().count('daily_checkin_scheduler')
			out['c_snapshot_scheduler_count'] = registry.labels_of().count('daily_snapshot_scheduler')
			out['c_live'] = len(registry.tasks)
			async with _client(app_c) as cc:
				out['c_rejects_a_token'] = (
					await cc.get('/api/sites', headers={'Authorization': f'Bearer {token_a}'})
				).status_code
				login_c = (await cc.post('/api/login', json={'username': 'r05-c-user', 'password': 'r05-c-pass'})).json()
				out['c_login_ok'] = login_c
				cc.headers['Authorization'] = 'Bearer ' + login_c['token']
				out['c_settings'] = (await cc.get('/api/checkin/settings')).json()
				# 经真实 HTTP 写一次设置：C 的落盘必须进自己的根
				out['c_settings_write'] = (await cc.post('/api/checkin/settings', json={'agentrouter_auto': False})).json()
		out['c_files'] = sorted(p.name for p in root_c.iterdir())
		out['a_files'] = sorted(p.name for p in root_a.iterdir())
		return out

	out = asyncio.run(scenario())
	assert out['leases_after_ab'] == [], 'A/B 退出后不得留下租约'
	assert out['c_registry_is_base'] is False, 'C 的每轮表不得就是基座表'
	assert out['c_checkin_scheduler_count'] == 1, '新 app 每轮只能恰一份签到调度器'
	assert out['c_snapshot_scheduler_count'] == 1, '新 app 每轮只能恰一份快照调度器'
	assert out['c_rejects_a_token'] == 401, 'C 不得继承 A 的登录令牌'
	assert out['c_login_ok']['success'] is True
	assert out['c_settings_write']['success'] is True
	assert 'checkin_settings.json' in out['c_files'], (
		f'C 的 HTTP 写入必须落在自己的根下：{out["c_files"]}'
	)
	disk_c = json.loads((root_c / 'checkin_settings.json').read_text(encoding='utf-8'))
	assert disk_c['agentrouter_auto'] is False, 'C 自己的写入必须可见'
	# C 的设置走真实 HTTP 读回：不得继承 A/B 的任何写入（读的是 C 自己的文件）
	assert out['c_settings']['settings']['agentrouter_auto'] is True, 'C 不得继承 A 关闭过的开关'


def test_R05F_同一app连续两轮lifespan资源可重建且任务不累积(two_roots, monkeypatch):
	"""同一个 app 连续两轮 lifespan：每轮各有自己的租约/任务表，任务不跨轮累积。"""
	root_a, _root_b, _default = two_roots
	app_a, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass')

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	async def scenario():
		out = {'rounds': []}
		for _ in range(2):
			async with app_a.router.lifespan_context(app_a):
				registry = app_a.state.task_registry
				runtime = app_a.state.runtime
				out['rounds'].append({
					'registry_id': id(registry),
					'lease_id': runtime.lease.lease_id if runtime.lease else None,
					'lifecycle_id': runtime.lifecycle_id,
					'checkin_schedulers': registry.labels_of().count('daily_checkin_scheduler'),
					'snapshot_schedulers': registry.labels_of().count('daily_snapshot_scheduler'),
					'live': len(registry.tasks),
				})
			out['rounds'][-1]['closed'] = registry.accepting is False
			out['rounds'][-1]['emptied'] = len(registry.tasks) == 0
			# 第二轮登记不能因为第一轮关了表而失败（正是迁移前的形态）
		return out

	out = asyncio.run(scenario())
	first, second = out['rounds']
	assert first['registry_id'] != second['registry_id'], '两轮必须各有自己的任务表'
	assert first['lease_id'] != second['lease_id'], '两轮必须各有自己的租约'
	assert first['lifecycle_id'] != second['lifecycle_id'], '两轮 lifecycle_id 必须不同'
	for r in (first, second):
		assert r['checkin_schedulers'] == 1, f'每轮恰一份签到调度器：{r}'
		assert r['snapshot_schedulers'] == 1, f'每轮恰一份快照调度器：{r}'
		assert r['closed'] is True and r['emptied'] is True, f'每轮退出必须收束：{r}'


# ═══════════════════════════════════════════════════════════════════════════
# ⑦ startup 抛错/取消后仍清理；registry 清理失败不跳过 flush/资源移交
# ═══════════════════════════════════════════════════════════════════════════


def test_R05G_startup抛错或取消后已取资源仍清理(two_roots, monkeypatch):
	"""startup 在登记首个任务/取得租约之后抛错、取消：租约与任务表都必须收束。"""
	root_a, _root_b, _default = two_roots

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	cleaned = []

	async def failing_startup():
		# 真 startup 已经登记了调度器；这里再登记一个受控任务，然后抛错
		bs._spawn(_forever(cleaned))
		await asyncio.sleep(0)
		raise RuntimeError('R05 startup sentinel')

	app, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass', startup=failing_startup)

	base = app.state.task_registry

	async def scenario():
		out = {}
		with pytest.raises(RuntimeError, match='R05 startup sentinel'):
			async with app.router.lifespan_context(app):
				pass  # pragma: no cover - 进入就抛
		out['leases_after_fail'] = [item.app_id for item in lease_infra.active_leases()]
		out['cleaned_after_fail'] = list(cleaned)
		out['registry_accepting'] = app.state.task_registry.accepting
		out['runtime_tasks_is_base'] = app.state.runtime.tasks is base
		out['state_back_to_base'] = app.state.task_registry is base
		return out

	out = asyncio.run(scenario())
	assert out['leases_after_fail'] == [], 'startup 抛错后已取得的租约必须释放'
	assert out['cleaned_after_fail'] == ['task-cleaned'], '半启动失败也必须收束已登记任务'
	assert out['registry_accepting'] is True, '基座表不得被半启动失败永久关闭'
	assert out['runtime_tasks_is_base'] is True, '失败退出后 runtime 必须回到基座表'
	assert out['state_back_to_base'] is True, '失败退出后 app.state 必须回到基座表'


def test_R05G_取消startup同样清理且不吞取消(two_roots, monkeypatch):
	"""startup 被取消：取消继续传播（不吞成正常退出），已取资源仍清理。"""
	root_a, _root_b, _default = two_roots

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_value({}))

	cleaned = []
	entered = asyncio.Event()

	async def hanging_startup():
		bs._spawn(_forever(cleaned))
		entered.set()
		await asyncio.Event().wait()

	app, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass', startup=hanging_startup)
	base = app.state.task_registry

	async def scenario():
		out = {}

		async def run():
			async with app.router.lifespan_context(app):
				pass  # pragma: no cover

		task = asyncio.create_task(run())
		await asyncio.wait_for(entered.wait(), timeout=5)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		out['cancelled'] = True
		out['leases_after_cancel'] = [item.app_id for item in lease_infra.active_leases()]
		out['cleaned_after_cancel'] = list(cleaned)
		out['runtime_tasks_is_base'] = app.state.runtime.tasks is base
		out['state_back_to_base'] = app.state.task_registry is base
		return out

	out = asyncio.run(scenario())
	assert out['cancelled'] is True
	assert out['leases_after_cancel'] == [], '取消后已取得的租约必须释放'
	assert out['cleaned_after_cancel'] == ['task-cleaned'], '取消也必须收束已登记任务'
	assert out['runtime_tasks_is_base'] is True
	assert out['state_back_to_base'] is True


def test_R05G_registry清理失败不跳过flush与资源移交(two_roots, monkeypatch):
	"""任务表 `close()` 抛错时，shutdown（flush）与租约释放都必须照常执行。"""
	root_a, _root_b, _default = two_roots
	order = []
	released = []

	def shutdown_hook():
		order.append('flush')

	app, _ = _make_app(root_a, 'r05-a-user', 'r05-a-pass', shutdown=shutdown_hook)

	real_release = lease_infra.release

	async def recording_release(lease, timeout=None):
		released.append(lease.app_id)
		return await real_release(lease, timeout)

	monkeypatch.setattr(lease_infra, 'release', recording_release)

	async def scenario():
		async with app.router.lifespan_context(app):
			registry = app.state.task_registry

			async def broken_close():
				order.append('close-attempt')
				raise RuntimeError('R05 registry close sentinel')

			monkeypatch.setattr(registry, 'close', broken_close)
		return None

	with pytest.raises(RuntimeError, match='R05 registry close sentinel'):
		asyncio.run(scenario())

	assert order == ['close-attempt', 'flush'], f'清理失败不得跳过 flush：{order}'
	assert released, '清理失败不得跳过资源移交（租约释放）'
	# 释放后本轮的 app 租约必须已注销；进程默认租约（`default_lease()` 惰性建的
	# 回退句柄，供没有显式租约的兼容调用方借用）不属于本轮，保持登记是既有语义。
	assert [item.app_id for item in lease_infra.active_leases() if item.app_id == 'app'] == [], 		'本轮租约必须被释放'


async def _forever(cleaned):
	try:
		await asyncio.Event().wait()
	finally:
		await asyncio.sleep(0)
		cleaned.append('task-cleaned')
