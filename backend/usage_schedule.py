"""用量 API 与快照调度：3 条用量路由、每日快照、key 迁移与禁用过滤（PY-06；R04-e 迁实例）。

本模块持有 PY-06 的**用量**整块。迁移前实现全部写在入口 `balance_server.py`，
入口只保留同名兼容转发。

| 外部入口 | 本模块实现 | 说明 |
| --- | --- | --- |
| `GET /api/usage/today` | `get_today_usage` | 今日基线（`used0`），出参前过滤禁用对象 |
| `GET /api/usage/history` | `get_usage_history` | 最近 90 天历史，同样过滤禁用对象 |
| `POST /api/usage/snapshot` | `manual_snapshot` | 手动触发一次每日快照 |
| 启动补快照 + 每日 0 点调度 | `startup_snapshot_tasks` / `daily_snapshot_scheduler` | 只按原条件触发，每轮各注册一次 |

## 三个持久化/运行域不可误视为同一事务（规格 §11 交付项）

| 域 | 权威持有方 | 落盘时机 | 文件 |
| --- | --- | --- | --- |
| 用量记账 | `backend/services/usage.py`（内存 `_cache` + `_dirty`） | **延迟**：`record_account_usage` 只标脏；`flush()` 才整文件原子写 | `daily_usage.json` |
| 站点健康 | `backend/services/health.py` | **立即**：每次 `record_site_health` 都整文件写 | `newapi_health.json` |
| 监控运行态 | `backend.monitor` 的服务实例 | **不落盘**（纯内存） | — |

`take_daily_snapshot` 会同时碰前两个域：逐站点 `record_site_health`（健康立刻落盘、
每站一次）+ 最后合并一次 `save_usage_data`（用量只写一次）。它们**不是**同一事务 ——
快照中途失败时，已经写下的健康结论仍然在盘上，用量文件保持上一次的完整内容
（要么全是旧的、要么全是新的，不会半写）。

## 归属、`used0` 与裁剪规则（保持原样，不悄悄改）

- key 是 `站点:账号名`（`usage_key`），跨站重名各记各的；
- `used0` 是当天第一次观测到的累计已用量，写入后当天不再改动（`merge_entry` 保证）；
- 保留最近 90 天：记账路径用 `backend.services.usage._trim`，快照路径用本模块里的
  `[:90]` 排序截断；两条规则数值一致，本批都不改；
- 快照是**合并而非覆盖**：Login 账号在签到时增量写入的余额与当天已定下的基线都保留。

## 快照确认的身份口径（R14 §8.1：不把展示名当 identity，不新增稳定账号 ID）

快照只对三类账号各取**既有模型字段**作为 `Observation.identity`/`auth`：

| 桶 | identity 来源 | auth |
| --- | --- | --- |
| 旧格式 cookie（`saved_config.json` 的 `AccountItem`） | `api_user` | `cookie` |
| 新格式 PAT（`TokenAccountItem`） | `user_id` | `token` |
| 通用站点（`NewapiAccountItem.identity`） | `user_id`（token）/ `api_user`（cookie） | `auth` |

这三点都是上游用户标识，不是展示名，也不是新造的稳定 ID；Login（agentrouter）桶
没有身份字段（`LoginAccountItem` 只有 name/username/password），快照不查它，签到时
由 `checkin.py` 自行决定（本批未改）。`usage_schedule` 只把调用方已持有的账号对象字段
原样传下去，不读全局、不推断。

## 依赖方向（R04-e：实例依赖，不再回读入口模块）

本模块**不反向 import 入口**，也**不再持有入口模块对象**（R04-e 删除 `_owner` /
`install` / `_mod` / `_name` / `_call`）。`UsageDeps` 的字段是零参可调用对象，
返回「当前」的值/函数对象（与迁移前的 `_name(name)` 逐字同义）；函数型名字在调用点
写 `deps.<名字>()(…)`。组合层（入口 `_build_usage_deps()`）注入 `lambda: <入口名字>`，
因此既有 monkeypatch 仍然拦截真实调用链。

**`CONFIG_FILE` 的直读已迁到注入路径**：`take_daily_snapshot` 读旧格式账号配置时经
`deps.CONFIG_FILE()`（入口的模块级路径，patch 仍生效），不再按名现读入口模块。

## 本模块不做的事

不改保留天数、不改快照触发条件、不做快照并发性能升级、不把监控扩展到所有账号类型。
"""

