"""确认提交点：受锁保护的领域观测合并 + 认领标记防重复记账（计划 §R06.1；R14 补齐边界）。

计划 §R06.1 的硬要求在这里落地：

> completion ledger 只接收**已解码且携带原身份/日期**的领域观测。……正常路径在单项返回前
> 提交已确认观测，不能借这条例外丢弃取消前已经解码的成功。
>
> worker 迟到返回的观测仍按原账号/日期校验。提交走受锁保护的明确服务方法；正常协程和
> 延后清理通过认领标记保证只有一个提交者，防止重复记账。不要让任意 worker 直接改无锁业务 dict。

因此本模块提供**每 app 一个**的实例（`ObservationCommitter`）：

- `begin_run()`：开一轮（生成 run token）。claim id 带 token，因此「同一进程里多轮批次」
  不会互相顶掉，而**同一轮内**同一账号/日期/身份只提交一次；
- `confirm(observation)`：登记并立即提交 —— 正常协程在**单项返回前**走这里，所以取消不会
  丢掉取消前已经解码的成功；
- `register(observation)`：只登记不提交（同步 worker 迟到返回的观测用它登记，由延后清理提交）；
- `commit_pending(run_token=...)`：提交尚未被认领的登记项（外层 finally 与延后清理共用；
  claim 保证幂等）；
- `flush()`：既有批量写语义的提交点（一批一次整文件写，不退回逐账号重写）。

## R14：身份/日期绑定、轮次契约与显式状态

1. **迟到观测按原日期保存**（`DatedUsageRecorder`）：`Observation.date` 参与合并 ——
   同日走既有 `usage_record`；迟到日期并入内存缓存对应日期桶并标脏，由整批 `flush`
   落盘一次；日期不可用（格式非法/超出保留窗口/未来日期）**明确拒绝并留诊断**，
   绝不静默改写成提交当天。
2. **轮次 token 由调用者携带**（§R12 第 5 条）：`confirm/register/commit_pending` 都接受
   显式 `run_token`；普通线程里 ContextVar 为空时，`commit_pending` 只在该 app
   **恰好只有一个在途轮次**时按它提交，否则拒绝提交并记 `ambiguous_commits`
   （空/未知 token 不得顺手提交别的轮次）。`handoff_prefix()` 供延后清理捕获本轮前缀。
3. **状态区分**（§R14 第 3 条）：`commits`（已合并）/ `dropped`（身份/日期终局拒绝）/
   `failures`（合并或校验异常，条目保留可重试）/ `flush_failures`（落盘失败，脏缓存与
   诊断保留）分别计数；身份拒绝与写盘失败绝不都记成「已处理」。
4. **身份变化不继承**（ADR 0002）：同站点同账号名但 `identity` 变化时，不继承旧
   `used0`，基线重置为本次观测；身份只在进程内记忆，不落盘、不引入稳定账号 ID。

**不新增持久化 unknown 枚举**：无法同步确认的结果不登记，沿用既有失败/错误语义。
"""

import contextvars
import itertools
import threading
from datetime import datetime as _datetime

from backend.infra.ledger import (
	CompletionLedger,
	Observation,
	claim_id_for,
	valid_run_token,
)

# 与 backend.services.usage 的保留窗口数值一致（90 天）；迟到观测超出窗口即不可用。
DEFAULT_KEEP_DAYS = 90
# 没有轮次上下文的调用者登记到的兜底桶（不会被「唯一在途轮次」自动认领为别的轮次）。
UNSCOPED_RUN = 'run#unscoped'


def _today_str() -> str:
	return _datetime.now().strftime('%Y-%m-%d')


def _service_of_bound_method(fn):
	"""从 `UsageService` 的绑定方法（`usage.record`）反推服务实例；否则返回 None。

	组合层注入的是绑定方法（`usage.record` / `usage.flush`），因此生产路径无需额外
	参数即可启用日期感知记录器；纯函数替身（lambda）返回 None，保持既有语义。
	"""
	owner = getattr(fn, '__self__', None)
	if owner is not None and hasattr(owner, 'load') and hasattr(owner, 'save'):
		return owner
	return None


