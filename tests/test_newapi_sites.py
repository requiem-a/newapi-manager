"""通用 new-api 站点层的离线单测：站点注册表、按站点隔离、签到与 Turnstile 分支。

不发任何上游请求 —— 用假 Response 驱动。
    .venv/bin/python -m pytest test_newapi_sites.py -q
"""

import asyncio
import json
from datetime import datetime

import pytest

import backend.services.health as health_service
import backend.services.usage as usage_service
import balance_server as bs


class FakeResponse:
	"""够用的 curl_cffi Response 替身。"""

	def __init__(self, status_code=200, payload=None, body=None, content_type='application/json; charset=utf-8'):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': content_type}
		self.cookies = {}

	def json(self):
		return json.loads(self.text)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
	"""把站点注册表、账号文件、状态文件、用量快照、健康记录全部指到 tmp_path，避免碰真实配置。

	用量与健康记录的路径、缓存真正由服务模块持有（§6.5）：必须替换服务模块的绑定并
	reset_cache()，只改 bs.USAGE_FILE / 给 bs._usage_cache 赋值动不到服务缓存。
	"""
	sites_file = tmp_path / 'newapi_sites.json'
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', sites_file)
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	# NewapiSite.accounts_path()/state_path() 用 __file__ 所在目录，这里改成 tmp_path
	# R04-b：站点路径的数据根由组合层显式绑定（`bs.DATA_DIR`），模型不再有隐式全局根。
	# 把绑定根指到 tmp_path 就隔离了真实读写的账号/状态文件，且走的是生产解析链。
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	# 用量快照也必须隔离：save_usage_data 是整文件覆盖，写错地方会抹掉真实历史
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	usage_service.reset_cache()
	# 健康记录同理：health_service 持有路径与唯一缓存，入口包装共享同一份
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	health_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()


def write_sites(sandbox, sites):
	(sandbox / 'newapi_sites.json').write_text(json.dumps(sites, ensure_ascii=False), encoding='utf-8')


def site(id='tabitoken', label='TaBiAI', domain='https://tabitoken.com', **kw):
	return bs.NewapiSite(id=id, label=label, domain=domain, **kw)


def cookie_account(name='cookie', api_user='42', **kw):
	return bs.NewapiAccountItem(name=name, auth='cookie', cookies={'session': 'test-session', 'extra': 'value'}, api_user=api_user, **kw)


def test_cookie_account_roundtrip_and_validation(sandbox):
	s = site()
	acc = cookie_account(disabled=True)
	bs.save_newapi_accounts(s, [acc])
	assert bs.load_newapi_accounts(s) == [acc]
	assert bs.NewapiAccountItem(name='legacy', access_token='t', user_id='1').auth == 'token'
	with pytest.raises(ValueError):
		bs.NewapiAccountItem(name='invalid', auth='cookie')
	with pytest.raises(ValueError):
		bs.NewapiAccountItem(name='invalid', auth='unknown')


def test_cookie_query_uses_site_headers_and_records_health(sandbox, monkeypatch):
	s = site(api_user_key='x-user', quota_per_unit=100)
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [cookie_account(access_token='stale-token', user_id='old')])

	async def request(s_, method, path, headers, json_body=None):
		assert (method, path) == ('GET', s.user_info_path)
		assert headers['x-user'] == '42'
		assert headers['Cookie'] == 'extra=value; session=test-session'
		assert 'Authorization' not in headers
		return FakeResponse(payload={'success': True, 'data': {'quota': 250, 'used_quota': 100}})

	monkeypatch.setattr(bs, 'newapi_request', request)
	out = asyncio.run(bs.query_site(s.id))
	assert out['results'][0]['quota'] == 2.5
	health = json.loads(health_service.NEWAPI_HEALTH_FILE.read_text(encoding='utf-8'))
	assert health[s.id]['results'][0]['name'] == 'cookie'
	assert 'test-session' not in json.dumps(health)
	assert 'Cookie' not in bs._newapi_headers(s, bs.NewapiAccountItem(name='t', access_token='token', user_id='1'))


def test_cookie_checkin_sync_keys_and_usage_keep_site_namespace(sandbox, monkeypatch):
	s = site()
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [cookie_account()])
	hits = []

	async def request(s_, method, path, headers, json_body=None):
		if path == s.status_path:
			return FakeResponse(payload={'data': {'turnstile_check': False}})
		assert 'session=test-session' in headers['Cookie']
		assert 'Authorization' not in headers
		hits.append((method, path))
		if path == s.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 100000}})
		return FakeResponse(payload={'success': True, 'data': {'stats': {'checked_in_today': True}}})

	monkeypatch.setattr(bs, 'newapi_request', request)
	asyncio.run(bs.run_newapi_checkin(s))
	assert bs.newapi_state(s)['signed'] == 1
	assert ('POST', s.sign_in_path) in hits
	sync = asyncio.run(bs.site_checkin_sync(s.id))
	assert sync['results'][0]['auth'] == 'cookie'
	assert sync['results'][0]['user_id'] == '42'
	assert sync['checked_in'] == 1
	ctx, err = asyncio.run(bs.resolve_key_ctx(f'site:{s.id}:0'))
	assert err is None
	asyncio.run(ctx.request('GET', '/api/token/'))
	assert ('GET', '/api/token/') in hits
	today = datetime.now().strftime('%Y-%m-%d')
	assert set(bs.load_usage_data()[today]) == {f'{s.id}:cookie'}


def test_cookie_snapshot_and_disabled_accounts_are_isolated(sandbox, monkeypatch):
	s = site()
	disabled = site(id='disabled', disabled=True)
	write_sites(sandbox, [s.model_dump(), disabled.model_dump()])
	bs.save_newapi_accounts(s, [cookie_account(), cookie_account('off', '43', disabled=True)])
	bs.save_newapi_accounts(disabled, [cookie_account()])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
	# take_daily_snapshot 会先取 WAF cookies（真实实现要出网打挑战页）；
	# 返回空 Cookie 只跳过旧格式账号部分，new-api 站点部分照常执行。
	async def no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', no_waf)

	async def request(s_, method, path, headers, json_body=None):
		assert s_.id == s.id
		assert headers[s.api_user_key] == '42'
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', request)
	asyncio.run(bs.take_daily_snapshot())
	assert set(bs.load_usage_data()[datetime.now().strftime('%Y-%m-%d')]) == {f'{s.id}:cookie'}
	assert [a.name for a in bs.active_newapi_accounts(s)] == ['cookie']
	assert bs.active_newapi_accounts(disabled) == []
	assert len(asyncio.run(bs.query_site(s.id))['results']) == 1
	assert len(asyncio.run(bs.site_checkin_info_all(s.id))['accounts']) == 1


