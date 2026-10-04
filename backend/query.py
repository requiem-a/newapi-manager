"""查询域：5 条查询路由、AgentRouter 出口轮换与站点健康读取（PY-06；R04-e 迁实例）。

本模块持有 PY-06 的**查询**整块：条件与行为逐字保留，只把所有者从入口
`balance_server.py` 换到这里。迁移前这些实现全部写在入口，入口只保留同名兼容转发。

覆盖范围（规格 §2 的「查询 / PY-06」5 条 + 「健康读取 / PY-06」1 条）：

| 外部入口 | 本模块实现 | 说明 |
| --- | --- | --- |
| `POST /api/query` | `query` | 旧桶 cookie 账号批量查余额（WAF 前置 + 并发） |
| `POST /api/token/query` | `query_with_token` | 旧桶 PAT 账号批量查余额 |
| `POST /api/login-accounts/query` | `query_login_accounts` | 账密账号顺序查余额（账号间 1.5s 防 429） |
| `GET /api/login-accounts/balances` | `login_accounts_balances` | 账密账号余额（出口轮换独占 + 记账提交点） |
| `POST /api/site/{site_id}/query` | `query_site` | 通用站点并发查余额 + 增量健康记录 |
| `GET /api/sites/health` | `sites_health` | 读健康记录（事实来源见下） |

## 依赖方向（R04-e：实例依赖，不再回读入口模块）

本模块**不反向 import 入口**，也**不再持有入口模块对象**（R04-e 删除 `_owner` /
`_name` / `_call` / `install`）。查询域的依赖与运行态都挂在**服务实例**上：

- `QueryService`（本模块）：实例字段 `waf_pass_cache`（出口探测结果缓存）与
  `balances_query_lock`（轮换独占锁）——迁移前它们是入口模块级对象；
- `QueryDeps`（本模块）：显式命名的依赖集合，由组合层（入口组装块 `_build_query_deps()`）
  注入。**每个字段都是零参可调用对象，返回「当前」的值/函数对象** —— 与迁移前的
  `_name(name)` 逐字同义，因此既有测试对入口名字（`query_balance` / `ExitRotator` /
  `WAF_*` / `_waf_pass_cache` / `datetime` …）的 monkeypatch 仍然拦截真实调用链，
  而不是「改了名字、实现还用自己那份」的空转绿。函数型名字的调用点写成
  `deps.<名字>()(…)`。

`default_service()` 返回模块默认实例（当前组合层使用的那个 app 的服务）；
模块级实现函数都接受可选的 `service=` 参数，R05 的按 app 组装会传自己的实例。

## 共享状态与所有者（不复制副本）

| 对象 | 权威持有方 | 本模块如何使用 |
| --- | --- | --- |
| `_balances_query_lock`（asyncio.Lock） | **本模块默认服务实例**（入口 `_balances_query_lock` 是同一对象的别名） | `service.balances_query_lock`；入口与 `backend.services.keys` 的 `in_rotation` 判定看到同一把锁 |
| `_waf_pass_cache`（dict，TTL 30 分钟） | **本模块默认服务实例**（入口 `_waf_pass_cache` 是同一对象的别名） | `service.waf_pass_cache`；就地 `update`，不进文件 |
| `_newapi_health`（健康记录内存缓存） | `backend/services/health.py` | 只经注入的 `load_newapi_health` / `record_site_health` 读写；本模块不持有字典 |
| 出口代数 | `backend/infra/http.py` | 切/恢复出口时调 `http.bump_exit_generation()` |
| 上游线程池 | `backend/infra/pool.py`（经 `backend.infra.lease` 的共享资源租约） | 每次提交现读进程唯一池，不新建池、不保存快照 |
| 今日用量内存缓存与落盘 | `backend/services/usage.py` | 只经注入的 `record_account_usage` 与 `flush_usage` |

`ExitRotator` 与 `_MihomoGroupSwitcher` 的**实现**搬到这里，但 `_KeysExitRotator`
（取全量密钥撞限流换出口）仍在 `backend/services/keys.py`：两者共用的是「按注入依赖
现读的本机 mihomo 控制器读取」，不是同一份状态。

## 本模块不做的事

不把监控扩展到所有账号类型、不做全局增量查询 UI、不做快照并发性能升级；不改变
`_run_with_rotation` 的 WAF 预算/重试/中止节奏，也不改变 `query_site` 的增量健康写入节奏。
"""

import asyncio
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from backend import config as cfg
from backend.infra import http
from backend.infra import lease as lease_infra
from backend.infra.cleanup import RestorePlan
from backend.models import LoginAccountItem, QueryRequest, TokenQueryRequest

# 并发上限的值与 backend.config 一致；**取用时经注入依赖现读**（测试会替换入口名字）。
ANYROUTER_CONCURRENCY = cfg.ANYROUTER_CONCURRENCY
NEWAPI_CONCURRENCY = cfg.NEWAPI_CONCURRENCY

# ── 出口轮换的参数（默认值与原入口一致；取用时经注入依赖现读，见各处）──────────
# 阿里云 WAF 对 agentrouter 的拦截（2026-08-22 实测）：同一出口 IP 连续 ~8 个 /api/user/self
# 触发滑块页；**吃过滑块页的 session cookie 换到任何 IP 依旧被拦，重登换新 cookie 立即恢复**；
# 被拦后快速重试还会升级成丢包（连接超时）。应对：ExitRotator 查询期间轮换 mihomo 出口
# （切到能过 WAF 的节点、结束后恢复原节点 —— 期间经 7890 的其它流量出口会跟着变），每轮每 IP 只查
# WAF_BATCH_SIZE 个账号，被拦的下一轮换 IP 重登再试。
MIHOMO_CONFIG_FILE = Path(os.environ.get('MIHOMO_CONFIG') or Path.home() / 'mihomo' / 'config.yaml')
MIHOMO_GROUP = os.environ.get('MIHOMO_GROUP', '')  # mihomo 代理组名，出口轮换用；空 = 不轮换（行为安全降级）
# 组里混着信息项（剩余流量/官网）和子分组（自动选择/故障转移），还有全部不可达的 V6 节点，都跳过
MIHOMO_NODE_SKIP = re.compile(r'剩余流量|重置|到期|建议|官网|自动选择|故障转移|V6')
WAF_BATCH_SIZE = 4  # 单个出口 IP 每轮最多查几个（实测 ~8 个触发滑块，留余量给重试）
WAF_ROUND_GAP = 4  # 换了新出口 IP 时，轮与轮之间的间隔秒数
WAF_DEGRADED_GAP = 20  # 没有轮换可用（同 IP 硬扛）时的间隔秒数
WAF_IP_BUDGET = 6  # 单个出口 IP 在整轮查询里的请求预算（实测 ~8 触发滑块）
WAF_COOLDOWN = 45  # 所有出口 IP 都花光预算时的冷却秒数（等 WAF 计数窗口滑过）
WAF_MAX_ATTEMPTS = 3  # 单个账号最多尝试次数（cookie 被滑块标记后要重登，反复被拦就放弃）
WAF_DEADLINE = 420  # 整轮查询的时长上限（秒），超时把剩余账号报错返回
WAF_ABORT_STREAK = 8  # 连续这么多个账号被拦且零成功就提前中止：再打只是给惩罚窗口续命
WAF_PASS_CACHE_TTL = 30 * 60  # 「哪些节点能过 WAF」的探测结果缓存（探测要 1~2 分钟，别每次点都来）

