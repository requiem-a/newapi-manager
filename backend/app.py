"""应用组装边界：可注入的依赖接缝与应用工厂（PY-01；R05.1 接通每 app 的配置与任务）。

本模块只负责「组装依赖 + 创建 app + 接入鉴权路由」，**不含任何业务实现**。
fastapi 的 `FastAPI` 类型在模块导入时可用，但所有业务 handler 由组合层
（当前是入口 `balance_server.py`）通过 `register_routes(application)` 注册，
因此 `backend/` 下层不会反向 import 入口，不存在循环依赖。

## 组装阶段（import / create_app / lifespan）的三件事严格分开（R05.1）

按验收规格 PY01-D 与计划 §R05.1 的要求，三个阶段互不掺杂：

1. **import**：只定义类型与函数。不读用户配置、不生成密码、不建线程池、不调度、
   不发请求。`create_app()` 才有副作用。
2. **create_app()**：解析配置（由传入的 `AppDeps` 决定，**不回读真实 `.env`**）、
   按该 app 的 `data_dir` 建 `DataPaths`/仓储/服务（`backend.runtime.build_runtime`）、
   创建 FastAPI 实例、安装中间件、注册路由。**不发起上游请求、不启动调度器、不登记任务**。
3. **lifespan 进入/退出**：
   - 进入：先取**本轮的共享资源租约**（`ResourceLease`），再建**本轮的任务表**
     （`TaskRegistry`）与操作登记（`OperationRegistry`），把本轮 runtime 设为当前，
     然后才调用注入的 `startup`（真实入口即 `startup_event`）。资源取得与 startup
     都在清理保护区内：半启动失败/取消也会释放已取得的资源。
   - 退出：按**固定顺序**收尾（顺序不可交换，见下）：

     1. `TaskRegistry.close()`：停止接受新 spawn、取消并等待本 app 已登记的受管任务；
     2. 注入的 `shutdown`（真实入口为最后一次用量落盘）：在任务全部结束**之后**调用，
        这样被取消任务在各自收尾里记的账也能落盘；同步/异步钩子都接受；
     3. `lease.release()`：**按租约收束**（R04-c/R06.3）—— 先收束本轮租约的在途 raw
        Future；**非最后租约绝不全局关池/关 Session**（另一个 app 还在跑时先退出的那个
        不得关掉共享资源）。收束本租约之后，若它是最后租约且无在途，才做进程级回收
        （等池排空 → 关全部 Session → 关独立同步设施）。资源关掉之后仍可再次创建
        （重启一轮组装可用）。

   「协程被取消」只表示调用方不再等待，**不代表**线程里的同步请求已经结束；第 3 步等的
   是原始 Future 与线程池本身，不由协程状态推断资源收尾。

## 每轮 lifespan 独立（计划 §R05.1）

每轮 lifespan 有独立的 `lifecycle_id`、任务表（`TaskRegistry`）与资源句柄
（`ResourceLease`），并把它自己的 `AppRuntime` 设为当前 runtime。路由经
`backend.runtime.current_runtime()` 取**当前轮次**，因此：

- 不会捕获上一轮已关闭的租约（每轮的 lease 都不同，`session_scope` 也随之不同）；
- 旧轮次任务的回调不会写进新轮次的 runtime（contextvar 每轮 set，旧任务看到的仍是旧值）。

业务数据（用量缓存/健康记录/密钥缓存）在每轮 lifespan 里按契约**重载**（
`load` 是启动动作），但承载它们的服务实例属于该 app 的 runtime，不随轮次重绑。

## 配置/状态的所有权（R05.2）

- `AppDeps.data_dir` 是**该 app 的数据根**，由组合层决定（生产=项目根，测试=临时目录）。
  `build_runtime` 用 `DataPaths.from_root(data_dir)` 推出全部业务文件路径，仓储/服务
  按这些路径构造 —— 因此两个 `data_dir` 不同的 app 读写两套文件。**不再有「用全局根
  算 Path 再写进 app.state」的形态**：路由读的路径就是 runtime 里那一份。
- `AppDeps.auth_username` / `auth_password` 是构造时的值；`AppDeps.credential_source`
  是组合层注入的取用回调，鉴权路由**优先走它并每次重新求值**，使
  `monkeypatch.setattr(balance_server, 'AUTH_PASSWORD', ...)` 继续生效。
- `TaskRegistry` 是受管后台任务的唯一登记入口（任务集合就是 `registry.tasks`）；
  `spawn(coro, label=...)` 在创建时登记强引用、完成时注销并观察异常。
- `AppDeps.keys_service` 是**该 app 的密钥服务实例**（R04-d）：三条 `/api/keys/*`
  路由直接调它的实例方法。未显式传入时，`create_app` 用 runtime 建的那一份。
"""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from inspect import isawaitable
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import FastAPI

