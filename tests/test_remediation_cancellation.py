"""R06.6 C01—C05：真实取消与逐结果确认（计划 §R06.6 的取消类用例）。

| 用例 | 触发 | 断言 |
| --- | --- | --- |
| C01 fast | 真实 HTTP `await task.cancel()`；A 成功、B 阻塞 | A 的完整身份/日期/结果/used0 可从磁盘读回；运行态复位；可再启动 |
| C02 slow | 取消真实后台 task（不是 `running=False`） | 同上 + registry/task 归属 |
| C03 prepare/preflight | 已切节点后取消 / 普通异常 | 恢复责任不丢、无提前释放 |
| C04 query/snapshot | 单项成功后整批取消 | usage/health 不丢，不能称「无已确认项」 |
| C05 并发确认 | 成功与失败核对并发；跨日/换身份 | 只保留同日同身份成功 |

全程离线：上游调用、控制器、SMTP 都是替身；conftest 的网络守卫全程生效。
屏障用例在 `finally` 里释放 worker（不用 `asyncio.sleep(0)` 代替）。
"""

import asyncio
import json
import threading

import pytest

import backend.services.usage as usage_service
import balance_server as bs
from backend.infra import cleanup as cleanup_infra
from backend.infra import lease as lease_infra
from backend.services import observations as observations_service
from tests.test_py06_query_monitor_usage import (  # noqa: F401 - 复用既有夹具
	_async_return,
	auth_headers,
	read_usage_from_disk,
	run_http,
	site,
	today,
	write_sites,
)

WAIT = 10.0


@pytest.fixture
def r06_env(tmp_path, monkeypatch):
	"""R06 统一隔离：站点/账号/用量/健康/签到状态全部指到 tmp_path，控制器与上游全部替身。"""
	assert cleanup_infra.coordinator().wait_idle(WAIT)
	cleanup_infra.egress_gate().clear()
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'saved_config.json')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'new_accounts_config.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'agentrouter_accounts.json')
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	usage_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	bs._checkin_service().checkin_state.update(
		running=False, task=None, date=None, total=0, accounts={}, order=[], current=None,
		next_at=None, logs=[], finished_at=None, started_at=None, trigger=None, mode=None, done=0,
	)
	# 提交点是进程级共享对象：每个用例开新一轮，避免上一轮的 claim 影响本轮去重
	bs._observations().begin_run('r06-test')
	yield tmp_path
	assert cleanup_infra.coordinator().wait_idle(WAIT)
	cleanup_infra.egress_gate().clear()
	usage_service.reset_cache()


# ═══════════════════════════════════════════════════════════════════════════
# C01：fast 请求内 await 路径被真实取消 —— A 完整读盘、运行态复位、可再启动
# ═══════════════════════════════════════════════════════════════════════════