_FATAL_LOGIN_MARKS = ('密码', '封禁', '限流', '429')


class QueryDeps:
	"""查询域的外部依赖集合（组合层注入；字段名与旧入口名字一一对应）。

	**约定：每个字段都是零参可调用对象，返回当前的值/函数对象**，与迁移前的
	`_name('<字段名>')` 逐字同义。函数型名字在调用点写 `deps.<名字>()(…)`。
	入口组装块注入的是 `lambda: <入口名字>`，所以既有 monkeypatch 仍然决定真实行为。

	字段列表 = 本模块读取的全部外部名字（R04-e 的「旧符号 → 新所有者」映射表：
	旧 `_name('X')` → `deps.X()`）。
	"""

	__slots__ = (
		# mihomo 定位与出口探测
		'MIHOMO_CONFIG_FILE', 'MIHOMO_GROUP', 'MIHOMO_NODE_SKIP', 'WAF_PASS_CACHE_TTL',
		'_mihomo_controller', '_mihomo_call', '_query_egress_ip', '_probe_exit_passes_waf',
		'_LOCAL_PROXY', '_AGENTROUTER_PROXY', 'AGENTROUTER_ORG_CONFIG', 'USER_AGENT',
		'agentrouter_block_reason',
		# agentrouter 登录 / 余额
		'_agentrouter_session', 'agentrouter_real_balance', '_agentrouter_key_sessions',
		'_FATAL_LOGIN_MARKS', 'sign_in_login',
		# 轮换调度（类对象与预算/节奏常量）
		'ExitRotator', 'WAF_BATCH_SIZE', 'WAF_IP_BUDGET', 'WAF_ROUND_GAP', 'WAF_DEGRADED_GAP',
		'WAF_COOLDOWN', 'WAF_MAX_ATTEMPTS', 'WAF_ABORT_STREAK', 'WAF_DEADLINE',
		# 内部编排的入口兼容名（测试会整体替换它们）
		'_login_balance_one', '_run_with_rotation', '_query_login_balances',
		# 上游调用与账号读取
		'_get_waf_cookies_if_needed', 'query_balance', 'query_balance_with_token',
		'query_balance_login', 'query_balance_newapi', 'load_token_accounts',
		'load_login_accounts', 'load_newapi_accounts', 'ANYROUTER_CONCURRENCY', 'NEWAPI_CONCURRENCY',
		# 记账 / 健康 / 站点定位
		'record_account_usage', 'flush_usage', '_site_or_error', 'record_site_health',
		'load_newapi_health', '_validate_newapi_accounts',
		# R06.1：确认提交点（受锁保护的合并 + 认领标记防重复记账）
		'committer',
	)

	def __init__(self, **fields):
		for name in self.__slots__:
			setattr(self, name, fields.get(name))


class QueryService:
	"""一个 app 的查询服务：出口轮换运行态与依赖集合的唯一持有方（R04-e）。

	**状态全在实例字段上**（迁移前是入口模块级对象）：

	- `waf_pass_cache`：能过 WAF 的节点/出口 IP 探测缓存（dict，永不重绑，就地 update）；
	- `balances_query_lock`：出口轮换独占锁（轮换是全局动作，同一时刻只允许一轮）。

	`deps` 是组合层注入的依赖集合；未注入时取用点会显式报错（而不是静默回退到
	某个隐式全局）——见 `deps_of()`。
	"""

	def __init__(self, *, deps=None):
		self.deps = deps
		self.waf_pass_cache: dict = {'ts': 0.0, 'nodes': [], 'ips': []}
		self.balances_query_lock = asyncio.Lock()
		# R06.2 第 1/5 条：有 raw work 在途（已切出口但还没恢复）时，新同类运行不得抢出口。
		# `rotator_restore_pending` 由 `_run_with_rotation` 在 prepare 已切出口后置位，
		# 恢复完成后清除；锁本身仍是既有独占语义（同一时刻只允许一轮轮换）。
		self.rotator_restore_pending = False
		# R06.5.1：不可丢失的出口恢复责任（超时移交时由 CleanupCoordinator 接管）。
		# 只保存 controller/group/original/同步控制器调用/owner token —— 不保存入口模块、
		# asyncio Task 或 Lock（`RestorePlan` 的字段约束）。
		self.restore_plan = RestorePlan()


# 默认实例（当前组合层使用的 app 服务）。入口的 `_waf_pass_cache` /
# `_balances_query_lock` 是它两个字段的**别名**（同一对象，永不重绑）。
_default = QueryService()


def default_service() -> QueryService:
	"""模块默认服务实例（当前组合层使用的那个 app 的服务）。"""
	return _default


def service_of(service: QueryService | None = None) -> QueryService:
	"""取要使用的服务实例：显式传入优先，其次**当前 app runtime**，最后模块默认实例。

	R05.1：路由经工厂的请求级中间件激活本 app 的 runtime，因此请求内取到的是
	**该 app 自己的**查询服务（出口探测缓存/轮换独占锁不跨 app 共享）；未激活时
	（纯单测、导入期、兼容转发）保持原行为（模块默认实例）。
	"""
	if service is not None:
		return service
	from backend import runtime as runtime_mod

	current = runtime_mod.current_service('query_service')
	return current if current is not None else _default


def configure(deps: QueryDeps, *, service: QueryService | None = None) -> QueryService:
	"""组装时把依赖注入**指定实例**（默认实例）；不写任何模块级全局依赖。"""
	target = service_of(service)
	target.deps = deps
	return target


def deps_of(service: QueryService | None = None) -> QueryDeps:
	"""当前生效的依赖集合；未注入时抛明确错误（不静默回退隐式全局）。"""
	deps = service_of(service).deps
	if deps is None:
		raise RuntimeError('backend.query 依赖未注入：请先调用 configure(QueryDeps, service=...)')
	return deps


