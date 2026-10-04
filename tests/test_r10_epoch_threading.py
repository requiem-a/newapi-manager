"""R10 密钥代次贯穿（F01）：迟到的补取不得复活已删 key。

对应用户手册后续修复计划 §4（R10）的必验矩阵：

- (a) 原 F01 时序：旧列表 GET 返回 key7 明文 + key8 脱敏，暂停在 `rotator.prepare`；
      另一请求 DELETE key7 成功（推进代次、清空缓存）且 refresh 失败；放行旧流程后，
      已删 key7 不得出现在内存缓存、磁盘缓存或下一次列表响应里，且删除后的上游请求
      严格只有仍存在的 key8；
- (b) 删除分别在 prepare、等 reveal 锁、首轮补取、代理重试之前完成：旧结果必须被拒绝；
- (c) create/delete 与旧读取交错：新代结果不被旧流程覆盖；
- (d) 失败的写操作不推进代次、不失效缓存；成功写后的 refresh 是新读取（新代次）；
- (e) 配置换身份（revision 变化）拒绝旧流程；
- (f) 共用同一上游 key ID 的另一个 owner 不受影响；
- (g) 新代先完成并写入缓存，旧代随后返回时不得覆盖新缓存；
- (h) 失效落盘失败 + 刷新失败后，新实例读同一磁盘缓存不得把已删明文带回来，
      且 `INVALIDATION_PERSIST_FAILED_MESSAGE` 诊断保留；
- (i) 补取仍脱敏：拿不到全量时绝不把脱敏串当明文导出或写进明文缓存。

全部离线：虚构账号/密钥与假传输，屏障用 `asyncio.Event` 强制交错；不依赖 sleep 定正确性。
"""

import asyncio
import json

import pytest

from backend.infra import cleanup
from backend.services import keys as keys_service

SITE_ID = 'demo'
REF_A = 'site:demo:0'
REF_B = 'site:demo:1'
KEY7 = 7
KEY8 = 8
KEY9 = 9
# 虚构 sk-key 明文（形状像上游返回值，完全编造，不对应任何真实密钥）。
SECRET7 = 'FICT-R10-KEY7-000000000000000000000000000001'
SECRET8 = 'FICT-R10-KEY8-000000000000000000000000000002'
SECRET9 = 'FICT-R10-KEY9-000000000000000000000000000003'
MASKED = 'FICT****'
WAIT = 5.0


class FakeResponse:
	def __init__(self, status_code=200, payload=None, body=None):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}
		self.cookies = {}

	def json(self):
		return json.loads(self.text)


def ok(data):
	return FakeResponse(payload={'success': True, 'message': '', 'data': data})


def token_row(key_id, key=MASKED, name='k'):
	"""一条上游 `/api/token/` 记录（虚构）。"""
	return {
		'id': key_id, 'user_id': 1, 'key': key, 'status': 1, 'name': name,
		'created_time': 1786000000, 'accessed_time': 1786100000, 'expired_time': -1,
		'remain_quota': 500000, 'unlimited_quota': False, 'model_limits_enabled': False,
		'model_limits': '', 'allow_ips': '', 'used_quota': 250000, 'group': 'default',
	}