def test_C01_fast取消后已成功账号完整读盘且运行态复位可再启动(r06_env, monkeypatch):
	accounts = [
		bs.LoginAccountItem(name='c01-a', username='u', password='p'),
		bs.LoginAccountItem(name='c01-b', username='u', password='p'),
	]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_BATCH_SIZE', 2)
	monkeypatch.setattr(bs, 'WAF_IP_BUDGET', 100)

	restored = []

	class Rotator:
		ip_count = 1
		current = 0

		async def start(self):
			return True

		async def next_ip(self):
			return None

		async def restore(self):
			restored.append(True)
			return True

	monkeypatch.setattr(bs, 'ExitRotator', Rotator)

	a_done = threading.Event()
	b_started = threading.Event()
	release_b = threading.Event()

	async def fake_sign_in(acc):
		if acc.name == 'c01-a':
			a_done.set()
			return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 42.0, 'used': 7.0}
		# B 阻塞在真实 await 上：外层 `task.cancel()` 必须能打断它
		b_started.set()
		await asyncio.get_running_loop().run_in_executor(None, release_b.wait, WAIT)
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 1.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)

	async def scenario():
		task = asyncio.create_task(bs.login_checkin_fast())
		await asyncio.wait_for(asyncio.to_thread(a_done.wait, WAIT), timeout=WAIT + 1)
		await asyncio.wait_for(asyncio.to_thread(b_started.wait, WAIT), timeout=WAIT + 1)
		task.cancel()
		cancelled = False
		try:
			await asyncio.wait_for(task, timeout=WAIT)
		except asyncio.CancelledError:
			cancelled = True
		finally:
			release_b.set()
		return cancelled

	assert asyncio.run(scenario()) is True, '取消必须继续向外传播（不吞成普通失败）'

	# A 的完整身份/日期/结果/used0 从磁盘读回（模拟重启）
	reloaded = read_usage_from_disk()
	day = reloaded[today()]
	assert day['agentrouter:c01-a'] == {'used': 7.0, 'quota': 42.0, 'used0': 7.0, 'tier': 'public'}, day
	state = json.loads((r06_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert state['accounts']['c01-a']['status'] == 'signed', state['accounts']
	assert state['accounts']['c01-a']['quota'] == 42.0
	assert state['date'] == today()
	# 运行态复位：running=False、finished_at 有值、current/next_at 清空
	assert state['running'] is False, '取消后磁盘不得停在 running=true'
	assert state['finished_at'] is not None, '取消后必须写下 finished_at'
	assert state['current'] is None and state['next_at'] is None
	assert 'task' not in state, '任务句柄不持久化'
	assert bs._checkin_service().checkin_state['running'] is False
	# 代理恢复责任不丢
	assert restored, 'fast 路径必须恢复代理（轮换节点）'
	# 可再启动：运行态已复位，第二次进入不被拒绝
	monkeypatch.setattr(bs, 'sign_in_login', lambda acc: _ok(acc))
	second = asyncio.run(bs.login_checkin_fast())
	assert second['success'] is True, second


async def _ok(acc):
	return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 1.0, 'used': 1.0}


# ═══════════════════════════════════════════════════════════════════════════
# C02：slow 后台任务被真实取消 —— 运行态收尾、任务归属、可再启动
# ═══════════════════════════════════════════════════════════════════════════


def test_C02_slow后台任务真实取消后收尾且任务归属正确(r06_env, monkeypatch):
	accounts = [
		bs.LoginAccountItem(name='c02-a', username='u', password='p'),
		bs.LoginAccountItem(name='c02-b', username='u', password='p'),
	]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 3600)
	import random

	monkeypatch.setattr(random, 'shuffle', lambda seq: None)

	sign = {'n': 0}

	async def fake_sign_in(acc):
		sign['n'] += 1
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 11.0, 'used': 3.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)
	# 干净的任务表（用本轮独立 registry 观测归属）
	registry = bs._task_registry
	registry.tasks.clear()
	registry.labels.clear()

	async def scenario():
		assert bs.start_login_checkin('manual') is True
		task = bs._checkin_service().checkin_state['task']
		assert task is not None and task in registry.tasks, '任务句柄必须登记在受管任务表里'
		assert registry.labels.get(task) == 'run_login_checkin'
		# 等第一个账号落盘、进入长等待（next_at 已设）
		for _ in range(300):
			disk_ok = False
			path = r06_env / 'checkin_state.json'
			if path.exists():
				try:
					d = json.loads(path.read_text(encoding='utf-8'))
					disk_ok = (d.get('accounts', {}).get('c02-a', {}) or {}).get('status') == 'signed'
				except ValueError:
					disk_ok = False
			if disk_ok:
				break
			await asyncio.sleep(0.02)
		assert bs._checkin_service().checkin_state['next_at'] is not None, '应处于慢速长等待中'
		task.cancel()
		cancelled = False
		try:
			await asyncio.wait_for(task, timeout=WAIT)
		except asyncio.CancelledError:
			cancelled = True
		await asyncio.sleep(0)  # 让 done_callback 清理登记
		return cancelled, task

	cancelled, task = asyncio.run(scenario())
	assert cancelled is True, '真实取消（不是 running=False）必须继续传播'

	st = bs._checkin_service().checkin_state
	assert st['running'] is False, '内存运行态必须复位'
	assert st['current'] is None and st['next_at'] is None
	assert st['finished_at'] is not None
	state = json.loads((r06_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert state['running'] is False, '磁盘不得停在 running=true（SPEC-S03 的 slow-cancel 缺口）'
	assert state['finished_at'] is not None, '磁盘必须写下 finished_at'
	assert state['accounts']['c02-a']['status'] == 'signed', '已成功结果必须保留'
	reloaded = read_usage_from_disk()
	assert reloaded[today()]['agentrouter:c02-a']['quota'] == 11.0, '已成功账号的用量必须落盘'
	# registry/task 归属：取消后任务从受管表注销
	assert task not in registry.tasks
	# 可再启动（`_spawn` 需要运行中的事件循环）
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 0)

	async def restart():
		assert bs.start_login_checkin('manual') is True
		second = bs._checkin_service().checkin_state['task']
		await asyncio.wait_for(second, timeout=WAIT)
		await asyncio.sleep(0)
		return second

	second = asyncio.run(restart())
	assert bs._checkin_service().checkin_state['running'] is False
	assert second not in registry.tasks


# ═══════════════════════════════════════════════════════════════════════════
# C03：prepare 已切节点后取消 / 普通异常 —— 恢复责任不丢、无提前释放
# ═══════════════════════════════════════════════════════════════════════════


def test_C03_prepare后取消仍恢复原节点且不提前释放(r06_env, monkeypatch):
	"""`rotator.start()` 内部已经切过节点（探测出口）→ 取消必须恢复 original。"""
	events = []
	node = {'current': 'orig'}

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return _FakeResp(200, {'now': node['current'], 'all': ['orig', 'n1']})
		node['current'] = body['name']
		events.append(f'select:{body["name"]}')
		return _FakeResp(204)

	monkeypatch.setattr(bs, '_mihomo_call', controller_call)
	monkeypatch.setattr(bs, '_mihomo_controller', lambda: ('http://ctl.invalid', 's'))
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', 'G')

	# 出口探测本身是 async 函数；替换点按名现读，替换值必须是 async 函数。
	# 每个节点给不同出口 IP，否则 `start()` 会把同 IP 的候选当成不可用并自己恢复。
	async def fake_egress():
		return f'198.51.100.{1 if node["current"] == "orig" else 7}'

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	bs._query_service().rotator_restore_pending = False

	class SlowRotator(bs.ExitRotator):
		async def start(self):
			# 先真的切一次节点（模拟 prepare 阶段探测出口），再阻塞
			await self._select('n1')
			self._original = 'orig'
			self._nodes = ['n1']
			self._touched = True
			gate['entered'].set()
			await gate['release'].wait()
			return True

	gate = {'entered': asyncio.Event(), 'release': asyncio.Event()}
	monkeypatch.setattr(bs, 'ExitRotator', SlowRotator)

	async def work(account, force):
		return {'name': account.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	accounts = [bs.LoginAccountItem(name='c03-a', username='u', password='p')]

	async def scenario():
		task = asyncio.create_task(bs._run_with_rotation(accounts, work))
		await asyncio.wait_for(gate['entered'].wait(), timeout=WAIT)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())
	assert node['current'] == 'orig', f'prepare 已切节点后取消必须恢复 original：{events}'
	assert 'select:orig' in events, events
	assert bs._query_service().rotator_restore_pending is False, '成功恢复后标记必须清除'


def test_C03_普通异常也恢复且恢复失败不提前释放(r06_env, monkeypatch):
	"""普通异常同样恢复；恢复失败时责任保留（不假报已恢复、不提前清标记）。"""
	events = []
	node = {'current': 'orig'}
	put_ok = {'value': True}

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return _FakeResp(200, {'now': node['current'], 'all': ['orig', 'n1']})
		events.append(f'select:{body["name"]}')
		if body['name'] == 'orig' and not put_ok['value']:
			return _FakeResp(500)
		node['current'] = body['name']
		return _FakeResp(204)

	monkeypatch.setattr(bs, '_mihomo_call', controller_call)
	monkeypatch.setattr(bs, '_mihomo_controller', lambda: ('http://ctl.invalid', 's'))
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', 'G')
	# 出口探测本身是 async 函数；测试替换点是「按名现读的函数对象」，替换值必须是
	# async 函数（不是返回协程的 lambda —— 那样 `deps._query_egress_ip()()` 会变成
	# 「调用两次」）。
	async def fake_egress():
		return '198.51.100.7'

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])

	async def boom(account, force):
		raise RuntimeError('C03 模拟上游异常')

	accounts = [bs.LoginAccountItem(name='c03-b', username='u', password='p')]

	async def scenario():
		with pytest.raises(RuntimeError, match='C03 模拟上游异常'):
			await bs._run_with_rotation(accounts, boom)

	# 1) 恢复成功：异常照常传播、节点已恢复、标记清除
	asyncio.run(scenario())
	assert node['current'] == 'orig'
	assert bs._query_service().rotator_restore_pending is False

	# 2) 恢复失败：节点未恢复、标记保留（责任可追踪，不提前释放）
	put_ok['value'] = False
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	asyncio.run(scenario())
	assert node['current'] != 'orig', '恢复失败时节点确实没回去'
	assert bs._query_service().rotator_restore_pending is True, '恢复失败必须保留责任标记'