class DatedUsageRecorder:
	"""按 `Observation.date` 合并的用量记录器（§R14.1/§R14.3）。

	- **同日**：走注入的 `usage_record`（既有 monkeypatch 与 `used0` 口径不变）；
	- **迟到日期（仍在保留窗口内）**：并入内存缓存的对应日期桶并标脏，由整批 `flush`
	  落盘一次 —— 不逐条整文件重写，也**不静默改写成提交当天**；
	- **日期不可用**（格式非法 / 早于保留窗口 / 未来日期）：返回 False，由提交点记为
	  终局拒绝并留下 `last_rejection` 诊断；
	- **身份变化**（同站点同账号名、不同 `user_id`/`api_user`）：不继承旧 `used0`，
	  基线重置为本次观测。身份只在进程内记忆（不落盘），因此不新增稳定账号 ID。

	`date_provider` 给出「今天」的判定时钟（默认真实系统日期；测试可注入固定值）。
	"""

	def __init__(self, usage_service, usage_record, *, keep_days=DEFAULT_KEEP_DAYS, date_provider=None):
		self._usage = usage_service
		self._usage_record = usage_record
		self._keep_days = max(1, int(keep_days))
		self._date_provider = date_provider or _today_str
		self._identities: dict[str, str] = {}
		self.rejected = 0
		self.last_rejection = ''

	def __call__(self, observation: Observation) -> bool:
		today = self._date_provider()
		if not self._usable(observation.date, today):
			self.rejected += 1
			self.last_rejection = f'unusable-date: {observation.date!r} (today={today})'
			return False
		key = f'{observation.provider}:{observation.name}'
		identity = str(observation.identity or '')
		previous = self._identities.get(key, '')
		changed = bool(identity) and bool(previous) and identity != previous
		if observation.date == today and not changed:
			# 同日且身份未变：走既有记账入口（used0 由用量服务按当天第一次观测确定）。
			self._usage_record(*observation.usage_args())
		else:
			self._merge_at(observation, reset_baseline=changed)
		if identity:
			self._identities[key] = identity
		return True

	def _usable(self, date_text, today_text: str) -> bool:
		try:
			parsed = _datetime.strptime(str(date_text), '%Y-%m-%d').date()
			today = _datetime.strptime(str(today_text), '%Y-%m-%d').date()
		except (TypeError, ValueError):
			return False
		age = (today - parsed).days
		# 未来日期与超出保留窗口的旧日期都不可用：不能悄悄改成提交当天。
		return 0 <= age < self._keep_days

	def _merge_at(self, observation: Observation, *, reset_baseline: bool) -> None:
		from backend.services.usage import merge_entry, usage_key

		usage = self._usage
		data = usage.load()
		key = usage_key(observation.provider, observation.name)
		bucket = data.get(observation.date)
		if not isinstance(bucket, dict):
			bucket = {}
		if reset_baseline and isinstance(bucket.get(key), dict):
			# 身份已变：旧基线不属于新身份，重置为本次观测，merge_entry 会原样保留。
			bucket[key] = {**bucket[key], 'used0': observation.used}
		merge_entry(bucket, key, observation.used, observation.quota, observation.tier)
		data[observation.date] = bucket
		# 与 backend.services.usage._trim 同一数值规则（保留最近 keep_days 天）。
		if len(data) > self._keep_days:
			kept = sorted(data.keys(), reverse=True)[: self._keep_days]
			for stale in [d for d in data if d not in kept]:
				del data[stale]
		self._mark_dirty()

	def _mark_dirty(self) -> None:
		"""内存缓存就地合并后标脏，由整批 `flush` 落盘（不逐条整文件重写）。"""
		usage = self._usage
		if hasattr(usage, '_dirty'):
			usage._dirty = True
			return
		# 不支持脏标记的服务替身：立即落盘，保证迟到观测不静默丢数据。
		usage.save(usage.load())