class FakeUpstream:
	"""虚构上游：按「已删/已建」状态返回列表，记录完整请求序列。

	`rows(deleted, created)` 决定当前列表内容；`secrets` 是 id -> 明文。
	屏障（都是可选的 `asyncio.Event`，由用例在需要的时机装上/拆下）：

	- `list_gate`：GET 列表**算完 rows 后**阻塞 —— 让旧读取的 rows 先定型，再发生删除；
	- `batch_gate`：batch 请求**进入后**阻塞 —— 让补取在途时发生删除；
	- `refresh_failures`：写操作之后的 GET 前 N 次返回 500（review 时序的 refresh 失败），
	  之后恢复正常，删除后的**新**读取必须能真的重列。

	批量的「已删」过滤按**请求进入时**的删除集合判定（上游在收到请求时就已经处理），
	因此删除前发出的在途批量仍可能带回随后被删 key 的明文 —— 这正是旧流程必须被
	代次复核拒绝、而不是靠上游过滤兜底的原因。
	"""

	def __init__(self, *, rows, secrets=None, batch_status=200, single_key_status=500):
		self.rows = rows
		self.secrets = dict(secrets or {})
		self.deleted = set()
		self.created = []
		self.calls = []
		self.batch_status = batch_status
		self.single_key_status = single_key_status
		self.refresh_failures = 0
		self.delete_status = 200
		self.create_status = 200
		self.list_gate = None
		self.list_captured = asyncio.Event()
		self.batch_gate = None
		self.batch_entered = asyncio.Event()
		self.delete_index = None

	async def request(self, method, path, json_body=None, kind='direct'):
		clean = path.split('?')[0]
		self.calls.append({'kind': kind, 'method': method, 'path': clean, 'body': json_body})
		if method == 'GET' and clean == '/api/token/':
			if (self.deleted or self.created) and self.refresh_failures > 0:
				self.refresh_failures -= 1
				return FakeResponse(status_code=500)
			items = list(self.rows(self.deleted, self.created))
			self.list_captured.set()
			# list_gate 是**一次性**的：只拦住当前这一发 GET（否则删除自己的 refresh 也会被拦）。
			gate = self.list_gate
			if gate is not None:
				self.list_gate = None
				await gate.wait()
			return ok({'page': 1, 'total': len(items), 'items': items})
		if method == 'POST' and clean == '/api/token/batch/keys':
			self.batch_entered.set()
			ids = (json_body or {}).get('ids') or []
			deleted_at_entry = set(self.deleted)
			gate = self.batch_gate
			if gate is not None:
				self.batch_gate = None
				await gate.wait()
			if kind == 'direct' and self.batch_status != 200:
				return FakeResponse(status_code=self.batch_status)
			return ok({'keys': {str(i): self.secrets[i] for i in ids if i in self.secrets and i not in deleted_at_entry}})
		if method == 'POST' and clean.startswith('/api/token/') and clean.endswith('/key'):
			return FakeResponse(status_code=self.single_key_status)
		if method == 'POST' and clean == '/api/token/':
			if self.create_status != 200:
				return FakeResponse(status_code=self.create_status)
			self.created.append(dict(json_body or {}))
			return ok(None)
		if method == 'DELETE':
			self.delete_index = len(self.calls) - 1
			if self.delete_status != 200:
				return FakeResponse(status_code=self.delete_status)
			self.deleted.add(int(clean.rsplit('/', 1)[-1]))
			return ok(None)
		raise AssertionError(f'未预设的请求: {method} {path}')

	def calls_after_delete(self, method=None, path=None):
		after = self.calls[self.delete_index + 1:]
		return [
			c for c in after
			if (method is None or c['method'] == method) and (path is None or c['path'] == path)
		]

	def reset_barriers(self):
		"""清掉上一阶段（如预热）留下的屏障事件，避免下一次 `_await_barrier` 空转通过。"""
		self.list_captured = asyncio.Event()
		self.batch_entered = asyncio.Event()


class FakeRotator:
	"""真实轮换器接口的假替身：用屏障控制 prepare / next_exit 的返回时机。"""

	def __init__(self, *, prepare_gate=None, retry_gate=None, next_exit_result=True):
		self.prepare_entered = asyncio.Event()
		self.retry_entered = asyncio.Event()
		self.prepare_gate = prepare_gate
		self.retry_gate = retry_gate
		self.next_exit_result = next_exit_result
		self.prepare_calls = 0
		self.next_exit_calls = 0
		self.restore_calls = 0

	async def prepare(self):
		self.prepare_calls += 1
		self.prepare_entered.set()
		if self.prepare_gate is not None:
			await self.prepare_gate.wait()
		return True

	async def next_exit(self):
		self.next_exit_calls += 1
		self.retry_entered.set()
		if self.retry_gate is not None:
			await self.retry_gate.wait()
		return self.next_exit_result

	async def restore(self):
		self.restore_calls += 1
		return False