from backend import runtime as runtime_mod
from backend.api import auth as auth_api
from backend.services import auth as auth_service
from backend.storage.data_lock import DataDirectoryLock

# 与 backend.config 保持同一默认值：进程环境未设置代理时指向本机 mihomo。
DEFAULT_LOCAL_PROXY = 'http://127.0.0.1:7890'


@dataclass
class AppDeps:
	"""一个 app 的全部可注入依赖。

	生产由 `build_default_deps()` 从**显式解析的默认配置**
	（`config.load_default_config_boundary()`）与进程环境构造；测试/探针可显式传入
	虚构值，不需要改模块级常量、也不需要真实凭据。**显式传入时不回读真实 `.env`**
	（R05.1 / R11-a：`create_app` 只从 `deps` 取值）。
	"""

	# 数据根。**这是该 app 真实读写的数据根**（R05.2）：`create_app` 用它建 DataPaths 与
	# 仓储/服务，路由读到的路径就是它推出来的。
	data_dir: Path
	# 本管理器登录账号密码（构造时快照，非上游凭据）。
	auth_username: str
	auth_password: str
	# 前端静态资源根：构建产物优先，旧模板回退。
	frontend_dist: Path
	legacy_index: Path
	# 凭据取用点：返回 (username, password) 的组合层回调，每次登录都重新求值。
	# 入口传自己的 `_current_credentials`，使
	# `monkeypatch.setattr(balance_server, 'AUTH_PASSWORD', ...)` 立即对登录生效，
	# 而不是拿到导入时的旧快照。凭据不落盘、不进日志。
	credential_source: Callable[[], tuple[str, str]] | None = None
	# 本地代理默认值。
	local_proxy: str = DEFAULT_LOCAL_PROXY
	# 本管理器登录态。组合层传入**同一个 dict** 时（入口把模块级 `active_tokens`
	# 传进来），`app.state.active_tokens` 与组合层模块级名字不会分裂成两份；
	# 不传则由工厂建一份新的（纯组装用例）。
	auth_tokens: dict | None = None
	# 本 app 的受管后台任务表；None 时由 create_app 建一份新的。
	tasks: 'TaskRegistry | None' = None
	# 静态资源根与代理诊断参数的**取用点**（R04-f）：组合层注入零参可调用对象，
	# 每次取用时现读。None 时用本对象的 `frontend_dist` / `legacy_index` /
	# `local_proxy` 快照（纯工厂用例）。
	static_sources: Callable[[], tuple[Path, Path]] | None = None
	proxy_info_sources: Callable[[], dict] | None = None
	# 进入 lifespan 时调用（真实入口为 startup_event；测试传替身）。
	startup: Callable[[], Awaitable[None]] | None = None
	# 退出 lifespan 时、收束受管任务**之后**、释放资源租约**之前**调用（真实入口为
	# usage_service.flush）。同步或异步钩子都接受。顺序不能反：被取消的签到会在自己的
	# 收尾里 flush，先等它们结束再最后落盘，才能保证「退出前一刻还在记账的内存条目」也
	# 写进磁盘；而资源回收要等所有使用者（含这个钩子）停下来之后再做。
	shutdown: Callable[[], None | Awaitable[None]] | None = None
	# 测试生命周期回归要求能观测到「startup 恰好执行一次」。
	startup_calls: list = field(default_factory=list)
	# 当前 app 的密钥服务实例（R04-d）：路由经 `app.state.keys_service` 取它。
	# None 时由 create_app 用 runtime 建的那一份（该 app 数据根下的缓存文件）。
	keys_service: object | None = None
	# 该 app 的标识（诊断与租约/任务标签用；不参与业务逻辑）。
	app_id: str = 'app'
	# 该 app 的域服务装配回调（R05.1/R05.2）：组合层注入「唯一一份装配实现」
	# （入口 `balance_server._wire_runtime_services`），`create_app` 在建出 runtime 后
	# 调用它，把四个域服务实例、密钥服务依赖与路径绑定都指到**这个 app** 的数据根。
	# 不注入时各域服务保持 None（纯工厂用例：不注册业务路由，取用点会显式报错，
	# 不静默回退到某个隐式全局）。
	service_wiring: Callable[[object], None] | None = None


