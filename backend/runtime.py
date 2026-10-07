"""一个 app 的运行时装配（R05.1/R05.2）：配置、路径、仓储、服务、任务表、资源租约。

本模块是 S03 的正题：迁移前 `AppDeps.data_dir` 只是「记录/测试断言用」的字段，
真实读写路径来自 `backend.config` 的模块级常量与组合层（入口）的模块级名字 ——
两个 app 用不同 `data_dir` 仍然读写同一批文件，任务也登记在同一个默认入口 registry 上。

## 三个阶段（计划 §R05.1）

| 阶段 | 做什么 | 不做什么 |
| --- | --- | --- |
| **import** | 只定义类型/函数 | 不读用户配置、不生成密码、不建线程池、不调度、不发请求 |
| **create_app** | 解析配置、建路径/仓储/服务/路由 | 显式 `AppDeps` 时**不回读真实 `.env`**、不进生命周期、不登记任务 |
| **lifespan** | 取资源租约、加载状态/缓存、启动原有工作 | 不在退出前释放资源（R06 的取消/移交语义） |

`build_runtime(deps)` 是 create_app 的第二阶段：它把 `AppDeps` 变成**真正被路由读写的
那一份路径**（`PathBinder` + 按 app 构造的仓储/服务），并挂到 `app.state.runtime`。
`current_runtime()` 返回当前 app 的 runtime；取用点（组合层入口的兼容访问器与各域服务
依赖）都经它解析，因此**同一个 `_register_routes` 注册到不同 app 上时读写各自的数据根**。

## 两条路径来源，同一套取用点

`PathBinder` 有两种构造方式，取用点完全相同：

1. `PathBinder.from_root(data_dir)`（**显式 AppDeps 用**）：11 个业务文件名 + 站点文件
   全部由该根推导，**冻结**在 binder 上。两个 `data_dir` 不同的 app 因此拿到两套
   互不相干的文件路径 —— 这就是 S03 的修复。
2. `PathBinder.from_providers(root_provider, providers)`（**组合层默认入口用**）：每个路径
   是一个零参回调，现读组合层的模块级名字。既有 `monkeypatch.setattr(bs, 'CONFIG_FILE', ...)`
   因此继续拦截真实读写（默认 app 就是「现读入口名字」的那一个 app）。

**不存在「先用全局根算 Path 再冒充注入」**：路由读的路径永远来自当前 runtime 的 binder。

## 为什么用 contextvar 而不是模块级全局

计划 §R05.1 要求「每轮 lifespan 有独立 lifecycle_id/任务表/资源句柄；路由取得当前轮次，
不捕获上一轮已关闭租约」。asyncio 的每个 task 会复制创建时的 context，因此：

- 在 lifespan 的 task 里 `set` 的 runtime，同一条 task 链（含它派生的协程）能看到；
- 另一个 app 在自己的 lifespan task 里 `set` 自己的 runtime，互不覆盖；
- 请求处理在中间件里按 `request.app.state.runtime` 显式激活，因此**每个 app 的请求
  看到的一定是它自己那份 runtime**（哪怕两个 app 同时在跑）。

这与「模块级全局 `_current`」的关键差别：后者在 A、B 两个 app 同时跑时会被最后进入
生命周期的那一个覆盖（正是 S03 的形态）。

## 服务装配由组合层提供

`wire_domain_services(runtime)` 调用 `runtime.service_wiring(runtime)` —— 装配实现
**只有一份**，在组合层（入口 `balance_server`）：它按传入的 runtime 决定各域依赖指向
「本 app 的路径/仓储/服务」还是「入口的兼容名字」。这样不存在「backend 里再抄一份
生产组装」的第二实现（R04-a 反复警告的形态）。

未注入 wiring 时（纯工厂用例、不注册业务路由）各域服务保持 None，取用点会抛明确错误，
**不静默回退到某个隐式全局**。
"""

import asyncio
import contextvars
from dataclasses import dataclass
from pathlib import Path

from backend.infra import lease as lease_infra
from backend.infra import operations as operations_infra
from backend.providers import context as provider_context
from backend.storage.paths import DataPaths, site_accounts_path, site_state_path

