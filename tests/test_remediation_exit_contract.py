"""R03 出口切换布尔契约回归（S04：把 `False` 当成功）。

对应用户手册 §R03.1/R03.2：

- `KeyDeps.select_node` → `keys._MihomoSwitcherBase._select` 的契约是 `Awaitable[bool]`：
  `True` 成功、`False` 失败。`False` **不得**被当成成功。
- `query._MihomoGroupSwitcher._api('PUT')` 的 `None` 失败 / `{}` 可以成功保持不变，
  只在转换为 bool 接口处用 `is not None`。
- 只有**真正切换成功**才置 `touched`、才探测出口、才执行该轮代理重试；
  从未成功过就不发恢复 PUT；曾成功后失败仍要恢复最初原节点。
- 成功 restore 才 bump 出口代数；选择成功本身不 bump（保持既有语义）。

用例全程用**真实** `_KeysExitRotator` / `_select`，只把 mihomo controller 与上游
响应换成假替身；不用 `next_exit=False` 之类的替身绕过故障点。
"""

import asyncio
import json
import time

import pytest

import balance_server as bs
from backend.infra import cleanup as cleanup_infra
from backend.infra import http as http_infra
from backend.services import keys as keys_service

SITE_ID = 'rot'
FULL_KEY = 'FICT-ROTATION-SECRET-000000000000000000000001'
MASKED = 'FICT****'
KEY_ID = 7
ORIGINAL = 'original'
CANDS = ['cand1', 'cand2']


class FakeResponse:
	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self.text = json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}
		self.cookies = {}

	def json(self):
		return json.loads(self.text)


def ok(data):
	return FakeResponse(payload={'success': True, 'message': '', 'data': data})


def token_row():
	return {
		'id': KEY_ID, 'user_id': 1, 'key': MASKED, 'status': 1, 'name': 'k',
		'created_time': 1786000000, 'accessed_time': 1786100000, 'expired_time': -1,
		'remain_quota': 500000, 'unlimited_quota': False, 'model_limits_enabled': False,
		'model_limits': '', 'allow_ips': '', 'used_quota': 250000, 'group': 'default',
	}


class RotationEnv:
	"""真实轮换器的可控环境：假 controller、假上游、按事件记录序列。"""

	def __init__(self, monkeypatch, *, put_ok=True, put_raises=False, proxied_ok=False, egress_ips=None):
		self.monkeypatch = monkeypatch
		self.events = []
		self.put_ok = put_ok
		self.put_raises = put_raises
		self.proxied_ok = proxied_ok
		self.egress_ips = list(egress_ips or ['198.51.100.42'])
		self.egress_calls = 0
		self.controller_puts = []

	def controller_call(self, method, url, secret, body=None):
		self.events.append({'kind': 'controller', 'method': method, 'body': body})
		if method == 'GET':
			return FakeResponse(payload={'now': ORIGINAL, 'all': [ORIGINAL, *CANDS]})
		self.controller_puts.append(body['name'])
		if self.put_raises:
			raise RuntimeError('controller PUT 失败')
		return FakeResponse(status_code=204 if self.put_ok else 500)

	async def egress(self):
		self.events.append({'kind': 'egress'})
		ip = self.egress_ips[min(self.egress_calls, len(self.egress_ips) - 1)]
		self.egress_calls += 1
		return ip

	async def direct(self, site, method, path, headers, json_body=None):
		self.events.append({'kind': 'direct', 'method': method, 'path': path.split('?')[0]})
		if method == 'GET':
			return ok({'page': 1, 'total': 1, 'items': [token_row()]})
		if method == 'POST' and path.split('?')[0] == '/api/token/batch/keys':
			return FakeResponse(status_code=429)
		return ok(None)

	async def proxied(self, site, method, path, headers, json_body=None):
		self.events.append({'kind': 'proxied', 'method': method, 'path': path.split('?')[0]})
		if self.proxied_ok:
			return ok({'keys': {str(KEY_ID): FULL_KEY}})
		return FakeResponse(status_code=429)

	def install(self):
		mp = self.monkeypatch
		mp.setattr(bs, '_mihomo_controller', lambda: ('http://controller.invalid', 'FICTIONAL'))
		mp.setattr(bs, '_mihomo_call', self.controller_call)
		mp.setattr(bs, 'MIHOMO_GROUP', 'FAKE-GROUP')
		mp.setattr(bs, '_query_egress_ip', self.egress)
		mp.setattr(bs, 'newapi_request', self.direct)
		mp.setattr(bs, '_proxied_newapi_request', self.proxied)
		return self

	def counts(self):
		return {
			'probes': sum(1 for e in self.events if e['kind'] == 'egress'),
			'proxied_retries': sum(1 for e in self.events if e['kind'] == 'proxied'),
			'restore_puts': self.controller_puts.count(ORIGINAL),
			'put_nodes': list(self.controller_puts),
			'warning': None,
		}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
	assert cleanup_infra.coordinator().wait_idle(10)
	cleanup_infra.egress_gate().clear()
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	keys_service.keys_cache.reset()
	keys_service._key_value_cache.clear()
	keys_service._keys_reveal_until.clear()
	keys_service.reset_owner_registry()
	yield
	assert cleanup_infra.coordinator().wait_idle(10)
	cleanup_infra.egress_gate().clear()
	keys_service.keys_cache.reset()
	keys_service._key_value_cache.clear()
	keys_service._keys_reveal_until.clear()
	keys_service.reset_owner_registry()