class TaskRegistry:
	"""受管后台任务的登记与收束（R05.3）。

	事件循环对 task 只持弱引用，不保存随时可能被 GC 静默杀掉，所以必须持有强引用。

	`spawn(coro, label=...)`：

	- 创建时登记**强引用**（`self.tasks` 与 `self.labels`）；
	- 完成时注销，并**观察异常**（把未取回的异常取出来打印，避免 "exception was never
	  retrieved" 噪声与静默失败）；
	- `close()` 先 `accepting = False`（拒绝新 spawn），再取快照取消并等待；
	- 关闭期间 spawn 被拒绝；被拒绝的 coroutine **由调用方负责关闭** ——
	  `close()` 之后到达的 coroutine 若从未被调度，`spawn` 会关闭它以避免
	  "coroutine was never awaited" 泄漏警告。

	**没有默认入口 registry 回退**：本对象就是任务集合的唯一权威持有方
	（R04-f 删除了 `owner`/`bind`/`_live_tasks` 回读；R05.3 删除任何隐式全局回退）。
	"""

	def __init__(self, *, app_id: str = 'app', lifecycle_id: str = ''):
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self.tasks: set = set()
		self.labels: dict = {}
		self.accepting = True
		self.closed = False
		self.errors: list = []

	def spawn(self, coro, label: str = ''):
		"""create_task 并持有引用，结束后自动清理。

		`label` 是任务的可读标签（诊断与「调度不重复」核对用）。关闭期间调用会
		关闭传入的 coroutine 并抛 `RuntimeError`（不静默吞掉，也不留下未 await 的协程）。
		"""
		if not self.accepting:
			# 拒绝新登记：把这个从未被调度的 coroutine 关掉，避免泄漏警告。
			close = getattr(coro, 'close', None)
			if close is not None:
				with suppress(Exception):
					close()
			raise RuntimeError(f'任务表已停止接受新登记（app={self.app_id} lifecycle={self.lifecycle_id}）')

		from backend.infra import lease as lease_infra
		resource_token = None
		try:
			if lease_infra.has_binding():
				resource_token = lease_infra.bind(lease_infra.current_lease(), getattr(self, 'operations', None), 'task')
			task = asyncio.create_task(coro)
		except BaseException:
			coro.close()
			raise
		finally:
			if resource_token is not None:
				lease_infra.unbind(resource_token)
		self.tasks.add(task)
		if label:
			self.labels[task] = label
		task.add_done_callback(self._on_done)
		return task

	def _on_done(self, task) -> None:
		"""完成时注销并观察异常（不把失败留给 GC 报「exception was never retrieved」）。"""
		self.tasks.discard(task)
		self.labels.pop(task, None)
		if task.cancelled():
			return
		exc = task.exception()
		if exc is not None:
			self.errors.append(exc)
			print(f'[TASKS] 受管任务异常（app={self.app_id}）: {exc!r}')

	def snapshot(self) -> list:
		"""当前未结束任务的快照（诊断用）。"""
		return [t for t in list(self.tasks) if not t.done()]

	def labels_of(self, tasks=None) -> list:
		"""给定任务集合（缺省全部登记）的标签列表（「每轮调度恰一次」的核对点）。"""
		items = self.tasks if tasks is None else tasks
		return [self.labels.get(t, '') for t in items]

	def begin_stop(self) -> None:
		"""停止接受新登记（关闭的第一步）。"""
		self.accepting = False

	async def close(self) -> None:
		"""停止接受新登记，然后取消并等待本表内仍未完成的任务。

		只收束**已登记**的任务。取消不是「线程请求已结束」的证据（那属于 PY-07/R06），
		这里只承诺「登记过的任务会结束」。
		"""
		self.begin_stop()
		self.closed = True
		pending = self.snapshot()
		for task in pending:
			task.cancel()
		if pending:
			with suppress(asyncio.CancelledError):
				await asyncio.gather(*pending, return_exceptions=True)
		# 取消后仍可能有已排定但未执行的 done_callback：让它们跑完，集合才真的清空。
		await asyncio.sleep(0)


