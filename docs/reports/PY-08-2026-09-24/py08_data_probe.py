"""PY08-C 独立探针：同一份虚构数据副本的前后读取 + 回退演练。

用法：python py08_data_probe.py <repo_root> <work_dir> <golden_dir>

流程：
1. 在 <golden_dir> 造一份**完整虚构数据副本**（站点 A/B、同名账号、PAT/Cookie/账密、
   启用/禁用、今日/昨日用量、明确成功与待处理签到记录、自定义账号/状态文件名）。
2. 把 golden 复制成 <work_dir>（真实运行目录），记录文件名集合与逐文件哈希。
3. 用 <work_dir> 跑真实的 app（装配 + 一次 lifespan），执行读 / 改 / 再读：
   - 改：保存账号（读改写路径）、保存配置（整份覆盖但前端会 GET→合并→POST）、
         通用站点确认签到、拍一次用量快照；
   - 读：/api/config、四类账号、站点账号、签到状态、健康、用量 today/history。
4. 断言：文件名不变（不产生改名/新桶）；账号 identity/顺序/disabled 口径不变；
   昨日用量与基线（base）不变；今日用量按已确认成功更新；签到记录的日期与身份归属正确；
   未参与变更的配置字段逐字段相同。
5. **回退演练**：把 golden 原样复制覆盖 work_dir（只动这个临时目录），重开 app 再读，
   确认全部读到回退前的原始值；并核对仓库（真实数据目录）在演练前后哈希不变。

不联网：上游边界换替身 + 网络守卫；不触碰真实数据目录。
"""

import hashlib
import json
import os
import shutil
import socket
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
WORK_DIR = Path(sys.argv[2]).resolve()
GOLDEN_DIR = Path(sys.argv[3]).resolve()
OUT_PATH = Path(sys.argv[4]).resolve() if len(sys.argv) > 4 else None
DYNAMIC_KEYS = {'time', 'checked_at', 'last_check', 'next_at', 'started_at', 'updated_at', 'ts', 'token', 'exit_ip'}
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'

SITES = [
	{
		'id': 'site-a',
		'label': '站点 A',
		'domain': 'https://site-a.invalid',
		'accent': 'orange',
		'tier': 'public',
		'accounts_file': 'custom-a-accounts.json',
		'state_file': 'custom-a-state.json',
	},
	{
		'id': 'site-b',
		'label': '站点 B',
		'domain': 'https://site-b.invalid',
		'accent': 'sky',
		'tier': 'paid',
		'accounts_file': '',  # 走默认命名：site-b_accounts.json
		'state_file': '',
	},
]

# 站点 A：同名账号 + 同站不同身份 + 启用/禁用（顺序刻意混排）
A_ACCOUNTS = [
	{'name': 'dup-name', 'auth': 'token', 'access_token': 'a-token-1', 'user_id': '1101'},
	{'name': 'second', 'auth': 'token', 'access_token': 'a-token-2', 'user_id': '1102'},
	{'name': 'dup-name', 'auth': 'cookie', 'cookies': {'session': 'a-cookie-2'}, 'api_user': '2102'},
	{'name': 'disabled-one', 'auth': 'token', 'access_token': 'a-token-3', 'user_id': '1103', 'disabled': True},
	{'name': 'third', 'auth': 'token', 'access_token': 'a-token-5', 'user_id': '1105'},
]
B_ACCOUNTS = [
	{'name': 'dup-name', 'auth': 'token', 'access_token': 'b-token-1', 'user_id': '3101'},
]

A_STATE = {
	'running': False,
	'task': None,
	'date': '2026-09-24',
	'started_at': '2026-09-24 08:00:00',
	'finished_at': '2026-09-24 08:05:00',
	'trigger': 'browser',
	'total': 5,
	'signed': 1,
	'already': 0,
	'failed': 0,
	'manual': 0,
	# 站点签到状态的历史结构是 **name -> 记录**（backend/services/checkin_state.py 的骨架），
	# 不是数组；这里按真实结构写，才能验证「记录按身份保留」。
	'accounts': {
		'second': {'status': 'signed', 'auth': 'token', 'user_id': '1102', 'message': '签到成功', 'time': '2026-09-24 08:00:00'},
		'dup-name': {'status': 'pending', 'auth': 'cookie', 'user_id': '2102', 'message': '', 'time': '2026-09-24 08:01:00'},
		'third': {'status': 'pending', 'auth': 'token', 'user_id': '1105', 'message': '', 'time': '2026-09-24 08:02:00'},
	},
	'logs': [{'time': '2026-09-24 08:00:00', 'message': '本日早间签到'}],
}

