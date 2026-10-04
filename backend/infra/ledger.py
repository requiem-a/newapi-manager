"""已确认领域观测的登记与认领（计划 §R06.1 的 completion ledger）。

计划 §R06.1 的要求：

> completion ledger 只接收**已解码且携带原身份/日期**的领域观测。raw Future 若返回原始
> cffi Response，必须由该操作预先提供的纯同步 decoder 完成既有业务成功解析；decoder 不得
> 登录、重试、发送新请求或等待 async 流程。无法同步确认的原始响应保留为未确认结果，不凭
> HTTP 200 编造成功，也不能让 coordinator 泛化续跑已取消 provider 协程。正常路径在单项返回前
> 提交已确认观测，不能借这条例外丢弃取消前已经解码的成功。
>
> 提交走受锁保护的明确服务方法；正常协程和延后清理通过认领标记保证只有一个提交者，
> 防止重复记账。不要让任意 worker 直接改无锁业务 dict。

本模块只做两件事，**不理解任何业务语义**：

1. **登记**（`confirm`）：操作在单项成功点把「已解码、带原身份/日期」的观测登记进来，
   同一 `claim_id` 只登记一次（认领标记）；
2. **认领与提交**（`commit` / `commit_pending`）：只有**真正把观测交给受锁保护的服务方法
   并成功合并**的那一次调用才算提交；认领标记保证「正常协程 + 延后清理」不会重复记账。

## 认领 / 合并 / 持久化完成是三种不同的状态（R14 §8.3）

`commit` 返回 `CommitOutcome`，状态是显式的：

- `committed`：已认领并成功合并（**尚未落盘**；落盘由 `flush` 负责）；
- `rejected`：身份/日期校验明确拒绝 —— 这是终局结论，条目不再保留、不重试；
- `failed`：合并抛错 —— 条目**放回** ledger，保留可重试与诊断责任；
- `missing`：该 claim 不存在或已被别的提交者取走。

`bool(outcome)` 为真当且仅当 `committed`，既有调用方（延后清理的 `if ledger.commit(...)`）
不需要改动。`pending_runs()` 暴露「哪些轮次还有待提交项」，供普通线程的
`commit_pending` 判定是否歧义（不能拿空 token 提交一切）。

`claim_id` 由提交者生成，建议形如 `<域>:<站点>:<账号>:<日期>:<身份>`（`claim_id_for`）。
`Observation` 的字段是既有业务口径的直译：`provider`（站点 id / `agentrouter`）、
`name`、`used`、`quota`、`tier`、`date`（首次观测日期）、`identity`（原账号身份）、
`auth`（原认证方式）、`source`（诊断用标签）。`used0` 由用量服务在合并时按既有规则
确定（当天第一次观测），ledger 不参与该规则。
"""

import threading
from dataclasses import dataclass, field

# 显式的提交状态（R14 §8.3：不能把身份拒绝和写盘失败统称“已处理”）。
COMMIT_COMMITTED = 'committed'
COMMIT_REJECTED = 'rejected'
COMMIT_FAILED = 'failed'
COMMIT_MISSING = 'missing'


@dataclass(frozen=True)
class CommitOutcome:
	"""一次提交尝试的显式结果；`bool(outcome)` 为真当且仅当已成功合并。"""

	claim_id: str
	state: str
	error: str = ''

	def __bool__(self) -> bool:
		return self.state == COMMIT_COMMITTED

	def describe(self) -> dict:
		"""非秘密诊断。"""
		return {'claim_id': self.claim_id, 'state': self.state, 'error': self.error}


@dataclass(frozen=True)
class Observation:
	"""一条已解码、携带原身份/日期的领域观测（可安全跨线程传递）。"""

	provider: str
	name: str
	used: float
	quota: float
	date: str
	tier: str | None = None
	identity: str = ''
	auth: str = ''
	source: str = ''
	extra: dict = field(default_factory=dict)

	def usage_args(self) -> tuple:
		"""既有用量服务 `record(provider, name, used, quota, tier)` 的参数。"""
		return (self.provider, self.name, self.used, self.quota, self.tier)