def build_default_deps() -> AppDeps:
	"""从**显式解析的默认配置**与进程环境拼出生产依赖。

	这是「默认入口取得原默认值」的边界（R05.1 第 2 条 / R11-a）：`.env` 的加载、
	环境优先级解析与兼容名字绑定都在 `backend.config` 的显式边界里完成，本函数
	调用 `load_default_config_boundary()` 取一次结果，不读磁盘上的业务数据文件。
	显式 `AppDeps` 的调用方**不经过**本函数。
	"""
	from backend import config as cfg

	conf = cfg.load_default_config_boundary()
	username, password = auth_service.load_credentials()
	return AppDeps(
		data_dir=conf.data_dir,
		auth_username=username,
		auth_password=password,
		frontend_dist=conf.frontend_dist,
		legacy_index=conf.legacy_index,
		local_proxy=conf.local_proxy,
	)


def create_app(deps: AppDeps, register_routes: Callable[[FastAPI], None] | None = None) -> FastAPI:
	"""创建并组装一个 FastAPI 应用。

	参数：
	  - `deps`：依赖集合。数据根、鉴权、任务表、startup 都从这里取。**不回读 `.env`**。
	  - `register_routes`：组合层注入的路由注册函数（入口传它自己的
	    `_register_routes`，把全部已暂存路由注册到**同一个 app** 上）。
	    不注入时只组装框架与鉴权路由，用于工厂自身的用例。

	组装阶段不做的事：不发上游请求、不启动调度器、不读 `.env`、不登记任务。
	"""
	runtime = runtime_mod.build_runtime(deps)
	# 第二阶段收尾：把该 app 的域服务/路径依赖接到**它自己**的 runtime 上
	# （装配实现只有一份，由组合层经 `AppDeps.service_wiring` 注入）。
	# 不注入 wiring 时（纯工厂用例）各域服务保持 None，取用点显式报错。
	runtime_mod.wire_domain_services(runtime)
	# 基座任务表：`AppDeps.tasks`（组合层传入入口 `_task_registry`）或工厂新建的那一份。
	# 它**不是**某一轮 lifespan 的取消范围，而是「未进入生命周期时」`_spawn` 的回退目标
	# （导入期调用、纯工厂用例）。每轮 lifespan 会在 `_acquire_round_lease` 里换成本轮
	# 自己的任务表；退出时收束的必须是**本轮**那一份，不能是这里捕获的基座表 ——
	# 否则本轮登记的任务不会被取消，而基座表会被永久关闭（下一轮/下一次 `_spawn`
	# 直接 `任务表已停止接受新登记`）。
	base_registry = runtime.tasks
	if deps.keys_service is not None:
		runtime.keys = deps.keys_service

	@asynccontextmanager
	async def _lifespan(_app: FastAPI):
		# Acquire before startup can read/write or schedule work. A failed acquisition
		# does not enter this round's cleanup and cannot disturb an existing owner.
		data_lock = DataDirectoryLock.acquire(runtime.paths.root())
		# ── 进入：资源取得 + startup，**都在清理保护区内** ──────────────────
		# 半启动失败/取消也必须释放已取得的东西（租约 + 本轮任务表）。
		lease = None
		token = None
		round_registry = base_registry
		try:
			lease = _acquire_round_lease(runtime)
			# 本轮任务表由 `_acquire_round_lease` 建出并挂回 `runtime.tasks`；
			# 收束与 `app.state` 都用**这一份**（见 base_registry 的说明）。
			round_registry = runtime.tasks
			_prepare_round(runtime, lease)
			token = runtime_mod.activate(runtime)
			_app.state.runtime = runtime
			_app.state.task_registry = round_registry
			_app.state.operation_registry = runtime.operations
			_app.state.resource_lease = lease
			if deps.startup is not None:
				deps.startup_calls.append(deps.startup)
				await deps.startup()
			yield
		finally:
			# ── 退出：固定顺序（§R06.4，不可交换）──────────────────────────
			# 1) 停止新业务：先关操作登记（拒绝新的资源提交），再收束受管协程；
			# 2) 收尾运行态并 flush 已确认观测（宿主钩子）；
			# 3) 等本轮 raw Futures 真正结束、认领可确认的完成结果；
			# 4) touched 操作恢复 original（业务路径自己的 finally 已恢复；未恢复的由
			#    租约释放按 RestorePlan 移交进程级协调者）；
			# 5) 释放本轮资源租约（非最后租约不全局回收）。
			#
			# 三个步骤**互不跳过**（计划 §R05.4 第 7 条）：任务表收束抛错时仍必须做
			# flush 与资源移交；flush 抛错时仍必须释放租约。保留原始异常，资源不泄漏。
			close_error = None
			runtime.operations.begin_stop()  # §R06.4 第 1 条：先停提交入口
			if lease is not None:
				lease.begin_stop()
			try:
				# 租约没取到（半启动第一步就失败）时没有本轮任务表，绝不能关基座表。
				if lease is not None:
					await round_registry.close()
			except BaseException as e:
				close_error = e
			try:
				try:
					if deps.shutdown is not None:
						result = deps.shutdown()
						if isawaitable(result):
							await result
				finally:
					# 宿主钩子抛错也必须释放资源：否则 32 个上游线程与全部 Session 会留到进程结束。
					# 注册表清理失败同样不能跳过 flush / 资源移交（shutdown 在上面的 finally 之前
					# 已经跑过；这里只保证 release 一定被执行）。
					if lease is not None:
						await _release_round_lease(runtime, lease)
			finally:
				# A timed-out lease can keep persisting from a cleanup thread after
				# lifespan returns. Transfer the data lock with that responsibility.
				job = lease.handoff_context.get('release_job') if lease is not None else None
				if job is not None and not job.completion.done():
					data_lock.release_after(job.completion)
				else:
					data_lock.close()
				if token is not None:
					runtime_mod.deactivate(token)
					# 退出后当前轮次不再指向已关闭的租约/任务表。
					_app.state.resource_lease = None
					# 本轮任务表已关闭，不能再被后续 `_spawn` 当成登记目标：
					# `runtime.tasks` 与 `app.state.task_registry` 都回到基座表
					# （与 `_spawn` 未激活 runtime 时的回退目标一致）。
					runtime.tasks = base_registry
					_app.state.task_registry = base_registry
				# 任务表收束失败不能静默：flush 与资源移交都做完了再重抛原异常。
				if close_error is not None:
					raise close_error

	application = FastAPI(title='New API Balance Manager', lifespan=_lifespan)
	application.state.app_deps = deps
	application.state.data_dir = runtime.data_dir
	application.state.paths = runtime.paths
	application.state.runtime = runtime
	# 静态资源根与代理诊断参数：组合层注入的现读取用点（R04-f）。
	# 缺省时退回构造时的快照，保证纯工厂用例（不注入取用点）行为不变。
	application.state.static_sources = deps.static_sources or (
		lambda: (runtime.frontend_dist, runtime.legacy_index)
	)
	application.state.proxy_info_sources = deps.proxy_info_sources or (
		lambda: {'proxy': runtime.local_proxy, 'mihomo_group': '', 'mihomo_config': None}
	)
	# 登录态：注入同一个 dict 就不分裂；否则新建。
	application.state.active_tokens = deps.auth_tokens if deps.auth_tokens is not None else {}
	# 未进入生命周期时指向基座表；每轮 lifespan 进入后换成该轮自己的那一份。
	application.state.task_registry = base_registry
	application.state.operation_registry = runtime.operations
	application.state.resource_lease = None  # 进入 lifespan 后指向本轮租约
	application.state.auth_username = deps.auth_username
	application.state.auth_password = deps.auth_password
	# 凭据的取用点：有 credential_source 就走它（每次都重新求值），否则用注入的快照。
	application.state.credential_source = deps.credential_source
	# 密钥服务实例（R04-d）：三条 /api/keys/* 路由直接调它的实例方法。
	application.state.keys_service = runtime.keys

	# 鉴权路由与中间件必须装在**同一个 app** 上。
	# 中间件不能靠 include_router 接入，必须显式安装，否则组装出的 app 是个无鉴权的公开接口。
	application.middleware('http')(auth_api.auth_middleware)
	application.include_router(auth_api.router)
	# 请求级 runtime 绑定：`contextvars` 是**按 task 复制**的，lifespan 协程里 `activate()`
	# 只作用于那个协程自身，请求在**另一个 task** 里跑，读到的仍是未激活的值。所以每个请求
	# 进入时必须重新绑定本 app 的 runtime，处理函数里的 `_runtime()` 才解析到**这个 app**
	# 的路径/服务 —— 两个不同 `data_dir` 的 app 各自读写各自的文件（S03 的修复点）。
	# 顺序：`add_middleware` 是**后进先出**，这条最后注册因而最外层，早于鉴权中间件生效，
	# 使鉴权读到的 `active_tokens` 也来自同一个 app。
	application.middleware('http')(_bind_runtime_middleware(runtime))

	if register_routes is not None:
		register_routes(application)

	return application