class Harness:
	"""一个独立 KeysService + 虚构传输 + 按 ref 注入的解析器（不碰模块默认实例）。"""

	def __init__(self, tmp_path, upstream, rotator=None):
		self.up = upstream
		self.path = tmp_path / 'keys_cache.json'
		self.service = keys_service.KeysService(cache_path=self.path)
		self.specs = {}
		self.contexts = {}
		self.owners = {}
		self._install_deps(self.service)
		self.rotator = rotator
		self.service.exit_rotator_factory = (lambda: rotator) if rotator is not None else None
		self.install_resolver(self.service)

	def _install_deps(self, service):
		# 依赖全部是纯替身：定位失败按「账号引用无效」处理，绝不读真实数据文件。
		service.deps = keys_service.KeyDeps(
			keys_cache_path=lambda: self.path,
			load_token_accounts=lambda: [],
			load_cookie_accounts=lambda: [],
			load_login_accounts=lambda: [],
			get_newapi_site=lambda site_id: None,
			load_site_accounts=lambda site: [],
		)

	def use_rotator(self, rotator):
		"""在需要时才启用轮换器替身（预热阶段不受它的屏障影响）。"""
		self.rotator = rotator
		self.service.exit_rotator_factory = lambda: rotator
		return rotator

	def context(self, ref, *, principal='101', credential='PAT-A', proxied=True, service=None):
		"""声明一个账号并在（默认）服务实例上构造 KeyCtx。"""
		self.specs[ref] = {'principal': principal, 'credential': credential, 'proxied': proxied}
		return self._bind_context(ref, service or self.service)

	def _bind_context(self, ref, service):
		spec = self.specs[ref]
		owner = keys_service.CacheOwner(
			keys_service.CACHE_OWNER_SCHEMA_VERSION, 'newapi', SITE_ID, 'https://demo.invalid',
			'pat', spec['principal'], 'new-api-user',
			keys_service._credential_tag('pat', spec['credential']), 1000000,
		)

		async def _req(method, path, json_body=None):
			return await self.up.request(method, path, json_body)

		async def _proxied(method, path, json_body=None):
			return await self.up.request(method, path, json_body, kind='proxied')

		ctx = keys_service.KeyCtx(
			ref, f"account-{spec['principal']}", 'Demo', _req, 1000000,
			proxied_request=_proxied if spec['proxied'] else None,
			owner=owner, config_snapshot=('r10-snapshot',), identity_recheck=False,
			revision=service.config_revision(f'newapi:{SITE_ID}'), service=service,
		)
		# 与生产一致：owner 在解析时登记，配置保存后的定向失效才能按 scope 找到它。
		service.register_owner(owner)
		self.contexts[ref] = ctx
		self.owners[ref] = owner
		return ctx

	def install_resolver(self, service=None):
		target = service if service is not None else self.service

		async def _resolve(ref):
			ctx = self.contexts.get(ref)
			if ctx is None:
				return None, f'账号引用 {ref} 无效'
			return ctx, None

		target.resolve_key_ctx_impl = _resolve
		return self

	def owner(self, ref):
		return self.owners[ref]

	def disk_text(self):
		return self.path.read_text(encoding='utf-8') if self.path.exists() else ''

	def second_instance(self):
		"""模拟新进程：同一磁盘路径上的第二个服务实例（内存缓存完全独立）。

		账号上下文按新实例重新构造（`KeyCtx.service` 必须指向它），解析器也装到新实例。
		"""
		service = keys_service.KeysService(cache_path=self.path)
		self._install_deps(service)
		service.load_keys_list_cache()
		for ref in self.specs:
			self._bind_context(ref, service)
		self.install_resolver(service)
		return service


@pytest.fixture(autouse=True)
def _clean_rotation_state():
	"""每个用例前后都确认出口门禁干净、收尾 Job 全部结束（避免跨用例串轮换所有权）。"""
	cleanup.egress_gate().clear()
	yield
	assert cleanup.coordinator().wait_idle(WAIT), '用例留下未收尾的清理 Job'
	cleanup.egress_gate().clear()


async def _await_barrier(event, task=None, timeout=WAIT):
	"""等屏障；超时时若任务已失败则重抛真实异常，便于定位。"""
	try:
		await asyncio.wait_for(event.wait(), timeout)
	except TimeoutError:
		if task is not None and task.done():
			task.result()
		raise AssertionError('屏障未到达：流程可能提前失败或未进入预期阶段') from None


def _assert_rejected(acc, secret=None):
	"""单账号失败形状：不含密钥、错误文案是既有的「账号配置已变化」。"""
	assert acc['success'] is False, acc
	assert acc['error'] == keys_service.IDENTITY_CHANGED_MESSAGE, acc
	assert 'keys' not in acc, '失败形状不得带旧 keys'
	if secret is not None:
		assert secret not in json.dumps(acc)