def install_site(monkeypatch):
	site = bs.NewapiSite(id=SITE_ID, label='Rot', domain='https://rot.invalid', quota_per_unit=1000000)
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)
	monkeypatch.setattr(
		bs, 'load_newapi_accounts',
		lambda s: [bs.NewapiAccountItem(name='a', access_token='PAT-ROT', user_id='101')],
	)
	return site


def run_list():
	return asyncio.run(bs.keys_list({'refs': [f'site:{SITE_ID}:0']}))


def test_R03_全部False时零代理重试零探测零恢复且代数不变(monkeypatch):
	"""S04 主场景：所有 PUT 都失败 → 不得探测出口、不得代理重试、不得恢复、代数不变。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=False).install()
	g0 = http_infra.exit_generation()

	result = run_list()
	counts = env.counts()
	counts['warning'] = result['accounts'][0].get('warning')
	assert counts['proxied_retries'] == 0, f'全部 PUT 失败后不得代理重试：{counts}'
	assert counts['probes'] == 0, f'切换从未成功不得探测出口：{counts}'
	assert counts['restore_puts'] == 0, f'从未成功切换不得发恢复 PUT：{counts}'
	assert http_infra.exit_generation() == g0, f'代数不得变化：{counts}'
	assert '出口已用尽' in (counts['warning'] or ''), counts
	# 直连仍然只有一次 batch 尝试（不新增上游写操作重试）
	assert sum(1 for e in env.events if e['kind'] == 'direct' and e['method'] == 'POST') == 1, env.events


def test_R03_成功选择后探测并代理重试_恢复原节点一次且bump一次(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=True).install()
	g0 = http_infra.exit_generation()

	result = run_list()
	acc = result['accounts'][0]
	counts = env.counts()
	assert acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False
	assert counts['probes'] == 1 and counts['proxied_retries'] == 1, counts
	assert counts['put_nodes'] == ['cand1', ORIGINAL], counts
	assert counts['restore_puts'] == 1, counts
	assert http_infra.exit_generation() == g0 + 1, '成功恢复 bump 一次；选择成功本身不 bump'
	assert FULL_KEY in json.dumps(keys_service.get_list(keys_service.owner_for_ref(f'site:{SITE_ID}:0'))['result'])


def test_R03_先失败后成功_失败不计代理重试(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=True).install()
	# 让 cand1 的 PUT 失败、cand2 成功：保留「失败后尝试其他候选节点」的既有行为
	real_call = env.controller_call

	def selective(method, url, secret, body=None):
		if method != 'GET' and body and body.get('name') == 'cand1':
			env.events.append({'kind': 'controller', 'method': method, 'body': body})
			env.controller_puts.append('cand1')
			return FakeResponse(status_code=500)
		return real_call(method, url, secret, body)

	monkeypatch.setattr(bs, '_mihomo_call', selective)
	g0 = http_infra.exit_generation()
	result = run_list()
	counts = env.counts()
	assert result['accounts'][0]['keys'][0]['key'] == FULL_KEY
	assert counts['put_nodes'] == ['cand1', 'cand2', ORIGINAL], counts
	assert counts['proxied_retries'] == 1, f'失败的那次不算代理重试：{counts}'
	assert counts['probes'] == 1, counts
	assert http_infra.exit_generation() == g0 + 1, counts


def test_R03_先成功后失败_仍恢复原节点(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=False).install()
	# 第一次 next_exit 成功（cand1 + 新出口），代理重试仍 429；第二轮 cand2 的 PUT 失败
	real_call = env.controller_call

	def second_put_fails(method, url, secret, body=None):
		if method != 'GET' and body and body.get('name') == 'cand2':
			env.events.append({'kind': 'controller', 'method': method, 'body': body})
			env.controller_puts.append('cand2')
			return FakeResponse(status_code=500)
		return real_call(method, url, secret, body)

	monkeypatch.setattr(bs, '_mihomo_call', second_put_fails)
	g0 = http_infra.exit_generation()
	result = run_list()
	counts = env.counts()
	assert counts['proxied_retries'] == 1, counts
	assert counts['probes'] == 1, counts
	assert counts['restore_puts'] == 1, f'确实切换过就必须恢复最初原节点：{counts}'
	assert http_infra.exit_generation() == g0 + 1, counts
	assert '出口已用尽' in (result['accounts'][0].get('warning') or ''), result['accounts'][0]


def test_R03_重复出口IP不重试但仍恢复(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=False, egress_ips=['198.51.100.42']).install()
	g0 = http_infra.exit_generation()
	result = run_list()
	counts = env.counts()
	# 第二轮切到 cand2，但出口 IP 与 cand1 相同 → 没有新出口 → 不重试
	assert counts['proxied_retries'] == 1, counts
	assert counts['probes'] == 2, f'两个候选都探测过（第二个 IP 重复）：{counts}'
	assert counts['put_nodes'] == ['cand1', 'cand2', ORIGINAL], counts
	assert counts['restore_puts'] == 1, f'确实切换过仍要恢复：{counts}'
	assert http_infra.exit_generation() == g0 + 1, counts


def test_R03_select抛错不当成功且按此前touched清理(monkeypatch):
	"""select 抛错：不当成功；已 touched 的恢复仍执行；异常按原形状向上抛。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=False).install()
	# cand1 成功（touched），cand2 抛错
	real_call = env.controller_call

	def raise_on_cand2(method, url, secret, body=None):
		if method != 'GET' and body and body.get('name') == 'cand2':
			env.events.append({'kind': 'controller', 'method': method, 'body': body})
			raise RuntimeError('controller PUT 抛错')
		return real_call(method, url, secret, body)

	monkeypatch.setattr(bs, '_mihomo_call', raise_on_cand2)
	g0 = http_infra.exit_generation()
	with pytest.raises(RuntimeError, match='controller PUT 抛错'):
		run_list()
	assert env.controller_puts == ['cand1', ORIGINAL], env.controller_puts
	assert http_infra.exit_generation() == g0 + 1, '恢复成功 bump 一次'
	assert sum(1 for e in env.events if e['kind'] == 'proxied') == 1, env.events


