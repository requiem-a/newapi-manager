"""R14-b / 计划 §8 第 1—4 条：身份与日期绑定、轮次 token、状态区分、并发不互覆。

覆盖已确认缺口（修复前必红）：

- `Observation.date` 曾被 `usage_args()` 丢掉、`usage.record` 按「现在」分桶，
  迟到观测跨午夜会被静默改写到提交当天（R14 §8.1）；
- `ObservationCommitter` 依赖 ContextVar 的 `run_token`，普通线程里回退 `run#0`；
  空/未知前缀会让 `commit_pending` 提交**全部**轮次（R14 §8.2）；
- 身份拒绝与写盘失败都只是 `dropped += 1` / 静默，无法区分（R14 §8.3）；
- 快照把展示名当身份（`identity=str(name)`），换身份会继承 `used0`（R14 §8.1）；
- 快照健康要等整站 `gather` 返回，A 成功后取消时不承认 A（R14 §8.2）。

全程离线：上游调用、健康/用量文件都是 tmp_path 里的替身或真实服务；conftest 的
curl_cffi/socket/DNS 守卫全程生效。
"""

import asyncio
import json
import threading
from datetime import datetime, timedelta

import pytest

import backend.services.health as health_service
import backend.services.usage as usage_service
import balance_server as bs
from backend.infra.ledger import CompletionLedger, Observation
from backend.services import observations as observations_service
from tests.test_py06_query_monitor_usage import (  # noqa: F401 - 复用既有夹具与工具
	_async_return,
	auth_headers,
	read_usage_from_disk,
	run_http,
	site,
	today,
	write_sites,
)

WAIT = 15.0


def _frozen_at(hour: int, minute: int = 0):
	"""与 `backend.services.usage` 同一「今天」的假时钟（日期必须对齐真实今天）。"""
	return datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)


@pytest.fixture
def r14b_env(tmp_path, monkeypatch):
	"""R14-b 隔离：站点/账号/用量/健康全部指到 tmp_path。"""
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
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	usage_service.reset_cache()
	health_service.reset_cache()
	bs.waf_cache.clear()
	# 提交点是进程级共享对象：每个用例开新一轮，避免上一轮 claim 影响本轮去重。
	bs._observations().begin_run('r14b-test')
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()


# ═══════════════════════════════════════════════════════════════════════════
# 1) 迟到观测按原日期落桶；不可用日期明确拒绝，绝不改写成提交当天
# ═══════════════════════════════════════════════════════════════════════════


def test_R14B_迟到观测跨午夜按原日期落桶(r14b_env, monkeypatch):
	"""`date=<昨天>` 的观测在午夜后提交，必须落在昨天的桶里（或明确拒绝）。"""
	yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
	committer = bs._observations()
	monkeypatch.setattr(bs, 'record_account_usage', usage_service.record_account_usage)
	# 重建提交点，注入真实用量服务以启用日期感知记录器（生产 wiring 的方向）。
	committer = observations_service.ObservationCommitter(app_id='r14b-date')
	committer.configure(
		usage_record=usage_service._default.record,
		flush=usage_service._default.flush,
		usage_service=usage_service._default,
	)
	token = committer.begin_run('late-observation')

	observation = Observation(
		provider='late-site', name='n1', used=7.0, quota=42.0, date=yesterday,
		identity='uid-1', auth='token', source='late',
	)
	assert committer.confirm(observation, run_token=token) is True
	committer.flush()

	disk = json.loads((r14b_env / 'daily_usage.json').read_text(encoding='utf-8'))
	assert yesterday in disk, f'迟到观测必须落在原日期桶：{sorted(disk)}'
	assert disk[yesterday]['late-site:n1'] == {
		'used': 7.0, 'quota': 42.0, 'used0': 7.0, 'tier': 'public',
	}, disk[yesterday]
	today_str = datetime.now().strftime('%Y-%m-%d')
	assert today_str not in disk or 'late-site:n1' not in disk.get(today_str, {}), (
		'迟到观测不得被静默改写成提交当天'
	)
	assert committer.snapshot()['dropped'] == 0, '窗口内的迟到观测是正常提交，不是拒绝'


