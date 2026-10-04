"""签到编排、确认与续期的唯一实现模块（PY-05；R04-e 迁实例）。

本模块持有 PY-05 的 19 条签到相关路由与其背后的**三个编排**、**三套状态机访问器**与
**受管任务登记**。迁移前这些实现全部留在入口 `balance_server.py`，本模块接手实现，
入口只保留同名兼容转发（compat forwarders）。

## 依赖方向（R04-e：实例依赖，不再回读入口模块）

本模块**不反向 import 入口**，也**不再持有入口模块对象**（R04-e 删除 `_owner` /
`install` / `_mod` / `_name` / `_call`）。签到域的依赖与三套状态机都挂在**服务实例**上：

- `CheckinService`（本模块）：实例字段 `checkin_state`（AgentRouter）、
  `anyrouter_state`（AnyRouter）、`newapi_states`（通用站点容器）、`settings`
  （签到设置内存字典）—— 迁移前它们是入口模块级对象。**这是 S06 的正题**：
  入口不再有独立业务状态，状态字典的对象由服务创建、由服务按 id 惰性分片。
- `CheckinDeps`（本模块）：显式命名的依赖集合，由组合层（入口组装块
  `_build_checkin_deps()`）注入。**每个字段都是零参可调用对象，返回「当前」的值/
  函数对象**，与迁移前的 `_name(name)` 逐字同义；函数型名字在调用点写
  `deps.<名字>()(…)`。因此既有测试对入口名字（`sign_in_login`、`newapi_request`、
  `_spawn`、`datetime`、`_site_or_error` …）的 monkeypatch 仍然拦截真实调用链。

`default_service()` 返回模块默认实例（当前组合层使用的那个 app 的服务）；
模块级实现函数都接受可选的 `service=` 参数，R05 的按 app 组装会传自己的实例。

## 三套状态机的权威持有方

| 状态机 | 状态字段（服务实例） | 持久化文件 | 恢复函数 |
| --- | --- | --- | --- |
| AgentRouter（Login） | `service.checkin_state` | `checkin_state.json`（注入路径） | `load_checkin_state` |
| AnyRouter（cookie） | `service.anyrouter_state` | `anyrouter_checkin_state.json`（注入路径） | `load_anyrouter_checkin_state` |
| 通用站点 | `service.newapi_states[site.id]` | 各站点 `state_path()` | `load_newapi_checkin_state` |

字典对象由服务实例创建（入口不再有同名别名），本模块就地读写、绝不重绑；
三套状态机的**通用操作**（日志/持久化/恢复）在 `backend.services.checkin_state`。

## 任务句柄与「历史结果分离」

任务句柄写在状态字典的 `'task'` 键上，登记走注入的 `_spawn`（即工厂 `TaskRegistry`）。
`_checkin_save` 落盘时剔除 `task`；`_checkin_load` 恢复时强制复位
`running`/`task`/`current`/`next_at`。因此**重启后运行态清零、历史结果保留**。

`status: "manual"`（需浏览器验证）与 `trigger: "manual"`（用户手动触发）是两个不同字段，
本模块不混用；`running` 是批次字段，不是第六个账号结果状态。
"""

import asyncio
import contextlib

from backend import config as cfg
from backend.infra.ledger import Observation
from backend.models import (
	NewapiAccountItem,
	NewapiSite,
	SiteCheckinConfirmation,
	SiteCheckinSyncRequest,
	SiteCookieCheckinRequest,
	TokenQueryRequest,
)
from backend.services import checkin_state as checkin_state_service

# 通用站点与 anyrouter 并发的默认值。站点自己配了 concurrency 就用站点的（既有契约，未改）。
NEWAPI_CONCURRENCY = cfg.NEWAPI_CONCURRENCY
ANYROUTER_CONCURRENCY = cfg.ANYROUTER_CONCURRENCY

# 文件路径常量：与 backend.config 同值。保留模块级名字，供测试夹具自动隔离
# （conftest 靠「模块里存在同名 Path 属性」重定向；这里指向同一路径值）。
# 服务实例的实际读写路径经注入依赖现读这些名字（见 `_build_checkin_deps`）。
CHECKIN_STATE_FILE = cfg.CHECKIN_STATE_FILE
CHECKIN_SETTINGS_FILE = cfg.CHECKIN_SETTINGS_FILE
ANYROUTER_CHECKIN_STATE_FILE = cfg.ANYROUTER_CHECKIN_STATE_FILE


def _blank_state() -> dict:
	"""AgentRouter 签到状态骨架（字段与迁移前入口模块级 dict 逐字一致）。"""
	return {
		'running': False,  # 是否正在执行签到流程
		'task': None,  # asyncio.Task
		'date': None,  # 本轮签到所属日期 YYYY-MM-DD
		'started_at': None,  # 本轮开始时间
		'finished_at': None,  # 本轮结束时间
		'trigger': None,  # 触发方式：manual / auto
		'mode': None,  # 本轮模式：slow（默认，逐个间隔签）/ fast（出口轮换批量签）
		'total': 0,  # 账号总数
		'done': 0,  # 已处理数（含成功/失败）
		'order': [],  # 本轮随机顺序的账号名
		'current': None,  # 当前正在签到的账号名
		'next_at': None,  # 下一个账号预计签到时间
		'accounts': {},  # name -> {status: pending|signed|already|failed, message, time}
		'logs': [],  # 最近的签到日志
	}


def _blank_anyrouter_state() -> dict:
	"""AnyRouter（cookie/session 方式）签到状态骨架，与 Login 状态完全独立。"""
	return {
		'running': False,
		'task': None,
		'date': None,
		'started_at': None,
		'finished_at': None,
		'trigger': None,
		'total': 0,
		'signed': 0,
		'already': 0,
		'failed': 0,
		'manual': 0,
		'accounts': {},  # name -> {status: pending|signed|already|failed|manual, message, time}
		'logs': [],
	}


def _blank_settings() -> dict:
	"""签到设置骨架（持久化到 checkin_settings.json）。"""
	return {
		'agentrouter_auto': True,
		'agentrouter_gap_min': 30,  # 缓慢签到模式：账号间隔下限（分钟）
		'agentrouter_gap_max': 60,  # 缓慢签到模式：账号间隔上限（分钟）
		'anyrouter_auto': True,
	}


class CheckinDeps:
	"""签到域的外部依赖集合（组合层注入；字段名与旧入口名字一一对应）。

	**约定：每个字段都是零参可调用对象，返回当前的值/函数对象**，与迁移前的
	`_name('<字段名>')` 逐字同义。函数型名字在调用点写 `deps.<名字>()(…)`。
	入口组装块注入的是 `lambda: <入口名字>`，所以既有 monkeypatch 仍然决定真实行为。

	字段列表 = 本模块读取的全部外部名字（R04-e 的「旧符号 → 新所有者」映射表：
	旧 `_name('X')` / `_call('X', …)` → `deps.X()`）。
	"""

	__slots__ = (
		# 路径与数据根（`_state_file` / `_newapi_state_path` 的注入点）
		'CHECKIN_STATE_FILE', 'ANYROUTER_CHECKIN_STATE_FILE', 'DATA_DIR', 'NewapiSite',
		# 时钟与任务登记
		'datetime', '_spawn', 'checkin_gap_seconds',
		# 账号与站点
		'load_login_accounts', 'load_cookie_accounts', 'load_token_accounts',
		'load_newapi_sites', 'load_newapi_accounts', 'active_newapi_accounts',
		'_site_or_error', '_validate_newapi_accounts', 'save_newapi_sites',
		'load_newapi_checkin_state', 'save_checkin_settings',
		# 上游调用
		'_get_waf_cookies_if_needed', 'sign_in', 'sign_in_with_token', 'sign_in_login',
		'sign_in_newapi', 'newapi_turnstile_status', 'newapi_checkin_info',
		'query_balance_newapi',
		# 记账（用量服务唯一持有方）与轮换
		'record_account_usage', 'flush_usage', '_run_with_rotation', '_sign_in_one',
		'_balances_query_lock', 'seconds_until_midnight',
		# 确认提交点（R06.1）：受锁保护的合并 + 认领标记防重复记账
		'committer',
		# 任务体与启动器（按名现读，测试会整体替换）
		'run_login_checkin', 'run_anyrouter_checkin', 'run_newapi_checkin',
		'start_login_checkin', 'start_anyrouter_checkin', 'start_newapi_checkin',
		# 续期（`_session_expiry_info` / `_session_is_authenticated` 由入口薄包装显式传入
		# `renew_one_cookie`，不进依赖集合）
		'renew_one_cookie', 'save_renewed_sessions',
		# 并发上限
		'ANYROUTER_CONCURRENCY', 'NEWAPI_CONCURRENCY',
		'CHECKIN_MIN_DELAY', 'CHECKIN_MAX_DELAY',
	)

	def __init__(self, **fields):
		for name in self.__slots__:
			setattr(self, name, fields.get(name))


class CheckinService:
	"""一个 app 的签到服务：三套状态机与签到设置的唯一持有方（R04-e）。

	**状态全在实例字段上**（迁移前是入口模块级对象）：两个固定状态字典、一个按
	`site.id` 惰性分片的站点状态容器、一份签到设置内存字典。就地读写、永不重绑，
	因此「谁持有」在对象层面唯一。

	`deps` 是组合层注入的依赖集合；未注入时取用点显式报错（`deps_of()`），
	不静默回退到某个隐式全局。
	"""

	def __init__(self, *, deps=None):
		self.deps = deps
		self.checkin_state: dict = _blank_state()
		self.anyrouter_state: dict = _blank_anyrouter_state()
		self.newapi_states: dict[str, dict] = {}
		self.settings: dict = _blank_settings()

	# ── 路径（注入依赖现读，不读模块级全局）─────────────────────────────────

	def state_file(self, kind: str):
		"""按注入依赖现读状态文件路径（`monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', …)` 生效）。"""
		if kind == 'login':
			return deps_of(self).CHECKIN_STATE_FILE()
		return deps_of(self).ANYROUTER_CHECKIN_STATE_FILE()

	def newapi_state_path(self, site: NewapiSite):
		"""站点状态文件路径。

		数据根按**注入依赖现读**（`DATA_DIR`，R04-b：站点路径必须显式传根），
		并用依赖现读的 `NewapiSite` 类实例上的 `state_path(data_dir=...)`；这使
		`monkeypatch.setattr(bs.NewapiSite, 'state_path', ...)` 仍拦截真实调用链。
		测试夹具把站点模型换成别的类时退回存储层的按路径规则实现。
		"""
		deps = deps_of(self)
		cls = deps.NewapiSite()
		if isinstance(site, cls) and type(site) is cls:
			return site.state_path(data_dir=deps.DATA_DIR())
		# 惰性导入：`backend.storage.paths` 不再持有 `backend.config` 引用，
		# 但保持惰性导入以免导入期绑定与 `tests/test_backend_config.py::fresh_config`
		# 重建 config 的顺序产生意外。
		from backend.storage import paths as storage_paths

		return storage_paths.site_state_path(site, data_dir=deps.DATA_DIR())

	# ── 站点状态分片 ────────────────────────────────────────────────────────

	def newapi_state(self, site: NewapiSite) -> dict:
		"""取（或初始化）某站点的签到状态（容器就地惰性分片，不重绑容器）。"""
		st = self.newapi_states.get(site.id)
		if st is None:
			st = blank_state()
			self.newapi_states[site.id] = st
		return st