class _FakeResp:
	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self._payload = payload or {}

	def json(self):
		return self._payload


# ═══════════════════════════════════════════════════════════════════════════
# C04：query / snapshot 整批取消 —— 已成功项不丢，不能称「无已确认项」
# ═══════════════════════════════════════════════════════════════════════════


def test_C04_站点查询单项成功后取消_用量与健康都不丢(r06_env, monkeypatch):
	s = site(id='c04', label='C04', domain='https://c04.example', concurrency=1)
	write_sites(r06_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='a1', access_token='t', user_id='101'),
		bs.NewapiAccountItem(name='a2', access_token='t', user_id='202'),
	])
	started = asyncio.Event()

	async def fake_balance(s_, acc):
		if acc.name == 'a1':
			return {'name': acc.name, 'success': True, 'used': 12.0, 'quota': 88.0}
		started.set()
		await asyncio.Event().wait()
		return {'name': acc.name, 'success': True, 'used': 1.0, 'quota': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario():
		task = asyncio.create_task(bs.query_site(s.id))
		await asyncio.wait_for(started.wait(), timeout=WAIT)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())

	# 1) 已成功账号的用量落盘（模拟重启读回）
	reloaded = read_usage_from_disk()
	assert reloaded[today()]['c04:a1'] == {'used': 12.0, 'quota': 88.0, 'used0': 12.0, 'tier': 'public'}, reloaded
	# 2) 健康记录：running=False（不能停在「进行中」），已完成列表保留
	health = json.loads((r06_env / 'newapi_health.json').read_text(encoding='utf-8'))[s.id]
	assert health['running'] is False, '取消后健康记录不得停在 running=true（SPEC-S06）'
	assert health['total'] == 2
	assert [r['name'] for r in health['results']] == ['a1'], '已完成列表必须保留（不能称「无已确认项」）'


