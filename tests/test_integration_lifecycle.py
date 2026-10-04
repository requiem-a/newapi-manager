"""整合后共享资源、真实后台入口和取消路径的回归测试。"""

import asyncio
import json
from datetime import datetime

import pytest
from conftest import NetworkAccessInTest

import balance_server as bs
from backend import upstream
from backend.infra import pool
from backend.providers import anyrouter, newapi
from backend.services import usage


def test_入口和provider共用上游并发预算():
	"""单一共享线程池（R04-c：断言改到 provider/资源接口，不再读入口 `_UPSTREAM_POOL`）。

	迁移前入口用 `__getattr__` 活代理暴露池名，而 `monkeypatch.setattr(bs, '_UPSTREAM_POOL', X)`
	会写入真实模块全局并遮蔽它 —— 两套机制并存正是 R04-a §3.3 item 3 点名的隐患。
	现在入口不再暴露池名，租约接口与 provider 上下文都指向同一个进程级池。
	"""
	from backend.infra import lease as lease_infra

	assert lease_infra.shared_pool() is pool.upstream_pool(), '不能让入口和 provider 各建一个 32 线程池'
	assert upstream.default_lease() is lease_infra.default_lease(), '默认租约也只有一份'
	# provider 的取 Session / 提交都经这个进程级池（不保存快照）
	assert newapi.context is not None and anyrouter.context is not None


@pytest.mark.parametrize('kind', ['login', 'anyrouter', 'newapi', 'monitor'])
def test_真实后台入口在退出前收束并提交最后记账(kind, monkeypatch):
	monkeypatch.setattr(bs._task_registry, 'tasks', set())
	monkeypatch.setattr(bs._checkin_service(), 'checkin_state', {**bs._checkin_service().checkin_state, 'running': False, 'task': None})
	monkeypatch.setattr(bs._checkin_service(), 'anyrouter_state', {**bs._checkin_service().anyrouter_state, 'running': False, 'task': None})
	monkeypatch.setattr(bs._monitor_service(), 'monitor_state', {**bs._monitor_service().monitor_state, 'running': False, 'task': None})
	monkeypatch.setattr(bs._checkin_service(), 'newapi_states', {})

	async def startup():
		pass

	monkeypatch.setattr(bs, 'startup_event', startup)

	async def scenario():
		entered = asyncio.Event()

		async def worker(*args):
			entered.set()
			try:
				await asyncio.Event().wait()
			finally:
				await asyncio.sleep(0)  # 清理也可能让出控制权；必须先等它完成。
				usage.record_account_usage('offline', kind, 2.0, 8.0)

		for name in ('run_login_checkin', 'run_anyrouter_checkin', 'run_newapi_checkin', 'monitor_loop'):
			monkeypatch.setattr(bs, name, worker)
		task = None
		try:
			async with bs._lifespan(bs.app):
				if kind == 'login':
					assert bs.start_login_checkin()
					task = bs._checkin_service().checkin_state['task']
				elif kind == 'anyrouter':
					assert bs.start_anyrouter_checkin()
					task = bs._checkin_service().anyrouter_state['task']
				elif kind == 'newapi':
					site = bs.NewapiSite(id='offline', label='Offline', domain='https://example.invalid')
					assert bs.start_newapi_checkin(site)
					task = bs.newapi_state(site)['task']
				else:
					req = bs.MonitorStartRequest(accounts=[], email=bs.EmailConfig(
						smtp_server='example.invalid', email_user='fake', email_pass='fake', email_to='fake@example.invalid',
					))
					assert (await bs.monitor_start(req))['success']
					task = bs._monitor_service().monitor_state['task']
				await asyncio.wait_for(entered.wait(), timeout=1)
			done_on_exit = task.done()
			disk = json.loads(usage.USAGE_FILE.read_text(encoding='utf-8')) if usage.USAGE_FILE.exists() else {}
			return done_on_exit, disk
		finally:
			if task is not None and not task.done():
				task.cancel()
				await asyncio.gather(task, return_exceptions=True)

	done, disk = asyncio.run(scenario())
	assert done, '退出清理必须等待真实入口创建的后台任务'
	assert disk[datetime.now().strftime('%Y-%m-%d')][f'offline:{kind}']['used'] == 2.0


def test_签到批处理不能吞掉网络守卫异常(monkeypatch):
	site = bs.NewapiSite(id='offline', label='Offline', domain='https://example.invalid')
	account = bs.NewapiAccountItem(name='a', access_token='fake', user_id='1')
	monkeypatch.setattr(bs, '_site_or_error', lambda _: (site, None))
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda _: [account])
	monkeypatch.setattr(bs._checkin_service(), 'newapi_states', {})

	async def turnstile(_):
		return {'enabled': False}

	async def forbidden(*args):
		raise NetworkAccessInTest('offline guard sentinel')

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile)
	monkeypatch.setattr(bs, 'sign_in_newapi', forbidden)
	with pytest.raises(NetworkAccessInTest, match='offline guard sentinel'):
		asyncio.run(bs.run_newapi_checkin(site))
	assert bs.newapi_state(site)['running'] is False


def test_签到被取消后复位并持久化运行状态(monkeypatch):
	site = bs.NewapiSite(id='cancel', label='Cancel', domain='https://example.invalid')
	account = bs.NewapiAccountItem(name='a', access_token='fake', user_id='1')
	monkeypatch.setattr(bs, '_site_or_error', lambda _: (site, None))
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda _: [account])
	monkeypatch.setattr(bs._checkin_service(), 'newapi_states', {})

	async def scenario():
		entered = asyncio.Event()

		async def turnstile(_):
			return {'enabled': False}

		async def waiting(*args):
			entered.set()
			await asyncio.Event().wait()

		monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile)
		monkeypatch.setattr(bs, 'sign_in_newapi', waiting)
		task = asyncio.create_task(bs.run_newapi_checkin(site))
		await asyncio.wait_for(entered.wait(), timeout=1)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())
	assert bs.newapi_state(site)['running'] is False
	assert json.loads(site.state_path(data_dir=bs.DATA_DIR).read_text(encoding='utf-8'))['running'] is False