# 默认实例（当前组合层使用的 app 服务）。
_default = CheckinService()


def default_service() -> CheckinService:
	"""模块默认服务实例（当前组合层使用的那个 app 的服务）。"""
	return _default


def service_of(service: CheckinService | None = None) -> CheckinService:
	"""取要使用的服务实例：显式传入优先，其次**当前 app runtime**，最后模块默认实例。

	R05.1：路由经工厂的请求级中间件激活本 app 的 runtime，因此请求内取到的是
	**该 app 自己的**签到服务（三套状态机/设置不跨 app 共享）；未激活时（纯单测、
	导入期、兼容转发）保持原行为（模块默认实例）。
	"""
	if service is not None:
		return service
	from backend import runtime as runtime_mod

	current = runtime_mod.current_service('checkin_service')
	return current if current is not None else _default


def configure(deps: CheckinDeps, *, service: CheckinService | None = None) -> CheckinService:
	"""组装时把依赖注入**指定实例**（默认实例）；不写任何模块级全局依赖。"""
	target = service_of(service)
	target.deps = deps
	return target


def deps_of(service: CheckinService | None = None) -> CheckinDeps:
	"""当前生效的依赖集合；未注入时抛明确错误（不静默回退隐式全局）。"""
	deps = service_of(service).deps
	if deps is None:
		raise RuntimeError('backend.checkin 依赖未注入：请先调用 configure(CheckinDeps, service=...)')
	return deps


def blank_state() -> dict:
	"""一个空的签到状态骨架（通用 new-api 站点用）"""
	return checkin_state_service.blank_state()


# 历史名字（PY-05 起的模块私有名）：`docs/reports/PY-05-2026-09-24/py05_probe.py` 按名引用。
# 生产与测试都不再调用；保留是为了不修改历史证据材料。
_blank_checkin_state = blank_state


def _checkin_add_log(st: dict, tag: str, msg: str):
	"""添加签到日志到状态字典，最多保留 100 条"""
	checkin_state_service.add_log(st, tag, msg)


def _checkin_save(st: dict, path, tag: str):
	"""持久化签到状态到文件（排除不可序列化的 task）"""
	checkin_state_service.save(st, path, tag)


def _checkin_load(st: dict, path, tag: str):
	"""服务启动时从文件恢复签到状态，并强制复位运行标记"""
	checkin_state_service.load(st, path, tag)


def _now(service: CheckinService | None = None):
	"""按注入依赖现读 `datetime`（测试用假时钟 patch `bs.datetime` 跨午夜）。"""
	return deps_of(service).datetime().now()


def _datetime_cls(service: CheckinService | None = None):
	"""按注入依赖现读 `datetime` 类（`fromtimestamp` 等类方法用）。"""
	return deps_of(service).datetime()


def _spawn(coro, service: CheckinService | None = None):
	"""按注入依赖现读受管任务登记入口（工厂 TaskRegistry 的唯一写入者）。"""
	return deps_of(service)._spawn()(coro)


def _flush_usage(service: CheckinService | None = None):
	"""按注入依赖现读用量服务的 flush（记账的批次提交点）。"""
	return deps_of(service).flush_usage()()


def _record_usage(provider: str, name: str, used, quota, tier=None, service: CheckinService | None = None):
	return deps_of(service).record_account_usage()(provider, name, used, quota, tier)


def _committer(service: CheckinService | None = None):
	"""当前 app 的确认提交点（§R06.1）；没有时返回 None（纯单测/兼容转发）。"""
	return deps_of(service).committer()


def _begin_confirm_run(label: str, service: CheckinService | None = None) -> None:
	"""开一轮确认（claim id 带轮次 token，轮内去重、轮间互不影响）。"""
	committer = _committer(service)
	if committer is not None:
		committer.begin_run(label)


def _confirm_usage(
	provider: str, name: str, used, quota, *, date: str, identity: str = '', auth: str = '',
	source: str = '', tier=None, service: CheckinService | None = None,
) -> bool:
	"""单项成功点的确认提交（§R06.1）：登记进 completion ledger 并立即合并。

	- 有确认提交点（当前 app 的 `ObservationCommitter`）时：走受锁保护的服务方法，
	  同一 claim 只提交一次 —— 取消后的延后清理因此不会重复记账；
	- 没有（纯单测、兼容转发）时退回既有 `record_account_usage` 注入点，行为不变。

	`used0` 由用量服务在合并时按既有规则确定（当天第一次观测），本函数不参与。
	"""
	committer = _committer(service)
	if committer is None:
		_record_usage(provider, name, used, quota, tier, service=service)
		return True
	observation = Observation(
		provider=provider, name=name, used=used, quota=quota, date=date, tier=tier,
		identity=str(identity or ''), auth=str(auth or ''), source=source or 'checkin',
	)
	return committer.confirm(observation)


def _commit_pending_usage(service: CheckinService | None = None) -> int:
	"""提交本轮尚未被认领的登记项（外层 finally / 延后清理共用；幂等）。"""
	committer = _committer(service)
	if committer is None:
		return 0
	return committer.commit_pending()


def _safe_flush(service: CheckinService | None = None) -> str | None:
	"""提交尚未认领的确认项并落盘；返回失败描述（None = 成功）。

	清理路径专用（§R06.2.4）：某一步失败**不跳过其它责任**，也不顶掉正在传播的原异常；
	失败信息由调用方写进日志与状态字典（明确报告，不静默）。
	"""
	error = None
	try:
		_commit_pending_usage(service)
	except Exception as e:
		error = f'提交已确认项失败：{type(e).__name__}: {e}'
	try:
		_flush_usage(service)
	except Exception as e:
		error = (error + '；' if error else '') + f'用量落盘失败：{type(e).__name__}: {e}'
	return error


def _report_flush_failure(st: dict, svc: CheckinService, error: str | None) -> None:
	"""把清理阶段的落盘失败写进日志与状态字典（明确报告，不静默、不吞原异常）。"""
	if not error:
		return
	print(f'[CHECKIN] 收尾落盘失败（已记录，运行态仍会复位并落盘）: {error}')
	st.setdefault('logs', []).append({
		'time': _now(svc).strftime('%Y-%m-%d %H:%M:%S'),
		'message': f'收尾落盘失败：{error}',
	})