def test_C04_快照部分完成后取消_已确认桶不丢(r06_env, monkeypatch):
	"""快照多桶：第一个桶（站点）完成后在第二个桶取消 —— 第一个桶的条目必须落盘。"""
	s1 = site(id='c04s1', label='S1', domain='https://s1.example')
	s2 = site(id='c04s2', label='S2', domain='https://s2.example')
	write_sites(r06_env / 'newapi_sites.json', [s1.model_dump(), s2.model_dump()])
	bs.save_newapi_accounts(s1, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	bs.save_newapi_accounts(s2, [bs.NewapiAccountItem(name='n2', access_token='t', user_id='2')])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
	started = asyncio.Event()

	async def fake_balance(s_, acc):
		if s_.id == 'c04s1':
			return {'name': acc.name, 'success': True, 'quota': 5.0, 'used': 2.0}
		started.set()
		await asyncio.Event().wait()
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario():
		task = asyncio.create_task(bs.take_daily_snapshot())
		await asyncio.wait_for(started.wait(), timeout=WAIT)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())
	reloaded = read_usage_from_disk()
	assert reloaded[today()]['c04s1:n1'] == {'used': 2.0, 'quota': 5.0, 'used0': 2.0, 'tier': 'public'}, reloaded


# ═══════════════════════════════════════════════════════════════════════════
# C05：并发确认 + 跨日 / 换身份不继承
# ═══════════════════════════════════════════════════════════════════════════