def _mihomo_controller(service: QueryService | None = None) -> tuple[str, str] | None:
	"""从 mihomo 配置读 (controller 地址, secret)；读不到返回 None（此时不轮换）。"""
	try:
		text = deps_of(service).MIHOMO_CONFIG_FILE().read_text(encoding='utf-8')
	except OSError:
		return None
	addr = secret = None
	for line in text.splitlines():
		if addr is None and line.startswith('external-controller:'):
			addr = line.split(':', 1)[1].strip()
		elif secret is None and line.startswith('secret:'):
			secret = line.split(':', 1)[1].strip().strip('\'"')
	if not addr:
		return None
	host, _, port = addr.rpartition(':')
	host = host.strip('[]')
	if host in ('0.0.0.0', '::', ''):
		host = '127.0.0.1'
	return f'http://{host}:{port}', secret or ''


def _mihomo_call(method: str, url: str, secret: str, body: dict | None = None):
	"""同步调 mihomo controller；异常返回 None（本地服务，失败就当不可用）。"""
	from curl_cffi import requests as cffi_requests

	try:
		return cffi_requests.request(
			method, url, headers={'Authorization': f'Bearer {secret}'}, json=body, timeout=8,
		)
	except Exception:
		return None


def _mihomo_endpoint(service: QueryService | None = None) -> tuple[str, str]:
	"""mihomo controller 的 (地址, secret)；读不到时给空串（走「不轮换」分支）。"""
	ctl = deps_of(service)._mihomo_controller()()
	return (ctl[0], ctl[1]) if ctl else ('', '')


async def _mihomo_select_via_module(node: str, service: QueryService | None = None) -> bool:
	"""按注入依赖切 mihomo 节点（patch 入口 `_mihomo_call` 仍生效）。

	R04-a §3.3 item 4：这是**出口切换的唯一实现**（入口的重复实现已删除，入口只保留
	兼容名指向本函数）。提交经共享资源租约（§R06.3），不再按名读入口的池代理。
	"""
	deps = deps_of(service)
	base, secret = _mihomo_endpoint(service)
	if not base:
		return False
	resp = await lease_infra.run_operation(
		'query:mihomo-select', deps._mihomo_call(), 'PUT',
		f'{base}/proxies/{quote(deps.MIHOMO_GROUP())}', secret, {'name': node},
	)
	return resp is not None and resp.status_code < 300


async def _query_egress_ip(service: QueryService | None = None) -> str | None:
	"""当前代理出口的公网 IP。切完节点必须核对它 —— 节点名不同 ≠ 出口 IP 不同
	（实测原生 03/04 同 IP，专线 01/02 与 IPLC06 同 IP）。"""
	from curl_cffi import requests as cffi_requests

	local_proxy = deps_of(service)._LOCAL_PROXY()
	proxies = {'https': local_proxy, 'http': local_proxy}

	def _do():
		for url in ('https://api.ip.sb/ip', 'https://ifconfig.me/ip'):
			try:
				r = cffi_requests.get(url, proxies=proxies, timeout=6)
				if r.status_code == 200 and r.text.strip():
					return r.text.strip()
			except Exception:
				continue
		return None

	return await lease_infra.run_operation('query:egress-ip', _do)


async def _probe_exit_passes_waf(service: QueryService | None = None) -> bool:
	"""匿名探测当前出口能否过 agentrouter 的 WAF。

	打 /api/user/self 但带一次性假 cookie —— 即使被滑块标记，标记的也是这个假 cookie，
	不伤真账号的 session。拿到 JSON（401 也算）= 放行；滑块页/429/不可达 = 不放行。
	实测（2026-08-22）：原生/家宽/专线 IP 基本都过，廉价数据中心（Vless 系）被拦，
	与地区无关 —— 所以轮换池不挑地区，谁能过用谁。
	"""
	from curl_cffi import requests as cffi_requests

	deps = deps_of(service)
	config = deps.AGENTROUTER_ORG_CONFIG()

	def _do():
		try:
			r = cffi_requests.get(
				f'{config["domain"]}{config["user_info_path"]}',
				headers={
					'User-Agent': deps.USER_AGENT(),
					'Accept': 'application/json, text/plain, */*',
					'new-api-user': '1',
					'Authorization': 'Bearer probe',
					'cookie': 'session=probe',
				},
				proxies={'https': deps._AGENTROUTER_PROXY(), 'http': deps._AGENTROUTER_PROXY()},
				impersonate='chrome131',
				timeout=6,
			)
			return deps.agentrouter_block_reason()(r) is None
		except Exception:
			return False

	return await lease_infra.run_operation('query:probe-waf', _do)


class _MihomoGroupSwitcher:
	"""mihomo 代理组切换的公共底座：controller 定位、API 封装、原节点记忆与恢复。

	ExitRotator（余额/全签的 WAF 出口轮换）与 `backend.services.keys._KeysExitRotator`
	（取密钥撞限流换出口）共用这套机制，差别只在「怎么挑下一个节点」的策略（子类实现）。
	本类只保留 ExitRotator 一侧；keys 侧的实现归 PY-04，不再共用同一个类对象。

	依赖从**服务实例**取（R04-e）：构造时注入 `service`，`_api` / `_select` 现读
	`deps_of(service)`，因此池关停重建、入口名字被替换都立即生效。
	"""

	def __init__(self, service: QueryService | None = None):
		self._service = service_of(service)
		self._base, self._secret = None, None
		self._original = None
		self._nodes: list[str] = []
		self._idx = -1
		self._touched = False

	async def _api(self, method: str, path: str, body: dict | None = None):
		# 经共享资源租约提交（R04-c）：不保存池快照，每次现读进程唯一池。
		resp = await lease_infra.run_operation(
			f'query:mihomo-api:{method}', deps_of(self._service)._mihomo_call(),
			method, f'{self._base}{path}', self._secret, body,
		)
		if resp is None or resp.status_code >= 300:
			return None
		if method == 'GET':
			try:
				return resp.json()
			except Exception:
				return None
		return {}

	async def _select(self, node: str) -> bool:
		operation = lease_infra.rotation()
		if operation is not None:
			_fill_restore_plan(self, operation.plan, deps_of(self._service), self._service)
		with lease_infra.selecting(operation.plan if operation is not None else None):
			ok = await self._api('PUT', f'/proxies/{quote(deps_of(self._service).MIHOMO_GROUP())}', {'name': node})
		if ok is not None:
			self._touched = True
		return ok is not None

	async def restore(self) -> bool:
		"""恢复最初记住的原节点；返回是否**真的恢复成功**（§R06.2.5）。

		只有曾成功切换过（`_touched`）才有恢复责任；恢复失败不假报成功、也不清掉
		`_touched`（责任仍可追踪，`rotator_restore_pending` 保持置位）。成功恢复才
		bump 出口代数（原语义）。
		"""
		if not (self._touched and self._original):
			return False
		if await self._select(self._original):
			http.bump_exit_generation()  # 恢复原节点后同样要重新建连
			self._touched = False
			return True
		return False


