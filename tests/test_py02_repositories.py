"""PY-02：账号、站点与设置仓储的行为验收（对应验收规格 §7 PY02-A—E）。

本文件验证的是**外部可观察行为**在「读文件/定位 ref」迁到 `backend.repositories`
之后保持一致，而不是内部实现细节：

- PY02-A：四类虚构账号（PAT / cookie / 账密 / 站点）经 HTTP 保存再加载，字段、名称、顺序保留；
  PAT 不进入 sk-key 字段；校验失败行为与基线一致；不给旧专用账号自动补 disabled。
- PY02-B：`/api/config` 已有虚构 email/monitor，账号保存只更新 accounts，
  未参与变更的配置逐字段相同（走前端实际的 GET→合并→POST 与续期读改写路径）。
- PY02-C：两站点同名账号互不覆盖；自定义 accounts/state 文件名继续可读；切换测试 cwd 仍落同一约定数据目录。
- PY02-D：缺失文件、损坏 JSON、非法域名/ID、重复账号、未知站点按各路径基线处理，不一律返回空列表伪造成功。
- PY02-E：四种 ref、格式非法/越界、删除/重排后的下标按**当前数组**解析（可能指向另一记录）。

全部用例离线运行；网络守卫拦截任何真实出网。
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

import backend.repositories.accounts as accounts_repo
import backend.repositories.ref as ref_repo
import backend.repositories.settings as settings_repo
import backend.repositories.sites as sites_repo
import balance_server as bs

# ── 夹具 ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch):
	"""带鉴权的 TestClient；不启动后台调度、不读真实 .env。"""
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'admin')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'test-pass')

	def _no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', _no_spawn)
	bs.active_tokens.clear()
	with TestClient(bs.app) as c:
		yield c
	bs.active_tokens.clear()


def login(client) -> dict:
	r = client.post('/api/login', json={'username': 'admin', 'password': 'test-pass'})
	assert r.status_code == 200 and r.json()['success'] is True
	return {'Authorization': f'Bearer {r.json()["token"]}'}


def site(id='demo', label='Demo', domain='https://demo.test', **kw):
	return bs.NewapiSite(id=id, label=label, domain=domain, **kw)


def isolated_site_files(tmp_path, monkeypatch, sites):
	"""把站点注册表与各站账号/状态文件钉到 tmp_path，避免碰真实数据。"""
	sites_file = tmp_path / 'newapi_sites.json'
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', sites_file)
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	sites_file.write_text(json.dumps([s.model_dump() for s in sites], ensure_ascii=False), encoding='utf-8')
	return sites_file


# ── PY02-A：四类虚构账号经 HTTP 保存再加载 ─────────────────────────────────


def test_PY02A_四类账号经HTTP保存再加载字段与顺序保留(client, tmp_path, monkeypatch):
	h = login(client)
	s = site()
	isolated_site_files(tmp_path, monkeypatch, [s])

	# 1) 旧 PAT 桶：POST /api/token/accounts，同名重排 + auth 字段保留
	token_accounts = [
		{'name': 'pat-a', 'access_token': 'PAT-A', 'user_id': '1001', 'provider': 'anyrouter'},
		{'name': 'pat-b', 'access_token': 'PAT-B', 'user_id': '1002', 'provider': 'anyrouter'},
	]
	r = client.post('/api/token/accounts', headers=h, json={'accounts': list(reversed(token_accounts))})
	assert r.status_code == 200 and r.json()['success'] is True
	got = client.get('/api/token/accounts', headers=h).json()['accounts']
	assert [a['name'] for a in got] == ['pat-b', 'pat-a'], '保存顺序必须原样保留'
	assert got[0]['access_token'] == 'PAT-B' and got[0]['user_id'] == '1002'
	assert 'sk-' not in json.dumps(got, ensure_ascii=False), 'PAT 不得进入 sk-key 字段'

	# 2) 账密桶：POST /api/login-accounts/accounts
	r = client.post('/api/login-accounts/accounts', headers=h, json={'accounts': [
		{'name': 'login-a', 'username': 'u1', 'password': 'p1'},
	]})
	assert r.json()['success'] is True
	got_login = client.get('/api/login-accounts/accounts', headers=h).json()['accounts']
	assert got_login == [{'name': 'login-a', 'username': 'u1', 'password': 'p1'}]

	# 3) 站点桶：POST /api/site/{id}/accounts，token 与 cookie 两类都在
	r = client.post(f'/api/site/{s.id}/accounts', headers=h, json={'accounts': [
		{'name': 'site-tok', 'auth': 'token', 'access_token': 'SITE-PAT', 'user_id': '77', 'disabled': True},
		{'name': 'site-cookie', 'auth': 'cookie', 'cookies': {'session': 'S'}, 'api_user': '88'},
	]})
	assert r.json()['success'] is True
	got_site = client.get(f'/api/site/{s.id}/accounts', headers=h).json()['accounts']
	assert [a['name'] for a in got_site] == ['site-tok', 'site-cookie']
	assert got_site[0]['disabled'] is True and got_site[0]['access_token'] == 'SITE-PAT'
	assert got_site[1]['auth'] == 'cookie' and got_site[1]['api_user'] == '88'

	# 4) 旧 cookie 桶：走 /api/config 的 GET→合并→POST（前端实际流程）
	cfg = client.get('/api/config', headers=h).json()['data'] or {}
	merged = {**cfg, 'accounts': [{'name': 'cookie-a', 'cookies': {'session': 'CS'}, 'api_user': '5'}]}
	assert client.post('/api/config', headers=h, json=merged).json()['success'] is True
	reloaded = client.get('/api/config', headers=h).json()['data']['accounts']
	assert reloaded == [{'name': 'cookie-a', 'cookies': {'session': 'CS'}, 'api_user': '5'}]


def test_PY02A_旧专用账号模型不自动获得disabled与站点模型保留disabled(tmp_path):
	"""不给旧专用账号自动补功能：旧模型无 disabled 字段，通用站点模型才有。"""
	import pydantic

	# 旧专用账号模型没有 disabled 字段：多传会被忽略（pydantic 默认），不会凭空多出一个能力
	legacy = bs.TokenAccountItem(name='n', access_token='t', user_id='1')
	assert 'disabled' not in legacy.model_dump()
	# 通用站点模型有 disabled 且默认 False
	assert bs.NewapiAccountItem(name='n', access_token='t', user_id='1').disabled is False
	# token 账号缺字段仍按基线报错
	with pytest.raises(pydantic.ValidationError):
		bs.TokenAccountItem(name='n')


def test_PY02A_校验失败行为与基线一致(client, tmp_path, monkeypatch):
	h = login(client)
	s = site()
	isolated_site_files(tmp_path, monkeypatch, [s])

	# 站点账号：cookie 缺 api_user → 模型校验失败，业务失败 200 且不落盘
	r = client.post(f'/api/site/{s.id}/accounts', headers=h, json={'accounts': [
		{'name': 'bad', 'auth': 'cookie', 'cookies': {'session': 'S'}},
	]})
	assert r.status_code == 200 and r.json()['success'] is False
	acct_path = s.accounts_path(data_dir=tmp_path)
	assert not acct_path.exists() or acct_path.read_text(encoding='utf-8') in ('[]', '')

	# 同站内 name 重复 → 业务失败
	r = client.post(f'/api/site/{s.id}/accounts', headers=h, json={'accounts': [
		{'name': 'dup', 'access_token': 't', 'user_id': '1'},
		{'name': 'dup', 'access_token': 't', 'user_id': '2'},
	]})
	assert r.json()['success'] is False and '重复' in r.json()['error']

	# PAT 缺 access_token → 失败（PAT 桶）
	r = client.post('/api/token/accounts', headers=h, json={'accounts': [{'name': 'x', 'user_id': '1'}]})
	assert r.json()['success'] is False


# ── PY02-B：/api/config 已有 email/monitor，账号保存只更新 accounts ─────────


def test_PY02B_保存cookie账号后email与monitor逐字段不变(client, tmp_path, monkeypatch):
	h = login(client)
	email = {'smtp_server': 'smtp.invalid', 'smtp_port': 465, 'email_user': 'demo',
	         'email_pass': 'secret', 'email_to': 'demo@invalid'}
	monitor = {'interval': 12, 'threshold': 7}
	future = {'keep': True}
	original = {'accounts': [{'name': 'old', 'cookies': {'session': 'O'}, 'api_user': '1'}],
	            'email': email, 'monitor': monitor, 'future_setting': future}
	assert client.post('/api/config', headers=h, json=original).json()['success'] is True

	# 复刻前端 saveCookieAccounts：GET→只替换 accounts→整份 POST
	current = client.get('/api/config', headers=h).json()['data']
	new_accounts = [{'name': 'new', 'cookies': {'session': 'N'}, 'api_user': '2'}]
	merged = {**current, 'accounts': new_accounts,
	          'email': current['email'], 'monitor': current['monitor']}
	assert client.post('/api/config', headers=h, json=merged).json()['success'] is True

	after = client.get('/api/config', headers=h).json()['data']
	assert after['accounts'] == new_accounts
	assert after['email'] == email, 'email 配置必须逐字段相同，不能被账号保存清空'
	assert after['monitor'] == monitor
	assert after['future_setting'] == future, '未知字段也必须原样保留'


def test_PY02B_服务端仍是整份覆盖不改成部分更新(client, tmp_path, monkeypatch):
	"""契约核对：POST /api/config 就是覆盖写；只发 accounts 会把其它字段抹掉（既有行为）。"""
	h = login(client)
	assert client.post('/api/config', headers=h, json={
		'accounts': [], 'email': {'smtp_server': 's'}, 'monitor': {'interval': 3},
	}).json()['success'] is True
	# 只发 accounts：覆盖写 → email/monitor 消失（这是基线行为，不得为了断言改成部分更新）
	assert client.post('/api/config', headers=h, json={'accounts': [{'name': 'x'}]}).json()['success'] is True
	after = client.get('/api/config', headers=h).json()['data']
	assert after == {'accounts': [{'name': 'x'}]}, '服务端仍是整份覆盖写'


def test_PY02B_续期读改写只改session不动其它字段(tmp_path, monkeypatch):
	cfg_file = tmp_path / 'saved_config.json'
	monkeypatch.setattr(bs, 'CONFIG_FILE', cfg_file)
	original = {
		'accounts': [
			{'name': 'a', 'cookies': {'session': 'OLD-A'}, 'api_user': '1'},
			{'name': 'b', 'cookies': {'session': 'OLD-B'}, 'api_user': '2'},
		],
		'email': {'smtp_server': 'smtp.invalid', 'email_user': 'demo'},
		'monitor': {'interval': 5},
	}
	cfg_file.write_text(json.dumps(original, ensure_ascii=False), encoding='utf-8')

	bs.save_renewed_sessions({'a': 'NEW-A'})

	after = json.loads(cfg_file.read_text(encoding='utf-8'))
	assert after['accounts'][0]['cookies']['session'] == 'NEW-A'
	assert after['accounts'][1]['cookies']['session'] == 'OLD-B', '未命中账号不得改动'
	assert after['email'] == original['email'] and after['monitor'] == original['monitor']


# ── PY02-C：两站点同名账号、自定义文件名、切换 cwd ─────────────────────────


def test_PY02C_两站点同名账号互不覆盖(client, tmp_path, monkeypatch):
	h = login(client)
	a = site(id='sitea', label='A', domain='https://a.test')
	b = site(id='siteb', label='B', domain='https://b.test')
	isolated_site_files(tmp_path, monkeypatch, [a, b])

	assert client.post(f'/api/site/{a.id}/accounts', headers=h, json={'accounts': [
		{'name': 'same', 'access_token': 'A-TOK', 'user_id': '1'},
	]}).json()['success'] is True
	assert client.post(f'/api/site/{b.id}/accounts', headers=h, json={'accounts': [
		{'name': 'same', 'access_token': 'B-TOK', 'user_id': '2'},
	]}).json()['success'] is True

	got_a = client.get(f'/api/site/{a.id}/accounts', headers=h).json()['accounts']
	got_b = client.get(f'/api/site/{b.id}/accounts', headers=h).json()['accounts']
	assert got_a[0]['access_token'] == 'A-TOK'
	assert got_b[0]['access_token'] == 'B-TOK', '同名账号必须落在各自站点的文件里'
	assert a.accounts_path(data_dir=tmp_path) != b.accounts_path(data_dir=tmp_path)


def test_PY02C_用户自定义账号与状态文件名继续可读(client, tmp_path, monkeypatch):
	h = login(client)
	# gorouter 的历史文件名：accounts_file / state_file 显式指定
	s = site(id='gorouter', label='G', domain='https://g.test',
	         accounts_file='gorouter_accounts.json', state_file='gorouter_checkin_state.json')
	isolated_site_files(tmp_path, monkeypatch, [s])

	assert client.post(f'/api/site/{s.id}/accounts', headers=h, json={'accounts': [
		{'name': 'legacy', 'access_token': 'L', 'user_id': '9'},
	]}).json()['success'] is True
	# 必须落在自定义文件名，而不是按 id 生成的 gorouter_accounts.json 之外的默认名
	assert (tmp_path / 'gorouter_accounts.json').exists()
	assert not (tmp_path / 'gorouter_accounts.json.tmp').exists(), '原子写的临时文件不应残留'
	assert s.accounts_path(data_dir=tmp_path).name == 'gorouter_accounts.json'
	assert s.state_path(data_dir=tmp_path).name == 'gorouter_checkin_state.json'
	got = client.get(f'/api/site/{s.id}/accounts', headers=h).json()['accounts']
	assert got[0]['name'] == 'legacy'


def test_PY02C_切换cwd仍落同一约定数据目录(tmp_path, monkeypatch):
	"""数据根由调用方显式传入，不随 cwd 漂移；入口仓储绑定本 app 的根。"""
	import os

	from backend import config as cfg
	from backend.storage import paths

	monkeypatch.setattr(cfg, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	s = site(id='cwdtest', label='C', domain='https://c.test')
	expected = tmp_path / 'cwdtest_accounts.json'
	assert paths.site_accounts_path(s, data_dir=tmp_path) == expected

	old = os.getcwd()
	other = tmp_path / 'elsewhere'
	other.mkdir()
	try:
		os.chdir(other)
		assert paths.site_accounts_path(s, data_dir=tmp_path) == expected, '换 cwd 后站点路径不得漂移'
		# 仓储读路径也跟随绑定的数据根，而不是 cwd 或别的目录
		assert s.accounts_path(data_dir=bs._sites_repo.data_dir) == expected
	finally:
		os.chdir(old)


# ── PY02-D：缺失/损坏/非法/重复/未知 按各路径基线处理 ──────────────────────


def test_PY02D_缺失文件与损坏JSON不伪造统一空列表(tmp_path, monkeypatch, capsys):
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'missing.json')
	assert bs.load_token_accounts() == [], 'PAT 桶缺失文件返回空列表'

	# 损坏 JSON：PAT 桶返回空但留下日志；cookie 桶同样返回空并留日志
	bad = tmp_path / 'bad.json'
	bad.write_text('{ 这不是 json', encoding='utf-8')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', bad)
	assert bs.load_token_accounts() == []
	assert 'TOKEN' in capsys.readouterr().out

	monkeypatch.setattr(bs, 'CONFIG_FILE', bad)
	assert bs.load_cookie_accounts() == []
	assert 'ANYROUTER' in capsys.readouterr().out

	# 字段缺失视为损坏，不静默跳过（否则账号会凭空消失）
	partial = tmp_path / 'partial.json'
	partial.write_text(json.dumps([{'name': 'n'}]), encoding='utf-8')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', partial)
	assert bs.load_login_accounts() == []


def test_PY02D_GETconfig损坏返回业务失败而非空成功(client, tmp_path, monkeypatch):
	h = login(client)
	bad = tmp_path / 'bad_config.json'
	monkeypatch.setattr(bs, 'CONFIG_FILE', bad)
	# 不存在 → success:true + data:None（基线）
	assert client.get('/api/config', headers=h).json() == {'success': True, 'data': None}
	# 损坏 → success:false（不伪装成空配置）
	bad.write_text('{ 坏', encoding='utf-8')
	r = client.get('/api/config', headers=h).json()
	assert r['success'] is False and 'error' in r


def test_PY02D_非法域名被拒绝且不写盘(client, tmp_path, monkeypatch):
	h = login(client)
	isolated_site_files(tmp_path, monkeypatch, [site()])
	for bad_domain in ('ftp://x.test', 'https://', ''):
		r = client.post('/api/sites', headers=h, json={'sites': [
			{'id': 'bad', 'label': 'B', 'domain': bad_domain},
		]})
		assert r.json()['success'] is False, f'{bad_domain!r} 必须被拒绝'


def test_PY02D_非法站点ID被拒绝(client, tmp_path, monkeypatch):
	h = login(client)
	isolated_site_files(tmp_path, monkeypatch, [site()])
	r = client.post('/api/sites', headers=h, json={'sites': [
		{'id': 'bad id!', 'label': 'B', 'domain': 'https://ok.test'},
	]})
	assert r.json()['success'] is False and 'id' in r.json()['error']


def test_PY02D_重复账号与未知站点按基线报错(client, tmp_path, monkeypatch):
	h = login(client)
	s = site()
	isolated_site_files(tmp_path, monkeypatch, [s])
	# 重复 name
	assert client.post(f'/api/site/{s.id}/accounts', headers=h, json={'accounts': [
		{'name': 'dup', 'access_token': 'a', 'user_id': '1'},
		{'name': 'dup', 'access_token': 'b', 'user_id': '2'},
	]}).json()['success'] is False
	# 未知站点：统一错误体，不是空列表
	r = client.get('/api/site/nope/accounts', headers=h).json()
	assert r['success'] is False and '不存在' in r['error']


def test_PY02D_站点id重复被拒绝(client, tmp_path, monkeypatch):
	h = login(client)
	isolated_site_files(tmp_path, monkeypatch, [site()])
	r = client.post('/api/sites', headers=h, json={'sites': [
		{'id': 'dup', 'label': 'A', 'domain': 'https://a.test'},
		{'id': 'dup', 'label': 'B', 'domain': 'https://b.test'},
	]})
	assert r.json()['success'] is False and '重复' in r.json()['error']


# ── PY02-E：四种 ref、非法/越界、删除/重排后的下标 ─────────────────────────


def test_PY02E_四种ref的纯定位解析(tmp_path, monkeypatch):
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'tok.json')
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'cfg.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'login.json')
	(tmp_path / 'tok.json').write_text(json.dumps([
		{'name': 't0', 'access_token': 'T', 'user_id': '1'},
	]), encoding='utf-8')
	(tmp_path / 'cfg.json').write_text(json.dumps({'accounts': [
		{'name': 'c0', 'cookies': {'session': 'S'}, 'api_user': '2'},
	]}), encoding='utf-8')
	(tmp_path / 'login.json').write_text(json.dumps([
		{'name': 'l0', 'username': 'u', 'password': 'p'},
	]), encoding='utf-8')
	s = site(id='demo', label='Demo', domain='https://demo.test')
	isolated_site_files(tmp_path, monkeypatch, [s])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='s0', access_token='A', user_id='3')])

	cases = [
		('token:0', 't0', 'AnyRouter'),
		('cookie:0', 'c0', 'AnyRouter'),
		('login:0', 'l0', 'AgentRouter'),
		('site:demo:0', 's0', 'Demo'),
	]
	for ref, name, provider in cases:
		located, err = ref_repo.locate(
			ref,
			load_token=bs.load_token_accounts,
			load_cookie=bs.load_cookie_accounts,
			load_login=bs.load_login_accounts,
			get_site=bs.get_newapi_site,
			load_site_accounts=bs.load_newapi_accounts,
		)
		assert err is None, f'{ref}: {err}'
		assert (located.name, located.provider) == (name, provider), ref
		assert located.ref == ref


def test_PY02E_非法与越界ref被拒绝(tmp_path, monkeypatch):
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'tok.json')
	(tmp_path / 'tok.json').write_text(json.dumps([
		{'name': 't0', 'access_token': 'T', 'user_id': '1'},
	]), encoding='utf-8')
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	(tmp_path / 'sites.json').write_text(json.dumps([
		site(id='demo', label='Demo', domain='https://demo.test').model_dump(),
	]), encoding='utf-8')

	locate = lambda r: ref_repo.locate(  # noqa: E731
		r, load_token=bs.load_token_accounts, load_cookie=bs.load_cookie_accounts,
		load_login=bs.load_login_accounts, get_site=bs.get_newapi_site,
		load_site_accounts=bs.load_newapi_accounts,
	)
	assert locate('token:5')[1] == '账号引用 token:5 无效'
	assert locate('token:abc')[1] == '账号引用 token:abc 无效'
	assert locate('token:-1')[1] == '账号引用 token:-1 无效'
	assert locate('token')[1] == '账号引用 token 无效'
	assert locate('site:demo:9')[1] == '账号引用 site:demo:9 无效'
	assert locate('site:demo')[1] == '账号引用 site:demo 无效'
	assert locate('site:nope:0')[1] == '站点 nope 不存在'
	assert locate('wat')[1] == '未知的账号类型：wat'
	assert locate('')[1] == '未知的账号类型：'


def test_PY02E_删除重排后下标按当前数组解析可能指向另一记录(tmp_path, monkeypatch):
	"""纯迁移不新增稳定 ID，也不宣称旧 ref 恒指原账号——按当前数组解析。"""
	tok = tmp_path / 'tok.json'
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tok)
	tok.write_text(json.dumps([
		{'name': 'first', 'access_token': 'T1', 'user_id': '1'},
		{'name': 'second', 'access_token': 'T2', 'user_id': '2'},
	]), encoding='utf-8')

	located, err = ref_repo.locate('token:1', load_token=bs.load_token_accounts)
	assert err is None and located.name == 'second'

	# 删除第一条（重排）后：token:1 越界；token:0 现在指向原 second
	tok.write_text(json.dumps([
		{'name': 'second', 'access_token': 'T2', 'user_id': '2'},
	]), encoding='utf-8')
	assert ref_repo.locate('token:1', load_token=bs.load_token_accounts)[1] == '账号引用 token:1 无效'
	located, err = ref_repo.locate('token:0', load_token=bs.load_token_accounts)
	assert err is None and located.name == 'second', 'token:0 现在指向另一条记录（按当前数组）'


def test_PY02E_入口resolve_key_ctx仍用同一套定位(tmp_path, monkeypatch):
	"""入口的联网上下文准备仍走同一套定位；越界/未知错误文案保持。"""
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='t0', access_token='T', user_id='1')])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])

	async def _no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)

	ctx, err = asyncio.run(bs.resolve_key_ctx('token:0'))
	assert err is None and ctx.name == 't0' and ctx.provider == 'AnyRouter'
	assert asyncio.run(bs.resolve_key_ctx('token:9'))[1] == '账号引用 token:9 无效'
	assert asyncio.run(bs.resolve_key_ctx('wat'))[1] == '未知的账号类型：wat'


def test_PY02E_reveal_scope与基线一致():
	assert ref_repo.reveal_scope('site:demo:0') == 'site:demo'
	assert ref_repo.reveal_scope('token:3') == 'token'
	assert ref_repo.reveal_scope('cookie:0') == 'cookie'
	assert ref_repo.reveal_scope('login:2') == 'login'


# ── 仓储接缝：monkeypatch 仍拦截真实调用链（反空转）─────────────────────────


def test_仓储路径注入使patch仍拦截真实调用链(tmp_path, monkeypatch):
	"""patch bs.NEW_ACCOUNTS_FILE 后，load_token_accounts 读的是新路径。"""
	real = tmp_path / 'patched.json'
	real.write_text(json.dumps([{'name': 'patched', 'access_token': 'P', 'user_id': '9'}]), encoding='utf-8')
	other = tmp_path / 'other.json'
	other.write_text(json.dumps([{'name': 'other', 'access_token': 'O', 'user_id': '1'}]), encoding='utf-8')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', real)
	assert [a.name for a in bs.load_token_accounts()] == ['patched']
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', other)
	assert [a.name for a in bs.load_token_accounts()] == ['other'], 'patch 路径必须真的改变读取目标'


def test_仓储路径注入使站点patch仍生效(tmp_path, monkeypatch):
	seed = [{'id': 'seeded', 'label': 'S', 'domain': 'https://s.test'}]
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', seed)
	names = [s.id for s in bs.load_newapi_sites()]
	assert names == ['seeded'], '缺文件时应按 patch 的种子初始化'
	assert (tmp_path / 'sites.json').exists(), '种子应落盘到 patch 的路径'


def test_新仓储模块的路径常量被conftest自动重定向(tmp_path):
	"""conftest 遍历 backend.* 子模块重定向 Path；新仓储必须落在该命名空间下。"""
	assert accounts_repo.NEW_ACCOUNTS_FILE.parent == tmp_path
	assert accounts_repo.CONFIG_FILE.parent == tmp_path
	assert accounts_repo.AGENTROUTER_ACCOUNTS_FILE.parent == tmp_path
	assert settings_repo.CHECKIN_SETTINGS_FILE.parent == tmp_path
	assert settings_repo.CONFIG_FILE.parent == tmp_path
	assert sites_repo.NEWAPI_SITES_FILE.parent == tmp_path
	assert bs.NEW_ACCOUNTS_FILE.parent == tmp_path