def test_cookie_turnstile_redeems_saved_account_once(sandbox, monkeypatch):
	s = site()
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [cookie_account(), cookie_account('off', '43', disabled=True)])
	hits = []

	async def request(s_, method, path, headers, json_body=None):
		hits.append(path)
		assert path == s.sign_in_path + '?turnstile=challenge%2B%26'
		assert 'session=test-session' in headers['Cookie']
		return FakeResponse(payload={'success': True})

	monkeypatch.setattr(bs, 'newapi_request', request)
	req = bs.SiteCookieCheckinRequest(name='cookie', turnstile='challenge+&')
	assert asyncio.run(bs.site_cookie_checkin(s.id, req))['result']['success']
	assert bs.newapi_state(s)['accounts']['cookie']['status'] == 'signed'
	assert not asyncio.run(bs.site_cookie_checkin(s.id, req.model_copy(update={'name': 'off'})))['success']
	assert not asyncio.run(bs.site_cookie_checkin(s.id, req.model_copy(update={'turnstile': ''})))['success']
	assert len(hits) == 1

	async def fail(*args, **kwargs):
		hits.append('failed')
		raise ConnectionError('offline')

	monkeypatch.setattr(bs, 'newapi_request', fail)
	assert not asyncio.run(bs.site_cookie_checkin(s.id, req))['result']['success']
	assert hits.count('failed') == 1


def test_browser_confirmation_wins_over_eventual_get_false(sandbox, monkeypatch):
	"""浏览器已收到签到成功后，即使随后 GET 仍是旧状态，也不能把弹窗结果改成失败。"""
	s = site()
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])

	async def request(s_, method, path, headers, json_body=None):
		if path == s.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		# 模拟上游状态接口最终一致性延迟：签到 POST 已成功，但 GET 暂时还返回未签到。
		return FakeResponse(payload={'success': True, 'data': {'stats': {'checked_in_today': False, 'total_checkins': 1}}})

	monkeypatch.setattr(bs, 'newapi_request', request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	req = bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
		name='n', auth='token', user_id='1', status='signed', checked_at=datetime.now().timestamp(),
	)])
	out = asyncio.run(bs.site_checkin_sync(s.id, req))
	assert out['checked_in'] == 1
	assert out['results'][0]['success'] is True
	assert bs.newapi_state(s)['accounts']['n']['status'] == 'signed'
	assert bs.newapi_state(s)['accounts']['n']['confirmed_by_frontend'] is True


def _audit_checkin_site(sandbox, monkeypatch):
	s = site()
	write_sites(sandbox, [s.model_dump()])
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	bs.save_newapi_accounts(s, [acc])

	async def no_balance(*args):
		return {'success': False}

	monkeypatch.setattr(bs, 'query_balance_newapi', no_balance)
	return s, acc


def _confirmation(account, checked_at=None, status='signed'):
	return bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
		name=account.name, auth=account.auth, user_id=account.identity, status=status,
		checked_at=checked_at if checked_at is not None else datetime.now().timestamp(),
	)])


def test_confirmation_persists_without_upstream_and_is_idempotent(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)
	monkeypatch.setattr(bs, 'newapi_request', lambda *a, **k: pytest.fail('确认接口不得等待上游'))
	assert asyncio.run(bs.site_checkin_confirm(s.id, _confirmation(acc)))['success']
	assert asyncio.run(bs.site_checkin_confirm(s.id, _confirmation(acc, status='already')))['success']
	persisted = json.loads(s.state_path(data_dir=sandbox).read_text(encoding='utf-8'))
	assert persisted['signed'] == 1 and persisted['already'] == 0
	assert persisted['accounts']['n']['user_id'] == '1'
	wrong = acc.model_copy(update={'user_id': 'other'})
	assert not asyncio.run(bs.site_checkin_confirm(s.id, _confirmation(wrong)))['success']
	assert bs.newapi_state(s)['signed'] == 1


@pytest.mark.parametrize('previous_date', [None, '2000-01-01'])
def test_sync_does_not_reuse_undated_or_previous_day_success(sandbox, monkeypatch, previous_date):
	s, _ = _audit_checkin_site(sandbox, monkeypatch)
	st = bs.newapi_state(s)
	st.update(date=previous_date, accounts={'n': {'status': 'signed', 'auth': 'token', 'user_id': '1'}})

	async def offline(*args):
		return {'success': False, 'error': 'offline'}

	monkeypatch.setattr(bs, 'newapi_checkin_info', offline)
	out = asyncio.run(bs.site_checkin_sync(s.id))
	assert not out['results'][0]['success']
	assert out['results'][0]['status'] == 'pending'
	assert out['checked_in'] == 0 and st['signed'] == 0


def test_sync_filters_disabled_deleted_and_replaced_account_records(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)
	accounts = [acc.model_copy(update={'name': name, 'user_id': str(i)}) for i, name in enumerate(['active', 'disabled', 'deleted', 'replaced'])]
	bs.save_newapi_accounts(s, accounts)
	for account in accounts:
		asyncio.run(bs.site_checkin_confirm(s.id, _confirmation(account)))
	bs.save_newapi_accounts(s, [accounts[0], accounts[1].model_copy(update={'disabled': True}), accounts[3].model_copy(update={'user_id': 'new-user'})])

	async def offline(*args):
		return {'success': False, 'error': 'offline'}

	monkeypatch.setattr(bs, 'newapi_checkin_info', offline)
	# 未同步时的只读状态也不能再展示删除/禁用/换身份账号的成功。
	status = asyncio.run(bs.site_checkin_status(s.id))['status']
	assert [a['name'] for a in status['accounts']] == ['active']
	out = asyncio.run(bs.site_checkin_sync(s.id))
	assert out['total'] == 2 and out['checked_in'] == 1
	assert set(bs.newapi_state(s)['accounts']) == {'active', 'replaced'}
	assert bs.newapi_state(s)['accounts']['replaced']['status'] == 'pending'