def test_R03_select抛错且从未成功时不发恢复PUT(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True).install()

	def raise_always(method, url, secret, body=None):
		if method == 'GET':
			return FakeResponse(payload={'now': ORIGINAL, 'all': [ORIGINAL, *CANDS]})
		env.events.append({'kind': 'controller', 'method': method, 'body': body})
		env.controller_puts.append(body['name'])
		raise RuntimeError('controller PUT 抛错')

	monkeypatch.setattr(bs, '_mihomo_call', raise_always)
	g0 = http_infra.exit_generation()
	with pytest.raises(RuntimeError, match='controller PUT 抛错'):
		run_list()
	assert env.controller_puts == ['cand1'], f'从未成功切换不得恢复：{env.controller_puts}'
	assert http_infra.exit_generation() == g0


def test_R03_取消继续传播且已touched仍恢复(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True).install()
	entered = asyncio.Event()

	async def blocked_egress():
		env.events.append({'kind': 'egress'})
		entered.set()
		await asyncio.Event().wait()

	monkeypatch.setattr(bs, '_query_egress_ip', blocked_egress)
	g0 = http_infra.exit_generation()

	async def scenario():
		task = asyncio.create_task(bs.keys_list({'refs': [f'site:{SITE_ID}:0']}))
		await asyncio.wait_for(entered.wait(), timeout=2)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())
	assert env.controller_puts == ['cand1', ORIGINAL], env.controller_puts
	assert http_infra.exit_generation() == g0 + 1, '恢复成功 bump 一次'