# 一个 app 的固定业务文件名（R01 清单；与 DataPaths 的属性一一对应）。
FILE_KEYS = (
	'config_file',
	'new_accounts_file',
	'agentrouter_accounts_file',
	'usage_file',
	'checkin_state_file',
	'anyrouter_checkin_state_file',
	'checkin_settings_file',
	'keys_cache_file',
	'agentrouter_sessions_file',
	'sites_file',
	'health_file',
)

# ── 当前 runtime（每轮 lifespan / 每个 app 独立）─────────────────────────────
_current: contextvars.ContextVar = contextvars.ContextVar('backend_runtime_current', default=None)


def current_runtime():
	"""当前 app 的 runtime；未激活时返回 None。"""
	return _current.get()


def require_runtime():
	"""当前 app 的 runtime；没有时抛明确错误（不静默回退到某个隐式全局）。"""
	runtime = _current.get()
	if runtime is None:
		raise RuntimeError('当前没有激活的 app runtime：请先进入该 app 的 lifespan（backend.app.create_app）')
	return runtime


def activate(runtime) -> contextvars.Token:
	"""把 runtime 设为当前（lifespan 进入 / 每个请求进入时）。"""
	return (
		_current.set(runtime),
		lease_infra.bind(runtime.lease, runtime.operations),
		provider_context.bind_status_cache(runtime.provider_status_cache),
	)


def deactivate(token: contextvars.Token) -> None:
	"""复位到 activate 之前的值。"""
	context_token, resource_token, cache_token = token
	provider_context.unbind_status_cache(cache_token)
	lease_infra.unbind(resource_token)
	_current.reset(context_token)


def current_service(attr: str):
	"""当前 runtime 上该 app 的某个域服务实例；没有激活 runtime 时返回 None。

	各域模块的 `service_of()` 与组合层取用点用它把「模块默认实例」换成**当前 app 的**
	服务实例：路由经工厂的请求级中间件激活本 app 的 runtime 后，取用点自然落到该 app
	的服务上；未激活时（纯单测、导入期、兼容转发）保持原行为（模块默认实例）。

	默认入口 app 的 runtime 由 `_wire_runtime_services` 显式指向**模块默认实例**
	（路径 provider 本来就指向模块级兼容名字，两者等价），因此取用点在两种情形下
	指向同一个对象，既有夹具的 `reset_cache()` / 按名替换仍精确作用在唯一那份缓存上。
	"""
	runtime = _current.get()
	if runtime is None:
		return None
	return getattr(runtime, attr, None)


def current_observations():
	"""当前 runtime 的确认提交点（§R06.1）；未激活时返回 None。"""
	return current_service('observations')


def current_cleanup():
	"""当前 runtime 的收尾登记能力（§R06.5）：ledger / persist / validate / restore_plans。

	返回一个 dict（未激活时为 None）；组合层在 lifespan 退出时用它把「超时仍未结束」的
	责任交给进程级 CleanupCoordinator。
	"""
	runtime = _current.get()
	if runtime is None:
		return None
	committer = getattr(runtime, 'observations', None)
	if committer is None:
		return None
	return {
		'app_id': runtime.app_id,
		'lifecycle_id': runtime.lifecycle_id,
		'ledger': committer.ledger,
		'persist': committer.commit,
		'validate': getattr(committer, '_validate', None),
		'flush': committer.flush,
	}