class ExitRotator(_MihomoGroupSwitcher):
	"""查询期间轮换 mihomo 出口 IP，结束后恢复原节点。

	候选是组里**全部真实节点**（不限地区）：按实际出口 IP 去重后逐个用匿名探针实测能否过
	agentrouter 的 WAF，能过的都进轮换池（2026-08-22 实测约 10 个独立 IP：香港原生/新加坡/
	日本专线/韩国家宽/美国原生与专线）。探测结果缓存 WAF_PASS_CACHE_TTL —— 探测要 1~2 分钟，
	而且探测本身也在消耗各 IP 的 WAF 配额。

	controller 读不到 / 凑不出能过的节点时 start() 返回 False，查询退化为「不换 IP 只分批」。
	探测要切节点（期间影响用户经 7890 的其它流量），限时 150 秒。

	`waf_pass_cache` 与 `MIHOMO_*` / `WAF_*` 全部经**注入依赖现读**：测试替换入口名字
	真的改变行为，不会在「改了名字、实现还用自己那份」的空转里静默跑完真实等待。
	"""

	def __init__(self, service: QueryService | None = None):
		super().__init__(service)
		self._ips: list[str] = []

	@property
	def ip_count(self) -> int:
		return len(self._ips)

	async def start(self) -> bool:
		"""发现能过 WAF 的出口节点，记住原节点。优先用缓存。"""
		deps = deps_of(self._service)
		ctl = deps._mihomo_controller()()
		if not ctl:
			return False
		self._base, self._secret = ctl
		group = deps.MIHOMO_GROUP()
		info = await self._api('GET', f'/proxies/{quote(group)}')
		if not info or not info.get('all'):
			return False
		self._original = info.get('now')
		pass_cache = self._service.waf_pass_cache
		if pass_cache['nodes'] and time.time() - pass_cache['ts'] < deps.WAF_PASS_CACHE_TTL():
			pairs = [
				(n, ip) for n, ip in zip(pass_cache['nodes'], pass_cache['ips'])
				if n in info['all'] and n != self._original
			]
			if pairs:
				# 缓存路径不再核对出口 IP（节点 IP 会漂移）；漂移导致撞上热 IP 由运行时的预算/热度记账兜底
				self._nodes = [n for n, _ in pairs]
				self._ips = [ip for _, ip in pairs]
				self._idx = -1
				return True
		used = set()
		if self._original:
			used.add(self._original)
		orig_ip = await deps._query_egress_ip()()
		if orig_ip:
			used.add(orig_ip)  # 用户刚被拦过的 IP，别再拿它查询
		t0 = time.time()
		node_skip = deps.MIHOMO_NODE_SKIP()
		for name in info['all']:
			if time.time() - t0 > 150:
				break
			if node_skip.search(name) or name in used:
				continue
			if not await self._select(name):
				continue
			ip = await deps._query_egress_ip()()
			if not ip or ip in used:
				continue  # 不可达，或与已试过的节点同 IP（同 IP 的 WAF 行为相同）
			used.add(ip)
			if await deps._probe_exit_passes_waf()():
				self._nodes.append(name)
				self._ips.append(ip)
		if not self._nodes:
			await self.restore()
			return False
		pass_cache.update(ts=time.time(), nodes=list(self._nodes), ips=list(self._ips))
		print(f'[AGENTROUTER] 出口探测完成：{len(self._ips)} 个能过 WAF 的独立 IP')
		self._idx = -1
		return True

	async def next_ip(self) -> None:
		"""切到下一个出口 IP；池子小就轮着用（轮与轮的间隔由调用方控制）。"""
		if not self._nodes:
			return
		self._idx = (self._idx + 1) % len(self._nodes)
		if await self._select(self._nodes[self._idx]):
			http.bump_exit_generation()  # 逼后续请求重新建连，否则旧隧道还钉在上一个出口上

	@property
	def current(self) -> int:
		"""当前用的是第几个出口 IP（-1 表示还没切过）"""
		return self._idx


async def _login_balance_one(account: LoginAccountItem, force: bool, service: QueryService | None = None) -> dict:
	"""查单个账号余额。fatal=True 的失败（密码错/封禁/限流）换 IP 重试也没用。"""
	deps = deps_of(service)
	marks = deps._FATAL_LOGIN_MARKS()

	def _login_err(e: Exception) -> dict:
		msg = f'{e}'[:120]
		return {'name': account.name, 'success': False, 'error': msg, 'fatal': any(m in msg for m in marks)}

	try:
		cookies, user_id = await deps._agentrouter_session()(account, force=force)
	except Exception as e:
		return _login_err(e)
	real, why = await deps.agentrouter_real_balance()(cookies, user_id)
	# 被 WAF 拦或被限流时当场重登也没用（拦的是 cookie/IP），只有 session 失效才值得马上重来
	if real is None and 'WAF' not in (why or '') and '限流' not in (why or ''):
		deps._agentrouter_key_sessions().pop(account.name, None)
		try:
			cookies, user_id = await deps._agentrouter_session()(account)
		except Exception as e:
			return _login_err(e)
		real, why = await deps.agentrouter_real_balance()(cookies, user_id)
	if real is not None:
		return {
			'name': account.name,
			'success': True,
			'quota': real['quota'],
			'used': real['used'],
			'username': real['username'],
		}
	return {
		'name': account.name,
		'success': False,
		'error': f'读取余额失败：{why}'[:160],
		'fatal': '限流' in (why or ''),
	}


async def _run_with_rotation(
	accounts: list, work, initial_force: bool = False, on_result=None, should_stop=None,
	service: QueryService | None = None,
) -> tuple[list[dict], bool]:
	svc = service_of(service)
	async with lease_infra.rotation_scope(lease_infra.current_lease(), 'query:rotation') as operation:
		try:
			return await _run_with_rotation_impl(accounts, work, initial_force, on_result, should_stop, service)
		finally:
			svc.restore_plan = operation.plan
			def finished(_future):
				if svc.restore_plan is operation.plan:
					svc.rotator_restore_pending = operation.plan.active()
			operation.completion.add_done_callback(finished)