def test_R14B_超出保留窗口与非法日期明确拒绝并留诊断(r14b_env):
	"""日期不可用（早于保留窗口 / 格式非法 / 未来）→ 明确拒绝 + 诊断，不静默改写。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-reject')
	committer.configure(
		usage_record=usage_service._default.record,
		flush=usage_service._default.flush,
		usage_service=usage_service._default,
	)
	token = committer.begin_run('bad-dates')
	too_old = (datetime.now() - timedelta(days=400)).strftime('%Y-%m-%d')
	future = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')

	for date_text in (too_old, 'not-a-date', future):
		accepted = committer.confirm(
			Observation(provider='x', name='n', used=1.0, quota=2.0, date=date_text, identity='u'),
			run_token=token,
		)
		assert accepted is False, f'不可用日期必须明确拒绝：{date_text!r}'
	snapshot = committer.snapshot()
	assert snapshot['dropped'] == 3, snapshot
	assert 'unusable-date' in snapshot['last_rejection'], snapshot
	assert snapshot['commits'] == 0, '拒绝的观测不得记为已合并'
	assert not (r14b_env / 'daily_usage.json').exists(), '拒绝路径不写任何文件'


def test_R14B_同站点换身份不继承used0(r14b_env):
	"""同站点同账号名、不同 `user_id`：新身份不继承旧身份的基线（ADR 0002）。"""
	day = datetime.now().strftime('%Y-%m-%d')
	committer = observations_service.ObservationCommitter(app_id='r14b-identity')
	committer.configure(
		usage_record=usage_service._default.record,
		flush=usage_service._default.flush,
		usage_service=usage_service._default,
	)
	first = committer.begin_run('identity-old')
	assert committer.confirm(
		Observation(provider='id-site', name='same', used=5.0, quota=50.0, date=day, identity='uid-1'),
		run_token=first,
	) is True
	second = committer.begin_run('identity-new')
	assert committer.confirm(
		Observation(provider='id-site', name='same', used=9.0, quota=40.0, date=day, identity='uid-2'),
		run_token=second,
	) is True
	committer.flush()

	entry = json.loads((r14b_env / 'daily_usage.json').read_text(encoding='utf-8'))[day]['id-site:same']
	assert entry['used'] == 9.0 and entry['quota'] == 40.0
	assert entry['used0'] == 9.0, f'换身份后基线必须重置为本次观测（不是旧身份的 5.0）：{entry}'

	# 身份只在进程内记忆，不落盘、不引入稳定账号 ID
	disk_text = (r14b_env / 'daily_usage.json').read_text(encoding='utf-8')
	assert 'uid-1' not in disk_text and 'uid-2' not in disk_text, '身份不得写进用量文件'


def test_R14B_仓储复核拒绝换身份与跨站错配(r14b_env):
	"""`validate` 用当前仓储复核：换身份/认证方式/账号已删除的迟到观测被明确拒绝。"""
	account = bs.NewapiAccountItem(name='n1', access_token='t', user_id='101', auth='token')
	validator = observations_service.make_repository_validator(lambda provider: [account] if provider == 'v-site' else None)

	ok = Observation(provider='v-site', name='n1', used=1.0, quota=2.0, date=today(), identity='101', auth='token')
	changed_identity = Observation(
		provider='v-site', name='n1', used=1.0, quota=2.0, date=today(), identity='999', auth='token',
	)
	changed_auth = Observation(
		provider='v-site', name='n1', used=1.0, quota=2.0, date=today(), identity='101', auth='cookie',
	)
	removed = Observation(
		provider='v-site', name='gone', used=1.0, quota=2.0, date=today(), identity='1', auth='token',
	)
	unknown_provider = Observation(
		provider='other', name='n1', used=1.0, quota=2.0, date=today(), identity='101', auth='token',
	)
	assert validator(ok) is True
	assert validator(changed_identity) is False, '同名换身份必须被仓储复核拒绝'
	assert validator(changed_auth) is False, '认证方式变化必须被仓储复核拒绝'
	assert validator(removed) is False, '账号已不在仓储中必须被拒绝'
	assert validator(unknown_provider) is False, '无法解析归属必须被拒绝'

	# 提交点接线：被拒绝的观测不合并、计入 dropped 且留诊断
	committer = observations_service.ObservationCommitter(app_id='r14b-validate')
	committer.configure(
		usage_record=lambda *a: pytest.fail('被身份复核拒绝的观测不得进入合并'),
		validate=validator,
	)
	token = committer.begin_run('validated')
	assert committer.confirm(changed_identity, run_token=token) is False
	assert committer.snapshot()['dropped'] == 1
	assert 'identity-or-date-rejected' in committer.snapshot()['last_rejection']


# ═══════════════════════════════════════════════════════════════════════════
# 2) 普通线程的轮次 token 契约：只提交自己的轮次，空/未知 token 不得提交别的轮次
# ═══════════════════════════════════════════════════════════════════════════


def test_R14B_普通线程显式token只提交本轮(r14b_env):
	"""普通线程（无 ContextVar）用显式 token 提交：只提交该轮，别的轮次原样保留。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-thread')
	merged: list[tuple] = []
	committer.configure(usage_record=lambda p, n, u, q, t=None: merged.append((p, n, u, q, t)))

	first = committer.begin_run('first')
	committer.register(
		Observation(provider='p', name='a', used=1.0, quota=2.0, date=today(), identity='1'),
		run_token=first,
	)
	second = committer.begin_run('second')
	committer.register(
		Observation(provider='p', name='b', used=3.0, quota=4.0, date=today(), identity='2'),
		run_token=second,
	)

	errors: list[BaseException] = []
	result: list[int] = []

	def worker():
		try:
			result.append(committer.commit_pending(run_token=first))
		except BaseException as exc:  # pragma: no cover - 失败时给断言用
			errors.append(exc)

	thread = threading.Thread(target=worker)
	thread.start()
	thread.join(WAIT)
	assert not thread.is_alive() and not errors, errors
	assert result == [1], f'只允许提交第一轮的 1 条，实际 {result}'
	assert merged == [('p', 'a', 1.0, 2.0, None)], merged
	assert committer.ledger.pending_count(f'{second}:') == 1, '第二轮登记不得被顺手提交'
	assert committer.snapshot()['ambiguous_commits'] == 0