def claim_id_for(observation: Observation) -> str:
	"""由观测内容生成稳定的 claim id（身份/日期参与，避免跨日/换身份互相覆盖）。"""
	return f'{observation.source}:{observation.provider}:{observation.name}:{observation.date}:{observation.identity}'


class CompletionLedger:
	"""一个 app（一轮生命周期）的已确认观测登记。

	线程安全（`threading.Lock`）：worker 线程/事件循环协程/延后清理线程都会碰它。
	"""

	def __init__(self, app_id: str = 'app', lifecycle_id: str = ''):
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self._lock = threading.Lock()
		self._entries: dict[str, Observation] = {}
		self._claimed: set[str] = set()

	def confirm(self, claim_id: str, observation: Observation) -> bool:
		"""登记一条已确认观测；返回 False 表示该 claim 已登记过（不重复登记）。"""
		with self._lock:
			if claim_id in self._claimed:
				return False
			self._claimed.add(claim_id)
			self._entries[claim_id] = observation
			return True

	def claim(self, claim_id: str) -> Observation | None:
		"""认领并取走一条观测；返回 None 表示不存在或已被别的提交者取走。"""
		with self._lock:
			return self._entries.pop(claim_id, None)

	def has_claim(self, claim_id: str) -> bool:
		with self._lock:
			return claim_id in self._claimed

	def pending(self, prefix: str = '') -> list[tuple[str, Observation]]:
		"""尚未被认领的 (claim_id, 观测) 快照；`prefix` 限定某轮的 claim id 前缀。"""
		with self._lock:
			return [(k, v) for k, v in self._entries.items() if not prefix or k.startswith(prefix)]

	def pending_count(self, prefix: str = '') -> int:
		with self._lock:
			return sum(1 for k in self._entries if not prefix or k.startswith(prefix))

	def commit(self, claim_id: str, commit_fn) -> CommitOutcome:
		"""认领并提交一条观测；`commit_fn(observation) -> bool` 为受锁保护的服务方法。

		返回 `CommitOutcome`（`bool()` 为真当且仅当 `committed`）：

		- `missing`：没有可提交的项（已被别的提交者认领或不存在），调用方据此判断
		  「这一条已经有人提交过」，不再重复记账。`_claimed` 保留该 id，因此同一轮内
		  重复登记会被 `confirm` 拒绝；
		- `rejected`：合并方法明确返回 False（身份/日期校验拒绝）——终局，不重试；
		- `failed`：合并抛错 —— 条目**放回** ledger，保留唯一可重试/诊断的责任，异常
		  继续向外传播；
		- `committed`：成功合并（尚未落盘，落盘由 `flush` 负责）。
		"""
		observation = self.claim(claim_id)
		if observation is None:
			return CommitOutcome(claim_id, COMMIT_MISSING)
		try:
			merged = bool(commit_fn(observation))
		except BaseException as exc:
			with self._lock:
				self._entries[claim_id] = observation
			raise
		if not merged:
			return CommitOutcome(claim_id, COMMIT_REJECTED)
		return CommitOutcome(claim_id, COMMIT_COMMITTED)

	def commit_pending(self, commit_fn, prefix: str = '') -> int:
		"""提交尚未被认领的观测；返回提交成功条数。

		`prefix` 给定时只提交该轮的登记（同一 app 的其它轮次由它们自己的收尾负责）。
		空/未知 prefix 的行为保持既有语义：`pending('')` 返回全部条目。
		"""
		committed = 0
		for claim_id, _ in self.pending(prefix):
			if self.commit(claim_id, commit_fn):
				committed += 1
		return committed

	def commit_all_pending(self, commit_fn) -> int:
		"""提交全部尚未被认领的观测（延后清理用：它负责的是移交时的那一轮）。"""
		return self.commit_pending(commit_fn, '')


def valid_run_token(token) -> str | None:
	"""把显式 run token 规范成字符串；空/含空白（含换行）返回 None。

	token 只作为 claim id 的**前缀**使用（`<token>:<claim>`），因此带 `:` 的标签
	（如 `query-site:<id>#1`）同样合法；前缀匹配要求 token 后紧跟 `:`，不存在
	`run#1` 误匹配 `run#10` 的问题。
	"""
	if token is None:
		return None
	text = str(token)
	if not text or any(ch.isspace() for ch in text):
		return None
	return text