import asyncio
import json
from datetime import timedelta

from backend import config as cfg
from backend.models import AccountItem

# 并发上限与 backend.config 一致；取用时经注入依赖现读。
ANYROUTER_CONCURRENCY = cfg.ANYROUTER_CONCURRENCY
NEWAPI_CONCURRENCY = cfg.NEWAPI_CONCURRENCY


class UsageDeps:
	"""用量域的外部依赖集合（组合层注入；字段名与旧入口名字一一对应）。

	**约定：每个字段都是零参可调用对象，返回当前的值/函数对象**，与迁移前的
	`_name('<字段名>')` 逐字同义。函数型名字在调用点写 `deps.<名字>()(…)`。
	"""

	__slots__ = (
		'datetime', 'CONFIG_FILE',
		'load_usage_data', 'save_usage_data', 'usage_key', '_merge_usage_entry',
		'load_newapi_sites', 'load_newapi_accounts', 'active_newapi_accounts',
		'load_token_accounts', 'load_cookie_accounts', 'load_login_accounts',
		'disabled_usage_keys', '_usage_providers_by_name', 'migrate_usage_keys',
		'_get_waf_cookies_if_needed', 'query_balance', 'query_balance_with_token',
		'query_balance_newapi', 'record_site_health',
		'_spawn', 'take_daily_snapshot', 'daily_snapshot_scheduler', 'seconds_until_midnight',
		'ANYROUTER_CONCURRENCY', 'NEWAPI_CONCURRENCY',
		# R06.1：确认提交点（受锁保护的合并 + 认领标记防重复记账）
		'committer', 'record_account_usage', 'flush_usage',
	)

	def __init__(self, **fields):
		for name in self.__slots__:
			setattr(self, name, fields.get(name))


class UsageScheduleService:
	"""一个 app 的用量调度服务：依赖集合的持有方（R04-e）。

	本域没有自己的可变业务状态（用量内存缓存归 `backend/services/usage.py`，
	健康记录归 `backend/services/health.py`），因此实例只承载依赖集合 —— 这是
	「状态在哪、依赖从哪来」两件事分开的结果，不是空壳：R05 的按 app 组装会给
	每个 app 注入自己的仓储/服务依赖。
	"""

	def __init__(self, *, deps=None):
		self.deps = deps


# 默认实例（当前组合层使用的 app 服务）。
_default = UsageScheduleService()


def default_service() -> UsageScheduleService:
	"""模块默认服务实例（当前组合层使用的那个 app 的服务）。"""
	return _default


def service_of(service: UsageScheduleService | None = None) -> UsageScheduleService:
	"""取要使用的服务实例：显式传入优先，其次**当前 app runtime**，最后模块默认实例。

	R05.1：路由经工厂的请求级中间件激活本 app 的 runtime，因此请求内取到的是
	**该 app 自己的**用量调度服务（依赖集合指向该 app 的数据根）；未激活时
	（纯单测、导入期、兼容转发）保持原行为（模块默认实例）。
	"""
	if service is not None:
		return service
	from backend import runtime as runtime_mod

	current = runtime_mod.current_service('usage_schedule_service')
	return current if current is not None else _default


def configure(deps: UsageDeps, *, service: UsageScheduleService | None = None) -> UsageScheduleService:
	"""组装时把依赖注入**指定实例**（默认实例）；不写任何模块级全局依赖。"""
	target = service_of(service)
	target.deps = deps
	return target