def test_R14B_空token不得提交另一轮且留歧义诊断(r14b_env):
	"""空/未知 token：不得提交任何轮次（空前缀会提交全部），并记歧义诊断。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-ambiguous')
	merged: list[str] = []
	committer.configure(usage_record=lambda p, n, u, q, t=None: merged.append(n))

	first = committer.begin_run('first')
	committer.register(
		Observation(provider='p', name='a', used=1.0, quota=2.0, date=today(), identity='1'),
		run_token=first,
	)
	second = committer.begin_run('second')
	committer.register(
		Observation(provider='p', name='b', used=3.0, quota=4.0, date=today(), identity='2'),
		run_token=second,
	)

	errors: list[BaseException] = []

	def worker_empty():
		try:
			committer.commit_pending()  # 普通线程：ContextVar 为空
		except BaseException as exc:  # pragma: no cover
			errors.append(exc)

	thread = threading.Thread(target=worker_empty)
	thread.start()
	thread.join(WAIT)
	assert not errors, errors
	assert merged == [], '空 token 不得提交任何轮次'
	assert committer.snapshot()['ambiguous_commits'] == 1, '歧义提交必须留下计数'
	assert 'ambiguous-run-token' in committer.snapshot()['last_rejection']
	assert committer.ledger.pending_count(f'{first}:') == 1
	assert committer.ledger.pending_count(f'{second}:') == 1

	# 未知 token 同样拒绝
	assert committer.commit_pending(run_token='never-started#99') == 0
	assert merged == []
	assert committer.snapshot()['ambiguous_commits'] == 2

	# 唯一在途轮次时，空 token 可以按那一个提交（无歧义），且只提交它
	committer.commit_pending(run_token=second)
	assert merged == ['b']
	assert committer.ledger.pending_count(f'{first}:') == 1, '第一轮仍由它自己的收尾负责'


def test_R14B_单一在途轮次时空token可唯一解析(r14b_env):
	"""恰好一个轮次有待提交项时，空 token 解析为该轮（不是提交全部）。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-single')
	merged: list[str] = []
	committer.configure(usage_record=lambda p, n, u, q, t=None: merged.append(n))
	token = committer.begin_run('only')
	committer.register(
		Observation(provider='p', name='only', used=1.0, quota=2.0, date=today(), identity='1'),
		run_token=token,
	)
	assert committer.commit_pending() == 1
	assert merged == ['only']
	assert committer.snapshot()['ambiguous_commits'] == 0


