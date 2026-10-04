"""T10/T11：记账调用链的最终提交点（方案 §5.1）。

`usage_service.record_account_usage()` 只更新内存（性能设计，不能退回逐调用落盘），
因此每个会记账的业务流程必须在边界处 `flush()`：
- 正常批次结束 → 一次 flush；
- 异常/取消 → 收束本轮自己的任务后，把已成功写入内存的条目落盘，取消继续传播；
- 慢速签到 → 每个成功账号在进入长等待前持久化（账号间可能隔 30~60 分钟）；
- 应用退出 → 受管任务收束后最终 flush。

所有用例都以「模拟重启」（reset_cache 后从磁盘重读）验收，不只看内存。
"""

import asyncio
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import backend.services.usage as usage_service
import backend.storage.json_store as json_store
import balance_server as bs
from tests.test_newapi_sites import FakeResponse


@pytest.fixture
def usage_disk(tmp_path, monkeypatch):
	"""把用量文件指到 tmp_path 并清缓存；提供模拟重启的 read_disk 助手。"""
	path = tmp_path / 'daily_usage.json'
	monkeypatch.setattr(usage_service, 'USAGE_FILE', path)
	usage_service.reset_cache()
	yield path
	usage_service.reset_cache()


def today() -> str:
	return datetime.now().strftime('%Y-%m-%d')


def read_after_restart() -> dict:
	"""模拟重启：清掉内存缓存，从磁盘重新加载。"""
	usage_service.reset_cache()
	return usage_service.load_usage_data()


# ===== T10：site_checkin_sync 的记账必须落盘 =====


def test_sync记账完成后重启可读回(usage_disk, monkeypatch):
	s = bs.NewapiSite(id='syncsite', label='SyncSite', domain='https://sync.example')
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', usage_disk.parent / 'sites.json')
	(usage_disk.parent / 'sites.json').write_text(json.dumps([s.model_dump()]), encoding='utf-8')
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])
	bs._checkin_service().newapi_states.clear()

	async def req(s_, method, path, headers, json_body=None):
		if path == s_.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 100000}})
		return FakeResponse(payload={'success': True, 'data': {'stats': {'checked_in_today': True}}})

	monkeypatch.setattr(bs, 'newapi_request', req)
	out = asyncio.run(bs.site_checkin_sync(s.id))
	assert out['success'] is True

	# 测试不手工 flush —— 是否提交是调用链的职责
	reloaded = read_after_restart()
	assert reloaded[today()][f'{s.id}:n']['used0'] == 0.2, 'sync 的记账必须在正常返回前落盘'


def test_sync不做每账号落盘(usage_disk, monkeypatch):
	"""批量语义保留：sync 两个账号也只应写一次用量文件。"""
	s = bs.NewapiSite(id='syncsite', label='SyncSite', domain='https://sync.example')
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', usage_disk.parent / 'sites.json')
	(usage_disk.parent / 'sites.json').write_text(json.dumps([s.model_dump()]), encoding='utf-8')
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='a', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='b', access_token='t', user_id='2'),
	])
	bs._checkin_service().newapi_states.clear()

	writes = []
	real = json_store.atomic_write_json

	def counting_write(path, data, *a, **kw):
		if str(path) == str(usage_service.USAGE_FILE):
			writes.append(1)
		return real(path, data, *a, **kw)

	monkeypatch.setattr(json_store, 'atomic_write_json', counting_write)

	async def req(s_, method, path, headers, json_body=None):
		if path == s_.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		return FakeResponse(payload={'success': True, 'data': {'stats': {'checked_in_today': True}}})

	monkeypatch.setattr(bs, 'newapi_request', req)
	asyncio.run(bs.site_checkin_sync(s.id))
	assert len(writes) == 1, f'sync 应整批合并落盘一次，实际 {len(writes)} 次'


# ===== T10：login_accounts_balances 批次边界 =====