def make_repository_validator(account_lookup, *, allow_missing: bool = False):
	"""构造「迟到观测按当前仓储复核」的 `validate` 回调（§R14.1）。

	`account_lookup(provider) -> list | None`：返回该归属下当前账号对象列表；None 表示
	归属无法解析（默认拒绝）。账号对象按 `name` 定位，身份口径与 CONTEXT 一致：
	优先 `identity`（通用站点 `NewapiAccountItem` 的 `user_id`/`api_user`），否则退回
	旧桶字段 `api_user`（cookie 桶）或 `user_id`（PAT 桶）。**不把展示名当身份**：
	两处都没有身份字段的账号（如 Login 桶）只核对名字是否存在，不做身份推断，也不
	为此新增稳定账号 ID。
	"""

	def _identity_of(account) -> str:
		for attr in ('identity', 'api_user', 'user_id'):
			value = getattr(account, attr, '') or ''
			if value:
				return str(value)
		return ''

	def validate(observation: Observation) -> bool:
		accounts = account_lookup(observation.provider)
		if accounts is None:
			return bool(allow_missing)
		for account in accounts:
			if getattr(account, 'name', None) != observation.name:
				continue
			identity = _identity_of(account)
			if identity and observation.identity and identity != observation.identity:
				return False
			auth = getattr(account, 'auth', '') or ''
			if auth and observation.auth and auth != observation.auth:
				return False
			return True
		return False

	return validate