def test_R14B_handoff前缀捕获本轮token(r14b_env):
	"""`handoff_prefix()` 捕获当前轮次，供延后清理只提交移交的那一轮。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-handoff')
	committer.configure(usage_record=lambda *a: True)
	token = committer.begin_run('handoff')
	assert committer.handoff_prefix() == f'{token}:'
	assert committer.ledger.pending(committer.handoff_prefix()) == []

	# 移交上下文把「本轮前缀」固定下来：即使之后又开了新轮，延后清理也只提交旧轮
	context = committer.handoff_context()
	assert context['persist_prefix'] == f'{token}:'
	committer.begin_run('newer-round')
	committer.register(
		Observation(provider='p', name='late', used=1.0, quota=2.0, date=today(), identity='1'),
		run_token=token,
	)
	assert context['persist_prefix'] == f'{token}:', '移交后新开轮次不得改变已捕获的前缀'
	assert len(context['ledger'].pending(context['persist_prefix'])) == 1


# ═══════════════════════════════════════════════════════════════════════════
# 3) 合并失败 / 落盘失败 / 身份拒绝三种状态互不混淆且责任保留
# ═══════════════════════════════════════════════════════════════════════════


def test_R14B_ledger三态显式区分(r14b_env):
	"""ledger.commit 返回显式状态：committed / rejected / failed（异常放回条目）。"""
	ledger = CompletionLedger()
	observation = Observation('p', 'n', 1.0, 2.0, today())
	assert ledger.confirm('run:1', observation) is True

	rejected = ledger.commit('run:1', lambda _row: False)
	assert rejected.state == 'rejected' and not rejected
	assert ledger.pending_count() == 0, '明确拒绝是终局：条目不保留'
	assert ledger.commit('run:1', lambda _row: True).state == 'missing', '已认领的项不重复提交'

	ledger.confirm('run:2', observation)
	def boom(_row):
		raise OSError('虚构：合并不可写')

	with pytest.raises(OSError, match='虚构：合并不可写'):
		ledger.commit('run:2', boom)
	assert ledger.pending_count() == 1, '合并抛错的条目必须放回，保留唯一可重试责任'
	outcome = ledger.commit('run:2', lambda _row: True)
	assert outcome.state == 'committed' and outcome


def test_R14B_合并失败与身份拒绝分别计数且失败可重试(r14b_env):
	"""合并异常 → failures + 条目保留可重试；身份拒绝 → dropped + 终局；两者可区分。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-states')
	state = {'fail': True}

	def flaky(*_args):
		if state['fail']:
			raise OSError('虚构：合并失败')
		state['merged'] = True

	committer.configure(usage_record=flaky)
	token = committer.begin_run('states')
	observation = Observation('p', 'n', 1.0, 2.0, today())

	with pytest.raises(OSError, match='虚构：合并失败'):
		committer.confirm(observation, run_token=token)
	snapshot = committer.snapshot()
	assert snapshot['failures'] == 1 and snapshot['dropped'] == 0, snapshot
	assert snapshot['pending'] == 1, '失败后条目必须保留在 ledger（可重试）'
	assert snapshot['commits'] == 0 and 'record: OSError' in snapshot['last_failure']

	state['fail'] = False
	assert committer.commit_pending(run_token=token) == 1, '恢复后可重试成功'
	snapshot = committer.snapshot()
	assert snapshot['commits'] == 1 and snapshot['pending'] == 0

	# 身份拒绝是另一种状态：dropped 增加、failures 不变、诊断文本不同
	reject = observations_service.ObservationCommitter(app_id='r14b-reject2')
	reject.configure(usage_record=lambda *a: True, validate=lambda _row: False)
	token2 = reject.begin_run('reject')
	assert reject.confirm(Observation('p', 'n', 1.0, 2.0, today()), run_token=token2) is False
	snapshot = reject.snapshot()
	assert snapshot['dropped'] == 1 and snapshot['failures'] == 0 and snapshot['commits'] == 0
	assert 'identity-or-date-rejected' in snapshot['last_rejection']
	assert 'record' not in snapshot['last_rejection'], '身份拒绝不得被记成写盘失败'