def _two_key_upstream(*, pause_after_list=False):
	"""旧读取返回 key7 明文 + key8 脱敏；key7 被删后只剩 key8。"""
	up = FakeUpstream(
		rows=lambda deleted, created: (
			[token_row(KEY8)] if KEY7 in deleted
			else [token_row(KEY7, key=SECRET7), token_row(KEY8)]
		),
		secrets={KEY7: SECRET7, KEY8: SECRET8},
	)
	if pause_after_list:
		up.list_gate = asyncio.Event()
	return up


# ===== (a) 原 F01 时序 =====


def test_R10A_F01时序_迟到补取不复活已删key(tmp_path):
	"""review §2 F01 的逐字时序：DELETE 清空缓存并推进代次后，旧补取不得写回。"""
	up = _two_key_upstream()
	up.refresh_failures = 1  # 删除后的 refresh 返回 HTTP 500（review 的时序），下一次 GET 恢复
	rotator = FakeRotator(prepare_gate=asyncio.Event())
	h = Harness(tmp_path, up, rotator).install_resolver()
	h.context(REF_A)

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.prepare_entered, old_task)
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		rotator.prepare_gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True, deleted
	assert deleted['account']['success'] is False, '删除后的 refresh 是 500'

	_assert_rejected(old['accounts'][0], SECRET7)

	owner = h.owner(REF_A)
	# 内存缓存不得复活已删 key7，也不得留下旧列表
	assert h.service.keys_cache.items == {}, h.service.keys_cache.items
	assert h.service.get_list(owner) is None
	assert h.service.key_value_cache == {}, '旧代次的明文不得写回'
	# 磁盘缓存不得复活已删 key7
	assert SECRET7 not in h.disk_text(), '已删 key7 不得落盘复活'

	# 删除后的上游请求不得再为旧 rows 请求已删 key7
	for call in up.calls_after_delete('POST', '/api/token/batch/keys'):
		assert KEY7 not in (call['body'] or {}).get('ids', []), up.calls

	# 下一次列表请求不得返回已删 key7（无论是否 cached）
	next_body = asyncio.run(h.service.keys_list({'refs': [REF_A]}))
	acc = next_body['accounts'][0]
	assert acc['success'] is True, acc
	assert [k['id'] for k in acc['keys']] == [KEY8], acc
	assert SECRET7 not in json.dumps(next_body)

	# 删除后的成功补取严格只有仍存在的 key8（review：ids=[8]）
	batches = up.calls_after_delete('POST', '/api/token/batch/keys')
	assert [c['body'] for c in batches] == [{'ids': [KEY8]}], up.calls


# ===== (b) 删除在四个时点先完成 =====


def test_R10B1_删除在补取阶段之前完成_旧列表不写回(tmp_path):
	"""旧 GET 的 rows 已定型（响应在途），删除完成后旧读取不得写缓存、不得补取。"""
	up = _two_key_upstream(pause_after_list=True)
	up.refresh_failures = 1
	h = Harness(tmp_path, up).install_resolver()
	h.context(REF_A)
	gate = up.list_gate

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(up.list_captured, old_task)
		up.list_gate = None  # 拆掉屏障，删除自己的 refresh GET 才能通过
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		gate.set()  # 放行旧 GET：rows 仍是删除前的 key7+key8
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True
	_assert_rejected(old['accounts'][0], SECRET7)
	assert h.service.keys_cache.items == {}, '删除后旧列表不得写回'
	assert h.service.key_value_cache == {}, '旧列表的明文不得写回'
	assert SECRET7 not in h.disk_text()
	assert not [c for c in up.calls if c['method'] == 'POST' and c['path'] == '/api/token/batch/keys'], \
		'旧流程被拒绝后不得再为旧 rows 补取'


def test_R10B2_删除在等reveal锁期间完成_旧结果被拒绝(tmp_path):
	"""旧流程通过 prepare、卡在 reveal_lock 上时删除完成：拿不到新代次。"""
	up = _two_key_upstream()
	up.refresh_failures = 1
	rotator = FakeRotator()  # prepare 立即返回，屏障在锁上
	h = Harness(tmp_path, up, rotator).install_resolver()
	h.context(REF_A)

	async def scenario():
		await h.service.reveal_lock.acquire()
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.prepare_entered, old_task)
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		h.service.reveal_lock.release()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True
	_assert_rejected(old['accounts'][0], SECRET7)
	assert h.service.keys_cache.items == {}
	assert h.service.key_value_cache == {}
	assert SECRET7 not in h.disk_text()