def test_late_sync_cannot_overwrite_concurrent_confirmation(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)

	async def scenario():
		started, release = asyncio.Event(), asyncio.Event()

		async def stale_info(*args):
			started.set()
			await release.wait()
			return {'success': True, 'checked_in_today': False}

		monkeypatch.setattr(bs, 'newapi_checkin_info', stale_info)
		task = asyncio.create_task(bs.site_checkin_sync(s.id))
		await started.wait()
		assert (await bs.site_checkin_confirm(s.id, _confirmation(acc)))['success']
		release.set()
		return await task

	out = asyncio.run(scenario())
	assert out['results'][0]['success'] and out['results'][0]['status'] == 'signed'
	assert out['checked_in'] == bs.newapi_state(s)['signed'] == 1


def test_late_server_failure_cannot_overwrite_browser_success(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)

	async def no_turnstile(*args):
		return {'enabled': False}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', no_turnstile)

	async def scenario():
		started, release = asyncio.Event(), asyncio.Event()

		async def rejected(*args):
			started.set()
			await release.wait()
			return {'success': False, 'message': 'expired challenge'}

		monkeypatch.setattr(bs, 'sign_in_newapi', rejected)
		task = asyncio.create_task(bs.run_newapi_checkin(s))
		await started.wait()
		assert (await bs.site_checkin_confirm(s.id, _confirmation(acc)))['success']
		release.set()
		await task

	asyncio.run(scenario())
	assert bs.newapi_state(s)['signed'] == 1 and bs.newapi_state(s)['failed'] == 0


def test_sync_crossing_midnight_does_not_overwrite_new_day_confirmation(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)

	class Clock(datetime):
		current = datetime(2026, 9, 19, 23, 59, 59)

		@classmethod
		def now(cls):
			return cls.current

	monkeypatch.setattr(bs, 'datetime', Clock)

	async def scenario():
		started, release = asyncio.Event(), asyncio.Event()

		async def stale_info(*args):
			started.set()
			await release.wait()
			return {'success': True, 'checked_in_today': False}

		monkeypatch.setattr(bs, 'newapi_checkin_info', stale_info)
		task = asyncio.create_task(bs.site_checkin_sync(s.id))
		await started.wait()
		Clock.current = datetime(2026, 9, 20, 0, 0, 1)
		assert (await bs.site_checkin_confirm(s.id, _confirmation(acc, Clock.current.timestamp())))['success']
		release.set()
		return await task

	out = asyncio.run(scenario())
	assert not out['success'] and '日期' in out['error']
	st = bs.newapi_state(s)
	assert st['date'] == '2026-09-20' and st['signed'] == 1


def test_sync_rechecks_account_identity_after_upstream_await(sandbox, monkeypatch):
	s, acc = _audit_checkin_site(sandbox, monkeypatch)

	async def replaced_info(*args):
		bs.save_newapi_accounts(s, [acc.model_copy(update={'user_id': 'new-user'})])
		return {'success': True, 'checked_in_today': True}

	async def balance(*args):
		return {'success': True, 'used': 1, 'quota': 2}

	monkeypatch.setattr(bs, 'newapi_checkin_info', replaced_info)
	monkeypatch.setattr(bs, 'query_balance_newapi', balance)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: pytest.fail('旧身份余额不可写回新账号'))
	out = asyncio.run(bs.site_checkin_sync(s.id))
	assert out['results'] == [] and out['checked_in'] == 0
	assert bs.newapi_state(s)['accounts'] == {}


# ===== 站点注册表 =====


def test_注册表不存在时用种子初始化(sandbox, monkeypatch):
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [{'id': 'gorouter', 'label': 'GoRouter', 'domain': 'https://gorouter.app'}])
	sites = bs.load_newapi_sites()
	assert [s.id for s in sites] == ['gorouter']
	assert (sandbox / 'newapi_sites.json').exists(), '初始化后应落盘，否则每次启动都重建'


def test_站点默认路径与新版newapi一致(sandbox):
	s = site()
	assert s.sign_in_path == '/api/user/checkin', '签到走 checkin，不是旧的 sign_in'
	assert s.status_path == '/api/status'
	assert s.api_user_key == 'new-api-user'
	assert s.quota_per_unit == 500000


def test_历史文件名可显式指定(sandbox):
	s = site(id='gorouter', accounts_file='gorouter_accounts.json', state_file='gorouter_checkin_state.json')
	assert s.accounts_path(data_dir=sandbox).name == 'gorouter_accounts.json', '升级到通用实现后旧账号文件要原地可用'
	assert s.state_path(data_dir=sandbox).name == 'gorouter_checkin_state.json'
	# 未指定时按 id 生成
	assert site(id='foo').accounts_path(data_dir=sandbox).name == 'foo_accounts.json'


def test_按id查站点(sandbox):
	write_sites(sandbox, [{'id': 'a', 'label': 'A', 'domain': 'https://a.com'}])
	assert bs.get_newapi_site('a').label == 'A'
	assert bs.get_newapi_site('nope') is None


# ===== 站点分区（公益 / 付费） =====


def test_未标注分区默认公益(sandbox):
	"""老 newapi_sites.json 里没有 tier 字段，升级后必须落到公益而不是加载失败。"""
	write_sites(sandbox, [{'id': 'a', 'label': 'A', 'domain': 'https://a.com'}])
	assert bs.get_newapi_site('a').tier == 'public'


def test_付费分区能落盘并在重启后读回(sandbox):
	s = site(id='paid-site', tier='paid')
	bs.save_newapi_sites([s])
	assert json.loads((sandbox / 'newapi_sites.json').read_text(encoding='utf-8'))[0]['tier'] == 'paid', '分区要写进注册表，否则重启就丢'
	assert bs.get_newapi_site('paid-site').tier == 'paid'


def test_非法分区值被拒绝(sandbox):
	"""分区只有 public/paid 两种，别让手改 JSON 写进一个前端不认识的值。"""
	with pytest.raises(Exception):
		site(id='a', tier='freebie')