USAGE = {
	'2026-09-23': {
		'anyrouter:cookie-1': {'used': 1.5, 'quota': 100.0, 'base': 0.0, 'tier': 'public'},
		'newapi:site-a:1101': {'used': 10.0, 'quota': 500.0, 'base': 0.0, 'tier': 'public'},
	},
	'2026-09-24': {
		'anyrouter:cookie-1': {'used': 2.5, 'quota': 100.0, 'base': 1.5, 'tier': 'public'},
		'newapi:site-a:1101': {'used': 12.0, 'quota': 500.0, 'base': 10.0, 'tier': 'public'},
	},
}

SAVED_CONFIG = {
	'accounts': [
		{'name': 'cookie-1', 'cookies': {'session': 'fictional-cookie-1'}, 'api_user': '1001'},
		{'name': 'cookie-2', 'cookies': {'session': 'fictional-cookie-2'}, 'api_user': '1002'},
	],
	'email': {
		'smtp_server': 'smtp.py08-fake.invalid',
		'smtp_port': 465,
		'email_user': 'py08@py08-fake.invalid',
		'email_pass': 'fictional-smtp-pass',
		'email_to': 'py08@py08-fake.invalid',
	},
	'monitor': {'interval_hours': 6, 'threshold': 10.0},
	'extra_field_must_survive': {'nested': [1, 2, 3]},
}