def deps_of(service: UsageScheduleService | None = None) -> UsageDeps:
	"""当前生效的依赖集合；未注入时抛明确错误（不静默回退隐式全局）。"""
	deps = service_of(service).deps
	if deps is None:
		raise RuntimeError('backend.usage_schedule 依赖未注入：请先调用 configure(UsageDeps, service=...)')
	return deps


def _now(service: UsageScheduleService | None = None):
	"""按注入依赖现读 `datetime`（测试用假时钟 patch `bs.datetime`）。"""
	return deps_of(service).datetime().now()


# ── 确认提交点（R06.1）────────────────────────────────────────────────────────


def _committer(service: UsageScheduleService | None = None):
	"""当前 app 的确认提交点；没有时返回 None（纯单测/兼容转发）。"""
	return deps_of(service).committer()


def _begin_confirm_run(label: str, service: UsageScheduleService | None = None) -> str:
	"""开一轮确认并**返回 run token**（R12 第 5 条：编号由调用者携带，不靠 ContextVar 推断）。"""
	committer = _committer(service)
	if committer is None:
		return ''
	return committer.begin_run(label)


def _confirm_observation(
	provider: str, name: str, used, quota, *, date: str, tier=None, source: str = '',
	identity: str = '', auth: str = '', run_token=None,
	service: UsageScheduleService | None = None,
) -> bool:
	"""单项成功点的确认提交：登记 + 立即合并（§R06.1）。

	`identity`/`auth` 由调用方从**当前账号对象**取真实值（R14 第 1 条：不把展示名
	冒充身份）；`run_token` 显式携带本轮编号，普通线程/延后路径不依赖 ContextVar。
	"""
	committer = _committer(service)
	if committer is None:
		return False
	from backend.infra.ledger import Observation

	observation = Observation(
		provider=provider, name=name, used=used, quota=quota, date=date, tier=tier,
		identity=str(identity or ''), auth=str(auth or ''), source=source or 'snapshot',
	)
	return committer.confirm(observation, run_token=run_token)


def _commit_pending_usage(service: UsageScheduleService | None = None, *, run_token=None) -> int:
	committer = _committer(service)
	if committer is None:
		return 0
	return committer.commit_pending(run_token=run_token)


def _flush_usage(service: UsageScheduleService | None = None) -> None:
	committer = _committer(service)
	if committer is not None:
		committer.flush()
		return
	flush = deps_of(service).flush_usage()
	if flush is not None:
		flush()


# ── 禁用对象的用量过滤（口径不复制，账号加载一律经注入依赖现读）─────────────


def disabled_usage_keys(service: UsageScheduleService | None = None) -> set[str]:
	"""被禁用对象在用量快照里的全部 key。总览统计与总额合计不计入禁用对象，
	在 usage 接口出参时统一过滤掉——这样无论前端怎么聚合都不会把禁用账号算进去。"""
	deps = deps_of(service)
	keys: set[str] = set()
	for site in deps.load_newapi_sites()():
		if site.disabled:
			keys.update(deps.usage_key()(site.id, a.name) for a in deps.load_newapi_accounts()(site))
		else:
			keys.update(
				deps.usage_key()(site.id, a.name)
				for a in deps.load_newapi_accounts()(site) if a.disabled
			)
	return keys


def _usage_providers_by_name(service: UsageScheduleService | None = None) -> dict[str, list[str]]:
	"""账号名 -> 拥有该名字的站点列表，用于迁移旧数据时判断归属"""
	deps = deps_of(service)
	owners: dict[str, list[str]] = {}

	def add(provider: str, names):
		for n in names:
			owners.setdefault(n, [])
			if provider not in owners[n]:
				owners[n].append(provider)

	# 顺序即歧义时的优先级：站点与 anyrouter 的余额由 0 点快照每天写入，值可信；
	# agentrouter 只在签到时写，重名条目基本不可能是它留下的。
	for site in deps.load_newapi_sites()():
		add(site.id, [a.name for a in deps.load_newapi_accounts()(site)])
	add('anyrouter', [a.name for a in deps.load_token_accounts()()])
	add('anyrouter', [a.name for a in deps.load_cookie_accounts()()])
	add('agentrouter', [a.name for a in deps.load_login_accounts()()])
	return owners