def test_种子站点都标了公益():
	"""种子里的都是公益站；付费站由用户自己在站点管理里加。

	不能用 sandbox 夹具：它会把 NEWAPI_SEED_SITES 清成 []。这里只读模块常量，不碰文件。
	"""
	assert {s.get('tier') for s in bs.NEWAPI_SEED_SITES} == {'public'}


# ===== 账号按站点隔离 =====


def test_两个站点的账号互不干扰(sandbox):
	s1, s2 = site(id='gorouter'), site(id='tabitoken')
	bs.save_newapi_accounts(s1, [bs.NewapiAccountItem(name='g1', access_token='t1', user_id='1')])
	bs.save_newapi_accounts(s2, [bs.NewapiAccountItem(name='t1', access_token='t2', user_id='2')])
	assert [a.name for a in bs.load_newapi_accounts(s1)] == ['g1']
	assert [a.name for a in bs.load_newapi_accounts(s2)] == ['t1']


def test_账号文件缺失返回空列表(sandbox):
	assert bs.load_newapi_accounts(site(id='never-created')) == []


# ===== 请求构造 =====


def test_请求头带bearer与站点自定义的user键(sandbox):
	s = site(api_user_key='x-user')
	acc = bs.NewapiAccountItem(name='n', access_token='tok', user_id='42')
	h = bs._newapi_headers(s, acc)
	assert h['Authorization'] == 'Bearer tok'
	assert h['x-user'] == '42', 'api_user_key 可按站点覆盖'
	assert h['Referer'] == 'https://tabitoken.com/console'


def test_请求打到站点自己的域名(sandbox, monkeypatch):
	seen = {}

	def fake_exec(pool, fn):
		# run_in_executor 的替身：直接调用同步函数
		raise AssertionError('不该走到这里')

	async def fake_request(s, method, path, headers, json_body=None):
		seen['url'] = s.domain + path
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	asyncio.run(bs.query_balance_newapi(site(), acc))
	assert seen['url'] == 'https://tabitoken.com/api/user/self'


