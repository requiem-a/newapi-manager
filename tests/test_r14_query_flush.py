"""R14 / F08：`query_site()` 正常成功路径的用量提交点（计划 §8）。

F08 反例：真实 `POST /api/site/probe-site/query` 返回 200/success，内存里
`used=7, quota=42, used0=2`，但同一进程立即读盘、或新建 `UsageService` 读回，
仍是旧值 `used=2, quota=100, used0=2`（`dirty=true`）—— 成功路径从不 flush。

本文件把该反例转成**正确行为断言**，并覆盖批量写、used0、取消与写盘失败边界：

- (a) 直接调用 `backend.query.query_site`：返回后立即读盘 + 新 `UsageService` 读回；
- (b) 真实 app（`create_app` + `ASGITransport`）HTTP 成功后、**退出 lifespan 之前**
      读盘，并用独立子进程再读一次（没有 shutdown、没有手工 flush）；
- (c) 100 个账号的批次恰好一次用量文件写；两次连续查询 used0 保持首次观测；
- (d) 两次同站查询：used/quota 更新、used0 不变、summary 数字正确；
- (e) 取消路径：已确认账号落盘、健康结束态含已完成列表、不重复 flush；
- (f) 用量落盘失败：明确暴露、健康结束态仍写、磁盘不留半份文件、责任可重试。

全程离线：上游调用是替身；conftest 的 curl_cffi/socket/DNS 守卫全程生效。
"""

import asyncio
import json
import subprocess
import sys
from datetime import datetime

import httpx
import pytest

import backend.services.health as health_service
import backend.services.usage as usage_service
import backend.storage.json_store as json_store
import balance_server as bs
from backend import query as query_domain
from backend.app import AppDeps, create_app
from backend.models import NewapiSite
from backend.services.usage import UsageService

WAIT = 10.0