def migrate_usage_keys(usage_data: dict, service: UsageScheduleService | None = None) -> tuple[dict, int, int]:
	"""把裸账号名的旧条目改写成 `站点:账号名`，返回 (新数据, 迁移条数, 无法归属条数)。

	归属唯一的直接改写；重名的按 `_usage_providers_by_name()` 的优先级归给第一个站点
	（证据表明那些条目确实是 0 点快照写的），被判给谁，另一方的历史就等于从迁移当天重新开始。
	实在找不到归属的账号（已删除的账号）原样保留，不丢数据也不乱认。
	"""
	deps = deps_of(service)
	owners = deps._usage_providers_by_name()()
	known_providers = {'anyrouter', 'agentrouter'}
	for candidates in owners.values():
		known_providers.update(candidates)
	migrated = 0
	orphaned = 0
	out: dict = {}
	for date, day in usage_data.items():
		if not isinstance(day, dict):
			out[date] = day
			continue
		new_day: dict = {}
		for key, value in day.items():
			prefix = key.split(':', 1)[0]
			if ':' in key and prefix in known_providers:  # 已经是新格式
				new_day[key] = value
				continue
			candidates = owners.get(key)
			if not candidates:
				new_day[key] = value  # 认不出来就别动
				orphaned += 1
				continue
			new_key = deps.usage_key()(candidates[0], key)
			# 新 key 已存在（同一天两边都写过）时不覆盖，新格式的数据更可信
			if new_key not in new_day:
				new_day[new_key] = value
			migrated += 1
		out[date] = new_day
	return out, migrated, orphaned


def run_usage_key_migration(service: UsageScheduleService | None = None):
	"""启动时跑一次 key 迁移，全是新格式则不写盘"""
	deps = deps_of(service)
	usage_data = deps.load_usage_data()()
	if not usage_data:
		return
	migrated_data, migrated, orphaned = deps.migrate_usage_keys()(usage_data)
	if migrated == 0:
		return
	deps.save_usage_data()(migrated_data)
	print(f'[USAGE] 用量 key 已迁移为「站点:账号名」：改写 {migrated} 条，无法归属 {orphaned} 条保持原样')


# ── 每日快照 ─────────────────────────────────────────────────────────────────