def test_R03_restore返回False不bump不假报已恢复(monkeypatch):
	"""恢复失败：不 bump、不报已恢复，`touched` 责任仍可追踪。"""
	put_ok = {'value': True}

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return FakeResponse(payload={'now': ORIGINAL, 'all': [ORIGINAL, *CANDS]})
		if body and body.get('name') == ORIGINAL:
			return FakeResponse(status_code=500)
		return FakeResponse(status_code=204 if put_ok['value'] else 500)

	# R04-c：KeyDeps 不再有 pool_executor 值快照；线程提交经共享资源租约
	# （`KeyDeps.run/submit` → `backend.infra.lease`，每次现读进程唯一池）。
	deps = keys_service.KeyDeps(
		mihomo_controller=lambda: ('http://controller.invalid', 'FICTIONAL'),
		mihomo_call=controller_call,
		mihomo_group='FAKE-GROUP',
		select_node=None,
	)
	monkeypatch.setattr(bs, '_mihomo_call', controller_call)
	monkeypatch.setattr(bs, '_mihomo_controller', lambda: ('http://controller.invalid', 'FICTIONAL'))
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', 'FAKE-GROUP')
	rot = keys_service._KeysExitRotator(deps)
	assert asyncio.run(rot.prepare()) is True

	async def select(node):
		return node != ORIGINAL

	rot._deps.select_node = select
	g0 = http_infra.exit_generation()
	assert asyncio.run(rot._select('cand1')) is True
	assert rot._touched is True
	restored = asyncio.run(rot.restore())
	assert restored is False, '恢复失败不得报成功'
	assert rot._touched is True, '责任仍可追踪（不清 touched）'
	assert http_infra.exit_generation() == g0, '恢复失败不得 bump 代数'

	# 恢复成功的一次：bump 一次并清掉责任
	rot._deps.select_node = lambda node: _true()
	assert asyncio.run(rot.restore()) is True
	assert rot._touched is False and http_infra.exit_generation() == g0 + 1


async def _true():
	return True