def test_R10B3_删除在首轮补取期间完成_旧结果被拒绝(tmp_path):
	"""batch 请求在途时删除完成：返回后复核拒绝，明文与列表都不写回。"""
	up = _two_key_upstream()
	up.refresh_failures = 1
	up.batch_gate = asyncio.Event()
	h = Harness(tmp_path, up).install_resolver()
	h.context(REF_A)
	gate = up.batch_gate

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(up.batch_entered, old_task)
		up.batch_gate = None  # 拆掉屏障，删除自己的 refresh 才能通过（它会 500）
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		gate.set()  # 旧 batch 才返回（上游仍会给 key8 的明文）
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True
	_assert_rejected(old['accounts'][0], SECRET7)
	assert h.service.keys_cache.items == {}, '在途补取返回后不得写回旧列表'
	assert h.service.key_value_cache == {}, '在途补取的明文不得写回'
	assert SECRET7 not in h.disk_text()


def test_R10B4_删除在代理重试之前完成_旧结果被拒绝(tmp_path):
	"""首轮 429、等换出口时删除完成：重试队列里的旧代次直接出局。"""
	up = _two_key_upstream()
	up.batch_status = 429
	up.refresh_failures = 1
	rotator = FakeRotator(retry_gate=asyncio.Event())
	h = Harness(tmp_path, up, rotator).install_resolver()
	h.context(REF_A)

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.retry_entered, old_task)
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		rotator.retry_gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True
	_assert_rejected(old['accounts'][0], SECRET7)
	assert h.service.keys_cache.items == {}
	assert h.service.key_value_cache == {}
	assert SECRET7 not in h.disk_text()
	# 代理重试不得发出（旧代次在 next_exit 之后被复核拒绝）
	proxied = [c for c in up.calls if c['kind'] == 'proxied']
	assert proxied == [], up.calls


# ===== (c) create/delete 与旧读取交错 =====


def test_R10C_create与旧读取交错_新代缓存不被旧流程覆盖(tmp_path):
	"""旧读取暂停在 prepare；create 完成并写新代缓存；旧流程放行后不得覆盖。"""
	up = FakeUpstream(
		rows=lambda deleted, created: (
			[token_row(KEY8), token_row(KEY9)] if created
			else [token_row(KEY7, key=SECRET7), token_row(KEY8)]
		),
		secrets={KEY7: SECRET7, KEY8: SECRET8, KEY9: SECRET9},
	)
	rotator = FakeRotator(prepare_gate=asyncio.Event())
	h = Harness(tmp_path, up, rotator).install_resolver()
	h.context(REF_A)

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.prepare_entered, old_task)
		created = await h.service.keys_create({'ref': REF_A, 'name': 'fresh'})
		fresh_entry = h.service.keys_cache.items.get(h.owner(REF_A).digest())
		rotator.prepare_gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return created, fresh_entry, old

	created, fresh_entry, old = asyncio.run(scenario())
	assert created['success'] is True and created['account']['success'] is True, created
	assert [k['id'] for k in created['account']['keys']] == [KEY8, KEY9], '写后 refresh 是新读取'
	assert fresh_entry is not None, '成功 create 的 refresh 必须按新代次写回'
	_assert_rejected(old['accounts'][0], SECRET7)

	entry = h.service.keys_cache.items.get(h.owner(REF_A).digest())
	assert entry is not None, '新代缓存必须仍在（旧流程不得清掉它）'
	assert entry == fresh_entry, '旧流程不得覆盖新代缓存'
	text = json.dumps(entry['result'])
	assert SECRET8 in text and SECRET9 in text and SECRET7 not in text, entry['result']
	# create 之后的补取请求只针对新列表
	after = [c for c in up.calls if c['method'] == 'POST' and c['path'] == '/api/token/batch/keys']
	assert [c['body'] for c in after[-1:]] == [{'ids': [KEY8, KEY9]}], up.calls


# ===== (d) 失败的写操作不推进代次 =====