def _cleanup_login_checkin(st: dict, svc: CheckinService, tag: str) -> None:
	"""Login 慢速签到的退出收尾（R06.2 第 2/3/4 条）。

	正常结束、手动停止、被取消都执行；`finished_at` 与 `current`/`next_at` 都在这里复位，
	**落盘一定发生**（迁移前这几行在 try/finally 之外，取消会被跳过，磁盘永远停在
	`running=true` / `finished_at=null`）。

	清理各步互不跳过（§R06.2.4）：flush 抛错时**明确报告**该失败，然后照常复位运行态并
	落盘；原异常（普通异常或 CancelledError）继续向上传播 —— 这里刻意不在 finally 里
	重抛 flush 异常，否则会顶掉正在传播的原异常（取消被伪装成落盘错误）。
	"""
	_report_flush_failure(st, svc, _safe_flush(svc))
	st['running'] = False
	st['current'] = None
	st['next_at'] = None
	st['finished_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	signed = sum(1 for v in st['accounts'].values() if v['status'] in ('signed', 'already'))
	add_checkin_log(f'签到流程结束：{signed}/{st["total"]} 个账号已签到', svc)
	save_checkin_state(svc)


# ── 日志/持久化薄封装（三套状态机各自一份，保持入口同名兼容）──────────────


def add_checkin_log(msg: str, service: CheckinService | None = None):
	_checkin_add_log(service_of(service).checkin_state, 'CHECKIN', msg)


def save_checkin_state(service: CheckinService | None = None):
	"""持久化签到状态到文件"""
	svc = service_of(service)
	_checkin_save(svc.checkin_state, svc.state_file('login'), 'CHECKIN')


def load_checkin_state(service: CheckinService | None = None):
	"""服务启动时从文件恢复签到状态（仅用于前端展示历史进度）"""
	svc = service_of(service)
	_checkin_load(svc.checkin_state, svc.state_file('login'), 'CHECKIN')


def add_anyrouter_checkin_log(msg: str, service: CheckinService | None = None):
	_checkin_add_log(service_of(service).anyrouter_state, 'ANYROUTER', msg)


def save_anyrouter_checkin_state(service: CheckinService | None = None):
	"""持久化 AnyRouter 签到状态"""
	svc = service_of(service)
	_checkin_save(svc.anyrouter_state, svc.state_file('anyrouter'), 'ANYROUTER')


def load_anyrouter_checkin_state(service: CheckinService | None = None):
	"""服务启动时恢复 AnyRouter 签到状态（仅用于前端展示历史进度）"""
	svc = service_of(service)
	_checkin_load(svc.anyrouter_state, svc.state_file('anyrouter'), 'ANYROUTER')


def newapi_state(site: NewapiSite, service: CheckinService | None = None) -> dict:
	"""取（或初始化）某站点的签到状态（服务实例上的惰性分片）。"""
	return service_of(service).newapi_state(site)


def add_newapi_checkin_log(site: NewapiSite, msg: str, service: CheckinService | None = None):
	_checkin_add_log(service_of(service).newapi_state(site), site.id.upper(), msg)


def save_newapi_checkin_state(site: NewapiSite, service: CheckinService | None = None):
	"""持久化签到状态"""
	svc = service_of(service)
	_checkin_save(svc.newapi_state(site), svc.newapi_state_path(site), site.id.upper())


def load_newapi_checkin_state(site: NewapiSite, service: CheckinService | None = None):
	"""服务启动时恢复签到状态（仅用于前端展示历史进度）"""
	svc = service_of(service)
	_checkin_load(svc.newapi_state(site), svc.newapi_state_path(site), site.id.upper())


# ── 通用站点账号的启用口径（注入依赖现读，唯一口径不复制）──────────────────


def active_newapi_accounts(site: NewapiSite, service: CheckinService | None = None) -> list[NewapiAccountItem]:
	"""参与查询/签到/统计的账号：站点禁用则整站为空，否则剔除逐账号禁用的。"""
	return deps_of(service).active_newapi_accounts()(site)


def _load_newapi_accounts(site: NewapiSite, service: CheckinService | None = None) -> list[NewapiAccountItem]:
	"""按注入依赖现读账号加载（测试会 patch `bs.load_newapi_accounts`）。"""
	return deps_of(service).load_newapi_accounts()(site)


def _site_or_error(site_id: str, service: CheckinService | None = None):
	"""按注入依赖现读站点定位（测试会 patch `bs._site_or_error`）。"""
	return deps_of(service)._site_or_error()(site_id)


def _validate_newapi_accounts(accounts, service: CheckinService | None = None) -> None:
	return deps_of(service)._validate_newapi_accounts()(accounts)


# ── 旧桶批量签到的两个纯编排（无状态机，依赖显式传入）────────────────────────
#
# 与其余三条编排不同，这两条**不读状态机**，也不写盘：它们只是「拿 WAF cookie →
# 并发调单个账号签到 → 汇总计数」。因此依赖从调用方（入口兼容层）显式传入，
# 使入口的 `sign_in` / `sign_in_with_token` / `_get_waf_cookies_if_needed` /
# `load_token_accounts` 这些 monkeypatch 目标继续决定真实行为。


async def run_batch_checkin(accounts, work, semaphore_size: int) -> list[dict]:
	"""对一个账号列表并发执行 `work(account)`（信号量限流），保序返回结果。"""
	sem = asyncio.Semaphore(semaphore_size)

	async def _one(acc):
		async with sem:
			return await work(acc)

	return await asyncio.gather(*[_one(a) for a in accounts])


def checkin_summary(results: list[dict]) -> dict:
	"""旧桶批量签到的统一汇总口径：total / success / new_signed。"""
	return {
		'total': len(results),
		'success': sum(1 for r in results if r.get('success')),
		'new_signed': sum(1 for r in results if r.get('success') and not r.get('already_signed')),
	}


# ── AgentRouter（Login）慢速编排 ─────────────────────────────────────────────


def checkin_gap_seconds(service: CheckinService | None = None) -> int:
	"""缓慢签到模式的账号间隔（秒），范围可由前端设置（分钟）。设置坏了就退回默认 30~60 分钟"""
	import random

	deps = deps_of(service)
	try:
		gmin = max(1, int(service_of(service).settings.get('agentrouter_gap_min')))
		gmax = max(gmin, int(service_of(service).settings.get('agentrouter_gap_max')))
	except (TypeError, ValueError):
		return random.randint(deps.CHECKIN_MIN_DELAY(), deps.CHECKIN_MAX_DELAY())
	return random.randint(gmin, gmax) * 60


async def run_login_checkin(trigger: str = 'manual', service: CheckinService | None = None):
	"""执行 Login 账号签到流程：随机顺序，逐个签到，账号之间随机等待 30~60 分钟。

	所有账号都会被签到，可中途停止（设置 checkin_state['running'] = False）。
	"""
	import random
	from collections import deque

	svc = service_of(service)
	deps = deps_of(svc)
	st = svc.checkin_state
	accounts = deps.load_login_accounts()()
	if not accounts:
		add_checkin_log('没有 Login 账号，签到流程结束', svc)
		st['running'] = False
		return

	# 随机打乱顺序，但保证每个账号都会被处理
	order = accounts[:]
	random.shuffle(order)

	today = _now(svc).strftime('%Y-%m-%d')
	_begin_confirm_run('login-slow', svc)
	st['running'] = True
	st['date'] = today
	st['trigger'] = trigger
	st['started_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	st['finished_at'] = None
	st['total'] = len(order)
	st['done'] = 0
	st['order'] = [a.name for a in order]
	st['current'] = None
	st['next_at'] = None
	st['accounts'] = {a.name: {'status': 'pending', 'message': '等待签到', 'time': None} for a in order}
	st['logs'] = []
	add_checkin_log(f'开始签到流程（{trigger}），共 {len(order)} 个账号，随机顺序', svc)
	save_checkin_state(svc)

	# 队列模型：失败的账号排到队尾稍后重试，确保所有账号都签到完。
	# 每次签到之间（含重试）随机等待 30~60 分钟，那时按 IP 的限流早已恢复。

	MAX_ATTEMPTS = 3
	queue = deque((acc, 1) for acc in order)
	processed_any = False

	async def _wait_between():
		"""签到间随机等待，分段睡眠以便及时响应停止"""
		st['current'] = None
		# 按注入依赖现读：既有测试 `monkeypatch.setattr(bs, 'checkin_gap_seconds', ...)`
		# 必须决定真实等待时长（否则是「测试改了名字、实现仍等 30~60 分钟」的空转绿）。
		delay = deps.checkin_gap_seconds()()
		next_time = _now(svc).timestamp() + delay
		st['next_at'] = _datetime_cls(svc).fromtimestamp(next_time).strftime('%Y-%m-%d %H:%M:%S')
		add_checkin_log(f'下一个账号将在 {delay // 60} 分钟后（{st["next_at"]}）签到', svc)
		save_checkin_state(svc)
		for _ in range(delay):
			if not st['running']:
				break
			await asyncio.sleep(1)

	try:
		while queue:
			if not st['running']:
				add_checkin_log('收到停止指令，签到流程中断', svc)
				break

			acc, attempt = queue.popleft()

			# 除第一个账号外，每个账号签到前先等待
			if processed_any:
				await _wait_between()
				if not st['running']:
					add_checkin_log('收到停止指令，签到流程中断', svc)
					break
			processed_any = True

			st['current'] = acc.name
			st['next_at'] = None
			save_checkin_state(svc)

			result = await deps.sign_in_login()(acc)

			ts = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
			if result.get('success'):
				status = 'already' if result.get('already_signed') else 'signed'
				msg = result.get('message', '签到成功')
				# 登录响应里带余额，顺便记录，供前端展示（无需再单独查登录接口）
				st['accounts'][acc.name] = {
					'status': status,
					'message': msg,
					'time': ts,
					'quota': result.get('quota'),
					'used': result.get('used'),
				}
				# 把本次拿到的余额写入今日用量快照（Login 账号余额仅在此处获取，不再单独查登录接口）。
				# **R06.1**：这是单项成功点 —— 立即校验身份/日期并合并，不等整轮结束；
				# claim 标记保证延后清理不会重复记账。
				if result.get('quota') is not None:
					_confirm_usage(
						'agentrouter', acc.name, result.get('used', 0), result.get('quota', 0),
						date=today, identity=acc.name, auth='login', source='login-slow', service=svc,
					)
				add_checkin_log(f'{acc.name}: {msg}', svc)
			else:
				msg = result.get('message', '签到失败')
				if attempt < MAX_ATTEMPTS:
					# 标记为待重试，排到队尾
					queue.append((acc, attempt + 1))
					st['accounts'][acc.name] = {
						'status': 'pending',
						'message': f'{msg}（第 {attempt} 次失败，稍后重试）',
						'time': ts,
					}
					add_checkin_log(f'{acc.name}: {msg} — 已排入重试队列（{attempt}/{MAX_ATTEMPTS}）', svc)
				else:
					st['accounts'][acc.name] = {'status': 'failed', 'message': msg, 'time': ts}
					add_checkin_log(f'{acc.name}: {msg} — 已达最大重试次数，放弃', svc)
			save_checkin_state(svc)
			# 记账的检查点：账号之间可能等 30~60 分钟，成功账号的记账必须在进入长等待前落盘，
			# 不能等数小时后整轮结束。失败账号没有记账，这次 flush 是空操作。
			_flush_usage(svc)
	finally:
		# 退出收尾：正常结束、手动停止、被取消都要落盘并复位运行标记。
		# **R06.2.3**：`finished_at` / `current` / `next_at` 与落盘都在 finally 内 ——
		# 迁移前这几行在 try/finally 之外，取消时会被跳过，磁盘永远停在 running=true
		# （SPEC-S03 的 slow-cancel 缺口：内存 running=false、磁盘 running=true、
		# finished_at=null）。清理各步互不跳过：flush 抛错也仍要复位运行态并落盘。
		_cleanup_login_checkin(st, svc, 'manual')


def start_login_checkin(trigger: str = 'manual', service: CheckinService | None = None) -> bool:
	"""启动签到任务，若已在运行则返回 False。

	任务体按**注入依赖现读** `run_login_checkin`，使
	`monkeypatch.setattr(bs, 'run_login_checkin', ...)` 仍决定真实登记的任务。
	"""
	svc = service_of(service)
	st = svc.checkin_state
	if st['running']:
		return False
	st['task'] = _spawn(deps_of(svc).run_login_checkin()(trigger), svc)
	return True


# ── AnyRouter（cookie）编排 ──────────────────────────────────────────────────


async def run_anyrouter_checkin(trigger: str = 'manual', service: CheckinService | None = None):
	"""执行 AnyRouter 签到：cookie 账号并发签到（Semaphore ANYROUTER_CONCURRENCY），数秒内完成。"""
	svc = service_of(service)
	deps = deps_of(svc)
	st = svc.anyrouter_state
	accounts = deps.load_cookie_accounts()()
	today = _now(svc).strftime('%Y-%m-%d')
	previous = st['accounts'] if st.get('date') == today else {}
	st['running'] = True
	st['date'] = today
	st['trigger'] = trigger
	st['started_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	st['finished_at'] = None
	st['total'] = len(accounts)
	st['signed'] = sum(previous.get(a.name, {}).get('status') == 'signed' for a in accounts)
	st['already'] = sum(previous.get(a.name, {}).get('status') == 'already' for a in accounts)
	st['failed'] = 0
	# 页面“签到待签账号”与后台重试共用：沿用旧桶按名字记录的契约，保留当天明确成功。
	st['accounts'] = {
		a.name: dict(previous[a.name]) if previous.get(a.name, {}).get('status') in ('signed', 'already')
		else {'status': 'pending', 'message': '等待签到', 'time': None}
		for a in accounts
	}
	st['logs'] = []
	add_anyrouter_checkin_log(f'开始 AnyRouter 签到（{trigger}），共 {len(accounts)} 个 cookie 账号', svc)
	save_anyrouter_checkin_state(svc)

	def _finish():
		st['signed'] = sum(1 for v in st['accounts'].values() if v['status'] == 'signed')
		st['already'] = sum(1 for v in st['accounts'].values() if v['status'] == 'already')
		st['failed'] = sum(1 for v in st['accounts'].values() if v['status'] == 'failed')
		st['running'] = False
		st['finished_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
		add_anyrouter_checkin_log(
			f'AnyRouter 签到结束：成功 {st["signed"]} · 今日已签 {st["already"]} · 失败 {st["failed"]}', svc
		)
		save_anyrouter_checkin_state(svc)

	if not accounts:
		add_anyrouter_checkin_log('没有 cookie 账号，AnyRouter 签到结束', svc)
		_finish()
		return

	# **R06.2 第 1/2 条**：状态登记与落盘之后立即进入 try/finally；WAF 预取（首个 await）
	# 也在保护区内 —— 取消/异常都会结束运行态并落盘（迁移前 `_finish()` 在保护区外，
	# 取消后内存与磁盘都停在 running=true）。
	try:
		waf_cookies = await deps._get_waf_cookies_if_needed()()
		if not waf_cookies:
			ts = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
			for name in st['accounts']:
				if st['accounts'][name]['status'] in ('signed', 'already'):
					continue
				st['accounts'][name] = {'status': 'failed', 'message': 'WAF cookies 获取失败', 'time': ts}
			add_anyrouter_checkin_log('WAF cookies 获取失败，AnyRouter 签到中止', svc)
			return

		sem = asyncio.Semaphore(ANYROUTER_CONCURRENCY)

		async def _one(acc):
			async with sem:
				if not st['running'] or st['accounts'][acc.name]['status'] in ('signed', 'already'):
					return
				result = await deps.sign_in()(acc, waf_cookies)
				ts = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
				if result.get('success'):
					status = 'already' if result.get('already_signed') else 'signed'
					st['accounts'][acc.name] = {'status': status, 'message': result.get('message', '签到成功'), 'time': ts}
				else:
					st['accounts'][acc.name] = {'status': 'failed', 'message': result.get('message', '签到失败'), 'time': ts}
				add_anyrouter_checkin_log(f'{acc.name}: {st["accounts"][acc.name]["message"]}', svc)
				save_anyrouter_checkin_state(svc)

		tasks = [asyncio.create_task(_one(a)) for a in accounts]
		try:
			await asyncio.gather(*tasks)
		finally:
			# 外层取消时 gather 会取消全部子任务：这里等它们真正结束再收尾（§R06.2.2），
			# 再次取消不跳过 flush 与运行态复位。
			with contextlib.suppress(asyncio.CancelledError):
				await asyncio.gather(*tasks, return_exceptions=True)
			_flush_usage(svc)  # 本批记账合并落盘一次，避免逐账号重写整个 90 天文件
	finally:
		_finish()


def start_anyrouter_checkin(trigger: str = 'manual', service: CheckinService | None = None) -> bool:
	"""启动 AnyRouter 签到任务，若已在运行则返回 False（任务体按注入依赖现读）"""
	svc = service_of(service)
	st = svc.anyrouter_state
	if st['running']:
		return False
	st['task'] = _spawn(deps_of(svc).run_anyrouter_checkin()(trigger), svc)
	return True


# ── 通用站点编排（最长最危险的一个）──────────────────────────────────────────


def _confirmed_checkin(record: dict, account: NewapiAccountItem) -> bool:
	"""调用方先限制为当天；同名但身份已变的账号不能继承成功。"""
	return (
		record.get('status') in ('signed', 'already')
		and record.get('auth') == account.auth
		and record.get('user_id') == account.identity
	)


def _current_checkin_records(st: dict, accounts: list[NewapiAccountItem], today: str | None) -> dict:
	"""只复用当天、仍启用且身份匹配的记录；旧文件缺少身份时重新核对。"""
	if not today or st.get('date') != today:
		return {}
	previous = st.get('accounts', {})
	return {
		a.name: previous[a.name] for a in accounts
		if not a.disabled and a.name in previous
		and previous[a.name].get('auth') == a.auth
		and previous[a.name].get('user_id') == a.identity
	}


def _recount_checkin(st: dict, total: int):
	st['total'] = total
	for status in ('signed', 'already', 'failed', 'manual'):
		st[status] = sum(v.get('status') == status for v in st['accounts'].values())


async def run_newapi_checkin(site: NewapiSite, trigger: str = 'manual', service: CheckinService | None = None):
	"""执行某站点的签到：token 账号并发签到（Semaphore 取站点 concurrency），数秒内完成。

	签到成功后顺便查一次余额写入今日快照，省去额外的查询请求。

	站点开着 Turnstile 时服务器侧签不了，这里会先探测一次并直接结束，把原因写进日志，
	避免所有账号各打一次上游只为拿到同一句「Turnstile token 为空」。
	站长关掉 Turnstile 后无需改代码，此路径自动恢复正常。

	**身份重查**：站点与账号身份在每个 await 前后都必须重查（登录/签到/查余额/写账），
	同名换身份不得把旧结果写回新账号。
	"""
	import contextlib

	svc = service_of(service)
	deps = deps_of(svc)

	# 禁用的站点/账号完全不参与：不碰上游、不入统计、不在签到中心占一颗红点
	accounts = [] if site.disabled else [a for a in _load_newapi_accounts(site, svc) if not a.disabled]
	st = svc.newapi_state(site)
	today = _now(svc).strftime('%Y-%m-%d')
	previous = st.get('accounts', {}) if st.get('date') == today else {}
	st['running'] = True
	st['date'] = today
	st['trigger'] = trigger
	st['started_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	st['finished_at'] = None
	st['total'] = len(accounts)
	st['signed'] = 0
	st['already'] = 0
	st['failed'] = 0
	st['accounts'] = {
		a.name: previous[a.name] if _confirmed_checkin(previous.get(a.name, {}), a)
		else {'status': 'pending', 'message': '等待签到', 'time': None, 'auth': a.auth, 'user_id': a.identity}
		for a in accounts
	}
	_recount_checkin(st, len(accounts))
	st['logs'] = []
	_begin_confirm_run(f'newapi:{site.id}', svc)
	add_newapi_checkin_log(site, f'开始 {site.label} 签到（{trigger}），共 {len(accounts)} 个账号', svc)
	save_newapi_checkin_state(site, svc)

	def _finish():
		if st.get('date') != today:
			# 昨天的在途任务不能覆盖今天刚同步的结果。
			st['running'] = False
			return
		current, err = _site_or_error(site.id, svc)
		if err or current.domain != site.domain:
			st['running'] = False
			return
		active = active_newapi_accounts(current, svc)
		st['accounts'] = _current_checkin_records(st, active, today)
		st['total'] = len(active)
		st['signed'] = sum(1 for v in st['accounts'].values() if v['status'] == 'signed')
		st['already'] = sum(1 for v in st['accounts'].values() if v['status'] == 'already')
		st['failed'] = sum(1 for v in st['accounts'].values() if v['status'] == 'failed')
		st['manual'] = sum(1 for v in st['accounts'].values() if v['status'] == 'manual')
		st['running'] = False
		st['finished_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
		manual_part = f' · 需浏览器验证 {st["manual"]}' if st.get('manual') else ''
		add_newapi_checkin_log(
			site, f'{site.label} 签到结束：成功 {st["signed"]} · 今日已签 {st["already"]} · 失败 {st["failed"]}{manual_part}', svc
		)
		save_newapi_checkin_state(site, svc)

	# **R06.2 第 1/2 条**：状态登记（running=True + 落盘）之后立即进入 try/finally，
	# **预探测（`newapi_turnstile_status`，首个 await）也在保护区内** —— 迁移前它在
	# 保护区之外，取消会让 `_finish()` 永不执行，磁盘停在 running=true（SPEC-S03 的
	# `canceled_preflight` 缺口）。取消/异常都会结束运行态并落盘。
	try:
		if not accounts:
			reason = f'{site.label} 已禁用，跳过全部账号' if site.disabled else f'没有 {site.label} 账号'
			add_newapi_checkin_log(site, f'{reason}，签到结束', svc)
			return

		ts_state = await deps.newapi_turnstile_status()(site)
		if st.get('date') != today or _now(svc).strftime('%Y-%m-%d') != today:
			return
		if ts_state['enabled']:
			# 服务器端没有 Turnstile token，代签必然失败。这是站点策略决定的，不是账号问题，
			# 不能标成 failed——用户看见一片红会以为账号坏了。标成中性态 manual（需浏览器验证），
			# 引导去签到中心走内嵌验证；真实签到状态由那里的 sync 接口核对覆盖。
			# 关键是**不无谓提交无验证请求**：这里直接结束，不为每个账号各打一次上游。
			ts_msg = 'Turnstile 人机验证：可选择「验证签到」或「手动签到」'
			now_str = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
			for name in st['accounts']:
				if st['accounts'][name].get('status') in ('signed', 'already'):
					continue
				st['accounts'][name] = {**st['accounts'][name], 'status': 'manual', 'message': ts_msg, 'time': now_str}
			add_newapi_checkin_log(site, ts_msg, svc)
			return

		sem = asyncio.Semaphore(site.concurrency or NEWAPI_CONCURRENCY)

		async def _one(acc: NewapiAccountItem):
			async with sem:
				if not st['running'] or st['date'] != today or _now(svc).strftime('%Y-%m-%d') != today or _confirmed_checkin(st['accounts'].get(acc.name, {}), acc):
					return
				current, err = _site_or_error(site.id, svc)
				if err or current.domain != site.domain or not any((a.name, a.auth, a.identity) == (acc.name, acc.auth, acc.identity) for a in active_newapi_accounts(current, svc)):
					return
				result = await deps.sign_in_newapi()(site, acc)
				current, err = _site_or_error(site.id, svc)
				if err or current.domain != site.domain or not any((a.name, a.auth, a.identity) == (acc.name, acc.auth, acc.identity) for a in active_newapi_accounts(current, svc)):
					return
				if st['date'] != today or _now(svc).strftime('%Y-%m-%d') != today:
					return
				ts = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
				if result.get('success'):
					status = 'already' if result.get('already_signed') else 'signed'
					if st['accounts'].get(acc.name, {}).get('status') != 'signed':
						st['accounts'][acc.name] = {'status': status, 'message': result.get('message', '签到成功'), 'time': ts, 'auth': acc.auth, 'user_id': acc.identity}
				elif not _confirmed_checkin(st['accounts'].get(acc.name, {}), acc):
					st['accounts'][acc.name] = {'status': 'failed', 'message': result.get('message', '签到失败'), 'time': ts, 'auth': acc.auth, 'user_id': acc.identity}
				add_newapi_checkin_log(site, f'{acc.name}: {st["accounts"][acc.name]["message"]}', svc)
				_recount_checkin(st, len(active_newapi_accounts(current, svc)))
				save_newapi_checkin_state(site, svc)
				if result.get('success'):
					bal = await deps.query_balance_newapi()(site, acc)
					current, err = _site_or_error(site.id, svc)
					if bal.get('success') and not err and current.domain == site.domain and _now(svc).strftime('%Y-%m-%d') == today and any((a.name, a.auth, a.identity) == (acc.name, acc.auth, acc.identity) for a in active_newapi_accounts(current, svc)):
						# **R06.1 单项成功点**：立即校验身份/日期并合并（claim 防重复记账）
						_confirm_usage(
							site.id, acc.name, bal['used'], bal['quota'], date=today,
							identity=acc.identity, auth=acc.auth, source=f'newapi:{site.id}',
							tier=site.tier, service=svc,
						)

		tasks = [asyncio.create_task(_one(a)) for a in accounts]
		try:
			results = await asyncio.gather(*tasks, return_exceptions=True)
			# return_exceptions=True 让单账号异常不中断整轮，但不能吞掉无声：逐个检查，
			# 非取消的异常必须留日志，否则该账号只会永远停在"等待签到"且无从排查。
			for acc, r in zip(accounts, results):
				if isinstance(r, BaseException) and not isinstance(r, Exception):
					# 取消和测试隔离守卫必须继续传播，不能按普通账号故障吞掉。
					raise r
				if isinstance(r, Exception):
					print(f'[{site.id.upper()}] {acc.name} 签到子任务异常（该账号保持待签到）: {r!r}')
					add_newapi_checkin_log(site, f'{acc.name}: 签到子任务异常 {r!r}', svc)
		finally:
			# 记账的最终提交点。先收束本轮自己创建的任务（外层取消时 gather 会取消全部
			# 子任务，这里等它们真正结束），再提交已写入内存的成功条目；取消继续向外传播，
			# 不吞掉、不向失败账号伪造结果。suppress 保证清理期间再次取消也不跳过 flush。
			with contextlib.suppress(asyncio.CancelledError):
				await asyncio.gather(*tasks, return_exceptions=True)
			_commit_pending_usage(svc)
			_flush_usage(svc)
	finally:
		_finish()


def start_newapi_checkin(site: NewapiSite, trigger: str = 'manual', service: CheckinService | None = None) -> bool:
	"""启动某站点的签到任务，若已在运行则返回 False（任务体按注入依赖现读）"""
	svc = service_of(service)
	st = svc.newapi_state(site)
	if st['running']:
		return False
	st['task'] = _spawn(deps_of(svc).run_newapi_checkin()(site, trigger), svc)
	return True


# ── AnyRouter cookie 续期（依赖显式传入，保住既有 monkeypatch 目标）──────────


def _session_expiry_info(session: str, service: CheckinService | None = None) -> dict | None:
	"""解码 gorilla securecookie，算出 session 的过期时间与剩余天数。

	cookie 整体是 base64url(时间戳|gob|HMAC)，首段为签名时刻(unix 秒)，有效期 30 天。
	"""
	import base64

	cls = _datetime_cls(service)
	try:
		raw = base64.urlsafe_b64decode(session + '=' * (-len(session) % 4))
		ts = int(raw.split(b'|')[0])
		if ts < 1_000_000_000:
			return None
		exp = ts + 2592000  # MaxAge 30 天
		days = (exp - cls.now().timestamp()) / 86400
		return {
			'expires_at': cls.fromtimestamp(exp).strftime('%Y-%m-%d %H:%M:%S'),
			'days_left': round(days, 1),
		}
	except Exception:
		return None


def _session_is_authenticated(session: str) -> bool | None:
	"""从 session cookie 本地判断它是否代表已登录身份。True/False 为确定结论，None 表示判不出来。

	gorilla securecookie 的载荷是 base64(时间戳|gob|HMAC)，gob 里是 gin session 的键值对明文
	（只签名不加密）。有 `id` 键即已登录；判不出来时返回 None 而不是 False：new-api 换了
	session 结构的话，宁可退回打接口核实，也不要把好账号误报成"已失效，请重新登录"。
	"""
	import base64

	try:
		raw = base64.urlsafe_b64decode(session + '=' * (-len(session) % 4))
		parts = raw.split(b'|')
		if len(parts) < 2:
			return None
		gob = base64.urlsafe_b64decode(parts[1] + b'=' * (-len(parts[1]) % 4))
	except Exception:
		return None
	if b'oauth_state' not in gob:
		return None  # 连预期的键都没有，说明结构变了，交给接口核实
	# gob 的字符串键以「长度字节 + 内容」编码，用 \x02id 精确匹配，避免撞上 username 里的 "id"
	return b'\x02id' in gob


async def renew_one_cookie(
	account,
	waf_cookies: dict,
	*,
	require,
	block_reason,
	expiry_info,
	is_authenticated,
	config,
	user_agent,
) -> dict:
	"""续期单个 cookie 账号的 session（+30 天）。

	调用 GET /api/oauth/state 触发服务端 session.Save() 重发 cookie。拿到新 cookie 后必须确认它
	仍代表已登录身份 —— 已过期的 session 打这个接口同样会 200 + 下发一个**匿名** cookie，写回去
	就把登录态弄丢了。优先用本地解码判断（零请求），只在解码判不出来时才打 /api/user/self 核实。

	请求函数与判身份原语由入口兼容层显式传入，使
	`monkeypatch.setattr(bs, 'anyrouter_request', ...)` 等替换仍拦截真实调用链。
	"""
	base = config['domain']
	headers = {
		'User-Agent': user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': f'{base}/console',
		'Origin': base,
		config['api_user_key']: account.api_user,
		'Cache-Control': 'no-store',
	}
	try:
		all_cookies = {**waf_cookies, **account.cookies}
		resp = await require('GET', base + '/api/oauth/state', headers, cookies=all_cookies)
		blocked = block_reason(resp)
		if blocked:
			kind, why = blocked
			return {'name': account.name, 'success': False, 'message': f'续期失败 · {why}', 'blocked': kind}
		try:
			new_session = resp.cookies.get('session')
		except Exception:
			new_session = None
		if not new_session:
			return {'name': account.name, 'success': False, 'message': '续期接口未下发新 cookie（接口可能已变更）'}

		# 本地解码判身份：匿名 cookie 的 gob 里只有 oauth_state，登录 cookie 才带 id/username（已实测）
		authed = is_authenticated(new_session)
		if authed is not True:
			# 解码判不出来（新版 new-api 可能换了 session 结构），退回打一次接口核实，别误判成失效
			check = await require(
				'GET', base + '/api/user/self', headers, cookies={**waf_cookies, 'session': new_session}
			)
			blocked = block_reason(check)
			if blocked:
				kind, why = blocked
				# 这里是核实请求被拦，不代表 cookie 有问题，别提示"重新登录"把人带偏
				return {
					'name': account.name,
					'success': False,
					'message': f'新 cookie 无法核实 · {why}',
					'blocked': kind,
				}
			ok = False
			try:
				cd = check.json()
				ok = bool(cd.get('success')) and cd.get('data', {}).get('id') is not None
			except Exception:
				ok = False
			if not ok:
				return {'name': account.name, 'success': False, 'message': 'cookie 已失效，无法续期，请重新登录'}
		info = expiry_info(new_session) or {}
		return {
			'name': account.name,
			'success': True,
			'message': '续期成功',
			'new_session': new_session,
			'expires_at': info.get('expires_at'),
			'days_left': info.get('days_left'),
		}
	except Exception as e:
		return {'name': account.name, 'success': False, 'message': f'{type(e).__name__}: {e}'[:100]}


async def run_anyrouter_renew(req, *, load_cookie_accounts, waf_needed, renew_one, save_renewed, concurrency: int) -> dict:
	"""续期全部（或指定）AnyRouter cookie 账号的 session。

	可传 {"names": [...]} 指定账号，不传则续期全部 cookie 账号。
	续期成功的新 session 会写回 saved_config.json。

	一旦某个账号撞上 ESA 的 IP 限流就中止后续账号：限的是出口 IP，剩下的账号必然同样失败，
	白打几十个请求还可能把限流窗口续上。实测触发后至少半小时内所有 anyrouter 功能全废。
	依赖全部由入口兼容层显式传入，使既有 monkeypatch 仍拦截真实调用链。
	"""
	accounts = load_cookie_accounts()
	if not accounts:
		return {'success': False, 'error': '没有 cookie 账号'}
	if req and req.get('names'):
		wanted = set(req['names'])
		accounts = [a for a in accounts if a.name in wanted]
		if not accounts:
			return {'success': False, 'error': '指定的账号不存在'}

	waf_cookies = await waf_needed()
	if not waf_cookies:
		return {'success': False, 'error': 'WAF cookies 获取失败，请稍后重试'}

	sem = asyncio.Semaphore(concurrency)
	ratelimited = asyncio.Event()

	def _skipped(name: str) -> dict:
		return {'name': name, 'success': False, 'message': '已跳过：站点正在限流，本轮提前中止', 'skipped': True}

	async def _limited(a):
		if ratelimited.is_set():
			return _skipped(a.name)
		async with sem:
			# 再判一次：排队等信号量的这段时间里，前面的账号可能已经撞上限流
			if ratelimited.is_set():
				return _skipped(a.name)
			r = await renew_one(a, waf_cookies)
		if r.get('blocked') == 'ratelimit':
			ratelimited.set()
		return r

	results = await asyncio.gather(*[_limited(a) for a in accounts])
	# 写回续期成功的新 session
	updates = {r['name']: r['new_session'] for r in results if r.get('success') and r.get('new_session')}
	save_renewed(updates)
	# 返回时剔除敏感的 new_session 字段
	clean = [{k: v for k, v in r.items() if k != 'new_session'} for r in results]
	skipped = sum(1 for r in results if r.get('skipped'))
	payload = {
		'success': True,
		'results': clean,
		'summary': {
			'total': len(results),
			'renewed': sum(1 for r in results if r.get('success')),
			'failed': sum(1 for r in results if not r.get('success')),
			'skipped': skipped,
		},
	}
	if ratelimited.is_set():
		payload['notice'] = (
			f'站点限流已触发，本轮中止（跳过 {skipped} 个账号）。这是按出口 IP 的临时封禁，'
			'期间余额查询与签到也会失败。请隔一段时间再点续期 —— 反复重试会让封禁持续更久。'
		)
	return payload


async def anyrouter_cookie_status_payload(*, load_cookie_accounts, expiry_info) -> dict:
	"""返回每个 cookie 账号 session 的过期时间与剩余天数。"""
	accounts = load_cookie_accounts()
	items = []
	for a in accounts:
		info = expiry_info(a.cookies.get('session', '')) or {}
		items.append({
			'name': a.name,
			'api_user': a.api_user,
			'expires_at': info.get('expires_at'),
			'days_left': info.get('days_left'),
		})
	return {'success': True, 'accounts': items}


# ── 状态返回体 ───────────────────────────────────────────────────────────────


def _checkin_status_payload(service: CheckinService | None = None) -> dict:
	"""组装 AgentRouter 签到状态返回体"""
	st = service_of(service).checkin_state
	accounts = [
		{
			'name': name,
			'status': info.get('status', 'pending'),
			'message': info.get('message', ''),
			'time': info.get('time'),
			'quota': info.get('quota'),
			'used': info.get('used'),
		}
		for name, info in st['accounts'].items()
	]
	# 按本轮随机顺序排序，便于前端展示进度
	order_index = {n: i for i, n in enumerate(st['order'])}
	accounts.sort(key=lambda a: order_index.get(a['name'], 999))
	signed = sum(1 for a in accounts if a['status'] in ('signed', 'already'))
	failed = sum(1 for a in accounts if a['status'] == 'failed')
	# done = 已到达终态（成功/今日已签/最终失败）的账号数；pending（含待重试）不计
	done = signed + failed
	return {
		'running': st['running'],
		'date': st['date'],
		'trigger': st['trigger'],
		'mode': st.get('mode') or 'slow',
		'started_at': st['started_at'],
		'finished_at': st['finished_at'],
		'total': st['total'],
		'done': done,
		'signed': signed,
		'failed': failed,
		'current': st['current'],
		'next_at': st['next_at'],
		'accounts': accounts,
		'logs': st['logs'][-30:],
	}


def _anyrouter_checkin_status_payload(service: CheckinService | None = None) -> dict:
	"""组装 AnyRouter 签到状态返回体"""
	st = service_of(service).anyrouter_state
	accounts = [
		{'name': name, 'status': info.get('status', 'pending'), 'message': info.get('message', ''), 'time': info.get('time')}
		for name, info in st['accounts'].items()
	]
	signed = sum(1 for a in accounts if a['status'] in ('signed', 'already'))
	failed = sum(1 for a in accounts if a['status'] == 'failed')
	return {
		'running': st['running'],
		'date': st['date'],
		'trigger': st['trigger'],
		'started_at': st['started_at'],
		'finished_at': st['finished_at'],
		'total': st['total'],
		'done': signed + failed,
		'signed': signed,
		'failed': failed,
		'accounts': accounts,
		'logs': st['logs'][-30:],
	}


def _newapi_checkin_status_payload(site: NewapiSite, service: CheckinService | None = None) -> dict:
	"""组装站点签到状态返回体"""
	svc = service_of(service)
	st = svc.newapi_state(site)
	current_records = _current_checkin_records(st, active_newapi_accounts(site, svc), st.get('date'))
	accounts = [
		{'name': name, 'status': info.get('status', 'pending'), 'message': info.get('message', ''), 'time': info.get('time')}
		for name, info in current_records.items()
	]
	signed = sum(1 for a in accounts if a['status'] in ('signed', 'already'))
	failed = sum(1 for a in accounts if a['status'] == 'failed')
	manual = sum(1 for a in accounts if a['status'] == 'manual')
	return {
		'site_id': site.id,
		'running': st['running'],
		'date': st['date'],
		'trigger': st['trigger'],
		'started_at': st['started_at'],
		'finished_at': st['finished_at'],
		'total': len(active_newapi_accounts(site, svc)),
		'done': signed + failed + manual,
		'signed': signed,
		'failed': failed,
		'manual': manual,
		'accounts': accounts,
		'logs': st['logs'][-30:],
	}


# ── 确认落盘（浏览器明确成功不被后到的 GET/服务器失败降级）──────────────────


def _persist_checkin_confirmations(site: NewapiSite, accounts: list[NewapiAccountItem], req, service: CheckinService | None = None) -> str | None:
	"""先验证整批，再同步落盘；独立于可能很慢的上游 GET。

	幂等：重复提交同一条确认时 `status != 'signed'` 才覆盖，已落盘的 `signed` 不被
	后到的 `already` 改变统计口径。同日同身份的明确成功单调保持。
	"""
	svc = service_of(service)
	today = _now(svc).strftime('%Y-%m-%d')
	cls = _datetime_cls(svc)
	confirmed = {}
	for result in (req.confirmed if req else []):
		try:
			checked_at = cls.fromtimestamp(result.checked_at)
		except (ValueError, OSError, OverflowError):
			return '签到确认时间无效'
		if checked_at.strftime('%Y-%m-%d') != today:
			continue
		account = next((a for a in accounts if (a.name, a.auth, a.identity) == (result.name, result.auth, result.user_id)), None)
		if account is None:
			return '签到确认的账号身份已变化，请刷新账号列表'
		confirmed[result.name] = {
			'status': result.status, 'auth': result.auth, 'user_id': result.user_id,
			'message': '签到成功' if result.status == 'signed' else '今日已签到',
			'time': checked_at.strftime('%Y-%m-%d %H:%M:%S'),
			'confirmed_by_frontend': True,
		}
	st = svc.newapi_state(site)
	if st.get('date') != today:
		st.update(started_at=None, finished_at=None, logs=[])
	st['accounts'] = _current_checkin_records(st, accounts, today)
	st['date'] = today
	for name, record in confirmed.items():
		# 已落盘的新签成功不被重复提交的「已签」改变统计口径。
		if st['accounts'].get(name, {}).get('status') != 'signed':
			st['accounts'][name] = record
	_recount_checkin(st, len(accounts))
	if confirmed:
		st['trigger'] = 'browser'
	save_newapi_checkin_state(site, svc)
	return None


# ── 19 条路由的 handler（PY-05 的全部外部入口）───────────────────────────────
#
# 路由注册本身仍由组合层（入口 `_ROUTE_TABLE`）完成 —— 它决定注册顺序，而 FastAPI 按
# 注册顺序匹配。本模块只提供 handler 实现，入口用**同一个函数对象**注册，因此
# 不存在「公开一份、受保护另一份」或 handler 名漂移。

# ==== 旧桶 anyrouter 批量签到（2 条，无状态机）====


async def checkin(req, service: CheckinService | None = None) -> dict:
	"""批量签到（旧桶 cookie 账号）"""
	deps = deps_of(service)
	waf_cookies = await deps._get_waf_cookies_if_needed()()
	if not waf_cookies:
		return {'success': False, 'error': 'WAF cookies 获取失败，请稍后重试'}

	async def _work(acc):
		return await deps.sign_in()(acc, waf_cookies)

	results = await run_batch_checkin(req.accounts, _work, ANYROUTER_CONCURRENCY)
	return {'success': True, 'results': results, 'summary': checkin_summary(results)}


async def checkin_with_token(req: TokenQueryRequest | None = None, service: CheckinService | None = None) -> dict:
	"""使用 access_token 批量签到（旧桶 PAT 账号）；不传 accounts 则从配置文件读取"""
	deps = deps_of(service)
	if req and req.accounts:
		accounts = req.accounts
	else:
		accounts = deps.load_token_accounts()()
		if not accounts:
			return {'success': False, 'error': 'new_accounts_config.json 不存在或为空'}

	waf_cookies = await deps._get_waf_cookies_if_needed()()
	if not waf_cookies:
		return {'success': False, 'error': 'WAF cookies 获取失败，请稍后重试'}

	async def _work(acc):
		return await deps.sign_in_with_token()(acc, waf_cookies)

	results = await run_batch_checkin(accounts, _work, ANYROUTER_CONCURRENCY)
	return {'success': True, 'results': results, 'summary': checkin_summary(results)}


# ==== AgentRouter 流程（4 条）====


async def login_checkin_fast(service: CheckinService | None = None) -> dict:
	"""一键全签：轮换出口 IP 分批登录（agentrouter 登录即签到），约 1~2 分钟跑完。

	与 /checkin/start 的缓慢模式（账号间隔默认 30~60 分钟，可在设置里改）互补。
	出口轮换是全局动作，与余额查询共用一把锁；今天已签到的账号直接跳过，省 WAF 配额。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	st = svc.checkin_state
	accounts = deps.load_login_accounts()()
	if not accounts:
		return {'success': False, 'error': 'agentrouter_accounts.json 不存在或为空'}
	if st['running']:
		return {'success': False, 'error': '签到流程正在运行（缓慢模式不可打断），请先停止或等它结束'}
	lock = deps._balances_query_lock()
	if lock.locked():
		return {'success': False, 'error': '已有一轮出口轮换任务（余额查询/全签到）在进行中，请等它结束再点'}

	# 今天已签到的账号跳过：登录即签到，已签过再登一次既没意义又白耗 WAF 配额
	today = _now(svc).strftime('%Y-%m-%d')
	done_status: dict = {}
	if st.get('date') == today:
		done_status = {
			n: v
			for n, v in (st.get('accounts') or {}).items()
			if v.get('status') in ('signed', 'already')
		}
	pending = [a for a in accounts if a.name not in done_status]

	st.update(
		running=True,
		date=today,
		trigger='fast',
		mode='fast',
		started_at=_now(svc).strftime('%Y-%m-%d %H:%M:%S'),
		finished_at=None,
		total=len(accounts),
		done=len(done_status),
		order=[a.name for a in accounts],
		current=None,
		next_at=None,
		logs=[],
	)
	st['accounts'] = {
		a.name: done_status.get(a.name) or {'status': 'pending', 'message': '等待签到', 'time': None}
		for a in accounts
	}
	_begin_confirm_run('login-fast', svc)
	add_checkin_log(f'一键全签开始（轮换出口）：{len(pending)} 个待签 / {len(done_status)} 个今日已签跳过', svc)
	save_checkin_state(svc)

	def _on_result(account, r):
		ts = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
		if r.get('success'):
			st['accounts'][account.name] = {
				'status': 'already' if r.get('already_signed') else 'signed',
				'message': r.get('message', '签到成功'),
				'time': ts,
				'quota': r.get('quota'),
				'used': r.get('used'),
			}
			# 登录响应顺带拿到的余额写进今日快照（quota 为 None 说明没取到，跳过记账）。
			# **R06.1 单项成功点**：立即校验身份/日期并合并，不等整批结束 —— 取消/异常
			# 都不会丢掉取消前已经解码的成功；claim 标记保证延后清理不重复记账。
			if r.get('quota') is not None:
				_confirm_usage(
					'agentrouter', account.name, r.get('used', 0), r.get('quota', 0),
					date=today, identity=account.name, auth='login', source='login-fast', service=svc,
				)
			add_checkin_log(f'{account.name}: {r.get("message", "签到成功")}', svc)
		else:
			msg = r.get('error') or r.get('message') or '签到失败'
			st['accounts'][account.name] = {'status': 'failed', 'message': msg, 'time': ts}
			add_checkin_log(f'{account.name}: 签到失败 — {msg}', svc)
		st['done'] = sum(
			1 for v in st['accounts'].values() if v.get('status') in ('signed', 'already', 'failed')
		)
		save_checkin_state(svc)

	results: list = []
	aborted = False
	# **R06.2 第 1/2 条**：取得运行编号（`running=True` + 落盘）之后立即进入 try/finally。
	# fast 是请求内 await，取消会在 `async with lock` 处抛出；下面的 finally 仍要结束运行态、
	# 提交已确认项并落盘（迁移前 `running=False`/`finished_at`/`save` 在 finally 之外，
	# 取消后内存与磁盘都停在 running=true，再次启动被拒绝）。
	stopped = False
	try:
		if pending:
			async with lock:
				try:
					# 停止按钮置 running=False，轮换调度每轮开始前检查它 —— fast 模式从此可停
					results, aborted = await deps._run_with_rotation()(
						pending, deps._sign_in_one(),
						on_result=_on_result, should_stop=lambda: not st['running'],
					)
				finally:
					# 记账的最终提交点：轮换批次完成或中止后落盘，已成功的条目不留在内存里等。
					# 落盘失败**明确报告**，不能顶掉正在传播的原异常（取消/上游异常）——
					# 运行态复位与状态落盘由外层 finally 的 `_cleanup_login_fast` 保证（§R06.2.4）。
					_report_flush_failure(st, svc, _safe_flush(svc))
		else:
			add_checkin_log('全部账号今日都已签到，无需签到', svc)
	finally:
		stopped = not st['running']  # 停止按钮已把 running 置 False（复位前读取）
		_cleanup_login_fast(st, svc, aborted, stopped)

	return {
		'success': True,
		'summary': {
			'total': len(accounts),
			'new_signed': sum(1 for r in results if r.get('success') and not r.get('already_signed')),
			'already': sum(1 for r in results if r.get('already_signed')) + len(done_status),
			'failed': sum(1 for v in st['accounts'].values() if v.get('status') == 'failed'),
			'aborted': aborted,
		},
		'status': _checkin_status_payload(svc),
	}


def _cleanup_login_fast(st: dict, svc: CheckinService, aborted: bool, stopped: bool) -> None:
	"""fast 全签的退出收尾（R06.2 第 2/3/4 条）：结束运行态并落盘，取消也执行。

	`running` / `finished_at` / `save` 都在这里 —— 迁移前它们在 finally 之外，取消会跳过。
	清理各步互不跳过：flush 失败明确报告，不顶掉正在传播的原异常（含 CancelledError）。
	"""
	_report_flush_failure(st, svc, _safe_flush(svc))
	st['running'] = False
	st['finished_at'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	signed = sum(1 for v in st['accounts'].values() if v.get('status') in ('signed', 'already'))
	failed = sum(1 for v in st['accounts'].values() if v.get('status') == 'failed')
	add_checkin_log(
		f'一键全签结束：{signed}/{st["total"]} 已签到，失败 {failed}'
		+ ('（WAF 惩罚期提前中止）' if aborted else '')
		+ ('（手动停止）' if stopped else ''), svc
	)
	save_checkin_state(svc)


async def login_checkin_start(service: CheckinService | None = None) -> dict:
	"""启动 Login 账号签到流程（随机顺序、账号间随机等待 30~60 分钟）"""
	svc = service_of(service)
	st = svc.checkin_state
	if st['running']:
		return {'success': False, 'error': '签到流程已在运行中', 'status': _checkin_status_payload(svc)}
	accounts = deps_of(svc).load_login_accounts()()
	if not accounts:
		return {'success': False, 'error': 'agentrouter_accounts.json 不存在或为空'}
	start_login_checkin(trigger='manual', service=svc)
	# 稍等片刻让任务初始化状态
	await asyncio.sleep(0.2)
	return {'success': True, 'message': f'签到流程已启动，共 {len(accounts)} 个账号', 'status': _checkin_status_payload(svc)}


async def login_checkin_stop(service: CheckinService | None = None) -> dict:
	"""停止正在运行的 Login 账号签到流程"""
	svc = service_of(service)
	st = svc.checkin_state
	if not st['running']:
		return {'success': False, 'error': '当前没有正在运行的签到流程'}
	st['running'] = False
	add_checkin_log('收到停止指令', svc)
	return {'success': True, 'message': '已发送停止指令'}


async def login_checkin_status(service: CheckinService | None = None) -> dict:
	"""获取 Login 账号签到流程的进度状态"""
	return {'success': True, 'status': _checkin_status_payload(service)}


# ==== 签到设置（2 条）====


def _all_checkin_settings(service: CheckinService | None = None) -> dict:
	"""把 AnyRouter/AgentRouter 的开关与各 new-api 站点的 auto_checkin 合成一份扁平设置。

	站点开关对外也叫 `<site_id>_auto`，与前两者同形，前端只需一套逻辑；
	真实存储位置不同（前两者在 checkin_settings.json，站点在 newapi_sites.json）。
	"""
	svc = service_of(service)
	merged = dict(svc.settings)
	for s in deps_of(svc).load_newapi_sites()():
		merged[f'{s.id}_auto'] = s.auto_checkin
	return merged


async def get_checkin_settings(service: CheckinService | None = None) -> dict:
	"""获取每日自动签到开关（含各 new-api 站点）"""
	return {'success': True, 'settings': _all_checkin_settings(service)}


async def update_checkin_settings(req: dict, service: CheckinService | None = None) -> dict:
	"""更新每日自动签到开关与缓慢签到间隔（仅影响 0 点自动触发，手动签到始终可用）"""
	svc = service_of(service)
	deps = deps_of(svc)
	st = svc.settings
	changed = []
	gap_keys = ('agentrouter_gap_min', 'agentrouter_gap_max')
	for k in st:
		if k in gap_keys:
			continue  # 这两个是数字（分钟），走下面的间隔处理，别被当布尔开关
		if isinstance(req.get(k), bool) and req[k] != st[k]:
			st[k] = req[k]
			changed.append(f'{k}={req[k]}')
	# 缓慢签到的间隔范围（分钟）：夹到 1~1440，填反了自动对调
	for k in gap_keys:
		v = req.get(k)
		if isinstance(v, bool) or not isinstance(v, int):
			continue
		clamped = min(1440, max(1, v))
		if clamped != st[k]:
			st[k] = clamped
			changed.append(f'{k}={clamped}')
	if st['agentrouter_gap_min'] > st['agentrouter_gap_max']:
		st['agentrouter_gap_min'], st['agentrouter_gap_max'] = (
			st['agentrouter_gap_max'], st['agentrouter_gap_min'])
		changed.append(f"间隔范围对调为 {st['agentrouter_gap_min']}~{st['agentrouter_gap_max']} 分钟")
	if changed:
		deps.save_checkin_settings()()
	# new-api 站点的开关落在 newapi_sites.json
	sites = deps.load_newapi_sites()()
	site_changed = False
	for s in sites:
		key = f'{s.id}_auto'
		if isinstance(req.get(key), bool) and req[key] != s.auto_checkin:
			s.auto_checkin = req[key]
			site_changed = True
			changed.append(f'{key}={req[key]}')
	if site_changed:
		deps.save_newapi_sites()(sites)
	if changed:
		print(f'[CHECKIN] 自动签到设置已更新: {", ".join(changed)}')
	return {'success': True, 'settings': _all_checkin_settings(svc)}


# ==== 每日自动签到调度与启动补签（PY-07 从入口迁入）====


async def daily_checkin_scheduler(service: CheckinService | None = None) -> None:
	"""每日 0 点自动启动 AgentRouter（Login）+ AnyRouter（cookie）+ 所有通用 new-api 站点的签到。

	AnyRouter/AgentRouter 受签到设置控制，new-api 站点受各自的 auto_checkin 控制；
	关闭后仅跳过自动触发，手动签到不受影响。新增站点会自动纳入，无需改这里。

	所有依赖经**注入依赖现读**：`seconds_until_midnight`、站点清单、两个状态、三个
	`start_*`。因此既有测试对入口名字的替换（例如
	`monkeypatch.setattr(bs, 'seconds_until_midnight', lambda: 0)`）仍决定真实行为。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	while True:
		try:
			wait_seconds = deps.seconds_until_midnight()()
			print(f'[CHECKIN] 下次自动签到将在 {wait_seconds:.0f} 秒后启动')
			await asyncio.sleep(wait_seconds + 10)  # 多等 10 秒确保过了 0 点
			settings = svc.settings
			if settings['agentrouter_auto']:
				if not svc.checkin_state['running']:
					deps.start_login_checkin()('auto')
			else:
				print('[CHECKIN] AgentRouter 每日自动签到已关闭，跳过')
			if settings['anyrouter_auto']:
				if not svc.anyrouter_state['running']:
					deps.start_anyrouter_checkin()('auto')
			else:
				print('[ANYROUTER] AnyRouter 每日自动签到已关闭，跳过')
			for site in deps.load_newapi_sites()():
				if site.disabled:
					print(f'[{site.id.upper()}] {site.label} 已禁用，跳过自动签到')
					continue
				if not site.auto_checkin:
					print(f'[{site.id.upper()}] {site.label} 每日自动签到已关闭，跳过')
					continue
				if not svc.newapi_state(site)['running']:
					deps.start_newapi_checkin()(site, 'auto')
		except Exception as e:
			# 调度器是长生命周期任务：单轮出错只记日志，绝不能让异常杀死整个循环
			print(f'[CHECKIN] 签到调度出错（下一轮继续）: {e}')
			await asyncio.sleep(60)


async def startup_checkin_tasks(today: str, service: CheckinService | None = None) -> None:
	"""启动时恢复三套签到状态，并按原条件各补签一轮（PY-07 从入口迁入）。

	`_startup_event_impl` 在恢复完设置、站点清单与调度器之后调用本函数；判定条件逐字保留：

	- 旧桶（Login / AnyRouter）只有当日的**全部账号都有非 pending 结果**才算「今日已完成」；
	- 通用站点按站点自己的 `auto_checkin` 与账号清单判断；
	- 开关关闭、已在运行、账号清单为空，都不触发补签。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	# 若今日尚未完成签到（服务在 0 点后才启动，或上一轮被重启中断），立即补一轮
	state = svc.checkin_state
	_accts = state.get('accounts', {})
	done_today = (
		state.get('date') == today
		and state.get('total', 0) > 0
		and len(_accts) >= state.get('total', 0)
		and all(v.get('status') != 'pending' for v in _accts.values())
	)
	if svc.settings['agentrouter_auto'] and not done_today and not state['running']:
		if deps.load_login_accounts()():
			print(f'[CHECKIN] 今日 ({today}) 签到未完成，启动时补签一轮')
			deps.start_login_checkin()('auto')

	# 恢复 AnyRouter（cookie）签到状态，若今日未完成则补签一轮
	a_state = svc.anyrouter_state
	_a_accts = a_state.get('accounts', {})
	a_done_today = (
		a_state.get('date') == today
		and a_state.get('total', 0) > 0
		and len(_a_accts) >= a_state.get('total', 0)
		and all(v.get('status') != 'pending' for v in _a_accts.values())
	)
	if svc.settings['anyrouter_auto'] and not a_done_today and not a_state['running']:
		if deps.load_cookie_accounts()():
			print(f'[ANYROUTER] 今日 ({today}) 签到未完成，启动时补签一轮')
			deps.start_anyrouter_checkin()('auto')

	# 恢复各 new-api 站点（token）的签到状态，若今日未完成则补签一轮
	for site in deps.load_newapi_sites()():
		deps.load_newapi_checkin_state()(site)
		st = svc.newapi_state(site)
		_s_accts = st.get('accounts', {})
		s_done_today = (
			st.get('date') == today
			and st.get('total', 0) > 0
			and len(_s_accts) >= st.get('total', 0)
			and all(v.get('status') != 'pending' for v in _s_accts.values())
		)
		if site.auto_checkin and not s_done_today and not st['running']:
			if deps.load_newapi_accounts()(site):
				print(f'[{site.id.upper()}] 今日 ({today}) 签到未完成，启动时补签一轮')
				deps.start_newapi_checkin()(site, 'auto')


# ==== AnyRouter 流程（4 条）====


async def anyrouter_checkin_start(service: CheckinService | None = None) -> dict:
	"""启动 AnyRouter cookie 账号签到（并发，数秒完成）"""
	svc = service_of(service)
	st = svc.anyrouter_state
	if st['running']:
		return {'success': False, 'error': 'AnyRouter 签到已在运行中', 'status': _anyrouter_checkin_status_payload(svc)}
	accounts = deps_of(svc).load_cookie_accounts()()
	if not accounts:
		return {'success': False, 'error': '没有 cookie 账号可签到'}
	start_anyrouter_checkin(trigger='manual', service=svc)
	await asyncio.sleep(0.2)
	return {
		'success': True,
		'message': f'AnyRouter 签到已启动，共 {len(accounts)} 个账号',
		'status': _anyrouter_checkin_status_payload(svc),
	}


async def anyrouter_checkin_status(service: CheckinService | None = None) -> dict:
	"""获取 AnyRouter 签到进度状态"""
	return {'success': True, 'status': _anyrouter_checkin_status_payload(service)}


async def anyrouter_cookie_status(service: CheckinService | None = None) -> dict:
	"""返回每个 cookie 账号 session 的过期时间与剩余天数（判身份原语经注入依赖现读）"""
	deps = deps_of(service)
	return await anyrouter_cookie_status_payload(
		load_cookie_accounts=deps.load_cookie_accounts(),
		expiry_info=lambda session: _session_expiry_info(session, service),
	)


async def anyrouter_renew(req: dict | None = None, service: CheckinService | None = None) -> dict:
	"""续期 AnyRouter cookie 账号的 session（依赖经注入依赖现读，保住既有 monkeypatch）"""
	deps = deps_of(service)
	return await run_anyrouter_renew(
		req,
		load_cookie_accounts=deps.load_cookie_accounts(),
		waf_needed=deps._get_waf_cookies_if_needed(),
		renew_one=deps.renew_one_cookie(),
		save_renewed=deps.save_renewed_sessions(),
		concurrency=ANYROUTER_CONCURRENCY,
	)


# ==== 通用站点（7 条）====


async def site_checkin_start(site_id: str, service: CheckinService | None = None) -> dict:
	"""启动某站点的账号签到（并发，数秒完成）"""
	svc = service_of(service)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	st = svc.newapi_state(site)
	if st['running']:
		return {'success': False, 'error': f'{site.label} 签到已在运行中', 'status': _newapi_checkin_status_payload(site, svc)}
	if site.disabled:
		return {'success': False, 'error': f'{site.label} 已禁用，不参与签到'}
	accounts = [a for a in _load_newapi_accounts(site, svc) if not a.disabled]
	if not accounts:
		return {'success': False, 'error': f'没有 {site.label} 账号可签到'}
	try:
		_validate_newapi_accounts(accounts, svc)
	except ValueError as e:
		return {'success': False, 'error': str(e)}
	start_newapi_checkin(site, trigger='manual', service=svc)
	await asyncio.sleep(0.2)
	return {
		'success': True,
		'message': f'{site.label} 签到已启动，共 {len(accounts)} 个账号',
		'status': _newapi_checkin_status_payload(site, svc),
	}


async def site_turnstile(site_id: str, service: CheckinService | None = None) -> dict:
	"""返回某站点当前的 Turnstile 状态，供前端决定签到走哪条路。

	enabled=True  → 服务器端签不了，前端展示内嵌浏览器验证，并可回退脚本 + 同步流程
	enabled=False → 站长关掉了校验，前端直接走 /checkin/start 一键签到
	"""
	svc = service_of(service)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	return {'success': True, 'turnstile': await deps_of(svc).newapi_turnstile_status()(site)}


async def site_checkin_status(site_id: str, service: CheckinService | None = None) -> dict:
	"""获取某站点的签到进度状态"""
	svc = service_of(service)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	return {'success': True, 'status': _newapi_checkin_status_payload(site, svc)}


async def site_checkin_confirm(site_id: str, req: SiteCheckinSyncRequest, service: CheckinService | None = None) -> dict:
	"""逐个接收浏览器已收到的明确成功，不等待整轮验证或上游状态核对。"""
	svc = service_of(service)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	if site.disabled:
		return {'success': False, 'error': f'{site.label} 已禁用'}
	accounts = active_newapi_accounts(site, svc)
	try:
		_validate_newapi_accounts(accounts, svc)
	except ValueError as e:
		return {'success': False, 'error': str(e)}
	error = _persist_checkin_confirmations(site, accounts, req, svc)
	if error:
		return {'success': False, 'error': error}
	return {'success': True, 'status': _newapi_checkin_status_payload(site, svc)}


async def site_cookie_checkin(site_id: str, req: SiteCookieCheckinRequest, service: CheckinService | None = None) -> dict:
	"""浏览器解出 Turnstile 后，用服务器保存的 Cookie 提交对应账号。

	**一次性验证结果只提交一次**：`req.turnstile` 直接作为第三参数交给
	`sign_in_newapi`，本函数内部没有重试循环，失败也不复用同一 token 再打一次。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	if site.disabled:
		return {'success': False, 'error': f'{site.label} 已禁用'}
	accounts = active_newapi_accounts(site, svc)
	try:
		_validate_newapi_accounts(accounts, svc)
	except ValueError as e:
		return {'success': False, 'error': str(e)}
	account = next((a for a in accounts if a.name == req.name and a.auth == 'cookie'), None)
	if account is None:
		return {'success': False, 'error': 'Cookie 账号不存在或已禁用'}
	if not req.turnstile.strip():
		return {'success': False, 'error': '缺少 Turnstile 验证结果'}
	checked_at = _now(svc).timestamp()
	result = await deps.sign_in_newapi()(site, account, req.turnstile)
	if result.get('success'):
		current, err = _site_or_error(site_id, svc)
		if err or current.disabled or current.domain != site.domain:
			return {'success': False, 'error': '站点配置已变化，请刷新后核对签到状态'}
		accounts = active_newapi_accounts(current, svc)
		error = _persist_checkin_confirmations(current, accounts, SiteCheckinSyncRequest(confirmed=[SiteCheckinConfirmation(
			name=account.name, auth=account.auth, user_id=account.identity,
			status='already' if result.get('already_signed') else 'signed', checked_at=checked_at,
		)]), svc)
		if error:
			return {'success': False, 'error': error}
	return {'success': True, 'result': result}


async def site_checkin_sync(site_id: str, req: SiteCheckinSyncRequest | None = None, service: CheckinService | None = None) -> dict:
	"""在浏览器脚本签完之后，从站点核对每个账号的真实签到状态。

	`GET /api/user/checkin` 没有挂 Turnstile 中间件（只有 POST 挂了，见 new-api 的
	router/api-router.go），所以服务器随时能读到 `stats.checked_in_today`。用它核对，
	就不需要浏览器脚本把结果回传 —— 脚本跑在站点的 HTTPS 页面上，受混合内容策略
	限制本来也无法 fetch 回 HTTP 的本服务。

	顺便查一次余额写入今日快照，与 run_newapi_checkin 的口径保持一致。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	if site.disabled:
		return {'success': False, 'error': f'{site.label} 已禁用'}
	accounts = [a for a in _load_newapi_accounts(site, svc) if not a.disabled]
	if not accounts:
		return {'success': False, 'error': f'没有 {site.label} 账号'}
	try:
		_validate_newapi_accounts(accounts, svc)
	except ValueError as e:
		return {'success': False, 'error': str(e)}

	today = _now(svc).strftime('%Y-%m-%d')
	# 明确 POST 成功先落盘，后续 GET 失败不会丢失成功；验证框变绿不是签到成功。
	error = _persist_checkin_confirmations(site, accounts, req, svc)
	if error:
		return {'success': False, 'error': error}

	sem = asyncio.Semaphore(site.concurrency or NEWAPI_CONCURRENCY)
	results: dict = {}

	async def _one(acc: NewapiAccountItem):
		async with sem:
			info = await deps.newapi_checkin_info()(site, acc)
			bal = await deps.query_balance_newapi()(site, acc)
		if not info.get('success') or not isinstance(info.get('checked_in_today'), bool):
			# 查询本身失败（WAF 拦截 / token 失效 / 网络不通）：不知道账号真实签到状态。
			# 下方合并时再考虑已确认的成功，响应与落盘状态必须一致。
			results[acc.name] = {
				'name': acc.name, 'auth': acc.auth, 'user_id': acc.identity, 'success': False, 'verified': False,
				'message': info.get('error') or '站点未返回今日签到状态',
				'quota': bal.get('quota') if bal.get('success') else None,
				'used': bal.get('used') if bal.get('success') else None,
			}
			return
		checked = bool(info.get('checked_in_today'))
		results[acc.name] = {
			'name': acc.name,
			'auth': acc.auth,
			'user_id': acc.identity,
			'success': checked,
			'verified': True,
			'checked': checked,
			'message': '今日已签到' if checked else '今日未签到',
			'already_signed': checked,
			'total_checkins': info.get('total_checkins'),
			'quota': bal.get('quota') if bal.get('success') else None,
			'used': bal.get('used') if bal.get('success') else None,
		}

	await asyncio.gather(*[_one(a) for a in accounts])

	if _now(svc).strftime('%Y-%m-%d') != today:
		return {'success': False, 'error': '日期已变化，请重新同步今日签到状态'}
	current, err = _site_or_error(site_id, svc)
	if err or current.disabled or current.domain != site.domain:
		return {'success': False, 'error': '站点配置已变化，请刷新后核对签到状态'}
	# 在途请求期间可能删除、禁用或更换账号，不向新身份写回旧结果。
	accounts = active_newapi_accounts(current, svc)
	ordered = [results[a.name] for a in accounts if a.name in results
		and (results[a.name]['auth'], results[a.name]['user_id']) == (a.auth, a.identity)]
	now_str = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
	st = svc.newapi_state(site)
	# 等待上游期间可能有另一轮同步刚确认成功，合并时再取最新状态。
	prev_accounts = _current_checkin_records(st, accounts, today)
	st['date'] = today
	st['trigger'] = 'browser'
	st['started_at'] = st.get('started_at') or now_str
	st['finished_at'] = now_str
	st['total'] = len(accounts)
	st['accounts'] = dict(prev_accounts)
	st['logs'] = []
	for r in ordered:
		account = next(a for a in accounts if a.name == r['name'])
		if r.get('quota') is not None and r.get('used') is not None:
			_record_usage(site.id, account.name, r['used'], r['quota'], site.tier, service=svc)
		old = prev_accounts.get(r['name'], {})
		if _confirmed_checkin(old, account):
			# 同一天的明确成功单调保持，GET 超时或暂时返回 false 都不能降级。
			r.update(success=True, status=old['status'], already_signed=old['status'] == 'already', message=old.get('message') or '今日已签到')
			st['accounts'][r['name']] = old
			continue
		if not r.get('verified'):
			# 查询失败是未知；已有明确的 POST 拒绝仍保留其失败信息。
			status = old.get('status') or 'pending'
			msg = old.get('message') if status == 'failed' else f'状态核对失败：{r["message"]}'
			r['status'] = status
			r['message'] = msg
			st['accounts'][r['name']] = {'status': status, 'message': msg, 'time': now_str, 'auth': account.auth, 'user_id': account.identity, 'confirmed_by_frontend': old.get('confirmed_by_frontend', False)}
			add_newapi_checkin_log(site, f'{r["name"]}: {msg}', svc)
			continue
		checked = r['checked']
		r['status'] = 'already' if checked else ('failed' if old.get('status') == 'failed' else 'pending')
		if r['status'] == 'failed':
			r['message'] = old.get('message') or r['message']
		st['accounts'][r['name']] = {
			'status': r['status'],
			'message': r['message'],
			'time': now_str,
			'auth': account.auth,
			'user_id': account.identity,
		}
		add_newapi_checkin_log(site, f'{r["name"]}: {r["message"]}', svc)
	_recount_checkin(st, len(accounts))
	# 记账的最终提交点：全部有效结果合并完成后、正常返回前落盘一次
	# （不在每账号循环中 flush，保持批量写入语义）。
	_flush_usage(svc)
	add_newapi_checkin_log(
		site,
		f'{site.label} 状态同步：已签到 {st["signed"] + st["already"]} · 失败 {st["failed"]} · 待核对 {sum(v.get("status") == "pending" for v in st["accounts"].values())}'
		+ (f' · 需浏览器验证 {st["manual"]}' if st['manual'] else ''), svc
	)
	save_newapi_checkin_state(site, svc)

	return {
		'success': True,
		'results': ordered,
		'checked_in': st['signed'] + st['already'],
		'total': len(accounts),
		'status': _newapi_checkin_status_payload(site, svc),
	}


async def site_checkin_info_all(site_id: str, service: CheckinService | None = None) -> dict:
	"""读取某站点各账号的签到状态与奖励区间（不触发签到）"""
	svc = service_of(service)
	site, err = _site_or_error(site_id, svc)
	if err:
		return err
	accounts = active_newapi_accounts(site, svc)
	if not accounts:
		return {'success': False, 'error': f'没有 {site.label} 账号'}

	sem = asyncio.Semaphore(site.concurrency or NEWAPI_CONCURRENCY)

	async def _limited(a):
		async with sem:
			return await deps_of(svc).newapi_checkin_info()(site, a)

	results = await asyncio.gather(*[_limited(a) for a in accounts])
	return {'success': True, 'accounts': results}