async def _run_with_rotation_impl(
	accounts: list, work, initial_force: bool = False, on_result=None, should_stop=None,
	service: QueryService | None = None,
) -> tuple[list[dict], bool]:
	"""分批 + 轮换出口 IP 地跑 work(account, force)，返回 (与 accounts 同序的结果, 是否提前中止)。

	调度规则（都是 2026-08-22 实测出的 WAF 行为）：
	- 每个出口 IP 有 WAF_IP_BUDGET 的请求预算，花光就换下一个；全花光就冷却 WAF_COOLDOWN 秒；
	- 被 WAF 拦/超时的账号换 IP 重试（cookie 被滑块标记后重登是唯一解法），最多 WAF_MAX_ATTEMPTS 次；
	- 连续 WAF_ABORT_STREAK 个被拦零成功就提前中止：再打只是给惩罚窗口续命；
	- 整轮有 WAF_DEADLINE 的时长上限，超时把剩余账号明确报错（别让前端无限等）；
	- 只在真的轮换成功时才重试 —— 没有新 IP，同一 IP 上重试也过不去（实测）。

	work 返回的 dict 用 success / fatal / error(message) 表达结果，fatal=True 的失败换 IP 也没用；
	on_result 在每个账号到达终态时回调，签到流程用它更新进度面板；
	should_stop 每轮开始前询问一次，返回 True 就停 —— fast 全签靠它响应停止按钮。

	**R06.2 第 1/5 条（清理边界）**：`rotator.start()`（prepare：读 controller、探测出口、
	**已经可能切节点**）与 `rotator.next_ip()`（真的切出口）都在同一个 `try/finally` 内；
	取消/普通异常都会在 `finally` 里恢复 original，且**重复取消不会撤销这次恢复**
	（`cleanup.await_protected`：等待者被取消不撤销唯一收尾责任）。有 raw work 在途时
	`service.rotator_restore_pending` 保持置位，新同类运行不得抢出口；未完成的恢复责任
	写进 `service.restore_plan`，供调用方挂到租约的收尾上下文（§R06.5.1）。

	所有 WAF 参数与 `ExitRotator` 均经**注入依赖现读**：既有 `monkeypatch.setattr(bs,
	'WAF_ROUND_GAP', 0)` / `bs.ExitRotator` 替换仍决定真实行为。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	rotator = deps.ExitRotator()()
	# 恢复责任容器（§R06.5.1）：本轮真的切过出口才 active；由调用方在结束时挂到租约上。
	plan = lease_infra.rotation().plan
	plan.controller_call = None
	todo = [(a, initial_force) for a in accounts]
	attempts = {a.name: 0 for a in accounts}
	final: dict[str, dict] = {}
	# 已在单项成功点回调过 `on_result` 的账号（成功项不重试，回调只发生一次）
	reported: set[str] = set()
	aborted = False
	ip_use = [0] * max(1, rotator.ip_count)
	deadline = time.time() + deps.WAF_DEADLINE()
	consec_fail = 0
	try:
		# prepare 也在保护区内：`start()` 内部会切节点探测出口，取消/异常都必须恢复。
		rotated = await rotator.start()
		if rotated:
			print(f'[AGENTROUTER] 出口轮换就绪：{rotator.ip_count} 个 IP')
		# 出口已被碰过（探测/切换）→ 置位恢复责任；恢复成功后才清除。
		if getattr(rotator, '_touched', False) or rotated:
			svc.rotator_restore_pending = True
		# 超时移交用：把恢复责任（controller/group/original + 同步调用）写进 RestorePlan，
		# 只保存这些值，不保存入口模块或任何 asyncio 对象（§R06.5）。
		_fill_restore_plan(rotator, plan, deps, svc)
		svc.restore_plan = plan
		ip_use = [0] * max(1, rotator.ip_count)
		batch_size = deps.WAF_BATCH_SIZE()
		ip_budget = deps.WAF_IP_BUDGET()
		round_gap = deps.WAF_ROUND_GAP()
		degraded_gap = deps.WAF_DEGRADED_GAP()
		cooldown = deps.WAF_COOLDOWN()
		max_attempts = deps.WAF_MAX_ATTEMPTS()
		abort_streak = deps.WAF_ABORT_STREAK()
		while todo and time.time() < deadline and not aborted:
			if should_stop and should_stop():
				for a, _ in todo:
					final[a.name] = {'name': a.name, 'success': False, 'error': '已手动停止', 'message': '已手动停止'}
				todo.clear()
				break
			if rotated:
				# 挑一个还有预算的出口 IP；全热就冷却一轮（不消耗账号）
				for _ in range(len(ip_use)):
					await rotator.next_ip()
					if ip_use[rotator.current] < ip_budget:
						break
				else:
					print(f'[AGENTROUTER] 出口 IP 都到预算，冷却 {cooldown}s')
					await asyncio.sleep(cooldown)
					ip_use = [0] * len(ip_use)
					continue
			chunk, todo = todo[:batch_size], todo[batch_size:]

			async def _confirmed(account, force):
				"""**单项 await → 身份校验 → 观测提交**（§R06.1）。

				确认在**每个单项任务内部**完成，不等整个 `gather` 返回：一个批里有慢账号时，
				先成功的账号已经进入 completion ledger 并合并进内存，取消/异常都不会丢。
				成功的终态在这里就回调 `on_result`（成功不会再重试，不存在重复上报）；
				失败的账号可能进重试队列，由外层循环在到达终态时回调。
				"""
				r = await work(account, force)
				if r.get('success'):
					reported.add(account.name)
					hook = getattr(svc, 'confirm_result_hook', None)
					if hook is not None:
						hook(account, r)
					if on_result:
						on_result(account, r)
				return r

			outcomes = await asyncio.gather(*[_confirmed(a, f) for a, f in chunk])
			cur = rotator.current if rotated else 0
			# 被 WAF 拦/连接超时说明这个 IP 已经热了，额外记账让下一轮尽快换掉它
			hot = sum(
				1
				for r in outcomes
				if not r.get('success') and any(
					m in (r.get('error') or r.get('message') or '') for m in ('WAF', 'Failed to perform')
				)
			)
			ip_use[cur] += len(chunk) + hot
			for (account, _), r in zip(chunk, outcomes):
				attempts[account.name] += 1
				consec_fail = 0 if r.get('success') else consec_fail + 1
				if r.get('success') or r.get('fatal') or not rotated or attempts[account.name] >= max_attempts:
					final[account.name] = r
					if on_result and account.name not in reported:
						on_result(account, r)
				else:
					todo.append((account, True))
			if consec_fail >= abort_streak:
				aborted = True
				print(f'[AGENTROUTER] 连续 {consec_fail} 个账号被拦且零成功，提前中止（WAF 惩罚期）')
			elif todo:
				await asyncio.sleep(round_gap if rotated else degraded_gap)
		for a in accounts:
			if a.name not in final:
				msg = (
					'WAF 惩罚期（出口 IP 连续被拦），本次提前中止 —— 等 30~60 分钟再点一次重试即可，已完成的账号不受影响'
					if aborted
					else '超时未完成（出口 IP 都在 WAF 冷却），稍后再试'
				)
				final[a.name] = {'name': a.name, 'success': False, 'error': msg, 'message': msg}
	finally:
		# 恢复 original：普通异常、取消都走这里；重复取消不撤销这次收尾（§R06.2.5）。
		try:
			await _restore_rotator(rotator, svc)
		finally:
			# 恢复后的真实状态写回 RestorePlan：成功恢复则无责任；失败/未恢复保留责任。
			plan.touched = plan.touched or bool(getattr(rotator, '_touched', False))
			plan.original = getattr(rotator, '_original', None)
	return [final[a.name] for a in accounts], aborted


def _fill_restore_plan(rotator, plan, deps, service) -> None:
	"""把当前轮换器的恢复责任写进 `RestorePlan`（§R06.5：只存值 + 同步控制器调用）。

	`plan` 是 `backend.infra.cleanup.RestorePlan`；本函数只填字段，不持有任何 app/loop。
	从未真正切换过（`_touched` 假）时 `touched=False`，因此不会凭空恢复。
	"""
	try:
		plan.operation_id = plan.operation_id or 'query:rotation'
		plan.app_id = plan.app_id or getattr(service, 'app_id', '') or 'app'
		base, secret = deps._mihomo_controller()() or ('', '')
		plan.controller = rotator._base or base
		plan.secret = rotator._secret or secret
		plan.group = deps.MIHOMO_GROUP()
		plan.original = rotator._original
		plan.touched = plan.touched or bool(getattr(rotator, '_touched', False))
		if plan.controller_call is None:
			call = deps._mihomo_call()
			plan.controller_call = (
				lambda method, url, secret, body=None: call(method, url, secret, body)
			)
	except Exception as e:  # 登记失败不影响业务；责任仍在 finally 里
		print(f'[AGENTROUTER] 恢复责任登记失败（不影响本轮恢复）: {e!r}')


async def _restore_rotator(rotator, service) -> None:
	"""恢复原节点并清掉「恢复未完成」标记；恢复失败不假报成功（责任仍可追踪）。

	恢复动作包在受保护任务里（`cleanup.await_protected`）：等待者被取消时**不撤销**这次
	恢复（§R06.2.5「重复 cancel 不能取消唯一收尾责任」），标记由恢复任务自己按结果清除。
	"""
	restore = getattr(rotator, 'restore', None)
	if restore is None:
		return
	from backend.infra import cleanup as cleanup_infra

	async def _run() -> bool:
		try:
			restored = await restore()
		except Exception as e:
			print(f'[AGENTROUTER] 出口恢复失败（责任保留）: {e!r}')
			return False
		if restored:
			service.rotator_restore_pending = False
		return bool(restored)

	# 等待者被取消时 CancelledError 继续向外传播，但内层恢复仍在跑（受保护）。
	if isinstance(rotator, _MihomoGroupSwitcher) and lease_infra.rotation() is not None:
		# The process owner waits for raw work, then restores through a synchronous plan.
		_fill_restore_plan(rotator, lease_infra.rotation().plan, deps_of(service), service)
		return
	await cleanup_infra.await_protected(_run())


def retain_restore_responsibility(service: QueryService | None = None) -> bool:
	"""把**未完成的出口恢复责任**挂到当前租约的收尾上下文（§R06.5.1）。

	调用点：业务路径（`login_accounts_balances` / fast 全签）在轮换结束或取消后。
	只有真正切换过且尚未恢复（`plan.active()`）才挂；挂上之后，若 app 退出时租约
	收束超时，`handoff_timeout` 会把这个 `RestorePlan`（controller/group/original +
	同步控制器调用）连同 raw Futures 一起强引用给进程级 CleanupCoordinator。
	"""
	svc = service_of(service)
	plan = getattr(svc, 'restore_plan', None)
	if plan is None or not plan.active():
		return False
	if plan.managed:
		return True
	lease = _current_lease()
	if lease is None:
		return False
	context = getattr(lease, 'handoff_context', None)
	if context is None:
		return False
	plans = list(context.get('restore_plans') or ())
	if plan not in plans:
		plans.append(plan)
	context['restore_plans'] = tuple(plans)
	return True


def _current_lease():
	"""当前生效的共享资源租约：优先当前 runtime 的本轮租约，否则进程默认租约。"""
	return lease_infra.current_lease()


async def _query_login_balances(
	accounts: list, live: bool, service: QueryService | None = None, on_result=None,
) -> list[dict]:
	"""余额查询的轮换封装（work 见 _login_balance_one，调度见 _run_with_rotation）。

	两个内部编排都经**注入依赖现读**：既有 `monkeypatch.setattr(bs, '_run_with_rotation', ...)`
	/ `bs._login_balance_one` 仍然拦截真实调用链。

	`on_result(account, result)` 在每个账号到达终态时回调 —— R06.1 的单项确认点用它
	（取消/异常时已确认的成功不会丢）。
	"""
	deps = deps_of(service)
	results, _ = await deps._run_with_rotation()(
		accounts, deps._login_balance_one(), initial_force=live, on_result=on_result,
	)
	return results


async def _sign_in_one(account: LoginAccountItem, force: bool, service: QueryService | None = None) -> dict:
	"""一键全签轮换调度里的单个账号。

	agentrouter **登录即签到**，sign_in_login 每次都是全新登录，force 参数没有额外作用，
	保留它是为了与 _run_with_rotation 的 work(account, force) 接口一致。
	密码错/封禁/限流这类失败换 IP 也没用（fatal），WAF/超时交给调度器换 IP 重试。

	实现归本模块（查询/余额域的轮换调度）；`backend.checkin` 的 fast 全签经注入依赖
	现读它，因此既有替换点不变。
	"""
	deps = deps_of(service)
	marks = deps._FATAL_LOGIN_MARKS()
	try:
		r = await deps.sign_in_login()(account)
	except Exception as e:
		msg = f'{type(e).__name__}: {e}'[:120]
		return {'name': account.name, 'success': False, 'error': msg, 'message': msg, 'fatal': True}
	msg = str(r.get('message') or '')
	out = {'name': account.name, **r}
	out['fatal'] = any(m in msg for m in marks)
	return out


# ── 5 条查询路由 ─────────────────────────────────────────────────────────────


async def query(req: QueryRequest, service: QueryService | None = None):
	"""批量查询账号余额（旧桶 cookie 账号）"""
	deps = deps_of(service)
	waf_cookies = await deps._get_waf_cookies_if_needed()()
	if not waf_cookies :
		return {'success': False, 'error': 'WAF cookies 获取失败，请稍后重试'}

	sem = asyncio.Semaphore(deps.ANYROUTER_CONCURRENCY())

	async def limited_query(acc):
		async with sem:
			return await deps.query_balance()(acc, waf_cookies)

	tasks = [limited_query(acc) for acc in req.accounts]
	results = await asyncio.gather(*tasks)

	total_quota = sum(r.get('quota', 0) for r in results if r.get('success'))
	total_used = sum(r.get('used', 0) for r in results if r.get('success'))

	return {
		'success': True,
		'results': results,
		'summary': {
			'total_quota': round(total_quota, 2),
			'total_used': round(total_used, 2),
			'account_count': len(results),
			'success_count': sum(1 for r in results if r.get('success')),
		},
	}


async def query_with_token(req: TokenQueryRequest | None = None, service: QueryService | None = None):
	"""使用 access_token 批量查询账号余额
	如果不传 accounts，则从 new_accounts_config.json 读取
	"""
	deps = deps_of(service)
	if req and req.accounts:
		accounts = req.accounts
	else:
		accounts = deps.load_token_accounts()()
		if not accounts:
			return {'success': False, 'error': 'new_accounts_config.json 不存在或为空'}

	waf_cookies = await deps._get_waf_cookies_if_needed()()
	if not waf_cookies :
		return {'success': False, 'error': 'WAF cookies 获取失败，请稍后重试'}

	sem = asyncio.Semaphore(deps.ANYROUTER_CONCURRENCY())

	async def limited_query(acc):
		async with sem:
			return await deps.query_balance_with_token()(acc, waf_cookies)

	tasks = [limited_query(acc) for acc in accounts]
	results = await asyncio.gather(*tasks)

	total_quota = sum(r.get('quota', 0) for r in results if r.get('success'))
	total_used = sum(r.get('used', 0) for r in results if r.get('success'))

	return {
		'success': True,
		'results': results,
		'summary': {
			'total_quota': round(total_quota, 2),
			'total_used': round(total_used, 2),
			'account_count': len(results),
			'success_count': sum(1 for r in results if r.get('success')),
		},
	}


async def query_login_accounts(service: QueryService | None = None):
	"""查询所有 agentrouter.org 账号余额"""
	deps = deps_of(service)
	accounts = deps.load_login_accounts()()
	if not accounts:
		return {'success': False, 'error': 'agentrouter_accounts.json 不存在或为空'}

	# 登录接口有按 IP 限流，顺序处理并在账号之间加延迟以规避 429
	results = []
	for i, acc in enumerate(accounts):
		if i > 0:
			await asyncio.sleep(1.5)
		results.append(await deps.query_balance_login()(acc))
	total_quota = sum(r.get('quota', 0) for r in results if r.get('success'))
	total_used = sum(r.get('used', 0) for r in results if r.get('success'))
	return {
		'success': True,
		'results': results,
		'summary': {
			'total_quota': round(total_quota, 2),
			'total_used': round(total_used, 2),
			'account_count': len(results),
			'success_count': sum(1 for r in results if r.get('success')),
		},
	}


async def login_accounts_balances(live: bool = False, names: str = '', service: QueryService | None = None):
	"""返回每个 agentrouter（Login）账号的余额。

	复用缓存 session 只打 /api/user/self；`live=true` 强制全部重登；`names=a,b` 只查指定账号
	（按名字精确匹配，逗号分隔）。结果写进今日快照当基线，今日用量从第二次查询起就能算出来。

	因为 WAF 按出口 IP + cookie 拦截（见 ExitRotator 的注释），这里不能全量并发：
	_query_login_balances 分批轮换出口 IP，一轮全量约 1~2 分钟。轮换是全局动作，
	同一时刻只允许一轮查询（重复点击会收到「查询进行中」）。

	**R06.1 记账提交点（单项成功点）**：每个账号到达终态时**立即**校验身份/日期并合并
	（`_confirm_usage` → completion ledger + 受锁保护的服务方法），不再等整批 `gather`
	才承认成功 —— 取消/异常都不会丢掉取消前已经解码的成功（SPEC-S06 / PY06-D）。
	正常路径仍在批尾 flush 一次（既有批量写语义，不退回逐账号整文件重写）；
	取消路径由外层 finally 提交尚未认领的项（claim 标记保证不重复记账）。
	轮换独占锁在 `async with` 结束时释放，取消路径不会把轮换独占权带走。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	accounts = deps.load_login_accounts()()
	if names:
		wanted = {n.strip() for n in names.split(',') if n.strip()}
		accounts = [a for a in accounts if a.name in wanted]
	if not accounts:
		return {
			'success': True,
			'results': [],
			'summary': {'total_quota': 0, 'total_used': 0, 'account_count': 0, 'success_count': 0},
		}
	lock = svc.balances_query_lock
	if lock.locked():
		return {'success': False, 'error': '已有一轮 AgentRouter 查询在进行中（要轮换出口 IP，必须独占），请等它结束再点'}
	today = _now_of(deps).strftime('%Y-%m-%d')
	committer = deps.committer()
	if committer is not None:
		committer.begin_run('login-balances')
	# 单项确认钩子挂在服务实例上（不改变 `_query_login_balances` 的既有签名，替换点不变）：
	# `_run_with_rotation` 在每个账号到达终态时调用它 → 取消/异常都不丢已解码的成功。
	previous_hook = getattr(svc, 'confirm_result_hook', None)
	svc.confirm_result_hook = _confirm_balance_result(svc, deps, today)
	svc.restore_plan = RestorePlan(operation_id='query:rotation', app_id=getattr(svc, 'app_id', '') or 'app')
	results: list[dict] = []
	try:
		try:
			async with lock:
				results = await deps._query_login_balances()(accounts, live)
		except BaseException:
			# 取消/异常：提交已确认项并落盘，再原样传播（§R06.1「外层 finally 只 flush 已确认项」）。
			_commit_pending(svc)
			_flush_usage(svc)
			raise
	finally:
		svc.confirm_result_hook = previous_hook
		# §R06.2.5：有 raw work 在途（出口已切未恢复）时，恢复责任挂到当前租约的收尾上下文，
		# 新同类运行不得抢出口；重复 cancel 也不会丢掉这次收尾。
		retain_restore_responsibility(svc)
	# 正常批尾：对返回结果再确认一次（claim 标记保证与钩子重复的部分不重复记账；
	# 覆盖 `_query_login_balances` 被替换成不回调的替身的情形）。
	for r in results:
		_confirm_balance_row(svc, deps, today, r)
	_commit_pending(svc)
	_flush_usage(svc)  # 记账的最终提交点：一批结果完成后落盘一次
	failed = sum(1 for r in results if not r.get('success'))
	if failed:
		print(f'[AGENTROUTER] 余额查询：{failed}/{len(results)} 个账号失败')
	total_quota = sum(r['quota'] for r in results if r.get('success'))
	total_used = sum(r['used'] for r in results if r.get('success'))
	return {
		'success': True,
		'results': results,
		'summary': {
			'total_quota': round(total_quota, 2),
			'total_used': round(total_used, 2),
			'account_count': len(results),
			'success_count': len(results) - failed,
		},
	}