def test_C05_并发成功与失败核对只保留成功且不重复记账(r06_env, monkeypatch):
	"""成功与失败并发到达：只提交成功项；同一轮同一账号重复确认只记一次。"""
	committer = bs._observations()
	committer.begin_run('c05')
	commit_calls = []
	real_record = bs.record_account_usage

	def counting(provider, name, used, quota, tier=None):
		commit_calls.append((provider, name, used, quota))
		return real_record(provider, name, used, quota, tier)

	monkeypatch.setattr(bs, 'record_account_usage', counting)

	def worker(ok: bool, name: str):
		from backend.infra.ledger import Observation

		obs = Observation(provider='c05', name=name, used=1.0, quota=2.0, date=today(), identity=name)
		if not ok:
			return None
		first = committer.confirm(obs)
		second = committer.confirm(obs)  # 同一轮内重复确认
		return first and not second

	results = []
	threads = [
		threading.Thread(target=lambda ok=ok, n=n: results.append(worker(ok, n)))
		for ok, n in ((True, 'ok1'), (False, 'bad1'), (True, 'ok2'), (False, 'bad2'))
	]
	for t in threads:
		t.start()
	for t in threads:
		t.join(WAIT)

	assert sorted(r for r in results if r is not None) == [True, True], f'只有成功项应被确认：{results}'
	assert results.count(None) == 2, f'失败项不产生确认结果：{results}'
	assert len(commit_calls) == 2, f'同一轮内重复确认不得重复记账：{commit_calls}'
	assert {c[1] for c in commit_calls} == {'ok1', 'ok2'}, commit_calls


def test_C05_跨日与换身份不继承已确认成功(r06_env, monkeypatch):
	"""同一账号跨日 / 换身份：claim id 带日期与身份，新的确认不会被旧的顶掉，旧的也不会漏。

	日期用相对当天（昨天/今天）取值：R14 起迟到观测按 `Observation.date` 落桶，硬编码的
	历史日期会落在 90 天保留窗口外而被明确拒绝（那是「不可用日期」的正确行为，不是本用例
	要验的跨日语义）。
	"""
	from datetime import datetime, timedelta

	committer = bs._observations()
	committer.begin_run('c05b')
	from backend.infra.ledger import Observation

	committed = []
	monkeypatch.setattr(bs, 'record_account_usage', lambda p, n, u, q, t=None: committed.append((p, n, u, q, t)))

	today_dt = datetime.strptime(today(), '%Y-%m-%d')
	day1_date = (today_dt - timedelta(days=1)).strftime('%Y-%m-%d')
	day2_date = today()
	day1 = Observation(provider='x', name='n', used=1.0, quota=9.0, date=day1_date, identity='uid-1')
	day2 = Observation(provider='x', name='n', used=2.0, quota=8.0, date=day2_date, identity='uid-1')
	other = Observation(provider='x', name='n', used=3.0, quota=7.0, date=day2_date, identity='uid-2')

	assert committer.confirm(day1) is True
	assert committer.confirm(day2) is True, '跨日不继承（不同 claim id）'
	assert committer.confirm(other) is True, '换身份不继承（不同 claim id）'
	assert committer.confirm(day2) is False, '同日同身份重复确认必须幂等'
	# 昨天（迟到观测）走日期分桶，今天（当天）走既有记账入口 —— 两者都真实合并进内存。
	assert committed == [('x', 'n', 2.0, 8.0, None)], committed
	usage_service.flush()  # 批量写语义：迟到观测由整批 flush 落盘，不逐条整文件重写
	reloaded = read_usage_from_disk()
	# 昨天的观测按原日期落桶，没有被改写成提交当天。
	assert reloaded[day1_date]['x:n'] == {'used': 1.0, 'quota': 9.0, 'used0': 1.0, 'tier': 'public'}, reloaded
	# 当天最终是 uid-2 的观测；换身份不得继承 uid-1 的基线（used0 重置为本次观测）。
	assert reloaded[day2_date]['x:n'] == {'used': 3.0, 'quota': 7.0, 'used0': 3.0, 'tier': 'public'}, reloaded
	# 延后清理不会重复提交已认领的项
	assert committer.commit_pending() == 0
	assert committer.pending_count() == 0