class PathBinder:
	"""一个 app 的路径绑定：11 个业务文件 + 站点账号/状态文件。

	`root` 显式持有该 app 的数据根（不做「模块默认根」回退）；站点路径由
	`site_accounts_path` / `site_state_path` 用**这个根**现算，因此自定义文件名与
	「按站点 id 生成默认名」的既有规则逐字保留。
	"""

	__slots__ = ('_root', '_files', '_providers')

	def __init__(self, root, *, files=None, providers=None):
		self._root = root
		self._files = dict(files or {})
		self._providers = dict(providers or {})

	@classmethod
	def from_root(cls, data_dir) -> 'PathBinder':
		"""按**显式数据根**冻结全部路径（显式 AppDeps 的路径来源）。"""
		paths = DataPaths.from_root(data_dir)
		files = {key: getattr(paths, key) for key in FILE_KEYS}
		return cls(paths.root, files=files)

	@classmethod
	def from_providers(cls, root_provider, providers) -> 'PathBinder':
		"""按组合层注入的**现读回调**构造（默认入口的路径来源，patch 仍生效）。"""
		return cls(root_provider, providers=providers)

	# ── 取用点 ──────────────────────────────────────────────────────────────

	def root(self) -> Path:
		"""该 app 的数据根（现读；显式根就是冻结值）。"""
		return Path(self._root() if callable(self._root) else self._root)

	def get(self, name: str) -> Path:
		"""按名字取业务文件路径（provider 优先，否则冻结值）。"""
		if name in self._providers:
			return Path(self._providers[name]())
		return Path(self._files[name])

	def site_accounts(self, site) -> Path:
		"""站点账号文件路径（显式传该 app 的根）。"""
		return site_accounts_path(site, data_dir=self.root())

	def site_state(self, site) -> Path:
		"""站点签到状态文件路径（显式传该 app 的根）。"""
		return site_state_path(site, data_dir=self.root())

	def __getattr__(self, name):
		if name in FILE_KEYS:
			return self.get(name)
		raise AttributeError(name)

	def __repr__(self) -> str:  # pragma: no cover - 诊断用
		return f'PathBinder(root={self.root()})'


@dataclass
class AppRuntime:
	"""一个 app 的运行态与依赖，包含每轮生命周期的资源句柄。

	字段分三层，全部由 `build_runtime` 按**该 app 的 data_dir / providers** 建出：

	1. **配置与路径**：`data_dir` / `paths`（`PathBinder`）；
	2. **仓储与服务**：settings/accounts/sites 仓储、usage/health/keys 服务；
	3. **运行态**：`tasks`（受管协程）、`operations`（请求内资源操作）、`lease`
	   （共享资源租约，lifespan 进入时取、退出时释放）。

	`lifecycle_id` 每轮 lifespan 唯一，`lease.session_scope` 因此每轮都不同，
	Session cookie jar 不跨轮复用。显式 WAF/Turnstile 缓存归 app 所有，按 TTL 失效。
	"""

	app_id: str
	data_dir: Path
	paths: PathBinder
	frontend_dist: Path
	legacy_index: Path
	local_proxy: str
	auth_username: str
	auth_password: str
	# 仓储（按 app 路径绑定）
	sites: object
	accounts: object
	settings: object
	# 服务（按 app 路径绑定；状态在实例字段上）
	usage: object
	health: object
	keys: object
	# 运行态
	tasks: object
	operations: operations_infra.OperationRegistry
	# WAF / Turnstile 在同一 app 内共享；兼容默认 app 复用模块默认缓存与锁。
	provider_status_cache: dict
	provider_waf_lock: asyncio.Lock
	lease: lease_infra.ResourceLease | None = None
	lifecycle_id: str = ''
	round: int = 0
	# 各域服务实例（R04-e 的 Service 对象；由 `wire_domain_services` 按本 runtime 注入依赖）
	checkin_service: object | None = None
	query_service: object | None = None
	monitor_service: object | None = None
	usage_schedule_service: object | None = None
	# 确认提交点（R06.1）：受锁保护的领域观测合并 + 认领标记防重复记账
	observations: object | None = None
	# 静态资源与代理诊断参数的取用点（R04-f）
	static_sources: object | None = None
	proxy_info_sources: object | None = None
	# 路径/服务绑定是否来自组合层兼容 provider（诊断用）
	provider_bound: bool = False
	# 组合层注入的服务组装回调（唯一一份装配实现，见模块文档）
	service_wiring: object | None = None

	def root(self) -> Path:
		"""该 app 的数据根（唯一权威值，不读任何模块级默认根）。"""
		return self.paths.root()

	# ── 路径取用点（仓储/服务需要的显式根）──────────────────────────────────

	def config_file(self) -> Path:
		return self.paths.config_file

	def new_accounts_file(self) -> Path:
		return self.paths.new_accounts_file

	def agentrouter_accounts_file(self) -> Path:
		return self.paths.agentrouter_accounts_file

	def usage_file(self) -> Path:
		return self.paths.usage_file

	def checkin_state_file(self) -> Path:
		return self.paths.checkin_state_file

	def anyrouter_checkin_state_file(self) -> Path:
		return self.paths.anyrouter_checkin_state_file

	def checkin_settings_file(self) -> Path:
		return self.paths.checkin_settings_file

	def keys_cache_file(self) -> Path:
		return self.paths.keys_cache_file

	def agentrouter_sessions_file(self) -> Path:
		return self.paths.agentrouter_sessions_file

	def sites_file(self) -> Path:
		return self.paths.sites_file

	def health_file(self) -> Path:
		return self.paths.health_file