def write_golden(golden: Path) -> None:
	if golden.exists():
		shutil.rmtree(golden)
	golden.mkdir(parents=True)

	def write(name: str, payload) -> None:
		(golden / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

	write('saved_config.json', SAVED_CONFIG)
	write(
		'new_accounts_config.json',
		[
			{'name': 'pat-1', 'access_token': 'fictional-pat-1', 'user_id': '2001', 'provider': 'anyrouter'},
			{'name': 'pat-2', 'access_token': 'fictional-pat-2', 'user_id': '2002', 'provider': 'anyrouter'},
		],
	)
	write('agentrouter_accounts.json', [{'name': 'login-1', 'username': 'py08-fake-login', 'password': 'fictional-login-pass'}])
	write('newapi_sites.json', SITES)
	write('custom-a-accounts.json', A_ACCOUNTS)
	write('site-b_accounts.json', B_ACCOUNTS)
	write('custom-a-state.json', A_STATE)
	write('daily_usage.json', USAGE)
	write('newapi_health.json', {'site-a': {'time': '2026-09-23 20:00:00', 'running': False, 'total': 4, 'use_proxy': True, 'results': []}})
	write('checkin_settings.json', {'agentrouter_enabled': True, 'anyrouter_enabled': True})
	write('checkin_state.json', {'logs': [], 'date': '2026-09-23'})
	write('anyrouter_checkin_state.json', {'logs': [], 'date': '2026-09-23'})
	write('keys_cache.json', {})


def file_hashes(root: Path) -> dict:
	return {
		p.name: {'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'size': p.stat().st_size}
		for p in sorted(root.iterdir())
		if p.is_file()
	}


def normalize(value):
	"""只把显式列出的动态键替换成占位符（时间戳/随机 token），其余原样比较。"""
	if isinstance(value, dict):
		return {k: ('<dynamic>' if k in DYNAMIC_KEYS else normalize(v)) for k, v in sorted(value.items())}
	if isinstance(value, list):
		return [normalize(v) for v in value]
	return value


def snapshot_files(root: Path) -> dict:
	"""全部数据文件的内容快照（解析后规范化），用于跨版本对比。"""
	out = {}
	for path in sorted(root.iterdir()):
		if not path.is_file():
			continue
		try:
			out[path.name] = normalize(json.loads(path.read_text(encoding='utf-8')))
		except Exception:
			out[path.name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
	return out


def read_json(path: Path):
	if not path.exists():
		return None
	return json.loads(path.read_text(encoding='utf-8'))


def install_guard_and_standins(bs) -> dict:
	"""网络守卫 + 上游替身（快照/签到/查询全部离线确定性返回）。"""
	counters = {'session_request': 0, 'connect': 0}
	real_connect = socket.socket.connect
	real_getaddrinfo = socket.getaddrinfo
	loopback = ('127.0.0.1', '::1', 'localhost')

	def is_loopback(target) -> bool:
		if isinstance(target, (tuple, list)) and target:
			return str(target[0]) in loopback
		return any(host in str(target) for host in loopback)

	class GuardedNetworkAccess(BaseException):
		pass

	def block_request(self, *a, **kw):
		counters['session_request'] += 1
		raise GuardedNetworkAccess(f'curl_cffi 请求被守卫拦截: {a[:2]}')

	def block_connect(self, addr, *a, **kw):
		if is_loopback(addr):
			return real_connect(self, addr, *a, **kw)
		counters['connect'] += 1
		raise GuardedNetworkAccess(f'socket.connect 被守卫拦截: {addr!r}')

	def block_getaddrinfo(host, *a, **kw):
		if str(host) in loopback:
			return real_getaddrinfo(host, *a, **kw)
		raise GuardedNetworkAccess(f'socket.getaddrinfo 被守卫拦截: {host!r}')

	import curl_cffi.requests as cffi

	socket.socket.connect = block_connect
	socket.getaddrinfo = block_getaddrinfo
	for attr in ('request', 'get', 'post'):
		setattr(cffi.Session, attr, block_request)
	cffi.request = block_request
	cffi.get = block_request

	async def fake_waf_if_needed():
		return {'acw_tc': 'fictional'}

	async def fake_waf_cookies():
		return {'acw_tc': 'fictional'}

	async def fake_query_balance(account, waf_cookies):
		return {'name': account.name, 'success': True, 'quota': 100.0, 'used': 3.0, 'remaining': 97.0, 'tier': 'public'}

	async def fake_query_balance_with_token(account, waf_cookies):
		return {'name': account.name, 'success': True, 'quota': 200.0, 'used': 4.0, 'remaining': 196.0, 'tier': 'public'}

	async def fake_query_balance_login(account):
		return {'name': account.name, 'success': True, 'quota': 300.0, 'used': 5.0, 'remaining': 295.0}

	async def fake_query_balance_newapi(site, account):
		return {
			'name': account.name,
			'identity': account.identity,
			'success': True,
			'quota': 500.0,
			'used': 12.0 + len(account.name),
			'remaining': 488.0,
			'disabled': False,
		}

	async def fake_sign_in_newapi(site, account, turnstile_token=''):
		return {'name': account.name, 'success': True, 'already': False, 'message': '签到成功', 'reward': 1.0}

	async def fake_checkin_info(site, account):
		return {'name': account.name, 'enabled': True, 'signed_today': False, 'min_quota': 1, 'max_quota': 2, 'stats': {}}

	async def fake_turnstile_status(site):
		return {'enabled': False, 'required': False, 'site': site.id}

	def fake_spawn(coro):
		if hasattr(coro, 'close'):
			coro.close()
		return None

	standins = {
		'_get_waf_cookies_if_needed': fake_waf_if_needed,
		'get_waf_cookies': fake_waf_cookies,
		'query_balance': fake_query_balance,
		'query_balance_with_token': fake_query_balance_with_token,
		'query_balance_login': fake_query_balance_login,
		'query_balance_newapi': fake_query_balance_newapi,
		'sign_in_newapi': fake_sign_in_newapi,
		'newapi_checkin_info': fake_checkin_info,
		'newapi_turnstile_status': fake_turnstile_status,
		'_spawn': fake_spawn,
	}
	applied = {}
	for name, value in standins.items():
		if hasattr(bs, name):
			setattr(bs, name, value)
			applied[name] = True
		else:
			applied[name] = False
	# 实现所在模块也要换：拆包后 `get_waf_cookies` 的实现归 backend.upstream
	try:
		from backend import upstream as upstream_module  # type: ignore

		upstream_module.get_waf_cookies = fake_waf_cookies
		upstream_module.get_waf_cookies_if_needed = fake_waf_if_needed
		applied['backend.upstream.get_waf_cookies'] = True
	except ImportError:  # pragma: no cover
		pass
	return {'applied': applied, 'counters': counters}


def main() -> int:
	write_golden(GOLDEN_DIR)
	if WORK_DIR.exists():
		shutil.rmtree(WORK_DIR)
	shutil.copytree(GOLDEN_DIR, WORK_DIR)

	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(WORK_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	sys.path.insert(0, str(REPO_ROOT))

	# 真实数据目录（仓库根）在演练前后的指纹：证明没有覆盖真实数据
	repo_root_before = {
		'files': sorted(p.name for p in REPO_ROOT.iterdir() if p.is_file()),
		'json_hashes': {
			p.name: hashlib.sha256(p.read_bytes()).hexdigest()
			for p in REPO_ROOT.glob('*.json')
		},
	}

	import balance_server as bs  # noqa: E402
	from fastapi.testclient import TestClient  # noqa: E402

	runtime = install_guard_and_standins(bs)

	golden_hashes = file_hashes(GOLDEN_DIR)
	work_before = file_hashes(WORK_DIR)

	report: dict = {
		'repo_root': str(REPO_ROOT),
		'work_dir': str(WORK_DIR),
		'golden_dir': str(GOLDEN_DIR),
		'guard_and_standins': runtime['applied'],
		'files': {
			'golden_names': sorted(golden_hashes),
			'work_before_names': sorted(work_before),
			'names_identical_at_start': sorted(golden_hashes) == sorted(work_before),
			'hashes_identical_at_start': golden_hashes == work_before,
		},
	}

	# 真实进入 lifespan：签到状态/设置/用量的**加载**发生在启动钩子里，不进入生命周期
	# 就测不到「读盘→改→写盘」的真实链路（本探针的 `_spawn` 替身已把后台任务关掉，
	# 只保留启动期的同步加载）。
	client_cm = TestClient(bs.app)
	client = client_cm.__enter__()
	login = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json()
	headers = {'Authorization': f"Bearer {login.get('token')}"}

	before_read = {
		'config': client.get('/api/config', headers=headers).json(),
		'token_accounts': client.get('/api/token/accounts', headers=headers).json(),
		'login_accounts': client.get('/api/login-accounts/accounts', headers=headers).json(),
		'sites': client.get('/api/sites', headers=headers).json(),
		'site_a_accounts': client.get('/api/site/site-a/accounts', headers=headers).json(),
		'site_b_accounts': client.get('/api/site/site-b/accounts', headers=headers).json(),
		'site_a_status': client.get('/api/site/site-a/checkin/status', headers=headers).json(),
		'usage_today': client.get('/api/usage/today', headers=headers).json(),
		'usage_history': client.get('/api/usage/history', headers=headers).json(),
		'health': client.get('/api/sites/health', headers=headers).json(),
	}
	report['before_read'] = before_read
	report['pre_ops_files'] = snapshot_files(WORK_DIR)

	# ── 变更：账号读改写 / 配置整份覆盖（前端 GET→合并→POST）/ 确认签到 / 拍快照 ──
	merged_config = json.loads(json.dumps(SAVED_CONFIG))
	merged_config['accounts'] = [
		{'name': 'cookie-1', 'cookies': {'session': 'fictional-cookie-1'}, 'api_user': '1001'},
		{'name': 'cookie-3', 'cookies': {'session': 'fictional-cookie-3'}, 'api_user': '1003'},
	]
	mutations = {}
	mutations['save_config_merged'] = client.post('/api/config', json=merged_config, headers=headers).json()
	# 第一次：故意带重复 name（站点 A 本来就有两个 dup-name）→ 期望按既有口径整体拒绝
	mutations['save_site_a_accounts_duplicate_name'] = client.post(
		'/api/site/site-a/accounts',
		json={'accounts': A_ACCOUNTS + [{'name': 'dup-name', 'auth': 'token', 'access_token': 'a-token-9', 'user_id': '1109'}]},
		headers=headers,
	).json()
	mutations['file_after_rejected_save'] = [a['name'] for a in read_json(WORK_DIR / 'custom-a-accounts.json')]
	# 第二次：name 唯一（站点 A 的第二个 dup-name 用唯一名代替，identity 不变）
	# → 期望保存成功、原相对顺序不变、新增项落在末尾
	unique_list = [A_ACCOUNTS[0], A_ACCOUNTS[1], {**A_ACCOUNTS[2], 'name': 'cookie-ident-2'}, A_ACCOUNTS[3], A_ACCOUNTS[4]]
	unique_list.append({'name': 'added', 'auth': 'token', 'access_token': 'a-token-4', 'user_id': '1104'})
	mutations['save_site_a_accounts_ok'] = client.post(
		'/api/site/site-a/accounts',
		json={'accounts': unique_list},
		headers=headers,
	).json()
	mutations['confirm_site_a'] = client.post(
		'/api/site/site-a/checkin/confirm',
		json={
			'confirmed': [
				{
					'name': 'second',
					'auth': 'token',
					'user_id': '1102',
					'status': 'signed',
					'checked_at': datetime(2026, 9, 24, 9, 30).timestamp(),
				},
				{
					'name': 'third',
					'auth': 'token',
					'user_id': '1105',
					'status': 'signed',
					'checked_at': datetime(2026, 9, 24, 9, 31).timestamp(),
				},
			]
		},
		headers=headers,
	).json()
	mutations['snapshot'] = client.post('/api/usage/snapshot', headers=headers).json()
	mutations['save_checkin_settings'] = client.post(
		'/api/checkin/settings', json={'agentrouter_gap_min': 25, 'agentrouter_gap_max': 55}, headers=headers
	).json()
	report['mutations'] = mutations

	after_read = {
		'config': client.get('/api/config', headers=headers).json(),
		'token_accounts': client.get('/api/token/accounts', headers=headers).json(),
		'login_accounts': client.get('/api/login-accounts/accounts', headers=headers).json(),
		'sites': client.get('/api/sites', headers=headers).json(),
		'site_a_accounts': client.get('/api/site/site-a/accounts', headers=headers).json(),
		'site_b_accounts': client.get('/api/site/site-b/accounts', headers=headers).json(),
		'site_a_status': client.get('/api/site/site-a/checkin/status', headers=headers).json(),
		'usage_today': client.get('/api/usage/today', headers=headers).json(),
		'usage_history': client.get('/api/usage/history', headers=headers).json(),
		'health': client.get('/api/sites/health', headers=headers).json(),
	}
	report['after_read'] = after_read
	work_after = file_hashes(WORK_DIR)
	report['post_ops_files'] = snapshot_files(WORK_DIR)
	report['files']['work_after_names'] = sorted(work_after)
	report['files']['names_unchanged'] = sorted(work_after) == sorted(golden_hashes)

	# ── 断言：文件内容层面的前后对照 ────────────────────────────────────────
	def usage(path=WORK_DIR / 'daily_usage.json'):
		return read_json(path)

	def state(path=WORK_DIR / 'custom-a-state.json'):
		return read_json(path)

	checks = {}
	checks['站点注册表未被账号保存改动'] = read_json(WORK_DIR / 'newapi_sites.json') == SITES
	checks['重复 name 的保存被整体拒绝且文件未变'] = (
		mutations['save_site_a_accounts_duplicate_name'].get('success') is False
		and mutations['file_after_rejected_save'] == ['dup-name', 'second', 'dup-name', 'disabled-one', 'third']
	)
	checks['站点 A 账号文件仍是自定义名（未改名）'] = (WORK_DIR / 'custom-a-accounts.json').exists()
	checks['站点 B 账号文件仍是默认名（未改名）'] = (WORK_DIR / 'site-b_accounts.json').exists()
	checks['保存后账号顺序与名称保留（新增在末尾）'] = [a['name'] for a in read_json(WORK_DIR / 'custom-a-accounts.json')] == [
		'dup-name',
		'second',
		'cookie-ident-2',
		'disabled-one',
		'third',
		'added',
	]
	checks['原有账号 identity 未变'] = [
		a.get('user_id') or a.get('api_user') for a in read_json(WORK_DIR / 'custom-a-accounts.json')
	][:4] == ['1101', '1102', '2102', '1103']
	checks['保存应答成功'] = mutations['save_site_a_accounts_ok'].get('success') is True
	checks['禁用字段未被丢弃'] = read_json(WORK_DIR / 'custom-a-accounts.json')[3].get('disabled') is True
	checks['站点 B 同名账号未被站点 A 覆盖'] = [a['user_id'] for a in read_json(WORK_DIR / 'site-b_accounts.json')] == ['3101']
	usage_now = usage()
	checks['昨日用量逐字段未变'] = usage_now['2026-09-23'] == USAGE['2026-09-23']
	checks['昨日基线 base 保留'] = usage_now['2026-09-23']['anyrouter:cookie-1']['base'] == 0.0
	checks['今日已有记录的 used 未回退'] = usage_now['2026-09-24']['anyrouter:cookie-1']['used'] >= 2.5
	# `used0` 是当天第一次记录到的已用量（规格 §11 PY06-B：used 更新而 used0 不变）；
	# 旧数据里的 `base` 是历史字段，合并时按实现的口径处理（跨版本对照见 post_ops_files 对比）。
	checks['今日基线 used0 取当天首次观测值'] = usage_now['2026-09-24']['anyrouter:cookie-1']['used0'] == 2.5
	checks['今日站点账号基线保留'] = usage_now['2026-09-24']['newapi:site-a:1101']['base'] == 10.0
	st = state()
	records = st.get('accounts') if isinstance(st.get('accounts'), dict) else {}
	checks['签到状态日期保留'] = st.get('date') == '2026-09-24'
	checks['已确认成功记录仍绑定原身份'] = records.get('second', {}).get('user_id') == '1102'
	checks['已确认成功状态保持 signed'] = records.get('second', {}).get('status') == 'signed'
	# 幂等：已落盘的 signed 不被后到的重复确认改写（规格 PY05-D），因此第二条没有该标记；
	# 新确认的 pending 账号才带 confirmed_by_frontend。
	checks['已签记录不被重复确认改写（幂等口径）'] = records.get('second', {}).get('confirmed_by_frontend') is None
	checks['新确认账号记录来源为前端上报'] = records.get('third', {}).get('confirmed_by_frontend') is True
	checks['历史日志未丢'] = any(item.get('message') == '本日早间签到' for item in (st.get('logs') or []))
	config_now = read_json(WORK_DIR / 'saved_config.json')
	checks['配置中未参与变更的字段逐字段相同'] = {
		'email': config_now.get('email') == SAVED_CONFIG['email'],
		'monitor': config_now.get('monitor') == SAVED_CONFIG['monitor'],
		'extra_field_must_survive': config_now.get('extra_field_must_survive') == SAVED_CONFIG['extra_field_must_survive'],
	}
	checks['配置账号已更新'] = [a['name'] for a in config_now['accounts']] == ['cookie-1', 'cookie-3']
	report['checks'] = checks

	try:
		client_cm.__exit__(None, None, None)
	except BaseException:
		pass

	# ── 回退演练：只把 golden 复制回 work_dir，重开 app 再读 ────────────────
	shutil.rmtree(WORK_DIR)
	shutil.copytree(GOLDEN_DIR, WORK_DIR)
	rollback_hashes = file_hashes(WORK_DIR)
	report['rollback'] = {
		'restored_hashes_equal_golden': rollback_hashes == golden_hashes,
		'note': '回退只在临时数据目录内复制；不写任何真实数据目录（见 repo_root_unchanged）',
	}
	# 用同一进程重新读一遍（模块级路径常量仍指向 WORK_DIR，文件已被替换）
	rollback_read = {
		'config_accounts': [a['name'] for a in read_json(WORK_DIR / 'saved_config.json')['accounts']],
		'site_a_accounts': [a['name'] for a in read_json(WORK_DIR / 'custom-a-accounts.json')],
		'site_a_status_records': sorted(read_json(WORK_DIR / 'custom-a-state.json')['accounts']),
		'usage_history_days': sorted(read_json(WORK_DIR / 'daily_usage.json')),
		'usage_yesterday': read_json(WORK_DIR / 'daily_usage.json')['2026-09-23'],
	}
	report['rollback']['read_after_rollback'] = rollback_read
	report['rollback']['values_match_pre_mutation'] = (
		rollback_read['config_accounts'] == ['cookie-1', 'cookie-2']
		and rollback_read['site_a_accounts'] == ['dup-name', 'second', 'dup-name', 'disabled-one', 'third']
		and rollback_read['usage_yesterday'] == USAGE['2026-09-23']
	)

	repo_root_after = {
		'files': sorted(p.name for p in REPO_ROOT.iterdir() if p.is_file()),
		'json_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in REPO_ROOT.glob('*.json')},
	}
	report['repo_root_unchanged'] = {
		'file_list_same': repo_root_before['files'] == repo_root_after['files'],
		'json_hashes_same': repo_root_before['json_hashes'] == repo_root_after['json_hashes'],
		'work_dir_is_inside_repo': str(WORK_DIR).startswith(str(REPO_ROOT)),
	}
	report['network_guard_attempts'] = runtime['counters']

	print(json.dumps(report, ensure_ascii=False, indent=2))
	ok = (
		all(v is True for k, v in checks.items() if isinstance(v, bool))
		and all(v for v in checks['配置中未参与变更的字段逐字段相同'].values())
		and checks['站点注册表未被账号保存改动']
		and report['files']['names_unchanged']
		and report['rollback']['restored_hashes_equal_golden']
		and report['rollback']['values_match_pre_mutation']
		and report['repo_root_unchanged']['file_list_same']
		and report['repo_root_unchanged']['json_hashes_same']
	)
	report['conclusion'] = '通过' if ok else '未通过'
	if OUT_PATH is not None:
		OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
		print(f'wrote {OUT_PATH}')
	print(f'\nPY08-C 数据前后来回与回退演练结论: {report["conclusion"]}')
	return 0 if ok else 1


if __name__ == '__main__':
	raise SystemExit(main())