class ObservationCommitter:
	"""一个 app 的确认提交点（§R06.1；R14 补齐身份/日期/轮次与状态区分）。

	`usage_record(provider, name, used, quota, tier)` / `flush()` 由组合层注入
	（内部按模块名现读），因此既有 monkeypatch 仍决定真实行为；
	`validate(observation) -> bool` 用于「迟到返回的观测按原账号/日期校验」；
	`usage_service` 注入后启用 `DatedUsageRecorder`（迟到观测按原日期落桶）。
	"""

	def __init__(self, *, app_id: str = 'app', lifecycle_id: str = '', ledger: CompletionLedger | None = None):
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self.ledger = ledger if ledger is not None else CompletionLedger(app_id, lifecycle_id)
		self._lock = threading.Lock()
		self._run_seq = itertools.count(1)
		self._run_token = contextvars.ContextVar(f'observation_run_{id(self)}', default='')
		self._known_runs: list[str] = []
		self._usage_record = None
		self._usage_service = None
		self._record_dated: DatedUsageRecorder | None = None
		self._flush = None
		self._validate = None
		self.commits = 0
		self.dropped = 0  # 身份/日期/不可用观测的终局拒绝（不重试）
		self.failures = 0  # 合并或校验异常（条目保留在 ledger，可重试）
		self.flush_failures = 0  # 落盘失败（脏缓存与诊断保留，可重试）
		self.ambiguous_commits = 0  # 空/未知轮次 token 被拒绝提交的次数
		self.last_rejection = ''
		self.last_failure = ''

	# ── 组装 ────────────────────────────────────────────────────────────────

	def configure(
		self, *, usage_record, flush=None, validate=None, usage_service=None,
		keep_days: int = DEFAULT_KEEP_DAYS, date_provider=None,
	) -> 'ObservationCommitter':
		"""注入同步合并回调（组合层在装配阶段调用；不新增 HTTP 接口）。

		`usage_service` 给出该 app 的用量服务实例后启用日期感知记录器：迟到观测按
		`Observation.date` 落桶；未注入时保持既有「按提交当天记账」语义（纯单测兼容）。
		`usage_record` 是 `UsageService` 的绑定方法（生产组合层注入的 `usage.record`）时
		自动识别出该实例，因此生产路径无需额外接线即可获得日期感知。
		"""
		if usage_service is None:
			usage_service = _service_of_bound_method(usage_record)
		self._usage_record = usage_record
		self._flush = flush
		self._validate = validate
		self._usage_service = usage_service
		self._record_dated = (
			DatedUsageRecorder(usage_service, usage_record, keep_days=keep_days, date_provider=date_provider)
			if usage_service is not None and usage_record is not None
			else None
		)
		return self

	def configured(self) -> bool:
		return self._usage_record is not None

	# ── 轮次 ────────────────────────────────────────────────────────────────

	@property
	def run_token(self) -> str:
		return self._run_token.get()

	def begin_run(self, label: str = 'run') -> str:
		"""开一轮确认（返回 run token）。claim id 带 token：轮内去重、轮间互不影响。

		调用者应**携带**返回的 token 调 confirm/register/commit_pending（§R12 第 5 条）：
		普通线程/延后清理里 ContextVar 不保证可见。
		"""
		with self._lock:
			token = f'{label}#{next(self._run_seq)}'
			self._run_token.set(token)
			if token not in self._known_runs:
				self._known_runs.append(token)
			self._prune_runs_locked()
		return token

	def _note_run(self, token: str) -> None:
		if not token:
			return
		with self._lock:
			if token not in self._known_runs:
				self._known_runs.append(token)
			self._prune_runs_locked()

	# 已知轮次表只用于「空 token 唯一解析」与诊断；上限避免长进程无界增长。
	_MAX_KNOWN_RUNS = 256

	def _prune_runs_locked(self) -> None:
		"""裁掉最老的、**已无待提交项**的轮次（有 pending 的轮次永不裁掉）。"""
		if len(self._known_runs) <= self._MAX_KNOWN_RUNS:
			return
		keep = []
		for index, token in enumerate(self._known_runs):
			young = index >= len(self._known_runs) - self._MAX_KNOWN_RUNS
			if young or self.ledger.pending_count(f'{token}:') > 0:
				keep.append(token)
		self._known_runs[:] = keep

	def _pending_runs(self) -> list[str]:
		"""仍有待提交登记项的已知轮次（按开启顺序）。"""
		with self._lock:
			known = list(self._known_runs)
		return [token for token in known if self.ledger.pending_count(f'{token}:') > 0]

	def _claim_id(self, observation: Observation, run_token=None) -> str:
		token = valid_run_token(run_token)
		if token is None:
			token = valid_run_token(self._run_token.get())
		if token is None:
			# 没有轮次上下文：进兜底桶，绝不借用「唯一在途轮次」的编号（那是提交端的回退）。
			token = UNSCOPED_RUN
		self._note_run(token)
		return f'{token}:{claim_id_for(observation)}'

	def _token_for_commit(self, run_token=None) -> str | None:
		"""提交端解析轮次：显式 > 当前上下文 > 唯一在途轮次；否则返回 None（拒绝提交）。"""
		explicit = valid_run_token(run_token)
		if explicit is not None:
			with self._lock:
				known = explicit in self._known_runs
			return explicit if known else None
		current = valid_run_token(self._run_token.get())
		if current is not None:
			return current
		pending = self._pending_runs()
		if len(pending) == 1:
			return pending[0]
		return None

	def handoff_prefix(self) -> str:
		"""延后清理要提交的轮次前缀（形如 `run#N:`）。

		在 lifespan 线程调用时取当前上下文轮次；无法确定时返回 ''，由调用方显式指定，
		避免延后清理顺手提交别的轮次。
		"""
		token = self._token_for_commit(None)
		return f'{token}:' if token else ''

	def handoff_context(self) -> dict:
		"""交给延后清理（CleanupJob）的最小责任集合：ledger/持久化/校验/本轮前缀/flush。

		`persist_prefix` 由 `handoff_prefix()` 捕获**移交时那一轮**，因此延后提交只碰
		自己负责的登记项（`CleanupJob._persist_deferred` 按前缀遍历）。组合层在
		lifespan 退出时把它放进租约的 `handoff_context` 即可（一行接线，见报告）。
		"""
		return {
			'ledger': self.ledger,
			'persist': self.commit,
			'validate': self._validate,
			'persist_prefix': self.handoff_prefix(),
			'flush': self.flush,
		}

	# ── 提交 ────────────────────────────────────────────────────────────────

	def commit(self, observation: Observation) -> bool:
		"""受锁保护的合并：先校验身份/日期，再写内存（`usage_record`/日期感知记录器）。

		返回 False = 终局拒绝（身份/日期校验或观测日期不可用，不重试）；
		抛异常 = 可重试失败（条目由 ledger 放回，诊断记入 `failures`）。
		"""
		with self._lock:
			if self._validate is not None:
				try:
					valid = bool(self._validate(observation))
				except Exception as exc:
					# 仓储读取失败是可重试责任：条目保留、异常继续传播（不伪装成身份拒绝）。
					self.failures += 1
					self.last_failure = f'validate: {type(exc).__name__}: {exc}'
					raise
				if not valid:
					self.dropped += 1
					self.last_rejection = (
						f'identity-or-date-rejected: {observation.source}:'
						f'{observation.provider}:{observation.name}'
					)
					return False
			recorder = self._record_dated
			if recorder is not None:
				try:
					recorded = bool(recorder(observation))
				except Exception as exc:
					self.failures += 1
					self.last_failure = f'record: {type(exc).__name__}: {exc}'
					raise
				if not recorded:
					self.dropped += 1
					self.last_rejection = recorder.last_rejection or (
						f'unusable-observation: {observation.provider}:{observation.name}@{observation.date}'
					)
					return False
				self.commits += 1
				return True
			if self._usage_record is None:
				return False
			try:
				self._usage_record(*observation.usage_args())
			except Exception as exc:
				self.failures += 1
				self.last_failure = f'record: {type(exc).__name__}: {exc}'
				raise
			self.commits += 1
			return True

	def confirm(self, observation: Observation, *, run_token=None) -> bool:
		"""登记并立即提交（单项成功点）；同一轮内同一账号/日期/身份只提交一次。

		`ledger.commit` 会**认领并取走**登记项再调用受锁保护的合并方法，因此延后清理
		（`commit_pending`）看不到它，绝不会重复记账。
		"""
		claim_id = self._claim_id(observation, run_token)
		if not self.ledger.confirm(claim_id, observation):
			return False
		return bool(self.ledger.commit(claim_id, self.commit))

	def register(self, observation: Observation, *, run_token=None) -> bool:
		"""只登记不提交（同步 worker 迟到返回的观测）；返回 False 表示已登记过。"""
		return self.ledger.confirm(self._claim_id(observation, run_token), observation)

	def commit_pending(self, *, run_token=None) -> int:
		"""提交**本轮**尚未被认领的登记项（外层 finally / 延后清理共用；幂等）。

		只提交带本轮 token 前缀的条目：上一轮的登记由上一轮自己的收尾负责，
		不会被下一轮顺手提交（否则一个测试/一次操作的成功会漏进另一次的落盘）。
		空/未知 token 且无法唯一确定轮次时**不提交任何条目**，并记
		`ambiguous_commits`/`last_rejection` 诊断。
		"""
		token = self._token_for_commit(run_token)
		if token is None:
			self.ambiguous_commits += 1
			pending = self._pending_runs()
			self.last_rejection = 'ambiguous-run-token: ' + (','.join(pending) if pending else 'none')
			return 0
		committed = 0
		for claim_id, _ in self.ledger.pending(f'{token}:'):
			if self.ledger.commit(claim_id, self.commit):
				committed += 1
		return committed

	def pending_count(self) -> int:
		return self.ledger.pending_count()

	def flush(self) -> None:
		"""既有批量写提交点：一批一次（异常/取消/退出也要调用）。

		落盘失败原样传播（调用方保留责任）；同时记 `flush_failures`/`last_failure`，
		与身份拒绝（`dropped`/`last_rejection`）严格分开。
		"""
		with self._lock:
			if self._flush is None:
				return
			try:
				self._flush()
			except Exception as exc:
				self.flush_failures += 1
				self.last_failure = f'flush: {type(exc).__name__}: {exc}'
				raise

	def snapshot(self) -> dict:
		"""非秘密诊断。"""
		return {
			'app_id': self.app_id,
			'lifecycle_id': self.lifecycle_id,
			'run_token': self.run_token,
			'commits': self.commits,
			'dropped': self.dropped,
			'failures': self.failures,
			'flush_failures': self.flush_failures,
			'ambiguous_commits': self.ambiguous_commits,
			'last_rejection': self.last_rejection,
			'last_failure': self.last_failure,
			'pending': self.pending_count(),
			'pending_runs': self._pending_runs(),
		}