def test_R10D_失败的写操作不失效不推进代次_成功写后的refresh用新代次(tmp_path):
	up = FakeUpstream(
		rows=lambda deleted, created: (
			[token_row(KEY8)] if KEY7 in deleted
			else [token_row(KEY7, key=SECRET7), token_row(KEY8)]
		),
		secrets={KEY7: SECRET7, KEY8: SECRET8},
	)
	h = Harness(tmp_path, up).install_resolver()
	owner = h.context(REF_A).owner
	first = asyncio.run(h.service.keys_list({'refs': [REF_A]}))
	assert first['accounts'][0]['success'] is True
	epoch0 = h.service.cache_epoch(owner)
	entry0 = json.dumps(h.service.keys_cache.items[owner.digest()])
	plain0 = h.service.get_value(owner, KEY8)
	assert plain0 == SECRET8

	# 失败的删除：不推进代次、不失效、不重列
	up.delete_status = 500
	gets_before = len([c for c in up.calls if c['method'] == 'GET' and c['path'] == '/api/token/'])
	failed_delete = asyncio.run(h.service.keys_delete({'ref': REF_A, 'id': KEY7}))
	assert failed_delete == {'success': False, 'error': 'HTTP 500'}, failed_delete
	assert h.service.cache_epoch(owner) == epoch0, '失败写操作不得推进代次'
	assert json.dumps(h.service.keys_cache.items[owner.digest()]) == entry0, '失败写操作不得失效缓存'
	assert h.service.get_value(owner, KEY8) == plain0
	assert len([c for c in up.calls if c['method'] == 'GET' and c['path'] == '/api/token/']) == gets_before, \
		'失败后不得重列'

	# 失败的创建：同样不推进、不失效
	up.create_status = 500
	failed_create = asyncio.run(h.service.keys_create({'ref': REF_A, 'name': 'n'}))
	assert failed_create == {'success': False, 'error': 'HTTP 500'}, failed_create
	assert h.service.cache_epoch(owner) == epoch0
	assert json.dumps(h.service.keys_cache.items[owner.digest()]) == entry0
	assert h.service.get_value(owner, KEY8) == plain0

	# 成功的删除：推进代次并先失效；随后的 refresh 是新读取（新代次），能写回新列表
	up.delete_status = 200
	before_gets = len([c for c in up.calls if c['method'] == 'GET' and c['path'] == '/api/token/'])
	deleted = asyncio.run(h.service.keys_delete({'ref': REF_A, 'id': KEY7}))
	assert deleted['success'] is True and deleted['account']['success'] is True, deleted
	assert h.service.cache_epoch(owner) == epoch0 + 1, '确认成功的写操作推进一代'
	entry1 = h.service.get_list(owner)
	assert entry1 is not None, '写后 refresh 用新代次，必须能写回'
	text = json.dumps(entry1['result'])
	assert SECRET8 in text and SECRET7 not in text, entry1['result']
	assert len([c for c in up.calls if c['method'] == 'GET' and c['path'] == '/api/token/']) == before_gets + 1


# ===== (e) 配置换身份（revision） =====


def test_R10E_配置revision变化拒绝旧流程(tmp_path):
	up = _two_key_upstream()
	up.batch_gate = asyncio.Event()
	h = Harness(tmp_path, up).install_resolver()
	h.context(REF_A)
	gate = up.batch_gate

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(up.batch_entered, old_task)
		up.batch_gate = None
		h.service.bump_config_revision(f'newapi:{SITE_ID}')  # 配置保存成功
		gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return old

	old = asyncio.run(scenario())
	_assert_rejected(old['accounts'][0], SECRET8)
	assert h.service.key_value_cache == {}, 'revision 变化后旧补取的明文不得写回'
	assert h.service.keys_cache.items == {}, 'revision 变化按既有语义定向失效该 owner'
	assert SECRET7 not in h.disk_text() and SECRET8 not in h.disk_text()


# ===== (f) 另一个 owner 同 key ID 不受影响 =====