def _bind_runtime_middleware(runtime):
	"""返回把当前 app 的 runtime 绑定到请求上下文的 ASGI 中间件（R05.1）。

	用 `contextvars.Token` 复位，请求结束（含异常/取消）后不留残留绑定。
	"""

	async def _bind_runtime(request, call_next):
		token = runtime_mod.activate(runtime)
		try:
			return await call_next(request)
		finally:
			runtime_mod.deactivate(token)

	return _bind_runtime


# ── 每轮 lifespan 的租约与任务表（R05.1/R05.3）───────────────────────────────
# 轮次计数是**进程级**的（诊断用），但每轮的 lease / lifecycle_id / 任务表都是新的。


def _acquire_round_lease(runtime) -> object:
	"""为本轮 lifespan 取一个共享资源租约（§R06.3 的 `acquire(app_id, lifecycle_id)`）。"""
	from backend.infra import lease as lease_infra

	runtime.round += 1
	lease = lease_infra.acquire(runtime.app_id, f'{runtime.app_id}-r{runtime.round}')
	runtime.lease = lease
	runtime.lifecycle_id = lease.lifecycle_id
	runtime.keys.lease = lease
	runtime.operations = runtime_mod.operations_infra.OperationRegistry(runtime.app_id, lease.lifecycle_id)
	lease.registry = runtime.operations
	# 本轮任务表：新建一份，旧轮次的任务集合不参与本轮取消范围（§R05.1）。
	registry = TaskRegistry(app_id=runtime.app_id, lifecycle_id=lease.lifecycle_id)
	runtime.tasks = registry
	return lease