def test_login余额批次完成后落盘(usage_disk, monkeypatch):
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='la', username='u', password='p')])

	async def fake_query(accounts, live=False):
		return [{'name': a.name, 'success': True, 'used': 1.5, 'quota': 30.0} for a in accounts]

	monkeypatch.setattr(bs, '_query_login_balances', fake_query)
	out = asyncio.run(bs.login_accounts_balances())
	assert out['success'] is True

	reloaded = read_after_restart()
	assert reloaded[today()]['agentrouter:la']['used'] == 1.5, '余额批次完成后必须 flush'


# ===== T10：login_checkin_fast 轮换批次边界 =====


def test_fast轮换批次完成后落盘(usage_disk, monkeypatch):
	accounts = [bs.LoginAccountItem(name='fa', username='u', password='p')]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: accounts)
	bs._checkin_service().checkin_state.update(running=False, date=None, accounts={})
	bs.waf_cache.clear()

	async def fake_rotation(pending, work, initial_force=False, on_result=None, should_stop=None):
		for a in pending:
			r = {'name': a.name, 'success': True, 'quota': 12.0, 'used': 3.0, 'already_signed': False}
			if on_result:
				on_result(a, r)
		return [{'name': a.name, 'success': True, 'quota': 12.0, 'used': 3.0, 'already_signed': False} for a in pending], False

	monkeypatch.setattr(bs, '_run_with_rotation', fake_rotation)
	out = asyncio.run(bs.login_checkin_fast())
	assert out['success'] is True

	reloaded = read_after_restart()
	assert reloaded[today()]['agentrouter:fa']['quota'] == 12.0, '轮换批次完成（含中止）后必须 flush'


def test_fast批次中止时已成功条目仍落盘(usage_disk, monkeypatch):
	"""WAF 惩罚期提前中止（aborted=True）也是一次「批次结束」，已成功的条目不能丢。"""
	accounts = [bs.LoginAccountItem(name='ok', username='u', password='p')]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: accounts)
	bs._checkin_service().checkin_state.update(running=False, date=None, accounts={})

	async def aborted_rotation(pending, work, initial_force=False, on_result=None, should_stop=None):
		r = {'name': pending[0].name, 'success': True, 'quota': 6.0, 'used': 1.0, 'already_signed': False}
		if on_result:
			on_result(pending[0], r)
		return [r], True

	monkeypatch.setattr(bs, '_run_with_rotation', aborted_rotation)
	out = asyncio.run(bs.login_checkin_fast())
	assert out['summary']['aborted'] is True

	reloaded = read_after_restart()
	assert reloaded[today()]['agentrouter:ok']['quota'] == 6.0


# ===== T11：慢速模式按账号检查点持久化 =====


def test_慢速模式成功账号进入等待前已落盘(usage_disk, monkeypatch, tmp_path):
	"""账号之间等 30~60 分钟：不能等整轮结束才落盘，成功一个就提交一个。"""
	accounts = [
		bs.LoginAccountItem(name='slow1', username='u', password='p'),
		bs.LoginAccountItem(name='slow2', username='u', password='p'),
	]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: accounts)
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')

	async def fake_sign_in(acc):
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 8.0, 'used': 2.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 3600, raising=True)  # 长等待

	bs._checkin_service().checkin_state.update(running=False, date=None, accounts={}, task=None)

	async def scenario():
		task = asyncio.create_task(bs.run_login_checkin('manual'))
		# 轮询磁盘文件，不是内存缓存：record_account_usage 本来就写内存，读内存的话
		# 即使删掉检查点 flush 这个测试也照样绿，锁不住"进入长等待前已落盘"的行为。
		first_done = False
		for _ in range(300):  # 最多 ~6s
			try:
				day = json.loads(usage_disk.read_text(encoding='utf-8')).get(today(), {})
			except (OSError, ValueError):
				day = {}  # 文件还没生成（或正被原子写替换，读到旧 inode 也一样）
			if any(k.startswith('agentrouter:slow') for k in day):
				first_done = True
				break
			await asyncio.sleep(0.02)
		# 已在长等待中：发出停止指令，收尾后退出
		bs._checkin_service().checkin_state['running'] = False
		await asyncio.wait_for(task, timeout=10)
		return first_done

	first_done = asyncio.run(scenario())
	assert first_done, '第一个账号成功后、进入长等待前，记账就该已落盘'
	reloaded = read_after_restart()
	slow_keys = [k for k in reloaded[today()] if k.startswith('agentrouter:slow')]
	assert len(slow_keys) == 1, f'停止在长等待中：恰好第一个成功账号已落盘，实际 {slow_keys}'