def test_余额换算用站点自己的quota单位(sandbox, monkeypatch):
	async def fake_request(s, method, path, headers, json_body=None):
		return FakeResponse(payload={'success': True, 'data': {'quota': 5000000, 'used_quota': 500000, 'username': 'u'}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	r = asyncio.run(bs.query_balance_newapi(site(), acc))
	assert (r['quota'], r['used']) == (10.0, 1.0)
	# 换个单位，同样的上游数据应换出不同美元数
	r2 = asyncio.run(bs.query_balance_newapi(site(quota_per_unit=1000000), acc))
	assert (r2['quota'], r2['used']) == (5.0, 0.5)


# ===== Turnstile 探测 =====


def test_turnstile状态从status接口读且不硬编码sitekey(sandbox, monkeypatch):
	async def fake_request(s, method, path, headers, json_body=None):
		assert path == '/api/status'
		return FakeResponse(payload={'data': {'turnstile_check': True, 'turnstile_site_key': '0xABC'}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	v = asyncio.run(bs.newapi_turnstile_status(site()))
	assert v == {'enabled': True, 'site_key': '0xABC', 'probed': True}


def test_turnstile探测失败保守假定已开启(sandbox, monkeypatch):
	async def boom(*a, **kw):
		raise RuntimeError('网络炸了')

	monkeypatch.setattr(bs, 'newapi_request', boom)
	v = asyncio.run(bs.newapi_turnstile_status(site()))
	assert v['enabled'] is True and v['probed'] is False, '探不到时宁可提示手动签，也别让自动签到静默失败'


def test_turnstile缓存按站点分开(sandbox, monkeypatch):
	calls = []

	async def fake_request(s, method, path, headers, json_body=None):
		calls.append(s.id)
		return FakeResponse(payload={'data': {'turnstile_check': s.id == 'a', 'turnstile_site_key': 'k-' + s.id}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	a, b = site(id='a'), site(id='b')
	va1 = asyncio.run(bs.newapi_turnstile_status(a))
	vb1 = asyncio.run(bs.newapi_turnstile_status(b))
	va2 = asyncio.run(bs.newapi_turnstile_status(a))  # 命中缓存
	assert va1['site_key'] == 'k-a' and vb1['site_key'] == 'k-b'
	assert va1['enabled'] is True and vb1['enabled'] is False
	assert va2 == va1
	assert calls == ['a', 'b'], '同一站点第二次应命中缓存，且缓存不能跨站点串'


# ===== 签到 =====


def _stub_signin(monkeypatch, responses):
	"""按账号名给出不同的签到响应。"""

	async def fake_request(s, method, path, headers, json_body=None):
		if method == 'GET' and path == s.status_path:
			return FakeResponse(payload={'data': {'turnstile_check': False}})
		if method == 'GET' and path == s.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		name = headers[s.api_user_key]
		return responses[name]

	monkeypatch.setattr(bs, 'newapi_request', fake_request)


def test_签到成功与今日已签区分(sandbox, monkeypatch):
	_stub_signin(
		monkeypatch,
		{
			'1': FakeResponse(payload={'success': True, 'message': '签到成功，获得 $7.5'}),
			'2': FakeResponse(payload={'success': False, 'message': '今日已签到'}),
		},
	)
	s = site()
	r1 = asyncio.run(bs.sign_in_newapi(s, bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')))
	r2 = asyncio.run(bs.sign_in_newapi(s, bs.NewapiAccountItem(name='n2', access_token='t', user_id='2')))
	assert r1['success'] and r1['already_signed'] is False
	assert r2['success'] and r2['already_signed'] is True, '已签到算成功，不该记为失败'


def test_turnstile拦截被标出来而不是当成账号问题(sandbox, monkeypatch):
	_stub_signin(monkeypatch, {'1': FakeResponse(payload={'success': False, 'message': 'Turnstile token 为空'})})
	r = asyncio.run(bs.sign_in_newapi(site(), bs.NewapiAccountItem(name='n', access_token='t', user_id='1')))
	assert r['success'] is False and r['turnstile_blocked'] is True


def test_开着turnstile时整轮标为需手动验证不打上游(sandbox, monkeypatch):
	"""Turnstile 是站点策略，不是账号问题：整轮标中性态 manual，不能一片红让用户以为账号坏了。"""
	s = site()
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name=f'n{i}', access_token='t', user_id=str(i)) for i in range(14)])
	signin_calls = []

	async def fake_request(s_, method, path, headers, json_body=None):
		if method == 'GET' and path == s_.status_path:
			return FakeResponse(payload={'data': {'turnstile_check': True, 'turnstile_site_key': '0xK'}})
		signin_calls.append(path)
		return FakeResponse(payload={'success': False, 'message': 'Turnstile token 为空'})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	asyncio.run(bs.run_newapi_checkin(s, trigger='auto'))
	st = bs.newapi_state(s)
	assert st['manual'] == 14 and st['failed'] == 0 and st['signed'] == 0
	assert signin_calls == [], '开着 Turnstile 时不该让 14 个账号各打一次上游拿同一句报错'
	assert 'Turnstile' in st['accounts']['n0']['message']
	assert st['accounts']['n0']['status'] == 'manual'


def test_单账号子任务异常时留日志且不中断整轮(sandbox, monkeypatch):
	"""return_exceptions=True 让单账号异常不中断整轮，但不能吞掉无声：
	异常必须写进站点日志，否则该账号只会永远停在"等待签到"且无从排查。"""
	s = site()
	write_sites(sandbox, [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='ok', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='boom', access_token='t', user_id='2'),
	])

	async def ts_off(_site):
		return {'enabled': False}

	async def fake_sign_in(_s, acc, turnstile_token=''):
		if acc.name == 'boom':
			raise RuntimeError('模拟 provider 突发异常')
		return {'name': acc.name, 'success': True, 'message': '签到成功'}

	async def fake_balance(_s, acc):
		return {'name': acc.name, 'success': True, 'quota': 10.0, 'used': 2.0}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', ts_off)
	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in)
	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	asyncio.run(bs.run_newapi_checkin(s, trigger='manual'))

	st = bs.newapi_state(s)
	assert st['accounts']['ok']['status'] == 'signed', '一个账号异常不能拖垮其他账号'
	assert st['accounts']['boom']['status'] == 'pending'
	joined = '\n'.join(log['message'] for log in st['logs'])
	assert 'boom' in joined and '签到子任务异常' in joined and '模拟 provider 突发异常' in joined, (
		f'子任务异常必须写进站点日志，实际日志: {joined}'
	)
	assert st['running'] is False and st['finished_at'], '异常轮次也要正常收尾复位'


def test_签到状态按站点隔离且各自落盘(sandbox, monkeypatch):
	a, b = site(id='a', label='A'), site(id='b', label='B')
	write_sites(sandbox, [a.model_dump(), b.model_dump()])
	bs.save_newapi_accounts(a, [bs.NewapiAccountItem(name='a1', access_token='t', user_id='1')])
	bs.save_newapi_accounts(b, [bs.NewapiAccountItem(name='b1', access_token='t', user_id='1')])

	async def fake_request(s_, method, path, headers, json_body=None):
		if method == 'GET' and path == s_.status_path:
			return FakeResponse(payload={'data': {'turnstile_check': False}})
		if method == 'GET' and path == s_.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		# a 站签到成功，b 站失败
		if s_.id == 'a':
			return FakeResponse(payload={'success': True, 'message': '签到成功'})
		return FakeResponse(payload={'success': False, 'message': '账号异常'})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a_: None)
	asyncio.run(bs.run_newapi_checkin(a))
	asyncio.run(bs.run_newapi_checkin(b))
	assert bs.newapi_state(a)['signed'] == 1 and bs.newapi_state(a)['failed'] == 0
	assert bs.newapi_state(b)['signed'] == 0 and bs.newapi_state(b)['failed'] == 1
	assert json.loads((sandbox / 'a_checkin_state.json').read_text(encoding='utf-8'))['signed'] == 1
	assert json.loads((sandbox / 'b_checkin_state.json').read_text(encoding='utf-8'))['failed'] == 1


def test_签到状态恢复后running被清掉(sandbox):
	s = site(id='a')
	(sandbox / 'a_checkin_state.json').write_text(
		json.dumps({'running': True, 'date': '2026-08-11', 'total': 3, 'accounts': {}}), encoding='utf-8'
	)
	bs.load_newapi_checkin_state(s)
	st = bs.newapi_state(s)
	assert st['running'] is False, '进程重启后不该以为还在跑'
	assert st['date'] == '2026-08-11' and st['total'] == 3


# ===== 自动签到开关 =====


def test_站点开关合并成扁平设置(sandbox):
	write_sites(
		sandbox,
		[
			{'id': 'gorouter', 'label': 'G', 'domain': 'https://g.com', 'auto_checkin': True},
			{'id': 'tabitoken', 'label': 'T', 'domain': 'https://t.com', 'auto_checkin': False},
		],
	)
	merged = bs._all_checkin_settings()
	assert merged['gorouter_auto'] is True
	assert merged['tabitoken_auto'] is False
	assert 'anyrouter_auto' in merged and 'agentrouter_auto' in merged


def test_更新站点开关写回站点文件(sandbox):
	write_sites(sandbox, [{'id': 'tabitoken', 'label': 'T', 'domain': 'https://t.com', 'auto_checkin': True}])
	out = asyncio.run(bs.update_checkin_settings({'tabitoken_auto': False}))
	assert out['settings']['tabitoken_auto'] is False
	assert json.loads((sandbox / 'newapi_sites.json').read_text())[0]['auto_checkin'] is False


def test_旧的gorouter_auto开关迁移到站点(sandbox, monkeypatch, tmp_path):
	"""通用化之前 gorouter 的开关存在 checkin_settings.json，迁移时不能把用户关掉的开关悄悄打开。"""
	settings_file = tmp_path / 'checkin_settings.json'
	settings_file.write_text(json.dumps({'anyrouter_auto': False, 'gorouter_auto': False}), encoding='utf-8')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', settings_file)
	write_sites(sandbox, [{'id': 'gorouter', 'label': 'G', 'domain': 'https://g.com', 'auto_checkin': True}])
	monkeypatch.setitem(bs._checkin_service().settings, 'anyrouter_auto', True)

	bs.load_checkin_settings()

	assert bs._checkin_service().settings['anyrouter_auto'] is False
	assert json.loads((sandbox / 'newapi_sites.json').read_text())[0]['auto_checkin'] is False
	assert 'gorouter_auto' not in json.loads(settings_file.read_text()), '迁移完要去掉旧键，否则每次启动都覆盖站点里的新值'


# ===== 接口层 =====


def test_未知站点返回明确错误(sandbox):
	write_sites(sandbox, [])
	for coro in (
		bs.get_site_accounts('nope'),
		bs.query_site('nope'),
		bs.site_checkin_start('nope'),
		bs.site_turnstile('nope'),
		bs.site_checkin_status('nope'),
		bs.site_checkin_sync('nope'),
	):
		out = asyncio.run(coro)
		assert out['success'] is False and 'nope' in out['error']


def test_保存站点拒绝重复id(sandbox):
	out = asyncio.run(
		bs.save_sites({'sites': [{'id': 'a', 'label': 'A', 'domain': 'https://a.com'}, {'id': 'a', 'label': 'B', 'domain': 'https://b.com'}]})
	)
	assert out['success'] is False and '重复' in out['error']


def test_保存站点拒绝非法id_裸域名自动补全https(sandbox):
	bad_id = asyncio.run(bs.save_sites({'sites': [{'id': 'a b/c', 'label': 'A', 'domain': 'https://a.com'}]}))
	assert bad_id['success'] is False
	bare_domain = asyncio.run(bs.save_sites({'sites': [{'id': 'a', 'label': 'A', 'domain': 'a.com'}]}))
	assert bare_domain['success'] is True, '不带 http 前缀的裸域名应该自动补全 https://'
	assert bare_domain['sites'][0]['domain'] == 'https://a.com'


def test_保存站点会去掉域名末尾斜杠(sandbox):
	out = asyncio.run(bs.save_sites({'sites': [{'id': 'a', 'label': 'A', 'domain': 'https://a.com/'}]}))
	assert out['sites'][0]['domain'] == 'https://a.com', '末尾斜杠会让拼出的路径变成 //api/...'


def test_保存站点接受大小写scheme并规范化(sandbox):
	out = asyncio.run(bs.save_sites({'sites': [{'id': 'a', 'label': 'A', 'domain': 'HtTp://a.com/'}]}))
	assert out['success'] is True
	assert out['sites'][0]['domain'] == 'http://a.com'


@pytest.mark.parametrize('domain', ['ftp://a.com', 'https://'])
def test_保存站点拒绝非法根地址(sandbox, domain):
	out = asyncio.run(bs.save_sites({'sites': [{'id': 'a', 'label': 'A', 'domain': domain}]}))
	assert out['success'] is False


def test_读取旧站点配置时自动补全裸域名(sandbox):
	write_sites(sandbox, [{'id': 'a', 'label': 'A', 'domain': 'a.com'}])
	assert bs.get_newapi_site('a').domain == 'https://a.com'


def test_站点账号拒绝同名账号(sandbox):
	s = site(id='dup')
	write_sites(sandbox, [s.model_dump()])
	out = asyncio.run(
		bs.post_site_accounts(
			'dup',
			{
				'accounts': [
					{'name': 'same', 'access_token': 't1', 'user_id': '1'},
					{'name': 'same', 'access_token': 't2', 'user_id': '2'},
				]
			},
		)
	)
	assert out['success'] is False and '重复' in out['error']


def test_遗留同名账号配置不能启动签到(sandbox, monkeypatch):
	s = site(id='dup')
	write_sites(sandbox, [s.model_dump()])
	s.accounts_path(data_dir=sandbox).write_text(
		json.dumps(
			[
				{'name': 'same', 'access_token': 't1', 'user_id': '1'},
				{'name': 'same', 'access_token': 't2', 'user_id': '2'},
			]
		),
		encoding='utf-8',
	)
	started = []
	monkeypatch.setattr(bs, 'start_newapi_checkin', lambda *args, **kwargs: started.append(True))
	out = asyncio.run(bs.site_checkin_start('dup'))
	assert out['success'] is False and '重复' in out['error']
	assert started == []


def test_turnstile缓存按代理模式隔离(sandbox, monkeypatch):
	calls = []

	async def fake_request(s_, method, path, headers, json_body=None):
		calls.append(s_.use_proxy)
		return FakeResponse(
			payload={'data': {'turnstile_check': True, 'turnstile_site_key': 'key' if s_.use_proxy else ''}}
		)

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	direct = site(id='same', use_proxy=False)
	proxied = site(id='same', use_proxy=True)
	first = asyncio.run(bs.newapi_turnstile_status(direct))
	second = asyncio.run(bs.newapi_turnstile_status(proxied))
	assert first['site_key'] == ''
	assert second['site_key'] == 'key'
	assert calls == [False, True]


def test_同步状态用未挂turnstile的get核对(sandbox, monkeypatch):
	"""浏览器脚本签完后，后端必须靠 GET 读真实状态，而不是相信脚本的自报。"""
	s = site()
	bs.save_newapi_accounts(
		s,
		[
			bs.NewapiAccountItem(name='n1', access_token='t', user_id='1'),
			bs.NewapiAccountItem(name='n2', access_token='t', user_id='2'),
		],
	)
	write_sites(sandbox, [s.model_dump()])
	methods = []

	async def fake_request(s_, method, path, headers, json_body=None):
		methods.append((method, path))
		if path == s_.sign_in_path:
			checked = headers[s_.api_user_key] == '1'
			return FakeResponse(
				payload={'success': True, 'data': {'stats': {'checked_in_today': checked, 'total_checkins': 3, 'total_quota': 0}}}
			)
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	out = asyncio.run(bs.site_checkin_sync('tabitoken'))

	assert out['checked_in'] == 1 and out['total'] == 2
	assert all(m == 'GET' for m, _ in methods), '同步只读状态，绝不能顺手 POST 触发签到'
	assert bs.newapi_state(s)['trigger'] == 'browser'
	assert bs.newapi_state(s)['accounts']['n2']['status'] == 'pending', '尚未签到不等于签到请求失败'


def test_同步时查询失败沿用旧状态不标红(sandbox, monkeypatch):
	"""GET 核对被拦/失败时并不知道账号的真实签到状态，不能反向把已签成功的账号覆盖成 failed。"""
	s = site()
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	write_sites(sandbox, [s.model_dump()])
	st = bs.newapi_state(s)
	st['date'] = datetime.now().strftime('%Y-%m-%d')
	st['accounts'] = {'n1': {'status': 'already', 'message': '今日已签到', 'time': datetime.now().isoformat(), 'auth': 'token', 'user_id': '1'}}

	async def fake_request(s_, method, path, headers, json_body=None):
		if path == s_.sign_in_path:
			return FakeResponse(status_code=503, payload={'success': False, 'message': 'Service Unavailable'})
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	out = asyncio.run(bs.site_checkin_sync('tabitoken'))

	acc = bs.newapi_state(s)['accounts']['n1']
	assert acc['status'] == 'already', '查询失败时不知道真实状态，应沿用旧状态，不能无端标红'
	assert out['results'][0]['success'] is True, '响应也必须保持成功，否则前端还会重复签到'
	assert out['results'][0]['verified'] is False
	assert out['checked_in'] == 1


def test_同步时查询失败且无旧状态挂待定(sandbox, monkeypatch):
	s = site()
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	write_sites(sandbox, [s.model_dump()])

	async def fake_request(s_, method, path, headers, json_body=None):
		if path == s_.sign_in_path:
			raise RuntimeError('connection reset')
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	asyncio.run(bs.site_checkin_sync('tabitoken'))

	acc = bs.newapi_state(s)['accounts']['n1']
	assert acc['status'] == 'pending', '没有旧状态可沿用时应挂 pending，不是 failed'
	assert '核对失败' in acc['message']


def test_探测非newapi站点给出可读原因(sandbox, monkeypatch):
	async def fake_request(s_, method, path, headers, json_body=None):
		return FakeResponse(body='<html>hi</html>', content_type='text/html')

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.probe_site({'domain': 'https://example.com'}))
	assert out['success'] is False and 'JSON' in out['error']


def test_探测newapi站点回传版本与turnstile(sandbox, monkeypatch):
	async def fake_request(s_, method, path, headers, json_body=None):
		return FakeResponse(
			payload={
				'data': {
					'version': 'v1.0.0-rc.23',
					'system_name': 'TaBiAI',
					'checkin_enabled': True,
					'turnstile_check': True,
					'quota_per_unit': 500000,
				}
			}
		)

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.probe_site({'domain': 'https://tabitoken.com/'}))
	assert out['success'] is True
	assert out['info']['system_name'] == 'TaBiAI' and out['info']['turnstile_check'] is True