def _now_of(deps: QueryDeps):
	"""查询域没有自己的时钟依赖；按既有实现用系统时钟（保留迁移前行为）。"""
	import datetime as _dt

	return _dt.datetime.now()


def _confirm_balance_row(svc, deps, today: str, r: dict) -> bool:
	"""把一条余额结果确认为领域观测（§R06.1）：成功项立即校验身份/日期并合并。

	`r['name']` 是该账号的既有展示名，`identity` 用同名（旧桶 Login 账号没有稳定 ID，
	既有身份口径就是名字；跨日不继承由 `today` 参与 claim id 保证）。
	"""
	committer = deps.committer()
	if committer is None or not r.get('success'):
		return False
	if r.get('used') is None or r.get('quota') is None:
		return False
	from backend.infra.ledger import Observation

	observation = Observation(
		provider='agentrouter', name=r['name'], used=r['used'], quota=r['quota'],
		date=today, identity=r['name'], source='login-balances',
	)
	return committer.confirm(observation)


def _confirm_balance_result(svc, deps, today: str):
	"""`_run_with_rotation` 的单项确认钩子（签名与既有 `on_result(account, result)` 一致）。"""

	def _on_result(account, r):
		_confirm_balance_row(svc, deps, today, r)

	return _on_result


def _commit_pending(svc) -> int:
	"""提交尚未认领的确认项（取消路径共用；幂等）。"""
	committer = svc.deps.committer() if svc.deps is not None else None
	if committer is None:
		return 0
	return committer.commit_pending()