# ═══════════════════════════════════════════════════════════════════════════
# 夹具与工具
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def r14_env(tmp_path, monkeypatch):
	"""R14 统一隔离：站点/账号/用量/健康全部指到 tmp_path（默认 app 走真实解析链）。"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	usage_service.reset_cache()
	health_service.reset_cache()
	bs.waf_cache.clear()
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()


def _today() -> str:
	"""与 `backend.services.usage` 的时钟一致（真实当前日期）。"""
	return datetime.now().strftime('%Y-%m-%d')


def _site(site_id='probe-site', **kw) -> NewapiSite:
	return NewapiSite(id=site_id, label=site_id.upper(), domain=f'https://{site_id}.invalid', **kw)


def _install_site(root, site: NewapiSite, accounts: list) -> None:
	"""把站点与账号写进默认 app 的真实解析链（数据根 = tmp_path）。"""
	(root / 'newapi_sites.json').write_text(
		json.dumps([site.model_dump()], ensure_ascii=False), encoding='utf-8'
	)
	bs.save_newapi_accounts(site, accounts)


def _write_json(path, data) -> None:
	path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def _count_usage_writes(monkeypatch, path):
	"""统计用量文件的原子写次数；返回可变列表（不弱化成「至少一次」）。"""
	writes: list[int] = []
	real = json_store.atomic_write_json

	def wrapper(written, data, *args, **kwargs):
		if str(written) == str(path):
			writes.append(1)
		return real(written, data, *args, **kwargs)

	monkeypatch.setattr(json_store, 'atomic_write_json', wrapper)
	return writes


_SUBPROCESS_READ = 'import json,sys;print(json.dumps(json.load(open(sys.argv[1], encoding="utf-8"))))'


def _read_via_subprocess(path) -> dict:
	"""独立进程读回文件：证明数据在「响应返回时」就已在磁盘上。"""
	proc = subprocess.run(
		[sys.executable, '-c', _SUBPROCESS_READ, str(path)],
		capture_output=True, text=True, timeout=60,
	)
	assert proc.returncode == 0, proc.stderr
	return json.loads(proc.stdout)


def _make_app(root):
	"""按显式 AppDeps 组装一个真实 app（组合层同一份 wiring + 同一份路由表）。"""
	deps = AppDeps(
		data_dir=root,
		app_id=root.name,
		auth_username='r14-user',
		auth_password='r14-pass',
		frontend_dist=root / 'dist',
		legacy_index=root / 'index.html',
		service_wiring=bs._wire_runtime_services,
	)
	return create_app(deps, register_routes=bs._register_routes), deps


# ═══════════════════════════════════════════════════════════════════════════
# (a) F08 反例转正确行为：直接调用后立即读盘 + 新 UsageService 读回
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_F08_查询成功返回后立即读盘与新服务实例可见(r14_env, monkeypatch):
	site = _site('probe-site')
	_install_site(r14_env, site, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	day = _today()
	usage_path = r14_env / 'daily_usage.json'
	# F08 反例的初始状态：磁盘上是旧观测（used=2 / quota=100），used0=2
	_write_json(usage_path, {
		day: {'probe-site:n1': {'used': 2.0, 'quota': 100.0, 'used0': 2.0, 'tier': 'public'}},
	})
	usage_service.reset_cache()

	async def fake_balance(site_, account):
		return {'name': account.name, 'success': True, 'quota': 42.0, 'used': 7.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	out = asyncio.run(query_domain.query_site('probe-site'))
	assert out['success'] is True
	assert out['summary'] == {'total_quota': 42.0, 'total_used': 7.0, 'account_count': 1, 'success_count': 1}

	# 1) 返回后立即读盘（没有 shutdown、没有手工 flush）：F08 里磁盘还是旧值，这里必须已更新
	on_disk = json.loads(usage_path.read_text(encoding='utf-8'))
	assert on_disk[day]['probe-site:n1'] == {'used': 7.0, 'quota': 42.0, 'used0': 2.0, 'tier': 'public'}, on_disk

	# 2) 新 UsageService 实例（F08 反例里仍读到旧值的那条路径）读回同样的新值
	fresh = UsageService(usage_path).load()
	assert fresh[day]['probe-site:n1']['used'] == 7.0, fresh
	assert fresh[day]['probe-site:n1']['quota'] == 42.0, fresh
	assert fresh[day]['probe-site:n1']['used0'] == 2.0, 'used0 仍是当天第一次观测（2.0），不因本次更新漂移'


# ═══════════════════════════════════════════════════════════════════════════
# (b) 真实 HTTP：响应返回时磁盘已可见 + 独立进程读回
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_HTTP成功后退出前磁盘已可见且独立进程读回(tmp_path, monkeypatch):
	root = tmp_path / 'app-root'
	root.mkdir()
	app, _deps = _make_app(root)
	runtime = app.state.runtime
	site = _site('probe-site')
	runtime.paths.sites_file.write_text(
		json.dumps([site.model_dump()], ensure_ascii=False), encoding='utf-8'
	)
	runtime.paths.site_accounts(site).write_text(json.dumps([
		{'name': 'n1', 'access_token': 'FICTIONAL-PAT', 'user_id': '1'},
	]), encoding='utf-8')
	day = _today()
	usage_path = root / 'daily_usage.json'
	# F08 反例的初始状态：磁盘上是旧观测，成功响应后仍是它
	_write_json(usage_path, {
		day: {'probe-site:n1': {'used': 2.0, 'quota': 100.0, 'used0': 2.0, 'tier': 'public'}},
	})

	async def fake_balance(site_, account):
		return {'name': account.name, 'success': True, 'quota': 42.0, 'used': 7.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	writes = _count_usage_writes(monkeypatch, usage_path)

	async def scenario():
		async with app.router.lifespan_context(app):
			async with httpx.AsyncClient(
				transport=httpx.ASGITransport(app=app), base_url='http://testserver'
			) as client:
				login = await client.post('/api/login', json={'username': 'r14-user', 'password': 'r14-pass'})
				assert login.json().get('success'), login.text
				headers = {'Authorization': f'Bearer {login.json()["token"]}'}
				response = await client.post(f'/api/site/{site.id}/query', headers=headers)
				assert response.status_code == 200, response.text
				# 响应返回的那一刻：没有 shutdown、没有手工 flush
				disk = json.loads(usage_path.read_text(encoding='utf-8'))
				fresh = UsageService(usage_path).load()
				subprocess_view = await asyncio.to_thread(_read_via_subprocess, usage_path)
				health = json.loads(runtime.paths.health_file.read_text(encoding='utf-8'))
				return response.json(), disk, fresh, subprocess_view, health

	body, disk, fresh, subprocess_view, health = asyncio.run(scenario())
	assert body['success'] is True
	assert body['summary'] == {'total_quota': 42.0, 'total_used': 7.0, 'account_count': 1, 'success_count': 1}
	assert disk[day]['probe-site:n1'] == {'used': 7.0, 'quota': 42.0, 'used0': 2.0, 'tier': 'public'}, disk
	assert fresh == disk, '新 UsageService 实例必须读到同一份新值'
	assert subprocess_view == disk, '独立进程读回的必须是已落盘的新值'
	assert len(writes) == 1, f'一批 1 个账号只允许一次用量写，实际 {len(writes)} 次'
	assert health[site.id]['running'] is False and health[site.id]['results'][0]['name'] == 'n1'


# ═══════════════════════════════════════════════════════════════════════════
# (c) 100 个账号：恰好一次用量写；used0 保持首次观测
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_100账号批次恰好一次用量写且used0保持首次(r14_env, monkeypatch):
	site = _site('big-site', concurrency=10)
	accounts = [
		bs.NewapiAccountItem(name=f'n{i:03d}', access_token='t', user_id=str(i)) for i in range(100)
	]
	_install_site(r14_env, site, accounts)
	observation = {'used': 1.0, 'quota': 100.0}

	async def fake_balance(site_, account):
		return {'name': account.name, 'success': True, 'used': observation['used'], 'quota': observation['quota']}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	usage_path = r14_env / 'daily_usage.json'
	writes = _count_usage_writes(monkeypatch, usage_path)
	day = _today()

	first = asyncio.run(query_domain.query_site(site.id))
	assert first['summary'] == {
		'total_quota': 10000.0, 'total_used': 100.0, 'account_count': 100, 'success_count': 100,
	}
	assert len(writes) == 1, f'100 个账号的批次必须合并成恰好 1 次用量文件写，实际 {len(writes)} 次'
	day_disk = json.loads(usage_path.read_text(encoding='utf-8'))[day]
	assert len(day_disk) == 100
	assert all(v['used0'] == 1.0 for v in day_disk.values()), '首次观测即当天基线'

	# 第二次查询：used/quota 更新，used0 不动；仍然恰好一次写
	observation.update(used=5.0, quota=90.0)
	second = asyncio.run(query_domain.query_site(site.id))
	assert second['summary'] == {
		'total_quota': 9000.0, 'total_used': 500.0, 'account_count': 100, 'success_count': 100,
	}
	assert len(writes) == 2, f'第二次查询同样只允许一次写（总计 2 次），实际 {len(writes)} 次'
	day_disk = json.loads(usage_path.read_text(encoding='utf-8'))[day]
	assert all(v['used'] == 5.0 and v['quota'] == 90.0 for v in day_disk.values())
	assert all(v['used0'] == 1.0 for v in day_disk.values()), 'used0 必须保持当天首次观测'
	assert not list(r14_env.glob('*.tmp')), '原子写不得留下临时文件'


# ═══════════════════════════════════════════════════════════════════════════
# (d) 连续两次同站查询：used/quota 更新、used0 不变、summary 正确
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_连续两次同站查询更新used与quota且used0不变(r14_env, monkeypatch):
	site = _site('twice-site')
	_install_site(r14_env, site, [
		bs.NewapiAccountItem(name='a', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='b', access_token='t', user_id='2'),
	])
	values = {'a': (1.0, 10.0), 'b': (2.0, 20.0)}

	async def fake_balance(site_, account):
		used, quota = values[account.name]
		return {'name': account.name, 'success': True, 'used': used, 'quota': quota}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	usage_path = r14_env / 'daily_usage.json'
	day = _today()

	first = asyncio.run(query_domain.query_site(site.id))
	assert first['summary'] == {'total_quota': 30.0, 'total_used': 3.0, 'account_count': 2, 'success_count': 2}
	first_disk = json.loads(usage_path.read_text(encoding='utf-8'))[day]
	assert first_disk['twice-site:a']['used0'] == 1.0 and first_disk['twice-site:b']['used0'] == 2.0

	values['a'] = (5.0, 8.0)
	values['b'] = (4.0, 18.0)
	second = asyncio.run(query_domain.query_site(site.id))
	assert second['summary'] == {'total_quota': 26.0, 'total_used': 9.0, 'account_count': 2, 'success_count': 2}
	second_disk = json.loads(usage_path.read_text(encoding='utf-8'))[day]
	assert second_disk['twice-site:a'] == {'used': 5.0, 'quota': 8.0, 'used0': 1.0, 'tier': 'public'}
	assert second_disk['twice-site:b'] == {'used': 4.0, 'quota': 18.0, 'used0': 2.0, 'tier': 'public'}


# ═══════════════════════════════════════════════════════════════════════════
# (e) 取消路径：已确认账号落盘、健康结束态、不重复 flush
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_取消路径已确认账号落盘且健康结束态含已完成列表(r14_env, monkeypatch):
	site = _site('cancel-site', concurrency=2)
	_install_site(r14_env, site, [
		bs.NewapiAccountItem(name='a1', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='a2', access_token='t', user_id='2'),
	])
	started = asyncio.Event()

	async def fake_balance(site_, account):
		if account.name == 'a1':
			return {'name': account.name, 'success': True, 'used': 12.0, 'quota': 88.0}
		started.set()
		await asyncio.Event().wait()
		return {'name': account.name, 'success': True, 'used': 1.0, 'quota': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	usage_path = r14_env / 'daily_usage.json'
	writes = _count_usage_writes(monkeypatch, usage_path)
	day = _today()

	async def scenario():
		task = asyncio.create_task(query_domain.query_site(site.id))
		await asyncio.wait_for(started.wait(), timeout=WAIT)
		# 等 a1 的确认真正进入内存（有界轮询，不用 sleep 猜）
		for _ in range(500):
			if 'cancel-site:a1' in usage_service.load_usage_data().get(day, {}):
				break
			await asyncio.sleep(0.01)
		else:
			pytest.fail('a1 的用量在 5s 内没有进入内存')
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())

	reloaded = UsageService(usage_path).load()
	assert reloaded[day]['cancel-site:a1'] == {'used': 12.0, 'quota': 88.0, 'used0': 12.0, 'tier': 'public'}, reloaded
	assert len(writes) == 1, f'取消路径只允许一次用量写（不重复 flush），实际 {len(writes)} 次'
	health = json.loads((r14_env / 'newapi_health.json').read_text(encoding='utf-8'))[site.id]
	assert health['running'] is False, '取消后健康结束态必须落盘'
	assert health['total'] == 2
	assert [r['name'] for r in health['results']] == ['a1'], '已完成列表必须保留（不能称「无已确认项」）'


# ═══════════════════════════════════════════════════════════════════════════
# (f) 写盘失败：明确暴露、健康结束态仍写、无半份文件、责任可重试
# ═══════════════════════════════════════════════════════════════════════════


def test_R14_用量落盘失败被明确暴露且不留半份文件(r14_env, monkeypatch):
	site = _site('broken-site')
	_install_site(r14_env, site, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	day = _today()
	usage_path = r14_env / 'daily_usage.json'
	old = {day: {'broken-site:n1': {'used': 2.0, 'quota': 100.0, 'used0': 2.0, 'tier': 'public'}}}
	_write_json(usage_path, old)
	usage_service.reset_cache()

	async def fake_balance(site_, account):
		return {'name': account.name, 'success': True, 'quota': 42.0, 'used': 7.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	real_write = json_store.atomic_write_json

	def broken_write(path, data, *args, **kwargs):
		if str(path) == str(usage_path):
			raise OSError('R14 虚构：用量文件不可写')
		return real_write(path, data, *args, **kwargs)

	monkeypatch.setattr(json_store, 'atomic_write_json', broken_write)

	# 失败必须被明确暴露（不是静默吞掉）：异常继续向外传播
	with pytest.raises(OSError, match='用量文件不可写'):
		asyncio.run(query_domain.query_site(site.id))

	# 健康结束态仍然写盘（用量写失败不跳过健康域）
	health = json.loads((r14_env / 'newapi_health.json').read_text(encoding='utf-8'))[site.id]
	assert health['running'] is False and [r['name'] for r in health['results']] == ['n1']
	# 磁盘上还是那份完整的旧 JSON：没有半写/损坏，也没有残留临时文件
	assert json.loads(usage_path.read_text(encoding='utf-8')) == old
	assert not list(r14_env.glob('*.tmp'))
	# 责任没有丢：内存仍是脏的，恢复可写后重试 flush 能把新值补上
	monkeypatch.setattr(json_store, 'atomic_write_json', real_write)
	usage_service.flush()
	disk = json.loads(usage_path.read_text(encoding='utf-8'))
	assert disk[day]['broken-site:n1'] == {'used': 7.0, 'quota': 42.0, 'used0': 2.0, 'tier': 'public'}


def test_R14_健康结束态写盘失败不跳过已确认用量落盘(r14_env, monkeypatch):
	"""提交点放在健康写盘的内层 `finally`：健康写失败也照样 flush 已确认用量。"""
	site = _site('health-broken')
	_install_site(r14_env, site, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])

	async def fake_balance(site_, account):
		return {'name': account.name, 'success': True, 'quota': 42.0, 'used': 7.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	real_record = bs.record_site_health
	final_calls = []

	def broken_record(site_, results, running=False, site_error=None, total=None):
		if running is False:
			final_calls.append(running)
			raise OSError('R14 虚构：健康文件不可写')
		return real_record(site_, results, running=running, site_error=site_error, total=total)

	monkeypatch.setattr(bs, 'record_site_health', broken_record)

	# 健康结束态写失败原样暴露（不静默吞掉），但已确认用量仍必须落盘
	with pytest.raises(OSError, match='健康文件不可写'):
		asyncio.run(query_domain.query_site(site.id))
	assert final_calls, '结束态写盘确实被触发并失败'
	reloaded = UsageService(r14_env / 'daily_usage.json').load()
	assert reloaded[_today()]['health-broken:n1'] == {
		'used': 7.0, 'quota': 42.0, 'used0': 7.0, 'tier': 'public',
	}, reloaded