def _prepare_round(runtime, lease) -> None:
	"""把本轮的 runtime 重新挂回该 app 的组装对象（每轮都是同一 app 的新一轮）。"""
	runtime.tasks.operations = runtime.operations


async def _release_round_lease(runtime, lease) -> dict:
	"""释放本轮租约；**非最后租约不全局回收**（§R06.3/§R06.4）。

	超时（仍有 raw Future 在途）时把收尾移交进程级 CleanupCoordinator：把本轮的
	completion ledger、同步持久化能力、RestorePlan 与释放责任一起交出去（§R06.5.1）。
	移交的**是这一轮的 run token 前缀**，因此不会顺手提交别的轮次。

	释放后必须把该 app 的 runtime 与服务实例上的租约引用**清掉**：否则这一轮结束后
	（例如测试用 `async with lifespan` 跑完一轮），服务仍指向那个已 `accepting=False`
	的租约，后续调用一律抛 `ResourceLeaseClosed`。清掉后 `current_lease()` 会回落到
	进程默认租约（下一轮 lifespan 再取新的）。
	"""
	from backend.infra import lease as lease_infra

	committer = getattr(runtime, 'observations', None)
	if committer is not None:
		# 超时移交的收尾上下文挂在租约上（§R06.5.1）：`release` 的既有签名保持不变，
		# 超时时 `handoff_timeout` 会取它把 ledger/持久化能力/恢复责任一起强引用过去。
		# 经 `handoff_context()` 取整份责任集合：除 ledger/persist/validate/flush 外还带
		# `persist_prefix`（本轮 run token 前缀），延后清理因此只提交**本轮**登记项，
		# 不会顺手提交别的轮次（§R14 / §R12 第 5 条）。
		lease.handoff_context.update(committer.handoff_context())
	try:
		return await lease_infra.release(lease)
	finally:
		# Retain the closed handle so direct service calls cannot fall back to a live default lease.
		if runtime.provider_bound and runtime.keys.lease is lease:
			# Only the default module's standalone compatibility calls may reacquire.
			runtime.keys.lease = None