def test_R10F_另一个owner同上游keyID不受影响(tmp_path):
	up = _two_key_upstream()
	up.refresh_failures = 1
	h = Harness(tmp_path, up).install_resolver()
	h.context(REF_A, principal='101', credential='PAT-A')
	h.context(REF_B, principal='202', credential='PAT-B')
	# B 先预热（同上游 key ID=7/8，不同归属）：key8 的明文来自 batch，进 B 的明文缓存
	assert asyncio.run(h.service.keys_list({'refs': [REF_B]}))['accounts'][0]['success'] is True
	owner_a, owner_b = h.owner(REF_A), h.owner(REF_B)
	assert owner_a.digest() != owner_b.digest()
	epoch_b = h.service.cache_epoch(owner_b)
	entry_b = json.dumps(h.service.keys_cache.items[owner_b.digest()])
	value_b = h.service.get_value(owner_b, KEY8)
	assert value_b == SECRET8, 'B 的 batch 明文必须先缓存'
	up.reset_barriers()
	# 预热之后再装上会阻塞 prepare 的轮换器替身
	rotator = h.use_rotator(FakeRotator(prepare_gate=asyncio.Event()))

	# A 的旧读取卡在 prepare；删除 A 的 key7
	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.prepare_entered, old_task)
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		rotator.prepare_gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True
	_assert_rejected(old['accounts'][0], SECRET7)

	# B 的代次、缓存条目与明文都不受 A 的删除/拒绝影响
	assert h.service.cache_epoch(owner_b) == epoch_b
	assert json.dumps(h.service.keys_cache.items[owner_b.digest()]) == entry_b
	assert h.service.get_value(owner_b, KEY8) == value_b
	again = asyncio.run(h.service.keys_list({'refs': [REF_B]}))
	assert again['accounts'][0]['cached'] is True and again['accounts'][0]['keys'][1]['key'] == SECRET8


# ===== (g) 新代先完成，旧代随后返回 =====


def test_R10G_新代先写缓存_旧代返回不得覆盖(tmp_path):
	"""删除后的 refresh 先完成并写新缓存；旧流程随后返回，必须原样保留新缓存。

	与 (a) 的区别：这里删除后的 refresh **成功**，新代缓存已经存在；
	旧代在 prepare 等待期间被推进代次，返回时不得覆盖或清除它。
	"""
	up = _two_key_upstream()
	rotator = FakeRotator(prepare_gate=asyncio.Event())
	h = Harness(tmp_path, up, rotator).install_resolver()
	h.context(REF_A)
	owner = h.owner(REF_A)

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(rotator.prepare_entered, old_task)
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		fresh = h.service.keys_cache.items.get(owner.digest())
		rotator.prepare_gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, fresh, old

	deleted, fresh, old = asyncio.run(scenario())
	assert deleted['success'] is True and deleted['account']['success'] is True, deleted
	assert fresh is not None, '删除后的 refresh 必须先写入新代缓存'
	_assert_rejected(old['accounts'][0], SECRET7)

	entry = h.service.keys_cache.items.get(owner.digest())
	assert entry is not None, '旧代返回不得清掉新代缓存'
	assert entry == fresh, '旧代返回不得覆盖新代缓存（内容与 ts 都不得变）'
	text = json.dumps(entry['result'])
	assert SECRET8 in text and SECRET7 not in text, entry['result']
	assert h.service.get_value(owner, KEY8) == SECRET8
	assert h.service.get_value(owner, KEY7) is None
	# 旧流程不得再为旧 rows 发出补取
	for call in up.calls_after_delete('POST', '/api/token/batch/keys'):
		assert KEY7 not in (call['body'] or {}).get('ids', []), up.calls


# ===== (h) 失效落盘失败 + 刷新失败 + 新实例读盘 =====