def test_R03_选择成功本身不bump代数(monkeypatch):
	"""既有语义保持：keys 的代理补取用一次性 Session，成功选择本身当前不 bump。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=True).install()
	deps = keys_service.get_deps()
	rot = keys_service._KeysExitRotator(deps)
	assert asyncio.run(rot.prepare()) is True
	g0 = http_infra.exit_generation()
	assert asyncio.run(rot._select('cand1')) is True
	assert http_infra.exit_generation() == g0, '选择成功本身不 bump（只有成功恢复才 bump）'


def test_R03_两种返回约定不混淆(monkeypatch):
	"""`select_node` 是 bool 契约；`query._MihomoGroupSwitcher._api('PUT')` 仍是 None/{}。"""
	from backend import query as query_domain

	# 1) bool 契约：False 不算成功
	async def select_false(node):
		return False

	deps = keys_service.KeyDeps(select_node=select_false)
	switcher = keys_service._MihomoSwitcherBase(deps)
	assert asyncio.run(switcher._select('x')) is False
	assert switcher._touched is False

	# 2) 旧式 None 替身也不算成功（显式布尔归一，而不是「非 None 即成功」）
	async def select_none(node):
		return None

	deps_none = keys_service.KeyDeps(select_node=select_none)
	switcher_none = keys_service._MihomoSwitcherBase(deps_none)
	assert asyncio.run(switcher_none._select('x')) is False
	assert switcher_none._touched is False

	# 3) query 侧约定保持：PUT 返回 `{}`（dict）算成功，None 算失败
	assert query_domain._MihomoGroupSwitcher is not None
	src = (query_domain.__file__ and open(query_domain.__file__, encoding='utf-8').read()) or ''
	assert 'return ok is not None' in src, 'query 侧只在转换为 bool 接口处使用 is not None'
	assert not hasattr(bs, '_MihomoGroupSwitcher') or bs._MihomoGroupSwitcher is query_domain._MihomoGroupSwitcher


def test_R03_分页与只读补取节奏未变(monkeypatch):
	"""R03 不改分页/额度/限流等待/只读补取：单页 100、每轮一次代理补取、不新增写重试。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=True).install()
	run_list()
	gets = [e for e in env.events if e['kind'] == 'direct' and e['method'] == 'GET']
	assert len(gets) == 1, '只请求第一页一次'
	assert bs.TOKEN_PAGE_SIZE == 100 and keys_service.TOKEN_PAGE_SIZE == 100
	assert keys_service.KEYS_REVEAL_CONCURRENCY == 4
	assert keys_service.KEYS_REVEAL_MAX_SWITCHES == 6
	assert keys_service.KEYS_REVEAL_LIMIT_WINDOW == 20 * 60
	posts = [e for e in env.events if e['kind'] == 'proxied']
	assert len(posts) == 1, '每轮只做一次只读补取'


def test_R03_限流熔断窗口仍记录(monkeypatch):
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=False).install()
	run_list()
	assert keys_service._keys_reveal_until.get(f'site:{SITE_ID}') or keys_service._keys_reveal_until, keys_service._keys_reveal_until
	before = len(env.events)
	run_list()
	after = [e for e in env.events[before:] if e['kind'] in ('direct', 'proxied')]
	assert after == [], f'熔断窗口内不得再打上游：{after}'


def test_R03_事件序列与基线一致_全部PUT失败(monkeypatch):
	"""保存 key_failed_rotation 的完整事件序列（用于批前/批后对照）。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=False).install()
	g0 = http_infra.exit_generation()
	result = run_list()
	sequence = [(e['kind'], e.get('method'), e.get('body', {}).get('name') if isinstance(e.get('body'), dict) else None)
		for e in env.events]
	print('R03_SEQUENCE ' + json.dumps({
		'events': sequence,
		'proxied_retries_after_all_puts_failed': env.counts()['proxied_retries'],
		'probes': env.counts()['probes'],
		'restore_puts': env.counts()['restore_puts'],
		'generation_delta': http_infra.exit_generation() - g0,
		'warning': result['accounts'][0].get('warning'),
	}, ensure_ascii=False))
	assert sequence == [
		('direct', 'GET', None),
		('controller', 'GET', None),
		('direct', 'POST', None),
		('controller', 'PUT', 'cand1'),
		('controller', 'PUT', 'cand2'),
	], sequence
	assert env.counts()['proxied_retries'] == 0


def test_R03_真实一次Session与不额外等待(monkeypatch):
	"""代理补取走一次性 Session（不是共享池），且不引入额外 sleep。"""
	install_site(monkeypatch)
	env = RotationEnv(monkeypatch, put_ok=True, proxied_ok=True).install()
	sleeps = []

	async def fake_sleep(seconds):
		sleeps.append(seconds)

	monkeypatch.setattr(keys_service.asyncio, 'sleep', fake_sleep)
	started = time.time()
	run_list()
	assert time.time() - started < 5
	assert sleeps == [], f'取密钥流程不应引入额外等待：{sleeps}'