def _flush_usage(svc) -> None:
	"""按既有批量写语义落盘一次（经确认提交点的注入 flush，未注入时退回注入依赖）。"""
	committer = svc.deps.committer() if svc.deps is not None else None
	if committer is not None:
		committer.flush()
		return
	flush = svc.deps.flush_usage()
	if flush is not None:
		flush()


async def query_site(site_id: str, service: QueryService | None = None):
	"""批量查询某站点账号余额（并发，无 WAF/代理依赖）。

	健康记录（事实，不是判定）在四个时点写入，节奏与迁移前逐字一致：
	开始前 `running=True` + `total`；每个账号查完增量写一次（前端可轮询进度）；
	全部结束 `running=False`；站点禁用 / 无账号 / 账号重复则在返回错误体前记录 site_error。

	**R06.1/R06.2（取消也保存已完成列表与结束态）**：迁移前 `running=False` 只在
	`gather` 成功返回后执行 —— 取消时磁盘停在 `running=true`（SPEC-S06：UI 永远显示
	「进行中」），已成功账号的健康结果也停在「进行中」。现在：

	- 每个账号的成功结果在**单项返回前**登记进 completion ledger 并合并用量
	  （claim 防重复记账）；
	- 外层 `finally` 无论如何都写一次健康结束态：把已完成的结果作为最终结论落盘
	  （`running=False`），取消继续向外传播；
	- 已确认的用量在正常批尾、取消/异常路径各提交并 flush 一次（既有批量写语义，
	  一批一次；正常路径的提交点放在健康写盘的内层 `finally`，健康写失败也不会
	  跳过已确认用量的落盘 —— F08 修复）。
	"""
	deps = deps_of(service)
	svc = service_of(service)
	site, err = deps._site_or_error()(site_id)
	if err:
		return err
	if site.disabled:
		msg = f'{site.label} 已禁用'
		deps.record_site_health()(site, [], running=False, site_error=msg)
		return {'success': False, 'error': msg}
	accounts = [a for a in deps.load_newapi_accounts()(site) if not a.disabled]
	if not accounts:
		msg = f'没有 {site.label} 账号'
		deps.record_site_health()(site, [], running=False, site_error=msg)
		return {'success': False, 'error': msg}
	try:
		deps._validate_newapi_accounts()(accounts)
	except ValueError as e:
		deps.record_site_health()(site, [], running=False, site_error=str(e))
		return {'success': False, 'error': str(e)}

	sem = asyncio.Semaphore(site.concurrency or deps.NEWAPI_CONCURRENCY())
	committer = deps.committer()
	if committer is not None:
		committer.begin_run(f'query-site:{site.id}')
	from backend.infra.ledger import Observation

	today = _now_of(deps).strftime('%Y-%m-%d')
	deps.record_site_health()(site, [], running=True, total=len(accounts))
	done: list[dict] = []
	results: list[dict] = []
	raised = False

	async def _limited(a):
		async with sem:
			r = await deps.query_balance_newapi()(site, a)
			# 增量落盘：前端可以轮询健康记录看「已完成 X / 总数」的实时进度
			done.append(r)
			deps.record_site_health()(site, done, running=True, total=len(accounts))
			# **R06.1 单项确认点**：成功结果立即登记并合并（取消不丢；claim 防重复记账）。
			# 用量口径与既有 checkin/snapshot 路径一致：key 是 `站点:账号名`，used0 由
			# 用量服务按「当天第一次观测」确定。
			if committer is not None and r.get('success') and r.get('used') is not None and r.get('quota') is not None:
				committer.confirm(Observation(
					provider=site.id, name=r.get('name', a.name), used=r['used'], quota=r['quota'],
					date=today, identity=a.identity, auth=a.auth, source=f'query-site:{site.id}',
					tier=site.tier,
				))
			return r

	try:
		results = await asyncio.gather(*[_limited(a) for a in accounts])
	except BaseException:
		# 取消/异常：不吞取消、不伪造结果，原样向外传播。已确认项的提交与落盘在下面的
		# `finally` 里统一完成（正常路径也走同一个提交点，F08 修复），这里不重复 flush。
		raised = True
		raise
	finally:
		# **结束态一定写**（§R06.1「取消也保存已完成列表和结束态」）：正常、取消、异常都到这里。
		# 取消时用「已完成列表」作为最终结论 —— 不把已经查完的账号说成没查过（SPEC-S06）。
		final_results = results if not raised else list(done)
		try:
			deps.record_site_health()(site, final_results, running=False, total=len(accounts))
		finally:
			# **F08 记账最终提交点**：提交已确认项并整批落盘一次，正常批尾也在这里
			# （与 `login_accounts_balances` 的成功路径对称）。放在健康写盘的内层
			# `finally`，健康写失败也不会跳过已确认用量的落盘；认领标记 + `flush` 的
			# dirty 检查保证取消/异常路径不重复记账、不重复写盘。
			_commit_pending(svc)
			_flush_usage(svc)
	ok = [r for r in results if r.get('success')]
	return {
		'success': True,
		'results': results,
		'summary': {
			'total_quota': round(sum(r['quota'] for r in ok), 2),
			'total_used': round(sum(r['used'] for r in ok), 2),
			'account_count': len(results),
			'success_count': len(ok),
		},
	}


# ── 健康读取 ─────────────────────────────────────────────────────────────────


async def sites_health(service: QueryService | None = None):
	"""所有站点最近一次余额查询的结论（时间 / 出口 / 逐账号结果）。

	健康点的颜色推导在前端 site-health.ts，这里只给事实。前端据此种子出
	「上次检查时间 + 上次结论」，刷新页面不再回到灰点（BUG#1）。

	事实来源是 `backend/services/health` 的唯一缓存；经注入依赖现读
	`load_newapi_health`，内存为空时该服务会从 `newapi_health.json` 重新读回 ——
	因此进程重启后仍能读到上次结论。
	"""
	return {'success': True, 'health': deps_of(service).load_newapi_health()()}
