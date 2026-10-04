"""provider 协议上下文（facade）：Session 取用 / 请求发送 / 共享缓存（R04-c）。

迁移前这三个东西是 provider 模块上的**全局槽位**，由 `backend.upstream.configure(owner)`
在组装时写入：`anyrouter._session_getter` / `agentrouter._session_getter` /
`newapi._session_getter` / `newapi._request_sender` / `newapi.status_cache`。
那是模块级 `set_*` 全局 hook —— 后创建的 app 只要再 configure 一次就会覆盖前一个
（计划 §R04.1「WAF/协议上下文」行要求按 facade 实例隔离）。

本模块把上下文收敛成一个**实例对象**：每个 provider 模块持有自己的
`context = ProviderContext()`，取用点读 `context.session_getter` /
`context.request_sender` / `context.status_cache`。组装层只写实例属性，不再有
`set_*` 模块函数，也不再有「按入口模块名回读」。

默认值（未注入时）：

- `session_getter is None` → 每次调用现读 `backend.infra.http.get_session`
  （模块属性在调用时解析，所以 monkeypatch `http.get_session` 能拦住真实链路）；
- `request_sender is None` → provider 走自己的真实实现；
- `status_cache` → 进程级共享 dict `shared_status_cache`：WAF cookies 与 Turnstile
  探测结果必须落在**同一个对象**上（各持一份会读到过期值，阶段 3 的实测教训）。

本模块只依赖 `backend.infra.http`，不 import 任何 provider，避免循环依赖。
"""

from backend.infra import http as http_infra

# WAF cookies（anyrouter）与 Turnstile 探测结果（newapi）共用的唯一 dict。
# 谁先拿到都指向它，不存在「各一份形似相同的 dict」。
shared_status_cache: dict = {}

# `configure` 的「未传入」哨兵：`None` 是有效值（表示退回默认实现），所以不能用 None 表示省略。
_UNSET = object()


class ProviderContext:
	"""一个 provider facade 的上下文（session / sender / 共享缓存）。

	`session_getter` 与 `request_sender` 都是**可调用对象**：组合层注入的是
	「调用时按组合层模块名现读」的访问器，因此既有 monkeypatch 仍拦得住真实调用链；
	不注入时退回 infra 默认实现（provider 单测、纯 provider 场景）。
	"""

	__slots__ = ('app_id', 'session_getter', 'request_sender', 'status_cache')

	def __init__(self, *, app_id='default', session_getter=None, request_sender=None, status_cache=None):
		self.app_id = app_id
		self.session_getter = session_getter
		self.request_sender = request_sender
		self.status_cache = shared_status_cache if status_cache is None else status_cache

	@property
	def session_scope(self) -> str:
		"""Session 缓存 scope（R06.3：缓存键须含租约/必要认证上下文）。

		当前是 provider 级上下文；R05 为每个 app 建独立上下文实例时把 `app_id` 设为该 app，
		于是同一站点 id 在不同 app 下也不会复用同一个 Session。
		"""
		return f'provider:{self.app_id}'

	def get_session(self, key: str, proxies: dict | None = None):
		"""取 Session：有注入走注入，否则现读 infra 默认实现（带本上下文的 scope）。"""
		getter = self.session_getter
		if getter is None:
			return http_infra.get_session(key, proxies, scope=self.session_scope)
		return getter(key, proxies)

	def clear_status_cache(self) -> None:
		"""清空共享缓存（就地 clear，保持对象同一性）。"""
		self.status_cache.clear()

	def configure(self, *, session_getter=_UNSET, request_sender=_UNSET, status_cache=_UNSET) -> 'ProviderContext':
		"""组装时显式注入（写实例属性，不碰模块全局）。返回自身便于链式使用。

		**只写显式传入的字段**：省略的字段保持原值（`None` 也是有效值 —— 传 `None`
		表示「退回 infra 默认实现」）。这样再 configure 一次不会把别的注入点清掉。
		"""
		if session_getter is not _UNSET:
			self.session_getter = session_getter
		if request_sender is not _UNSET:
			self.request_sender = request_sender
		if status_cache is not _UNSET:
			self.status_cache = status_cache
		return self