# ===== T11：newapi 批量签到 —— 正常批次一次落盘，取消不丢已成功条目 =====


def _make_site(usage_disk, count, monkeypatch):
	s = bs.NewapiSite(id='batch', label='Batch', domain='https://batch.example')
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', usage_disk.parent / 'sites.json')
	(usage_disk.parent / 'sites.json').write_text(json.dumps([s.model_dump()]), encoding='utf-8')
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name=f'n{i}', access_token='t', user_id=str(i)) for i in range(count)])
	bs._checkin_service().newapi_states.clear()
	return s


def test_100账号批次用量文件只写一次(usage_disk, monkeypatch):
	"""正常批次的落盘次数与账号数无关：100 个账号也是 1 次而不是 100 次。"""
	s = _make_site(usage_disk, 100, monkeypatch)
	writes = []
	real = json_store.atomic_write_json

	def counting_write(path, data, *a, **kw):
		if str(path) == str(usage_service.USAGE_FILE):
			writes.append(1)
		return real(path, data, *a, **kw)

	monkeypatch.setattr(json_store, 'atomic_write_json', counting_write)

	async def req(s_, method, path, headers, json_body=None):
		if path == s_.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		if method == 'POST':
			return FakeResponse(payload={'success': True})
		return FakeResponse(payload={'success': True, 'data': {}})

	monkeypatch.setattr(bs, 'newapi_request', req)
	asyncio.run(bs.run_newapi_checkin(s, trigger='manual'))

	reloaded = read_after_restart()
	assert len(reloaded[today()]) == 100, '100 个账号全部记账'
	assert len(writes) == 1, f'100 个账号的记账应合并成 1 次落盘，实际 {len(writes)} 次'


def test_站点签到被取消时成功条目仍落盘且取消传播(usage_disk, monkeypatch):
	"""取消/异常收尾：先收束本轮任务，把已成功的内存条目落盘，取消继续向外传播。"""
	s = _make_site(usage_disk, 2, monkeypatch)

	async def fake_sign_in(s_, acc, turnstile_token=''):
		if acc.name == 'n1':
			return {'name': acc.name, 'success': True, 'message': '签到成功'}
		await asyncio.Event().wait()  # 第二个账号挂起，等外层取消

	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in)

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 10.0, 'used': 2.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario():
		task = asyncio.create_task(bs.run_newapi_checkin(s, trigger='manual'))
		# 等 n1 的记账进入内存
		for _ in range(300):
			if today() in usage_service.load_usage_data() and 'batch:n1' in usage_service.load_usage_data()[today()]:
				break
			await asyncio.sleep(0.02)
		task.cancel()
		cancelled = False
		try:
			await task
		except asyncio.CancelledError:
			cancelled = True
		return cancelled

	cancelled = asyncio.run(scenario())
	assert cancelled, '取消必须继续传播，不能被吞掉'
	reloaded = read_after_restart()
	assert reloaded[today()]['batch:n1']['used'] == 2.0, '被取消时，已成功账号的记账也必须落盘'


# ===== T10：应用正常退出的最终 flush =====


def test_应用正常退出时收尾落盘(usage_disk, monkeypatch):
	"""_lifespan 退出路径：受管任务收束后做一次用量 flush。用假 startup，不启动真实定时作业。"""

	async def fake_startup():
		pass

	def no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, 'startup_event', fake_startup)
	monkeypatch.setattr(bs, '_spawn', no_spawn)

	# 内存里留一条未落盘的记账（模拟「退出前一刻还在记账」）
	usage_service.record_account_usage('agentrouter', 'last-minute', 3.0, 9.0)

	with TestClient(bs.app):
		pass

	reloaded = read_after_restart()
	assert reloaded[today()]['agentrouter:last-minute']['quota'] == 9.0, '正常退出也要保证已记账条目落盘'