def build_runtime(deps) -> AppRuntime:
	"""按 `AppDeps` 建一个 app 的 runtime（create_app 的第二阶段）。

	**只从 deps 取值**：显式 `AppDeps` 时不读 `.env`、不读模块级路径常量、不建线程池、
	不登记任务、不加载任何业务数据文件。所有路径由 `AppDeps.path_providers`（组合层
	注入的现读回调）或 `DataPaths.from_root(deps.data_dir)`（显式根）推出。
	"""
	from backend import app as app_factory  # 惰性：避免 app.py ← runtime.py 的导入环
	from backend import config as cfg
	from backend import upstream
	from backend.repositories import accounts as accounts_repo
	from backend.repositories import settings as settings_repo
	from backend.repositories import sites as sites_repo
	from backend.services import health as health_service
	from backend.services import keys as keys_service
	from backend.services import observations as observations_service
	from backend.services import usage as usage_service

	upstream.validate_provider_contexts()
	providers = getattr(deps, 'path_providers', None)
	if providers:
		binder = PathBinder.from_providers(
			providers.get('DATA_DIR', lambda: deps.data_dir),
			{k: v for k, v in providers.items() if k in FILE_KEYS},
		)
		provider_bound = True
	else:
		binder = PathBinder.from_root(deps.data_dir)
		provider_bound = False

	sites = sites_repo.SitesRepository(
		data_dir=lambda: binder.root(),
		sites_file=lambda: binder.sites_file,
		seed=lambda: cfg.NEWAPI_SEED_SITES,
	)
	accounts = accounts_repo.AccountsRepository(
		new_accounts_file=lambda: binder.new_accounts_file,
		agentrouter_accounts_file=lambda: binder.agentrouter_accounts_file,
		config_file=lambda: binder.config_file,
	)
	settings = settings_repo.SettingsRepository(
		config_file=lambda: binder.config_file,
		checkin_settings_file=lambda: binder.checkin_settings_file,
	)
	usage = usage_service.UsageService(lambda: binder.usage_file)
	health = health_service.HealthService(lambda: binder.health_file)
	keys = keys_service.KeysService(cache_path=lambda: binder.keys_cache_file)

	tasks = deps.tasks if deps.tasks is not None else app_factory.TaskRegistry(app_id=deps.app_id)
	return AppRuntime(
		app_id=deps.app_id or 'app',
		data_dir=binder.root(),
		paths=binder,
		frontend_dist=Path(deps.frontend_dist),
		legacy_index=Path(deps.legacy_index),
		local_proxy=deps.local_proxy,
		auth_username=deps.auth_username,
		auth_password=deps.auth_password,
		sites=sites,
		accounts=accounts,
		settings=settings,
		usage=usage,
		health=health,
		keys=keys,
		tasks=tasks,
		operations=operations_infra.OperationRegistry(app_id=deps.app_id or 'app'),
		provider_status_cache=upstream.waf_cache if provider_bound else {},
		provider_waf_lock=upstream._waf_lock if provider_bound else asyncio.Lock(),
		observations=observations_service.ObservationCommitter(app_id=deps.app_id or 'app'),
		static_sources=deps.static_sources,
		proxy_info_sources=deps.proxy_info_sources,
		provider_bound=provider_bound,
		service_wiring=getattr(deps, 'service_wiring', None),
	)


def wire_domain_services(runtime: AppRuntime) -> AppRuntime:
	"""给 runtime 装配各域服务实例（唯一实现由组合层经 `service_wiring` 注入）。

	未注入 wiring 时各域服务保持 None（纯工厂用例：不注册业务路由，也就不会取用它们）；
	取用点会抛明确错误，不静默回退到隐式全局。
	"""
	wiring = runtime.service_wiring
	if wiring is not None:
		wiring(runtime)
	return runtime