def test_探测自动补全裸域名https(sandbox, monkeypatch):
	async def fake_request(probe, method, path, headers, timeout=None):
		assert probe.domain == 'https://tabitoken.com'
		class Resp:
			status_code = 200
			def json(self): return {'data': {'version': '1.0', 'system_name': 'TaBiAI', 'turnstile_check': True}}
		return Resp()
	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.probe_site({'domain': 'tabitoken.com'}))
	assert out['success'] is True, '不带 http 前缀的裸域名应该自动补全 https://'
	assert out['info']['system_name'] == 'TaBiAI'


# ===== 禁用（站点级 / 账号级）：完全跳过，不入统计 =====


def _two_accounts(s):
	bs.save_newapi_accounts(
		s,
		[
			bs.NewapiAccountItem(name='ok', access_token='t', user_id='1'),
			bs.NewapiAccountItem(name='banned', access_token='t', user_id='2', disabled=True),
		],
	)


def test_禁用账号在查询时被跳过(sandbox, monkeypatch):
	s = site()
	_two_accounts(s)
	write_sites(sandbox, [s.model_dump()])
	hits = []

	async def fake_request(s_, method, path, headers, json_body=None):
		hits.append(headers[s_.api_user_key])
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.query_site(s.id))

	assert [r['name'] for r in out['results']] == ['ok'], '禁用账号不该出现在结果里'
	assert hits == ['1'], '禁用账号连一次上游请求都不该打'


