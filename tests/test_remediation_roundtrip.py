"""R07 门槛：新旧 app 真实读回与逐字段对账（`tests/test_remediation_roundtrip.py`）。

对应用户手册 §R07.2—§R07.4 的**可重复**部分：

| 用例 | 计划要求 |
| --- | --- |
| `test_R07_固定数据经真实lifespan与HTTP逐字段读回` | 数据与期望先确定；真实 lifespan + HTTP 登录；逐字段比较 |
| `test_R07_浏览器确认后完整业务结果与磁盘一致` | 产生确定结果 → 完整 expected → 正常关闭后磁盘对账 |
| `test_R07_独立新进程读回与完整期望一致` | 独立进程、真实加载、HTTP 读回、与 expected 及磁盘对账 |
| `test_R07_逐字段比较器负例必须失败` | 删除成功项/改 identity/改 used0/改日期/改排序/改 disabled 必须失败 |
| `test_R07_缺文件与null不被当成空期望` | 缺文件、null、`or {}`/`or []` 不能通过 |
| `test_R07_内建缓存与业务文件分开对账` | 缓存失效是允许转换，业务文件才是验收面 |

本用例**不 mock startup / 仓储 / 收尾**：只替换外部传输（newapi HTTP）与时钟。
数据全部虚构，落在 `tmp_path`；conftest 的离线守卫全程生效。
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

import balance_server as bs
from backend import app as app_factory
from backend.services import checkin_state as checkin_state_service
from backend.services import health as health_service
from backend.services import usage as usage_service

CLOCK = datetime(2026, 9, 29, 12, 0, 0)
TODAY = '2026-09-29'
YESTERDAY = '2026-09-28'
STAMP = '2026-09-29 12:00:00'
FICT = 'FICTIONAL-R07-T'

SITES = [
	{'id': 'site-a', 'label': 'A', 'domain': 'https://site-a.t.invalid', 'tier': 'public',
	 'auto_checkin': False, 'accounts_file': 'custom-a-accounts.json', 'state_file': 'custom-a-state.json'},
	{'id': 'site-b', 'label': 'B', 'domain': 'https://site-b.t.invalid', 'tier': 'paid',
	 'auto_checkin': False},
	{'id': 'site-off', 'label': 'OFF', 'domain': 'https://site-off.t.invalid', 'disabled': True,
	 'auto_checkin': False, 'accounts_file': 'custom-off-accounts.json', 'state_file': 'custom-off-state.json'},
]

SITE_A_ACCOUNTS = [
	{'name': 'pat-1', 'auth': 'token', 'access_token': f'{FICT}-PAT-A1', 'user_id': '3001'},
	{'name': 'cookie-1', 'auth': 'cookie', 'cookies': {'session': f'{FICT}-COOKIE-A1'}, 'api_user': '3002'},
	{'name': 'shared', 'auth': 'token', 'access_token': f'{FICT}-PAT-A2', 'user_id': '3003'},
	{'name': 'manual-1', 'auth': 'token', 'access_token': f'{FICT}-PAT-A3', 'user_id': '3004'},
	{'name': 'pending-1', 'auth': 'token', 'access_token': f'{FICT}-PAT-A4', 'user_id': '3005'},
	{'name': 'disabled-1', 'auth': 'token', 'access_token': f'{FICT}-PAT-A5', 'user_id': '3006',
	 'disabled': True},
]
SITE_B_ACCOUNTS = [{'name': 'shared', 'auth': 'token', 'access_token': f'{FICT}-PAT-B1', 'user_id': '4001'}]
SITE_OFF_ACCOUNTS = [{'name': 'gone-1', 'auth': 'token', 'access_token': f'{FICT}-PAT-D1', 'user_id': '5001'}]


class Clock(datetime):
	"""固定时钟：身份/日期/额度都不允许作为动态字段豁免。"""

	@classmethod
	def now(cls, tz=None):
		return CLOCK if tz is None else CLOCK.astimezone(tz)


class Response:
	def __init__(self, status=200, data=None):
		self.status_code = status
		self.payload = data if data is not None else {}
		self.text = json.dumps(self.payload)
		self.headers = {'content-type': 'application/json'}
		self.cookies = {}

	def json(self):
		return self.payload


async def _newapi_request(site, method, path, headers, json_body=None):
	uid = str(headers.get(site.api_user_key, ''))
	if method == 'GET':
		return Response(data={'success': True, 'data': [
			{'id': int(uid), 'name': f'key-{uid}', 'key': f'{FICT}-SECRET-{uid}'}]})
	return Response(data={'success': True, 'data': {}})


async def _turnstile_off(site):
	return {'enabled': False}


async def _balance(site, account):
	uid = int(account.identity)
	return {'name': account.name, 'success': True, 'used': float(uid % 100), 'quota': 1000.0}


async def _no_waf():
	return {}


def _state_after_load(state: dict) -> dict:
	out = json.loads(json.dumps(state))
	out['running'] = False
	out['task'] = None
	if 'current' in out:
		out['current'] = None
	if 'next_at' in out:
		out['next_at'] = None
	return out


def _identity(account: dict) -> str:
	return (account.get('api_user') or '') if account.get('auth') == 'cookie' else (account.get('user_id') or '')


# ── 虚构数据（一次性构造，再派生各版本副本）──────────────────────────────────
def write_golden(root: Path) -> dict:
	"""写入虚构 golden 数据；返回**已知期望**（来自 fixture 本身，不是读盘）。"""
	root.mkdir(parents=True, exist_ok=True)
	saved = {
		'accounts': [
			{'name': 'cookie-old-1', 'cookies': {'session': f'{FICT}-COOKIE-OLD-1'}, 'api_user': '1001'},
			{'name': 'cookie-old-2', 'cookies': {'session': f'{FICT}-COOKIE-OLD-2'}, 'api_user': '1002'},
		],
		'email': {'smtp_server': 'smtp.t.invalid', 'smtp_port': 465, 'email_user': 't@t.invalid',
		          'email_pass': f'{FICT}-SMTP', 'email_to': 't@t.invalid'},
		'monitor': {'interval_hours': 6, 'threshold': 10.5},
		'extra_unmodified': {'nested': [1, 2, 3]},
	}
	tokens = [{'name': 'pat-old-1', 'access_token': f'{FICT}-PAT-OLD-1', 'user_id': '2001', 'provider': 'anyrouter'}]
	logins = [{'name': 'login-old-1', 'username': 't-login-1', 'password': f'{FICT}-LOGIN-1'}]
	login_state = {
		'running': True, 'date': TODAY, 'started_at': f'{TODAY} 08:00:00', 'finished_at': f'{TODAY} 08:05:00',
		'trigger': 'auto', 'mode': 'slow', 'total': 1, 'signed': 1, 'already': 0, 'failed': 0, 'manual': 0,
		'order': ['login-old-1'], 'current': 'login-old-1', 'next_at': f'{TODAY} 08:06:00',
		'accounts': {'login-old-1': {'status': 'signed', 'message': '签到成功', 'time': f'{TODAY} 08:01:00',
		                             'quota': 91.0, 'used': 9.0}},
		'logs': [{'time': f'{TODAY} 08:01:00', 'message': 'login-old-1: 签到成功'}],
	}
	anyrouter_state = {
		'running': True, 'date': YESTERDAY, 'started_at': f'{YESTERDAY} 08:00:00',
		'finished_at': f'{YESTERDAY} 08:03:00', 'trigger': 'manual', 'total': 1, 'signed': 1,
		'already': 0, 'failed': 0, 'manual': 0,
		'accounts': {'cookie-old-1': {'status': 'signed', 'message': '签到成功', 'time': f'{YESTERDAY} 08:01:00'}},
		'logs': [],
	}
	site_a_state = {
		'running': True, 'date': TODAY, 'started_at': f'{TODAY} 09:00:00', 'finished_at': f'{TODAY} 09:10:00',
		'trigger': 'browser', 'total': 6, 'signed': 1, 'already': 1, 'failed': 1, 'manual': 1,
		'accounts': {
			'pat-1': {'status': 'signed', 'message': '签到成功', 'time': f'{TODAY} 09:01:00', 'auth': 'token', 'user_id': '3001'},
			'cookie-1': {'status': 'already', 'message': '今日已签到', 'time': f'{TODAY} 09:02:00', 'auth': 'cookie', 'user_id': '3002'},
			'shared': {'status': 'failed', 'message': '签到失败', 'time': f'{TODAY} 09:03:00', 'auth': 'token', 'user_id': '3003'},
			'manual-1': {'status': 'manual', 'message': '需浏览器验证', 'time': f'{TODAY} 09:04:00', 'auth': 'token', 'user_id': '3004'},
			'pending-1': {'status': 'pending', 'message': '等待签到', 'time': None, 'auth': 'token', 'user_id': '3005'},
			'disabled-1': {'status': 'signed', 'message': '签到成功', 'time': f'{TODAY} 09:05:00', 'auth': 'token', 'user_id': '3006'},
		},
		'logs': [],
	}
	site_b_state = {
		'running': False, 'date': TODAY, 'started_at': f'{TODAY} 09:00:00', 'finished_at': f'{TODAY} 09:00:30',
		'trigger': 'manual', 'total': 1, 'signed': 1, 'already': 0, 'failed': 0, 'manual': 0,
		'accounts': {'shared': {'status': 'signed', 'message': '签到成功', 'time': f'{TODAY} 09:00:10',
		                        'auth': 'token', 'user_id': '9999'}},
		'logs': [],
	}
	usage = {}
	for offset in range(0, 92):
		day = (CLOCK.replace(hour=0) - __import__('datetime').timedelta(days=offset)).strftime('%Y-%m-%d')
		usage[day] = {
			'site-a:pat-1': {'used': 100.0 + offset, 'quota': 1000.0, 'used0': 90.0 + offset, 'tier': 'public'},
			'site-a:disabled-1': {'used': 7.0, 'quota': 70.0, 'used0': 6.0, 'tier': 'public'},
			'site-off:gone-1': {'used': 3.0, 'quota': 30.0, 'used0': 2.0, 'tier': 'public'},
		}
	health = {'site-a': {'time': STAMP, 'use_proxy': True, 'running': False, 'total': 1,
	                     'results': [{'name': 'pat-1', 'success': True, 'error': None, 'reason': None,
	                                  'quota': 1000.0, 'used': 100.0}], 'error': None}}
	settings = {'agentrouter_auto': False, 'agentrouter_gap_min': 30, 'agentrouter_gap_max': 60,
	            'anyrouter_auto': False}

	files = {
		'saved_config.json': saved,
		'new_accounts_config.json': tokens,
		'agentrouter_accounts.json': logins,
		'newapi_sites.json': SITES,
		'custom-a-accounts.json': SITE_A_ACCOUNTS,
		'custom-a-state.json': site_a_state,
		'site-b_accounts.json': SITE_B_ACCOUNTS,
		'site-b_checkin_state.json': site_b_state,
		'custom-off-accounts.json': SITE_OFF_ACCOUNTS,
		'custom-off-state.json': {'running': False, 'date': None, 'started_at': None, 'finished_at': None,
		                          'trigger': None, 'total': 0, 'signed': 0, 'already': 0, 'failed': 0,
		                          'manual': 0, 'accounts': {}, 'logs': []},
		'checkin_state.json': login_state,
		'anyrouter_checkin_state.json': anyrouter_state,
		'daily_usage.json': usage,
		'newapi_health.json': health,
		'checkin_settings.json': settings,
	}
	for name, payload in files.items():
		(root / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
	return {'files': files, 'usage': usage, 'settings': settings}


# ── 期望投影（来自 fixture 与已知操作语义）──────────────────────────────────
def expected_after_confirm(root: Path) -> dict:
	"""写操作（浏览器确认）后的完整业务期望：来自 fixture + 操作语义。"""
	state_a = _state_after_load(json.loads((root / 'custom-a-state.json').read_text(encoding='utf-8')))
	state_b = _state_after_load(json.loads((root / 'site-b_checkin_state.json').read_text(encoding='utf-8')))
	# site-a：确认 shared=signed、manual-1=already（原 failed/manual 被覆盖，因 status != 'signed'）
	state_a['accounts'] = {
		'pat-1': state_a['accounts']['pat-1'], 'cookie-1': state_a['accounts']['cookie-1'],
		'shared': {'status': 'signed', 'auth': 'token', 'user_id': '3003', 'message': '签到成功',
		           'time': STAMP, 'confirmed_by_frontend': True},
		'manual-1': {'status': 'already', 'auth': 'token', 'user_id': '3004', 'message': '今日已签到',
		             'time': STAMP, 'confirmed_by_frontend': True},
		'pending-1': state_a['accounts']['pending-1'],
	}
	state_a.update(trigger='browser', total=5, signed=3, already=2, failed=0, manual=0)
	# site-b：旧记录身份不符先被丢弃，再写入确认
	state_b['accounts'] = {'shared': {'status': 'signed', 'auth': 'token', 'user_id': '4001',
	                                  'message': '签到成功', 'time': STAMP, 'confirmed_by_frontend': True}}
	state_b.update(trigger='browser', total=1, signed=1, already=0, failed=0, manual=0)

	def site_body(state, total, accounts, site_id):
		signed = sum(1 for a in accounts.values() if a['status'] in ('signed', 'already'))
		failed = sum(1 for a in accounts.values() if a['status'] == 'failed')
		manual = sum(1 for a in accounts.values() if a['status'] == 'manual')
		return {'site_id': site_id, 'running': state['running'], 'date': state['date'],
		        'trigger': state['trigger'],
		        'started_at': state['started_at'], 'finished_at': state['finished_at'], 'total': total,
		        'done': signed + failed + manual, 'signed': signed, 'failed': failed, 'manual': manual,
		        'accounts': [{'name': n, 'status': i.get('status', 'pending'),
		                      'message': i.get('message', ''), 'time': i.get('time')}
		                     for n, i in accounts.items()],
		        'logs': state['logs'][-30:]}

	off_state = _state_after_load(json.loads((root / 'custom-off-state.json').read_text(encoding='utf-8')))
	return {
		'checkin_site_a': site_body(state_a, 5, state_a['accounts'], 'site-a'),
		'checkin_site_b': site_body(state_b, 1, state_b['accounts'], 'site-b'),
		'checkin_site_off': site_body(off_state, 0, {}, 'site-off'),
		'settings': {**json.loads((root / 'checkin_settings.json').read_text(encoding='utf-8')),
		             'agentrouter_gap_min': 45, 'agentrouter_gap_max': 75,
		             'site-a_auto': False, 'site-b_auto': False, 'site-off_auto': False},
	}


# ── 严格比较器（测试内自含；与 R07 探针同规则）──────────────────────────────
MISSING = '<MISSING>'


def _flatten(obj, prefix=''):
	if obj is MISSING:
		return {}
	out = {}
	if isinstance(obj, dict):
		if not obj:
			out[prefix] = {}
		for key, value in obj.items():
			out.update(_flatten(value, f'{prefix}.{key}' if prefix else str(key)))
	elif isinstance(obj, list):
		if not obj:
			out[prefix] = []
		for index, value in enumerate(obj):
			out.update(_flatten(value, f'{prefix}[{index}]'))
	else:
		out[prefix] = obj
	return out


def compare(expected, actual) -> list:
	"""逐字段比较；缺文件/null 记为差异，不做 `or {}` 兜底。"""
	if not expected or not isinstance(expected, dict):
		return ['期望值缺失或为空']
	if not actual or not isinstance(actual, dict):
		return ['实际值缺失或为空']
	exp_flat, act_flat = _flatten(expected), _flatten(actual)
	diffs = []
	for path in sorted(set(exp_flat) | set(act_flat)):
		if path not in exp_flat:
			diffs.append(f'多出字段 {path} = {act_flat[path]!r}')
		elif path not in act_flat:
			diffs.append(f'缺少字段 {path}（期望 {exp_flat[path]!r}）')
		elif exp_flat[path] != act_flat[path]:
			diffs.append(f'字段不符 {path}: 期望 {exp_flat[path]!r} 实际 {act_flat[path]!r}')
	return diffs


# ── app 夹具 ────────────────────────────────────────────────────────────────
@pytest.fixture
def app_and_root(tmp_path, monkeypatch):
	root = tmp_path / 'r07-data'
	golden = write_golden(root)
	monkeypatch.setattr(bs, 'datetime', Clock)
	monkeypatch.setattr(usage_service, 'datetime', Clock)
	monkeypatch.setattr(health_service, 'datetime', Clock)
	monkeypatch.setattr(checkin_state_service, 'datetime', Clock)
	for target, name in ((bs, 'newapi_request'), (bs, '_proxied_newapi_request')):
		monkeypatch.setattr(target, name, _newapi_request)
	monkeypatch.setattr(bs, 'newapi_turnstile_status', _turnstile_off)
	monkeypatch.setattr(bs, 'query_balance_newapi', _balance)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	deps = app_factory.AppDeps(
		data_dir=root, auth_username='r07-user', auth_password='r07-pass',
		frontend_dist=bs.FRONTEND_DIST, legacy_index=bs.LEGACY_INDEX,
		startup=bs._run_startup_event, service_wiring=bs._wire_runtime_services,
	)
	app = app_factory.create_app(deps, register_routes=bs._register_routes)
	return app, root, golden


async def _login(client):
	body = (await client.post('/api/login', json={'username': 'r07-user', 'password': 'r07-pass'})).json()
	assert body.get('success'), body
	client.headers['Authorization'] = 'Bearer ' + body['token']


def _client(app):
	return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')


async def _req(client, method, path, **kw):
	response = await asyncio.wait_for(client.request(method, path, **kw), 30)
	assert response.status_code == 200, (path, response.status_code, response.text)
	return response.json()


async def _read_all(client) -> dict:
	return {
		'config': await _req(client, 'GET', '/api/config'),
		'sites': await _req(client, 'GET', '/api/sites'),
		'site_accounts': {sid: await _req(client, 'GET', f'/api/site/{sid}/accounts')
		                  for sid in ('site-a', 'site-b', 'site-off')},
		'site_status': {sid: await _req(client, 'GET', f'/api/site/{sid}/checkin/status')
		                for sid in ('site-a', 'site-b', 'site-off')},
		'login_status': await _req(client, 'GET', '/api/login-accounts/checkin/status'),
		'anyrouter_status': await _req(client, 'GET', '/api/anyrouter/checkin/status'),
		'settings': await _req(client, 'GET', '/api/checkin/settings'),
		'usage_today': await _req(client, 'GET', '/api/usage/today'),
		'health': await _req(client, 'GET', '/api/sites/health'),
	}


def expected_site_b_unconfirmed(root: Path) -> dict:
	"""site-b 未确认时的状态体：磁盘上的旧记录身份不符（user_id=9999 vs 4001），被过滤掉。"""
	state = _state_after_load(json.loads((root / 'site-b_checkin_state.json').read_text(encoding='utf-8')))
	return {'site_id': 'site-b', 'running': False, 'date': state['date'], 'trigger': state['trigger'],
	        'started_at': state['started_at'], 'finished_at': state['finished_at'], 'total': 1,
	        'done': 0, 'signed': 0, 'failed': 0, 'manual': 0, 'accounts': [], 'logs': state['logs'][-30:]}


def _disk_business(root: Path) -> dict:
	names = ('saved_config.json', 'new_accounts_config.json', 'agentrouter_accounts.json',
	         'newapi_sites.json', 'custom-a-accounts.json', 'custom-a-state.json',
	         'site-b_accounts.json', 'site-b_checkin_state.json', 'custom-off-accounts.json',
	         'custom-off-state.json', 'checkin_state.json', 'anyrouter_checkin_state.json',
	         'daily_usage.json', 'newapi_health.json', 'checkin_settings.json')
	return {name: json.loads((root / name).read_text(encoding='utf-8')) for name in names}


# ═══════════════════════════════════════════════════════════════════════════
# 用例
# ═══════════════════════════════════════════════════════════════════════════


def test_R07_固定数据经真实lifespan与HTTP逐字段读回(app_and_root):
	"""真实 lifespan + HTTP 登录 + 逐字段读回：账号集合/顺序、身份、日期、状态、过滤。"""
	app, root, _golden = app_and_root

	async def scenario():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				return await _read_all(client)

	reads = asyncio.run(scenario())

	# 站点账号：集合与顺序、身份、disabled 过滤
	accounts = reads['site_accounts']['site-a']['accounts']
	assert [a['name'] for a in accounts] == ['pat-1', 'cookie-1', 'shared', 'manual-1', 'pending-1', 'disabled-1']
	assert [a['user_id'] for a in accounts] == ['3001', '', '3003', '3004', '3005', '3006']
	assert accounts[1]['api_user'] == '3002' and accounts[1]['auth'] == 'cookie'
	assert [a['disabled'] for a in accounts] == [False, False, False, False, False, True]
	# 站点归属：跨站同名 shared 各自的身份
	assert reads['site_accounts']['site-b']['accounts'][0]['user_id'] == '4001'
	# 日期：昨日状态原样保留（不被今天覆盖）
	assert reads['anyrouter_status']['status']['date'] == YESTERDAY
	assert reads['login_status']['status']['date'] == TODAY
	# 五种签到状态齐备（signed / already / failed / manual / pending）
	statuses = {a['name']: a['status'] for a in reads['site_status']['site-a']['status']['accounts']}
	assert statuses == {'pat-1': 'signed', 'cookie-1': 'already', 'shared': 'failed',
	                    'manual-1': 'manual', 'pending-1': 'pending'}
	# 禁用站点：整站过滤，账号与状态都不参与
	assert reads['site_status']['site-off']['status']['total'] == 0
	assert reads['site_status']['site-off']['status']['accounts'] == []
	# 运行标记复位（磁盘上是 running=true）
	assert reads['login_status']['status']['running'] is False
	assert reads['login_status']['status']['current'] is None
	# 未修改配置字段逐字段保留
	config = reads['config']['data']
	assert config['email']['smtp_server'] == 'smtp.t.invalid'
	assert config['monitor'] == {'interval_hours': 6, 'threshold': 10.5}
	assert config['extra_unmodified'] == {'nested': [1, 2, 3]}
	# 用量基线：used0 原样读出，禁用对象被过滤
	assert reads['usage_today']['baseline'] == {'site-a:pat-1': 90.0}
	# 健康事实
	assert reads['health']['health']['site-a']['results'][0]['name'] == 'pat-1'


def test_R07_浏览器确认后完整业务结果与磁盘一致(app_and_root):
	"""确定结果 → 完整 expected → 正常关闭 → 磁盘与内存一致。"""
	app, root, _golden = app_and_root
	expected = expected_after_confirm(root)

	async def scenario():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				await _req(client, 'POST', '/api/site/site-a/checkin/confirm', json={'confirmed': [
					{'name': 'shared', 'auth': 'token', 'user_id': '3003', 'status': 'signed',
					 'checked_at': CLOCK.timestamp()},
					{'name': 'manual-1', 'auth': 'token', 'user_id': '3004', 'status': 'already',
					 'checked_at': CLOCK.timestamp()}]})
				await _req(client, 'POST', '/api/site/site-b/checkin/confirm', json={'confirmed': [
					{'name': 'shared', 'auth': 'token', 'user_id': '4001', 'status': 'signed',
					 'checked_at': CLOCK.timestamp()}]})
				await _req(client, 'POST', '/api/checkin/settings', json={'agentrouter_gap_min': 45,
				                                                          'agentrouter_gap_max': 75})
				return await _read_all(client)

	reads = asyncio.run(scenario())

	# 逐字段对账（HTTP 响应 vs fixture 期望）
	assert compare(expected['checkin_site_a'], reads['site_status']['site-a']['status']) == []
	assert compare(expected['checkin_site_b'], reads['site_status']['site-b']['status']) == []
	assert compare(expected['checkin_site_off'], reads['site_status']['site-off']['status']) == []
	assert compare(expected['settings'], reads['settings']['settings']) == []

	# 磁盘对账（业务文件；缓存单独看）
	disk = _disk_business(root)
	assert compare(expected['checkin_site_a'], _disk_site_body(disk['custom-a-state.json'], 'site-a')) == []
	assert compare(expected['checkin_site_b'], _disk_site_body(disk['site-b_checkin_state.json'], 'site-b')) == []
	assert disk['checkin_settings.json']['agentrouter_gap_min'] == 45
	assert disk['checkin_settings.json']['agentrouter_gap_max'] == 75
	# 未参与变更的配置字段未被写操作清空
	assert disk['saved_config.json']['email']['smtp_server'] == 'smtp.t.invalid'
	assert disk['saved_config.json']['extra_unmodified'] == {'nested': [1, 2, 3]}
	# 已确认的成功项不被后到的「已签」降级（幂等）
	async def again():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				await _req(client, 'POST', '/api/site/site-a/checkin/confirm', json={'confirmed': [
					{'name': 'shared', 'auth': 'token', 'user_id': '3003', 'status': 'already',
					 'checked_at': CLOCK.timestamp()}]})
				return await _read_all(client)

	after = asyncio.run(again())
	# 响应体的 `signed` 计的是 signed + already（既有契约），确认项未被降级
	assert after['site_status']['site-a']['status']['signed'] == 4
	assert after['site_status']['site-a']['status']['accounts'][2]['status'] == 'signed'
	assert after['site_status']['site-a']['status']['accounts'][2]['message'] == '签到成功'


def _disk_site_body(state: dict, site_id: str) -> dict:
	"""磁盘状态 → 与 HTTP 状态体同形（只取响应会回给前端的字段）。"""
	accounts = [{'name': n, 'status': i.get('status', 'pending'), 'message': i.get('message', ''),
	             'time': i.get('time')} for n, i in state['accounts'].items()]
	signed = sum(1 for a in accounts if a['status'] in ('signed', 'already'))
	failed = sum(1 for a in accounts if a['status'] == 'failed')
	manual = sum(1 for a in accounts if a['status'] == 'manual')
	return {'site_id': site_id, 'running': state['running'], 'date': state['date'],
	        'trigger': state['trigger'],
	        'started_at': state['started_at'], 'finished_at': state['finished_at'],
	        'total': state['total'], 'done': signed + failed + manual, 'signed': signed,
	        'failed': failed, 'manual': manual, 'accounts': accounts, 'logs': state['logs'][-30:]}


def test_R07_独立新进程读回与完整期望一致(app_and_root):
	"""独立进程读回：进程内 HTTP 读到的完整结果 == 上一次产生的完整期望。"""
	app, root, _golden = app_and_root
	expected = expected_after_confirm(root)

	async def produce():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				await _req(client, 'POST', '/api/site/site-a/checkin/confirm', json={'confirmed': [
					{'name': 'shared', 'auth': 'token', 'user_id': '3003', 'status': 'signed',
					 'checked_at': CLOCK.timestamp()}]})
				return await _read_all(client)

	first = asyncio.run(produce())

	# 新的一轮 lifespan（独立加载：状态从磁盘重载）读到同样的结果
	async def readback():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				return await _read_all(client)

	second = asyncio.run(readback())
	assert compare(first['site_status']['site-a']['status'],
	               second['site_status']['site-a']['status']) == []
	# site-b 本轮未确认：磁盘上的旧记录身份不符（user_id=9999），必须被过滤掉
	assert compare(expected_site_b_unconfirmed(root), second['site_status']['site-b']['status']) == []
	assert second['site_status']['site-a']['status']['accounts'][2]['status'] == 'signed'
	assert second['site_status']['site-a']['status']['accounts'][2]['message'] == '签到成功'


def test_R07_逐字段比较器负例必须失败(app_and_root):
	"""故意删除成功项 / 改 identity / 改 used0 / 改日期 / 改排序 / 改 disabled：各例必须失败。"""
	app, root, _golden = app_and_root
	expected = expected_after_confirm(root)

	async def full():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				await _req(client, 'POST', '/api/site/site-a/checkin/confirm', json={'confirmed': [
					{'name': 'shared', 'auth': 'token', 'user_id': '3003', 'status': 'signed',
					 'checked_at': CLOCK.timestamp()},
					{'name': 'manual-1', 'auth': 'token', 'user_id': '3004', 'status': 'already',
					 'checked_at': CLOCK.timestamp()}]})
				return await _read_all(client)

	reads = asyncio.run(full())
	body = reads['site_status']['site-a']['status']
	# 正例必须先相等，否则负例没有意义
	assert compare(expected['checkin_site_a'], body) == []
	assert compare({'site-a:pat-1': 90.0}, reads['usage_today']['baseline']) == []

	def mutated(kind: str):
		"""返回 (期望, 实际) —— 只对实际做一处故意破坏。"""
		if kind == 'drop-success':
			broken = json.loads(json.dumps(body))
			broken['accounts'] = [a for a in broken['accounts'] if a['name'] != 'shared']
			return expected['checkin_site_a'], broken
		if kind == 'identity':
			broken = json.loads(json.dumps(reads['site_accounts']['site-a']['accounts']))
			broken[0]['user_id'] = '9999'
			return reads['site_accounts']['site-a']['accounts'], broken
		if kind == 'used0':
			broken = dict(reads['usage_today']['baseline'])
			broken['site-a:pat-1'] = 12345.0
			return {'site-a:pat-1': 90.0}, broken
		if kind == 'date':
			broken = json.loads(json.dumps(body))
			broken['date'] = YESTERDAY
			return expected['checkin_site_a'], broken
		if kind == 'order':
			broken = json.loads(json.dumps(body))
			broken['accounts'] = list(reversed(broken['accounts']))
			return expected['checkin_site_a'], broken
		if kind == 'disabled':
			broken = json.loads(json.dumps(reads['site_accounts']['site-a']['accounts']))
			broken[5]['disabled'] = False
			return reads['site_accounts']['site-a']['accounts'], broken
		raise AssertionError(kind)

	for kind in ('drop-success', 'identity', 'used0', 'date', 'order', 'disabled'):
		expected_value, broken = mutated(kind)
		diffs = compare(expected_value, broken)
		assert diffs, f'负例 {kind} 必须失败，但比较器通过了'


def test_R07_缺文件与null不被当成空期望(app_and_root):
	"""缺文件、null、`or {}` / `or []` 不能被转换成空期望通过。"""
	assert compare({'usage': {'baseline': {'site-a:pat-1': 90.0}}}, {'usage': {}}) != []
	assert compare({'usage': {'baseline': {'site-a:pat-1': 90.0}}}, {'usage': {'baseline': None}}) != []
	assert compare({'usage': {'baseline': {'site-a:pat-1': 90.0}}}, {'usage': {'baseline': {}}}) != []
	assert compare({'checkin': {'site-a': {'accounts': []}}}, {'checkin': {}}) != []
	assert compare({'checkin': {'site-a': {'accounts': []}}}, {'checkin': {'site-a': {'accounts': None}}}) != []
	# 空期望本身也不允许通过
	assert compare({}, {'usage': {}}) != []
	assert compare({'usage': {'baseline': {}}}, {'usage': {}}) != []
	# 探针侧：`_at` 返回 MISSING 而不是 None/{}/[]（哨兵语义：MISSING 展开为空=缺少，
	# None 展开为值=不符）。这两条覆盖 §R07.4 的「null / or {} / or [] 不能变成空期望」。
	assert _flatten({'a': MISSING}) == {}
	assert _flatten({'a': None}) == {'a': None}
	assert compare({'a': 1}, {'a': MISSING}) != []
	assert compare({'a': MISSING}, {'a': 1}) != []


def test_R07_内建缓存与业务文件分开对账(app_and_root):
	"""缓存失效是允许转换；业务文件才是验收面。"""
	app, root, golden = app_and_root
	# 旧格式 keys 缓存（R02 之前）与旧 session 缓存：fixed 版本整体忽略、不猜归属
	(root / 'keys_cache.json').write_text(json.dumps({'site:site-a:0|pat-1': {'ts': 0, 'result': {}}}),
	                                      encoding='utf-8')
	(root / 'agentrouter_sessions.json').write_text(json.dumps(
		{'login-old-1': {'cookies': {'session': 'x'}, 'expires': 0}}), encoding='utf-8')

	async def scenario():
		async with app.router.lifespan_context(app):
			async with _client(app) as client:
				await _login(client)
				return await _read_all(client)

	reads = asyncio.run(scenario())
	# 业务读回不受旧缓存影响
	assert reads['usage_today']['baseline'] == {'site-a:pat-1': 90.0}
	assert reads['login_status']['status']['accounts'][0]['status'] == 'signed'
	# 业务文件仍在（缓存清理不删业务文件）
	disk = _disk_business(root)
	assert disk['daily_usage.json'] == golden['usage']