def test_C05_used0固定为当天首次观测(r06_env, monkeypatch):
	"""两次不同观测：used/quota 跟最新，used0 保持第一次（既有规则不被取消路径改掉）。"""
	monkeypatch.setattr(bs, 'record_account_usage', lambda p, n, u, q, t=None: usage_service.record_account_usage(p, n, u, q, t))
	committer = bs._observations()
	committer.begin_run('c05c')
	from backend.infra.ledger import Observation

	committer.confirm(Observation(provider='c05', name='u0', used=5.0, quota=50.0, date=today(), identity='u0'))
	committer.begin_run('c05d')  # 第二轮（当天第二次观测）
	committer.confirm(Observation(provider='c05', name='u0', used=9.0, quota=40.0, date=today(), identity='u0'))
	usage_service.flush()
	day = read_usage_from_disk()[today()]
	assert day['c05:u0']['used'] == 9.0 and day['c05:u0']['quota'] == 40.0
	assert day['c05:u0']['used0'] == 5.0, 'used0 是当天第一次观测，不能被后续观测改掉'


def test_C05_确认提交点未配置时退回既有注入点(r06_env):
	"""没有确认提交点（纯单测）时行为与迁移前一致：直接调 `record_account_usage` 注入点。"""
	plain = observations_service.ObservationCommitter(app_id='plain')
	assert plain.configured() is False
	from backend.infra.ledger import Observation

	obs = Observation(provider='p', name='n', used=1.0, quota=2.0, date=today())
	assert plain.confirm(obs) is False, '未配置时不得伪造成功'
	assert plain.pending_count() == 0


def test_C06_屏障证明worker未结束时不得关Session或恢复(r06_env, monkeypatch):
	"""C06（本文件内的资源侧断言）：`threading.Event` 证明 worker_started，再取消 await。

	放行前不得关 Session、不得恢复出口；放行后由收尾（租约 release / 协调者）最终收束。
	资源侧完整版本见 `tests/test_remediation_resource_drain.py`。
	"""
	from backend.infra import http as http_infra
	from backend.infra import pool as pool_infra

	worker_started = threading.Event()
	worker_release = threading.Event()
	worker_end = threading.Event()
	events: list[str] = []
	created = []

	class _Cookies:
		def clear(self):
			pass

	class _Sess:
		def __init__(self, **kw):
			self.cookies = _Cookies()
			self.closed = False
			created.append(self)

		def close(self):
			self.closed = True
			events.append('session_close')

	monkeypatch.setattr(http_infra, 'new_session', lambda **kw: _Sess(**kw))
	http_infra.reset_session_pool()

	def work():
		events.append('worker_start')
		http_infra.get_session('c06:shared', None)
		worker_started.set()
		worker_release.wait(WAIT)
		events.append('worker_end')
		worker_end.set()
		return 'done'

	lease = lease_infra.acquire('c06', 'r06')
	raw = lease_infra.submit(lease, 'op:c06', work)
	try:
		assert worker_started.wait(WAIT)
		report = asyncio.run(lease_infra.release(lease, timeout=0.2))
		assert report['pending'] is True and report['drained'] is False
		assert 'session_close' not in events, f'worker 未结束前不得关 Session：{events}'
		assert not created[0].closed
		assert 'handoff' in report, '超时必须把收尾移交（§R06.5.1）'
	finally:
		worker_release.set()

	assert raw.result(timeout=WAIT) == 'done'
	assert worker_end.wait(WAIT)
	assert cleanup_infra.coordinator().wait_idle(WAIT), '协调者必须把移交的收尾做完'
	assert 'session_close' in events, f'worker 结束后必须最终关闭 Session：{events}'
	assert events.index('worker_end') < events.index('session_close'), f'关闭必须晚于 worker 结束：{events}'
	assert pool_infra.pool_in_flight() == 0