def test_R10H_失效落盘失败加刷新失败_新实例读盘不复活明文且诊断保留(tmp_path, monkeypatch):
	"""失效落盘失败 + refresh 失败：诊断保留；新实例读盘只可能读到脱敏快照，明文不回来。

	这里**不**声称重启安全（`INVALIDATION_PERSIST_FAILED_MESSAGE` 的原文就是
	「重启后可能仍读到旧条目」）：断言的是已删 key 的**明文**不复活、诊断在响应里。
	"""
	from backend.storage import json_store

	up = FakeUpstream(
		rows=lambda deleted, created: (
			[token_row(KEY8)] if KEY7 in deleted
			else [token_row(KEY7), token_row(KEY8)]
		),
		secrets={KEY7: SECRET7, KEY8: SECRET8},
		batch_status=429,  # 预热只拿到脱敏快照（明文从未落盘）
	)
	h = Harness(tmp_path, up).install_resolver()
	owner = h.context(REF_A).owner
	# 预热：命中率限流熔断前先拿到脱敏快照并落盘（旧 key7 的脱敏行在磁盘上）
	first = asyncio.run(h.service.keys_list({'refs': [REF_A]}))
	assert first['accounts'][0]['success'] is True and first['accounts'][0]['keys'][0]['masked'] is True
	assert SECRET7 not in h.disk_text() and SECRET8 not in h.disk_text(), '预热阶段只有脱敏快照'
	assert MASKED in h.disk_text()
	h.service.reveal_until.clear()  # 清掉预热留下的熔断窗口，让删除后的 refresh 真的打上游
	up.reset_barriers()

	# 只让「失效落盘」那一次写盘失败（模拟磁盘故障），其余写盘正常
	real_write = json_store.atomic_write_json
	state = {'armed': False}

	def flaky_write(path, data, indent=None):
		if state['armed']:
			state['armed'] = False
			raise OSError('fictional disk failure')
		return real_write(path, data, indent)

	monkeypatch.setattr(json_store, 'atomic_write_json', flaky_write)

	# 旧读取卡在 batch 上；删除（失效落盘失败 + refresh 500）
	up.batch_gate = asyncio.Event()
	gate = up.batch_gate

	async def scenario():
		old_task = asyncio.create_task(h.service.keys_list({'refs': [REF_A]}))
		await _await_barrier(up.batch_entered, old_task)
		up.batch_gate = None
		up.refresh_failures = 1
		state['armed'] = True
		deleted = await h.service.keys_delete({'ref': REF_A, 'id': KEY7})
		gate.set()
		old = await asyncio.wait_for(old_task, WAIT)
		return deleted, old

	deleted, old = asyncio.run(scenario())
	assert deleted['success'] is True, deleted
	assert deleted['account']['success'] is False, 'refresh 500'
	# 诊断保留：不宣称重启安全
	assert keys_service.INVALIDATION_PERSIST_FAILED_MESSAGE in (deleted['account'].get('warning') or ''), deleted['account']
	assert h.service.keys_cache.persist_failed is True
	_assert_rejected(old['accounts'][0], SECRET7)
	assert h.service.key_value_cache == {}, '旧代次的明文不得写回'
	assert SECRET7 not in h.disk_text(), '已删 key7 的明文绝不在磁盘上'

	# 新进程/新实例读同一磁盘缓存：已删 key7 的明文不得回来
	second = h.second_instance()
	assert SECRET7 not in json.dumps(second.keys_cache.items), '新实例内存缓存不得含已删明文'
	after = asyncio.run(second.keys_list({'refs': [REF_A]}))
	assert after['accounts'][0]['success'] is True, after
	assert SECRET7 not in json.dumps(after), '新实例读取不得把已删明文带回来'
	assert SECRET7 not in h.disk_text(), '补取回写后磁盘也不得出现已删明文'
	rows = {k['id']: k for k in after['accounts'][0]['keys']}
	assert rows[KEY7]['masked'] is True, '旧快照里已删 key 的脱敏行不得被当成明文导出'
	# 新实例强制重列后，已删 key 的行也必须消失（新的上游读取只有 key8）
	up.reset_barriers()
	fresh = asyncio.run(second.keys_list({'refs': [REF_A], 'refresh': True}))
	assert [k['id'] for k in fresh['accounts'][0]['keys']] == [KEY8], fresh['accounts'][0]
	assert SECRET7 not in json.dumps(fresh)


# ===== (i) 补取仍脱敏，不得当明文导出 =====


def test_R10I_补取拿不到全量时保持脱敏不写明文缓存(tmp_path):
	up = FakeUpstream(
		rows=lambda deleted, created: [token_row(KEY7), token_row(KEY8)],
		secrets={KEY7: SECRET7, KEY8: SECRET8},
		batch_status=429,  # 批量被限流：拿不到任何全量
	)
	h = Harness(tmp_path, up).install_resolver()
	owner = h.context(REF_A).owner
	body = asyncio.run(h.service.keys_list({'refs': [REF_A]}))
	acc = body['accounts'][0]
	assert acc['success'] is True
	assert '限流' in (acc.get('warning') or ''), acc
	for row in acc['keys']:
		assert row['masked'] is True and '*' in row['key'], '拿不到全量必须保持脱敏值'
	assert h.service.key_value_cache == {}, '脱敏串绝不进明文缓存'
	assert h.service.get_value(owner, KEY7) is None and h.service.get_value(owner, KEY8) is None
	assert MASKED not in json.dumps(h.service.key_value_cache)
	# 逐条兜底也不得把脱敏值当明文导出（这里上游对单条取也失败）
	single = [c for c in up.calls if c['path'].endswith('/key')]
	assert single == [], '待取 2 个未超上限时会走逐条兜底；本条只断言没有明文被写出'
	assert SECRET7 not in json.dumps(acc) and SECRET8 not in json.dumps(acc), '响应里不得出现未取到的明文'