def test_R14B_落盘失败与身份拒绝严格区分(r14b_env):
	"""flush 失败 → flush_failures + last_failure，脏缓存保留可重试；不混入 dropped。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-flush')
	state = {'fail': True}

	def flaky_flush():
		if state['fail']:
			raise OSError('虚构：落盘失败')

	committer.configure(usage_record=lambda *a: True, flush=flaky_flush)
	token = committer.begin_run('flush')
	assert committer.confirm(Observation('p', 'n', 1.0, 2.0, today()), run_token=token) is True
	with pytest.raises(OSError, match='虚构：落盘失败'):
		committer.flush()
	snapshot = committer.snapshot()
	assert snapshot['flush_failures'] == 1 and snapshot['dropped'] == 0, snapshot
	assert snapshot['commits'] == 1, '合并已成功，只是落盘失败：不得标成身份拒绝'
	assert 'flush: OSError' in snapshot['last_failure']
	assert snapshot['last_rejection'] == '', '落盘失败不是身份拒绝'

	state['fail'] = False
	committer.flush()  # 责任保留：恢复后可重试
	assert committer.snapshot()['flush_failures'] == 1, '重试成功后历史失败仍可诊断'


def test_R14B_真实用量写盘失败后重试并读回(r14b_env, monkeypatch):
	"""真实 UsageService：写盘失败 → 异常暴露 + 脏缓存保留；恢复后 flush 补上。"""
	import backend.storage.json_store as json_store

	path = r14b_env / 'daily_usage.json'
	real_write = json_store.atomic_write_json

	def broken(path_arg, data, *args, **kwargs):
		if str(path_arg) == str(path):
			raise OSError('R14b 虚构：用量文件不可写')
		return real_write(path_arg, data, *args, **kwargs)

	monkeypatch.setattr(json_store, 'atomic_write_json', broken)
	committer = observations_service.ObservationCommitter(app_id='r14b-real-flush')
	committer.configure(
		usage_record=usage_service._default.record,
		flush=usage_service._default.flush,
		usage_service=usage_service._default,
	)
	token = committer.begin_run('real-flush')
	assert committer.confirm(
		Observation(provider='fs', name='n1', used=5.0, quota=9.0, date=today(), identity='1'),
		run_token=token,
	) is True
	with pytest.raises(OSError, match='用量文件不可写'):
		committer.flush()
	assert not path.exists() or json.loads(path.read_text(encoding='utf-8')) == {}
	assert usage_service._default._dirty is True, '失败后脏标记保留，责任不丢'

	monkeypatch.setattr(json_store, 'atomic_write_json', real_write)
	committer.flush()
	disk = json.loads(path.read_text(encoding='utf-8'))
	assert disk[today()]['fs:n1'] == {'used': 5.0, 'quota': 9.0, 'used0': 5.0, 'tier': 'public'}


# ═══════════════════════════════════════════════════════════════════════════
# 4) 两个并发操作的确认与 finally 不互相覆盖；快照 A 成功不等 B 完成
# ═══════════════════════════════════════════════════════════════════════════


def test_R14B_两个并发操作确认与finally不互相覆盖(r14b_env):
	"""两个操作各自开轮、各自 finally 提交：互不提交对方的条目，也不丢自己的。"""
	committer = observations_service.ObservationCommitter(app_id='r14b-concurrent')
	merged: list[str] = []
	committer.configure(usage_record=lambda p, n, u, q, t=None: merged.append(n))
	# 确定性屏障：两个线程都完成「登记」后才各自 finally 提交（不靠 sleep 猜时序）
	registered = threading.Barrier(2, timeout=WAIT)
	results: dict[str, int] = {}

	def operation(label: str, name: str):
		token = committer.begin_run(label)
		committer.register(
			Observation(provider='p', name=name, used=1.0, quota=2.0, date=today(), identity=name),
			run_token=token,
		)
		registered.wait()
		return committer.commit_pending(run_token=token)

	def run(label: str, name: str):
		results[label] = operation(label, name)

	threads = [
		threading.Thread(target=run, args=('a', 'a')),
		threading.Thread(target=run, args=('b', 'b')),
	]
	for thread in threads:
		thread.start()
	for thread in threads:
		thread.join(WAIT)
	assert not any(thread.is_alive() for thread in threads), '并发提交必须在有界时间内结束'

	assert results == {'a': 1, 'b': 1}, results
	assert sorted(merged) == ['a', 'b'], merged
	assert committer.snapshot()['pending'] == 0
	assert committer.snapshot()['ambiguous_commits'] == 0


def test_R14B_快照A成功后取消B仍写A的用量与健康(r14b_env, monkeypatch):
	"""A 成功、B 阻塞后取消：A 的 usage 与 health 都必须被承认（不等 B 完成）。"""
	s = site(id='r14b-snap', label='S', domain='https://r14b.example')
	write_sites(r14b_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='a1', access_token='t', user_id='101'),
		bs.NewapiAccountItem(name='a2', access_token='t', user_id='202'),
	])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
	started = asyncio.Event()

	async def fake_balance(s_, acc):
		if acc.name == 'a1':
			return {'name': acc.name, 'success': True, 'quota': 88.0, 'used': 12.0}
		started.set()
		await asyncio.Event().wait()
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario():
		task = asyncio.create_task(bs.take_daily_snapshot())
		await asyncio.wait_for(started.wait(), timeout=WAIT)
		# 等 A 的确认真正进入内存（有界轮询，不猜时间）
		for _ in range(500):
			if 'r14b-snap:a1' in usage_service.load_usage_data().get(today(), {}):
				break
			await asyncio.sleep(0.01)
		else:
			pytest.fail('a1 的用量在 5s 内没有进入内存')
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())

	reloaded = read_usage_from_disk()
	assert reloaded[today()]['r14b-snap:a1'] == {
		'used': 12.0, 'quota': 88.0, 'used0': 12.0, 'tier': 'public',
	}, reloaded
	health = json.loads((r14b_env / 'newapi_health.json').read_text(encoding='utf-8'))[s.id]
	assert health['running'] is False, '取消后健康结束态必须落盘'
	assert health['total'] == 2
	assert [r['name'] for r in health['results']] == ['a1'], (
		'A 单项成功必须立即被承认，不能等 B 完成'
	)


def test_R14B_快照身份取账号真实值而非展示名(r14b_env, monkeypatch):
	"""快照确认必须携带账号的真实 identity/auth（不把 name 冒充 identity）。"""
	day = today()
	seen: list[Observation] = []
	real_confirm = bs._observations().confirm

	def capture(observation, *, run_token=None):
		seen.append(observation)
		return real_confirm(observation, run_token=run_token)

	monkeypatch.setattr(bs._observations(), 'confirm', capture)
	# 快照路径经 usage_schedule 的注入依赖取 committer，替换其 confirm 观察入参
	monkeypatch.setattr(usage_service._default, 'record', lambda *a, **k: None)
	s = site(id='r14b-id', label='S', domain='https://r14b.example')
	write_sites(r14b_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='show-name', access_token='t', user_id='777')])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	asyncio.run(bs.take_daily_snapshot())

	assert seen, '快照必须产生确认观测'
	observation = next(o for o in seen if o.provider == 'r14b-id')
	assert observation.name == 'show-name'
	assert observation.identity == '777', 'identity 必须是账号的 user_id，不是展示名'
	assert observation.auth == 'token', 'auth 必须随观测登记'
	assert observation.date == day


def test_R14B_快照旧桶身份取api_user与user_id(r14b_env, monkeypatch):
	"""旧桶账号：cookie 桶 identity=api_user，PAT 桶 identity=user_id，auth 各自正确。"""
	seen: list[Observation] = []
	real_confirm = bs._observations().confirm

	def capture(observation, *, run_token=None):
		seen.append(observation)
		return real_confirm(observation, run_token=run_token)

	monkeypatch.setattr(bs._observations(), 'confirm', capture)
	(config := r14b_env / 'saved_config.json').write_text(json.dumps({
		'accounts': [{'name': 'cookie-acct', 'cookies': {'session': 's'}, 'api_user': '42'}],
	}), encoding='utf-8')
	(r14b_env / 'new_accounts_config.json').write_text(json.dumps([
		{'name': 'pat-acct', 'access_token': 'FICTIONAL-PAT', 'user_id': '77', 'provider': 'anyrouter'},
	]), encoding='utf-8')

	async def fake_waf():
		return {'acw_tc': 'w'}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', fake_waf)
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])

	async def fake_balance(acc, waf):
		return {'name': acc.name, 'success': True, 'quota': 5.0, 'used': 2.0}

	async def fake_balance_token(acc, waf):
		return {'name': acc.name, 'success': True, 'quota': 6.0, 'used': 3.0}

	monkeypatch.setattr(bs, 'query_balance', fake_balance)
	monkeypatch.setattr(bs, 'query_balance_with_token', fake_balance_token)
	asyncio.run(bs.take_daily_snapshot())

	by_name = {o.name: o for o in seen}
	assert by_name['cookie-acct'].identity == '42' and by_name['cookie-acct'].auth == 'cookie'
	assert by_name['pat-acct'].identity == '77' and by_name['pat-acct'].auth == 'token'
	assert all(o.identity != o.name for o in seen), '展示名不得冒充身份'


# ═══════════════════════════════════════════════════════════════════════════
# 5) 端到端：正常批尾 / 取消路径都 flush（不回退逐账号整文件重写）
# ═══════════════════════════════════════════════════════════════════════════


def test_R14B_快照正常批尾恰好一次用量写且批量(r14b_env, monkeypatch):
	"""100 个账号：批量落盘恰好一次（不退回逐账号重写），used0 保持首次观测。"""
	s = site(id='r14b-batch', label='B', domain='https://r14b.example')
	write_sites(r14b_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name=f'n{i:03d}', access_token='t', user_id=str(i)) for i in range(100)
	])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	import backend.storage.json_store as json_store

	writes: list[int] = []
	real_write = json_store.atomic_write_json

	def counting(path, data, *args, **kwargs):
		if str(path) == str(usage_service.USAGE_FILE):
			writes.append(1)
		return real_write(path, data, *args, **kwargs)

	monkeypatch.setattr(json_store, 'atomic_write_json', counting)
	asyncio.run(bs.take_daily_snapshot())

	assert len(writes) == 1, f'一批 100 个账号只允许一次用量写，实际 {len(writes)} 次'
	day = json.loads((r14b_env / 'daily_usage.json').read_text(encoding='utf-8'))[today()]
	assert len(day) == 100 and all(v['used0'] == 1.0 for v in day.values())
	assert not list(r14b_env.glob('*.tmp')), '原子写不得留下临时文件'


def test_R14B_健康写盘失败不跳过已确认用量落盘(r14b_env, monkeypatch):
	"""快照健康结束态写失败：原样暴露，但已确认用量仍落盘（不互相顶掉）。"""
	s = site(id='r14b-health', label='H', domain='https://r14b.example')
	write_sites(r14b_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	real_record = bs.record_site_health

	def broken_record(site_, results, running=False, site_error=None, total=None):
		if running is False:
			raise OSError('R14b 虚构：健康文件不可写')
		return real_record(site_, results, running=running, site_error=site_error, total=total)

	monkeypatch.setattr(bs, 'record_site_health', broken_record)
	with pytest.raises(OSError, match='健康文件不可写'):
		asyncio.run(bs.take_daily_snapshot())

	reloaded = read_usage_from_disk()
	assert reloaded[today()]['r14b-health:n1'] == {
		'used': 1.0, 'quota': 2.0, 'used0': 1.0, 'tier': 'public',
	}, '健康写失败不得跳过已确认用量的落盘'


def test_R14B_快照迟到观测仍按当天桶且不重复(r14b_env, monkeypatch):
	"""同日快照：正常走既有记账入口；同一 claim 重复确认不重复记账。"""
	s = site(id='r14b-same', label='S', domain='https://r14b.example')
	write_sites(r14b_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n1', access_token='t', user_id='1')])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	asyncio.run(bs.take_daily_snapshot())
	first = read_usage_from_disk()
	assert first[today()]['r14b-same:n1']['used'] == 1.0

	async def fake_balance2(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 9.0, 'used': 5.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance2)
	asyncio.run(bs.take_daily_snapshot())
	second = read_usage_from_disk()
	assert second[today()]['r14b-same:n1'] == {
		'used': 5.0, 'quota': 9.0, 'used0': 1.0, 'tier': 'public',
	}, 'used/quota 跟最新，used0 保持当天首次观测'