async def take_daily_snapshot(service: UsageScheduleService | None = None):
	"""执行每日 0 点快照（合并而非覆盖；用量文件整批只写一次）。

	**R06.1（多桶确认与部分完成）**：快照分三段取数（旧格式 cookie 桶 → 新格式 PAT 桶 →
	各站点桶）。迁移前所有桶的确认都堆在函数最后（`all_results` 汇总后一次性 `save_usage_data`），
	中途取消/异常会让已经查到的桶全部丢失。现在：

	- 每个桶的**单项成功点**立即登记进 completion ledger（`_confirm_observation`），
	  并写入内存用量缓存（`usage_record`）—— 取消时已确认的条目不会丢；
	- 正常路径仍在**批尾**合并落盘一次（`_save_confirmed_snapshot`），不退回逐账号整文件重写；
	- 取消/异常路径由外层 `finally` 调用同一个提交点：`commit_pending` 只提交尚未认领的项，
	  因此不会重复记账，也不会丢取消前已经解码的成功。

	**R14 第 1/2/4 条**：

	- 确认时携带账号的**真实身份/认证方式**（`identity`/`auth`，不把展示名冒充身份）；
	- 单项成功**同时**计入用量确认与健康候选（`completed_by_provider`），取消时在
	  `finally` 里把已完成列表作为该站点的结束态写盘 —— 一个账号的成功不等同批另一账号
	  结束才被承认（A 成功、B 阻塞再取消时 A 的 health/usage 都不丢）；
	- 本轮 run token 由调用者携带（`_begin_confirm_run` 返回），延后路径不依赖 ContextVar。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	today = _now(svc).strftime('%Y-%m-%d')
	print(f'[USAGE] 开始执行每日快照: {today}')
	run_token = _begin_confirm_run('snapshot', svc)
	confirmed: list[tuple[str, dict, str | None]] = []
	completed = False
	# 每个归属已完成的结果行（成功与失败都算「已完成」）；取消时作为健康结束态的事实来源。
	completed_by_provider: dict[str, list[dict]] = {}
	# 参与快照的站点对象与账号数（只有站点桶需要写健康）。
	health_sites: dict[str, object] = {}
	site_totals: dict[str, int] = {}

	# 获取 WAF cookies（仅 anyrouter 需要；失败则跳过 anyrouter 部分，gorouter 不受影响）
	waf_cookies = await deps._get_waf_cookies_if_needed()()
	if not waf_cookies:
		print('[USAGE] WAF cookies 获取失败，跳过 anyrouter 账号快照')

	sem = asyncio.Semaphore(deps.ANYROUTER_CONCURRENCY())
	all_results = []

	def _collect(
		provider: str, result: dict, tier: str | None, *,
		identity: str = '', auth: str = '', site_obj=None,
	) -> None:
		"""单项完成点：成功即登记 + 合并内存（取消不丢；claim 防重复），并计入健康候选。

		`identity`/`auth` 来自当前账号对象（旧桶 cookie=api_user/cookie、PAT=user_id/token、
		通用站点=NewapiAccountItem.identity/auth），不是展示名。
		"""
		completed_by_provider.setdefault(provider, []).append(result)
		if site_obj is not None:
			health_sites[provider] = site_obj
		if not result.get('success'):
			return
		if result.get('quota') is None or result.get('used') is None:
			return
		all_results.append((provider, result, tier))
		_confirm_observation(
			provider, result['name'], result['used'], result['quota'],
			date=today, tier=tier, source='snapshot',
			identity=identity, auth=auth, run_token=run_token, service=svc,
		)

	try:
		# 1. 读取旧格式账号配置 (saved_config.json)：路径经注入依赖现读（R04-e）
		config_file = deps.CONFIG_FILE()
		if waf_cookies and config_file.exists():
			try:
				config_data = json.loads(config_file.read_text(encoding='utf-8'))
				accounts_raw = config_data.get('accounts', [])
				if accounts_raw:
					accounts = [AccountItem(**acc) for acc in accounts_raw]

					async def limited_query_old(acc):
						async with sem:
							r = await deps.query_balance()(acc, waf_cookies)
							_collect('anyrouter', r, 'public', identity=acc.api_user, auth='cookie')
							return r

					tasks = [limited_query_old(acc) for acc in accounts]
					results = await asyncio.gather(*tasks)
					print(f'[USAGE] 旧格式账号查询完成: {len(results)} 个')
			except Exception as e:
				print(f'[USAGE] 读取旧格式配置失败: {e}')

		# 2. 读取新格式账号配置 (new_accounts_config.json)
		token_accounts = deps.load_token_accounts()() if waf_cookies else []
		if token_accounts:

			async def limited_query_token(acc):
				async with sem:
					r = await deps.query_balance_with_token()(acc, waf_cookies)
					_collect('anyrouter', r, 'public', identity=acc.user_id, auth='token')
					return r

			tasks = [limited_query_token(acc) for acc in token_accounts]
			results = await asyncio.gather(*tasks)
			print(f'[USAGE] 新格式账号查询完成: {len(results)} 个')

		# 注：Login（agentrouter.org）账号的余额不在此处查询。
		# 登录接口按 IP 限流，且每日 0 点会启动签到流程，余额在每个账号签到成功时
		# 由 record_account_usage() 增量写入今日快照，避免重复请求登录接口。

		# 3. 通用 new-api 站点账号（按站点 use_proxy 配置出口，各站点独立并发查询）
		for site in deps.load_newapi_sites()():
			site_accounts = deps.active_newapi_accounts()(site)
			if not site_accounts:
				continue
			site_sem = asyncio.Semaphore(site.concurrency or deps.NEWAPI_CONCURRENCY())
			health_sites[site.id] = site
			site_totals[site.id] = len(site_accounts)

			async def limited_query_site(acc, s=site, sem_=site_sem):
				async with sem_:
					r = await deps.query_balance_newapi()(s, acc)
					_collect(
						s.id, r, s.tier, identity=acc.identity, auth=acc.auth, site_obj=s,
					)
					return r

			results = await asyncio.gather(*[limited_query_site(acc) for acc in site_accounts])
			# 0 点快照是很多站点每天唯一一次查询，也记进健康结论，否则站点页一进来还是灰点
			deps.record_site_health()(site, results, running=False, total=len(results))
			print(f'[USAGE] {site.label} 账号查询完成: {len(results)} 个')

		if not all_results:
			print('[USAGE] 没有账号配置，跳过快照')
			completed = True
			return

		# 正常批尾：合并落盘一次（既有批量写语义保持）
		_save_confirmed_snapshot(deps, today, all_results, svc)
		completed = True
	finally:
		# 取消/异常边界：提交尚未认领的已确认项并落盘（§R06.1「外层 finally 只 flush 已确认项」）。
		# 正常路径已经整批落盘过，这里**不重复 flush**（避免同一批写两次）。
		if not completed:
			# R14 第 4 条：单项成功的健康考虑不等同批另一账号结束 —— 取消时把每个已尝试
			# 站点的已完成列表作为结束态写盘（没有已完成行的站点不写，避免清掉上次真实结论）。
			for provider, site_obj in health_sites.items():
				rows = completed_by_provider.get(provider, [])
				if not rows:
					continue
				try:
					deps.record_site_health()(
						site_obj, rows, running=False, total=site_totals.get(provider, len(rows)),
					)
				except Exception as e:
					print(f'[USAGE] 快照取消时健康结束态写盘失败（已记录，取消继续传播）: {type(e).__name__}: {e}')
			try:
				_commit_pending_usage(svc, run_token=run_token)
			except Exception as e:
				print(f'[USAGE] 快照收尾的确认提交失败（已记录，继续落盘）: {type(e).__name__}: {e}')
			try:
				_flush_usage(svc)
			except Exception as e:
				print(f'[USAGE] 快照收尾的落盘失败（已记录，取消继续传播）: {type(e).__name__}: {e}')


def _save_confirmed_snapshot(deps, today: str, all_results: list, svc) -> None:
	"""把已确认的观测合并进当天快照并落盘一次（既有批尾语义）。"""
	# key 必须带站点前缀，否则跨站重名的账号会互相覆盖
	# （anyrouter 的 cookie 账号与 gorouter 就撞了 `0`/`16`）。
	snapshot = {
		deps.usage_key()(provider, r['name']): (r, tier)
		for provider, r, tier in all_results if r.get('success')
	}
	if not snapshot:
		print('[USAGE] 所有账号查询失败，未保存快照')
		return
	usage_data = deps.load_usage_data()()
	# 合并而非覆盖：保留 Login 账号在签到时已增量写入的余额与当天已定下的基线
	day = usage_data.get(today, {})
	for key, (r, tier) in snapshot.items():
		deps._merge_usage_entry()(day, key, r['used'], r['quota'], tier)
	usage_data[today] = day
	# 只保留最近 90 天（与 backend.services.usage._trim 的保留天数一致，本批不改）
	sorted_dates = sorted(usage_data.keys(), reverse=True)[:90]
	usage_data = {d: usage_data[d] for d in sorted_dates}
	deps.save_usage_data()(usage_data)
	print(f'[USAGE] 快照完成，记录了 {len(snapshot)} 个账号')


def seconds_until_midnight(service: UsageScheduleService | None = None) -> float:
	"""计算距离下一个 0 点的秒数。

	用 timedelta 跨天，不要手动 day+1 —— 那样每月最后一天必抛 ValueError，
	会把依赖它的两个每日调度器一起带死。
	"""
	now = _now(service)
	tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
	return (tomorrow - now).total_seconds()


async def daily_snapshot_scheduler(service: UsageScheduleService | None = None):
	"""每日快照调度器"""
	deps = deps_of(service)
	while True:
		try:
			wait_seconds = deps.seconds_until_midnight()()
			print(f'[USAGE] 下次快照将在 {wait_seconds:.0f} 秒后执行')
			await asyncio.sleep(wait_seconds + 5)  # 多等 5 秒确保过了 0 点
			await deps.take_daily_snapshot()()
		except Exception as e:
			print(f'[USAGE] 快照调度出错（下一轮继续）: {e}')
			await asyncio.sleep(60)


def startup_snapshot_tasks(service: UsageScheduleService | None = None) -> str:
	"""启动时的用量侧动作：缺今日快照就补一次，并登记每日调度器。返回当前日期字符串。

	条件与迁移前逐字一致：`today not in load_usage_data()` 才补快照；每日调度器
	**每轮只登记一次**。返回 `today` 是为了让调用方（入口 startup）用同一个时钟读数，
	不再自己算一遍 —— 测试用假时钟推进时必须与快照判定看到同一时刻。
	"""
	deps = deps_of(service)
	today = _now(service).strftime('%Y-%m-%d')
	usage_data = deps.load_usage_data()()
	if today not in usage_data:
		print(f'[USAGE] 今日 ({today}) 无快照数据，启动时立即执行快照')
		deps._spawn()(deps.take_daily_snapshot()())
	deps._spawn()(deps.daily_snapshot_scheduler()())
	print('[USAGE] 每日快照调度器已启动')
	return today


# ── 3 条用量路由 ─────────────────────────────────────────────────────────────


async def get_today_usage(service: UsageScheduleService | None = None):
	"""返回今日已用量基线（daily_usage.json 当天条目的 used0），供前端算今日用量。

	今日用量 = 当前 used − 今日基线，由前端拿到余额结果后即时相减得出。基线是当天第一次
	记录到该账号时的已用量（0 点快照，或账号当天首次签到/首次入库的时刻），之后不再变动。

	原先是逐账号打 /api/log/self/stat：81 个 anyrouter 账号就是 81 个上游请求，占一次
	AnyRouter 查询总请求量的一半，且是三个并行请求里最慢的一个（14~17s）。改读本地快照后
	此接口零上游请求、毫秒级返回，代价是数据口径从「实时」变成「以当天基线为准」。

	当天还没有快照时返回空基线，前端显示 "--"。
	"""
	svc = service_of(service)
	deps = deps_of(svc)
	today = _now(svc).strftime('%Y-%m-%d')
	day = deps.load_usage_data()().get(today, {})
	skip = deps.disabled_usage_keys()()
	baseline = {}
	for key, v in day.items():
		if not isinstance(v, dict) or key in skip:
			continue
		# used0 是基线；老数据没有这个字段时退回 used
		base = v.get('used0', v.get('used'))
		if base is not None:
			# key 是「站点:账号名」，前端按同样的方式拼出来查
			baseline[key] = base
	return {
		'success': True,
		'date': today,
		'baseline': baseline,
	}


async def get_usage_history(service: UsageScheduleService | None = None):
	"""获取历史用量数据（最近 90 天）"""
	deps = deps_of(service)
	usage_data = deps.load_usage_data()()
	skip = deps.disabled_usage_keys()()
	sorted_dates = sorted(usage_data.keys(), reverse=True)[:90]
	history = {
		d: {k: v for k, v in usage_data[d].items() if k not in skip}
		for d in sorted_dates
	}
	return {
		'success': True,
		'history': history,
	}


async def manual_snapshot(service: UsageScheduleService | None = None):
	"""手动触发快照（用于测试或补录）"""
	await deps_of(service).take_daily_snapshot()()
	return {'success': True, 'message': '快照已执行'}