def test_禁用站点查询直接拒绝且不打上游(sandbox, monkeypatch):
	s = site(disabled=True)
	_two_accounts(s)
	write_sites(sandbox, [s.model_dump()])
	calls = []
	monkeypatch.setattr(bs, 'newapi_request', lambda *a, **k: calls.append(1) or FakeResponse())
	out = asyncio.run(bs.query_site(s.id))
	assert out['success'] is False and '禁用' in out['error']
	assert calls == [], '禁用站点不该打任何上游请求'


def test_禁用站点或账号不参与每日快照(sandbox, monkeypatch):
	"""快照是总览总额的唯一来源，禁用对象在这里被排除就等于从所有统计里消失。"""
	enabled = site(id='a', label='A')
	disabled_site = site(id='b', label='B', disabled=True)
	_two_accounts(enabled)
	bs.save_newapi_accounts(disabled_site, [bs.NewapiAccountItem(name='x', access_token='t', user_id='9')])
	write_sites(sandbox, [enabled.model_dump(), disabled_site.model_dump()])
	# take_daily_snapshot 会先取 WAF cookies，替身返回空即跳过旧格式账号部分
	async def no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', no_waf)

	async def fake_request(s_, method, path, headers, json_body=None):
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	monkeypatch.setattr(bs, 'record_account_usage', lambda *a: None)
	asyncio.run(bs.take_daily_snapshot())

	usage = bs.load_usage_data()[datetime.now().strftime('%Y-%m-%d')]
	assert 'a:ok' in usage
	assert 'a:banned' not in usage, '禁用账号不入快照'
	assert 'b:x' not in usage, '禁用站点不入快照'


def test_用量接口过滤禁用对象(sandbox, monkeypatch):
	"""已经落盘的历史快照里可能还有禁用前的数据，出参时必须再过滤一遍。"""
	s = site()
	_two_accounts(s)
	write_sites(sandbox, [s.model_dump()])
	today = datetime.now().strftime('%Y-%m-%d')
	bs.save_usage_data({today: {f'{s.id}:ok': {'used': 1, 'quota': 2}, f'{s.id}:banned': {'used': 9, 'quota': 9}}})

	baseline = asyncio.run(bs.get_today_usage())['baseline']
	assert f'{s.id}:ok' in baseline and f'{s.id}:banned' not in baseline
	history = asyncio.run(bs.get_usage_history())['history']
	assert f'{s.id}:banned' not in history[today], '历史曲线也不能把禁用账号算进去'


def test_禁用站点签到状态置空且不打上游(sandbox, monkeypatch):
	s = site(disabled=True)
	_two_accounts(s)
	write_sites(sandbox, [s.model_dump()])
	calls = []
	monkeypatch.setattr(bs, 'newapi_request', lambda *a, **k: calls.append(1) or FakeResponse())
	asyncio.run(bs.run_newapi_checkin(s, trigger='auto'))

	st = bs.newapi_state(s)
	assert st['accounts'] == {} and st['total'] == 0
	assert calls == []


def test_active账号助手站点禁用时整站为空(sandbox):
	s = site(disabled=True)
	_two_accounts(s)
	assert bs.active_newapi_accounts(s) == []
	s.disabled = False
	assert [a.name for a in bs.active_newapi_accounts(s)] == ['ok']


# ===== 上次查询结论落盘（BUG#1 / FEAT#4 查询体验）=====


def test_查询结论落盘并可读回(sandbox, monkeypatch):
	"""站点页/账号页一进来就要看到「上次检查时间 + 上次结论」，不能刷新就丢。"""
	s = site()
	_two_accounts(s)
	write_sites(sandbox, [s.model_dump()])

	async def fake_request(s_, method, path, headers, json_body=None):
		if headers[s_.api_user_key] == '2':
			return FakeResponse(status_code=401, payload={'success': False, 'message': '无权限'})
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 100000}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	asyncio.run(bs.query_site(s.id))

	rec = bs.load_newapi_health()[s.id]
	assert rec['running'] is False and rec['total'] == 1, '禁用账号不入计数'
	assert rec['use_proxy'] is s.use_proxy, '出口要记下来，换代理后旧结论应失效'
	by_name = {r['name']: r for r in rec['results']}
	assert by_name['ok']['success'] is True and by_name['ok']['quota'] == 1.0
	assert by_name['ok']['used'] == 0.2


def test_健康入口与服务共享同一份状态且清缓存可读回(sandbox, monkeypatch):
	"""实现与唯一缓存归 health_service，入口只是薄包装：
	1) 两边看到同一份 dict，不能各持一份；
	2) 清缓存后从磁盘重新加载，最终记录可读回（不只检查当前内存）。"""
	s = site()
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])
	write_sites(sandbox, [s.model_dump()])

	async def fake_request(s_, method, path, headers, json_body=None):
		return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	asyncio.run(bs.query_site(s.id))

	# 同一份 dict：入口别名与服务缓存是同一个对象
	assert bs._newapi_health is health_service._newapi_health
	assert bs.load_newapi_health() is health_service.load_newapi_health()
	# 清缓存后从磁盘读回，落盘内容仍然完整
	health_service.reset_cache()
	assert bs.load_newapi_health()[s.id]['running'] is False
	assert health_service.load_newapi_health()[s.id]['total'] == 1
	# 凭据不落盘
	disk = json.loads(health_service.NEWAPI_HEALTH_FILE.read_text(encoding='utf-8'))
	for leaked in ('access_token', "'t'", 'cookies'):
		assert leaked not in json.dumps(disk)


def test_失败原因按状态码分类(sandbox, monkeypatch):
	"""token 失效 / 被限流 / 站点挂了要分开报，不能笼统一句失败。"""
	s = site()
	bs.save_newapi_accounts(
		s,
		[
			bs.NewapiAccountItem(name='bad_token', access_token='t', user_id='1'),
			bs.NewapiAccountItem(name='limited', access_token='t', user_id='2'),
			bs.NewapiAccountItem(name='down', access_token='t', user_id='3'),
			bs.NewapiAccountItem(name='weird', access_token='t', user_id='4'),
		],
	)
	write_sites(sandbox, [s.model_dump()])

	codes = {'1': 401, '2': 429, '3': 502, '4': 418}

	async def fake_request(s_, method, path, headers, json_body=None):
		code = codes[headers[s_.api_user_key]]
		return FakeResponse(status_code=code, payload={'success': False, 'message': 'nope'})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.query_site(s.id))

	reasons = {r['name']: r['reason'] for r in out['results']}
	assert reasons == {
		'bad_token': 'auth_rejected',
		'limited': 'rate_limited',
		'down': 'site_down',
		'weird': 'unknown',
	}, '401/403 凭证被拒、429 限流、5xx 站点不通，其余归 unknown'


def test_网络异常归为站点不通(sandbox, monkeypatch):
	s = site()
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])
	write_sites(sandbox, [s.model_dump()])

	async def fake_request(s_, method, path, headers, json_body=None):
		raise ConnectionError('Failed to perform, curl: (7) Failed to connect')

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	out = asyncio.run(bs.query_site(s.id))
	assert out['results'][0]['reason'] == 'site_down'


def test_查询中记录实时进度(sandbox, monkeypatch):
	"""running 期间前端轮询健康记录，能看到「已完成 X / 总数」。"""
	s = site()
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name=f'n{i}', access_token='t', user_id=str(i)) for i in range(3)])
	write_sites(sandbox, [s.model_dump()])
	seen = []

	async def fake_request(s_, method, path, headers, json_body=None):
		# 每个账号查完都会增量落盘，轮询时能看到进度推进
		rec = bs.load_newapi_health()[s.id]
		seen.append((rec['running'], rec['total'], len(rec['results'])))
		return FakeResponse(payload={'success': True, 'data': {'quota': 0, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	asyncio.run(bs.query_site(s.id))

	rec = bs.load_newapi_health()[s.id]
	assert rec['running'] is False and len(rec['results']) == 3
	# 观察点在每个账号完成之前：记录从 0 条逐个涨到 3 条，total 始终是 3
	assert all(running is True and total == 3 for running, total, _ in seen), seen
	assert [n for _, _, n in seen] == [0, 1, 2]
