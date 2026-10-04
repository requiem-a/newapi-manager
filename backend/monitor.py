"""余额监控：3 条监控路由、监控循环与告警邮件（PY-06；R04-e 迁实例）。

本模块持有 PY-06 的**监控**整块。迁移前实现全部写在入口 `balance_server.py`，
入口只保留同名兼容转发。

| 外部入口 | 本模块实现 | 说明 |
| --- | --- | --- |
| `POST /api/monitor/start` | `monitor_start` | 置运行标记、重置去重集合与日志、登记后台任务 |
| `POST /api/monitor/stop` | `monitor_stop` | 置运行标记 False 并 `task.cancel()` |
| `GET /api/monitor/status` | `monitor_status` | 读运行态（**契约例外：不带 `success` 外层**） |

## 状态与所有者的边界（规格 §11 交付项：三个域不可当成一个事务）

| 对象 | 权威持有方 | 持久化 |
| --- | --- | --- |
| `monitor_state`（`running` / `task` / `config` / `last_check` / `next_check` / `alerted_accounts` / `logs`） | **本模块默认服务实例**（R04-e：迁移前是入口模块级 dict） | **不落盘**：纯运行态，进程结束即消失 |
| 用量记账（`record_account_usage` / `flush`） | `backend/services/usage.py` | `daily_usage.json`（延迟合并写） |
| 健康记录 | `backend/services/health.py` | `newapi_health.json`（每次调用整文件写） |

监控**完全不写**用量与健康文件：它只读余额、维护内存告警集合、经线程池发邮件。
因此「监控停止」「用量落盘」「健康记录」不是同一事务，不能用监控的运行标记推断
记账已提交。

## 依赖方向（R04-e：实例依赖，不再回读入口模块）

本模块**不反向 import 入口**，也**不再持有入口模块对象**（R04-e 删除 `_owner` /
`install` / `_mod` / `_name` / `_call`）。`MonitorDeps` 的字段是零参可调用对象，
返回「当前」的值/函数对象（与迁移前的 `_name(name)` 逐字同义）；函数型名字在调用点
写 `deps.<名字>()(…)`。组合层（入口 `_build_monitor_deps()`）注入 `lambda: <入口名字>`，
因此既有 `monkeypatch.setattr(bs, 'send_alert_email', ...)` 等替换仍然生效。

## 告警去重 / 恢复语义（保持原样）

- 余额低于阈值且该账号**不在** `alerted_accounts` 中 → 计入本轮告警并加入集合；
- 余额恢复到阈值以上 → 从集合中 `discard`，下次再低于阈值会重新告警；
- 因此「低 → 低 → 恢复 → 低」共两封邮件，中间那次不重复发。

## 停止与在途发送的显式规则（PY06-E；R06.1/R14 排队取消与关闭接管）

`monitor_stop` 只做两件事：置 `running=False`、取消调度协程。**协程取消不撤销已提交到
**明确登记的独立同步设施**的 SMTP 发送**（`backend.infra.pool.submit_independent`，R04-c
把原来的 asyncio 默认 executor 换成这个独立设施：容量固定、关停时序可核对），也不等待它结束：

- 停止返回后，循环不再开始任何新的一轮，也不再调度新的发送；
- 已开始的同步发送由线程自行走完（`smtplib` 的 `timeout=30` 是它的上界），
  它的成败不再写回 `monitor_state['logs']`；
- **R06.1**：等待者结束与同步发送结束**分别管理** —— 发送在 `send_tracker` 里显式登记
  （原始 concurrent Future + 开始时间），因此「协程已被取消但发送仍在跑」是可见、可等待、
  可诊断的状态，而不是靠「await 抛了 CancelledError 所以大概结束了」推断。
  `stop` 之后**不再登记新发送**（`begin_stop` 关掉入口），`wait_for_sends(timeout)` 供
  退出收尾有界等待已开始的发送真正结束（不撤销、不强杀）。
- **R14 §8.5**：`begin_stop` 对**尚未开始**的排队项尝试 `raw.cancel()`，成功 = 未执行、
  失败 = 已在跑并继续按在途追踪；取消事实记录在 `send_tracker` 的 `last_cancel_report`
  与 `snapshot()`（诊断面，不新增 HTTP 字段）。`shutdown_sends(timeout)` 是 app 关闭
  接管剩余发送的能力：关入口 + 有界等待，不取消整个 ASGI server task。

## 账号范围

监控只覆盖启动请求里传入的账号（旧桶 cookie 账号 `AccountItem`），不扩展到其他账号类型；
这是既有范围，本批不放大。
"""

import asyncio
import smtplib
import threading
import time
from email.mime.text import MIMEText

from backend import config as cfg
from backend.infra import pool as pool_infra
from backend.models import MonitorStartRequest

# 并发上限与 backend.config 一致；取用时经注入依赖现读（测试会替换入口名字）。
ANYROUTER_CONCURRENCY = cfg.ANYROUTER_CONCURRENCY


class MonitorDeps:
	"""监控域的外部依赖集合（组合层注入；字段名与旧入口名字一一对应）。

	**约定：每个字段都是零参可调用对象，返回当前的值/函数对象**，与迁移前的
	`_name('<字段名>')` 逐字同义。函数型名字在调用点写 `deps.<名字>()(…)`。
	"""

	__slots__ = (
		'datetime', 'add_monitor_log', '_spawn', 'monitor_loop',
		'_get_waf_cookies_if_needed', 'query_balance', 'send_alert_email',
		'ANYROUTER_CONCURRENCY',
	)

	def __init__(self, **fields):
		for name in self.__slots__:
			setattr(self, name, fields.get(name))


class MonitorService:
	"""一个 app 的监控服务：监控运行态与依赖集合的唯一持有方（R04-e）。

	`monitor_state` 是**纯内存运行态**（不落盘、不进 JSON）；对象由本实例创建、
	就地读写、永不重绑。`deps` 是组合层注入的依赖集合；未注入时取用点显式报错。

	`send_tracker`（R06.1）：已开始的同步 SMTP 发送的显式登记（原始 concurrent Future）。
	等待者（协程）结束与同步发送结束是两件事，这里让后者可见、可等待、可诊断；
	`stop` 之后不再登记新发送。
	"""

	def __init__(self, *, deps=None):
		self.deps = deps
		self.monitor_state: dict = {
			'running': False,
			'task': None,
			'config': None,
			'last_check': None,
			'next_check': None,
			'alerted_accounts': set(),  # 已告警的账号（避免重复发送）
			'logs': [],  # 最近的监控日志
		}
		self.send_tracker = SendTracker()

	def begin_stop(self) -> dict:
		"""停止新业务：拒绝登记新的同步发送，并尝试取消尚未开始的排队项（§R14.5）。

		返回取消报告（`cancelled_not_started` / `in_flight`），供调用方在既有状态面上
		诊断；取消失败的项按已开始/在途继续追踪。
		"""
		return self.send_tracker.begin_stop()

	def reopen(self) -> None:
		"""新一轮监控启动时重新打开发送登记入口（就地复位，不重绑 tracker 对象）。"""
		self.send_tracker.reopen()

	def wait_for_sends(self, timeout: float) -> dict:
		"""有界等待已开始的同步发送真正结束（不撤销、不强杀；返回可核对报告）。"""
		return self.send_tracker.wait(timeout)

	def shutdown_sends(self, timeout: float) -> dict:
		"""app 关闭接管剩余发送（§R14.5）：关登记入口 + 有界等待独立同步设施排空。

		不取消整个 ASGI server task，也不取消已开始的发送；返回报告供退出收尾诊断。
		生产接线在 `balance_server.py` 的 shutdown 钩子里调用一次（本模块不反向依赖入口）。
		"""
		report = self.begin_stop()
		report.update(self.send_tracker.wait(timeout))
		report['waited'] = True
		return report


class SendTracker:
	"""已开始的同步发送的显式登记（线程安全；原始 Future 的强引用）。

	`submit(raw)` 是**唯一**的登记入口（§R14.5：先登记再等待 —— 先提交后登记会在
	「停止」与「提交」并发时留下已提交未登记的缝隙）；`begin_stop()` 之后 `submit`
	返回 False 并**尝试取消排队项**（`raw.cancel()` 成功 = 尚未开始；失败 = 已在跑，
	按已开始/在途继续追踪）；`in_flight()` / `wait(timeout)` 让「等待者结束」与
	「同步发送结束」分别可核对。
	"""

	def __init__(self):
		self._lock = threading.Lock()
		self._futures: list = []
		self.accepting = True
		self.cancelled_not_started = 0
		self.last_cancel_report: dict | None = None

	def start(self, raw) -> bool:
		"""登记一次已提交的发送；`begin_stop()` 之后拒绝登记（返回 False）。"""
		with self._lock:
			if not self.accepting:
				return False
			self._futures.append(raw)
			return True

	def submit(self, submit_fn, *args) -> tuple[bool, object | None, dict | None]:
		"""登记与提交在同一个锁边界内完成（§R14.5）：返回 `(accepted, raw, None)`。

		- 接受：持锁调用 `submit_fn(*args)` 拿到原始 Future 并立即登记，返回
		  `(True, raw, None)` —— 并发的 `begin_stop` 只能看到「已登记」或「未提交」，
		  不存在「已提交未登记」的缝隙；
		- 已停止：不提交、不启动 worker，返回 `(False, None, None)`。
		"""
		with self._lock:
			if not self.accepting:
				return False, None, None
			raw = submit_fn(*args)
			self._futures.append(raw)
		return True, raw, None

	def begin_stop(self) -> dict:
		"""停止新业务：拒绝登记，并**尝试取消尚未开始**的排队项（报告事实）。"""
		with self._lock:
			self.accepting = False
			futures = list(self._futures)
		cancelled = 0
		for raw in futures:
			cancel = getattr(raw, 'cancel', None)
			if cancel is None or getattr(raw, 'done', lambda: True)():
				continue
			try:
				if cancel():
					cancelled += 1
			except Exception:
				pass
		with self._lock:
			self.cancelled_not_started += cancelled
			report = {
				'accepting': False,
				'cancelled_not_started': cancelled,
				'in_flight': sum(1 for f in self._futures if not f.done()),
			}
			self.last_cancel_report = report
			return report

	def in_flight(self) -> int:
		with self._lock:
			return sum(1 for f in self._futures if not f.done())

	def reopen(self) -> None:
		"""重新打开登记入口（新一轮监控启动；上一轮 stop 关过它，就地复位不重绑对象）。"""
		with self._lock:
			self.accepting = True
			self.last_cancel_report = None

	def wait(self, timeout: float) -> dict:
		"""有界等待（同步轮询；调用方按需放在线程/事件循环外）。返回报告。"""
		deadline = time.monotonic() + max(0.0, timeout)
		while time.monotonic() < deadline:
			if self.in_flight() == 0:
				break
			time.sleep(0.02)
		with self._lock:
			pending = sum(1 for f in self._futures if not f.done())
			total = len(self._futures)
		return {'total': total, 'pending': pending, 'completed': total - pending, 'timed_out': pending > 0}

	def snapshot(self) -> dict:
		"""非秘密诊断：登记入口状态、取消事实与在途数。"""
		with self._lock:
			report = {
				'accepting': self.accepting,
				'cancelled_not_started': self.cancelled_not_started,
				'in_flight': sum(1 for f in self._futures if not f.done()),
				'total': len(self._futures),
			}
		report['last_cancel'] = dict(self.last_cancel_report) if self.last_cancel_report else None
		return report


# 默认实例（当前组合层使用的 app 服务）。
_default = MonitorService()


def default_service() -> MonitorService:
	"""模块默认服务实例（当前组合层使用的那个 app 的服务）。"""
	return _default


def service_of(service: MonitorService | None = None) -> MonitorService:
	"""取要使用的服务实例：显式传入优先，其次**当前 app runtime**，最后模块默认实例。

	R05.1：路由经工厂的请求级中间件激活本 app 的 runtime，因此请求内取到的是
	**该 app 自己的**监控服务（运行态不跨 app 共享）；未激活时（纯单测、导入期、
	兼容转发）保持原行为（模块默认实例）。
	"""
	if service is not None:
		return service
	from backend import runtime as runtime_mod

	current = runtime_mod.current_service('monitor_service')
	return current if current is not None else _default


def configure(deps: MonitorDeps, *, service: MonitorService | None = None) -> MonitorService:
	"""组装时把依赖注入**指定实例**（默认实例）；不写任何模块级全局依赖。"""
	target = service_of(service)
	target.deps = deps
	return target


def deps_of(service: MonitorService | None = None) -> MonitorDeps:
	"""当前生效的依赖集合；未注入时抛明确错误（不静默回退隐式全局）。"""
	deps = service_of(service).deps
	if deps is None:
		raise RuntimeError('backend.monitor 依赖未注入：请先调用 configure(MonitorDeps, service=...)')
	return deps


def monitor_state(service: MonitorService | None = None) -> dict:
	"""监控运行态字典（服务实例字段，就地读写，不重绑）。"""
	return service_of(service).monitor_state


def _now(service: MonitorService | None = None):
	"""按注入依赖现读 `datetime`（测试用假时钟 patch `bs.datetime`）。"""
	return deps_of(service).datetime().now()


def add_monitor_log(msg: str, service: MonitorService | None = None):
	"""添加监控日志，最多保留 50 条"""
	ts = _now(service).strftime('%Y-%m-%d %H:%M:%S')
	st = service_of(service).monitor_state
	st['logs'].append({'time': ts, 'message': msg})
	if len(st['logs']) > 50:
		st['logs'] = st['logs'][-50:]
	print(f'[MONITOR {ts}] {msg}')


def _log(msg: str, service: MonitorService | None = None):
	"""按注入依赖现读日志实现：`monkeypatch.setattr(bs, 'add_monitor_log', ...)` 仍然生效。"""
	deps_of(service).add_monitor_log()(msg)


def send_alert_email(email_cfg, subject: str, body: str):
	"""发送告警邮件（同步阻塞，必须经线程池调用，别在事件循环里直接 await）"""
	msg = MIMEText(body, 'plain', 'utf-8')
	msg['From'] = f'AnyRouter Monitor <{email_cfg.email_user}>'
	msg['To'] = email_cfg.email_to
	msg['Subject'] = subject

	# timeout 必须给：SMTP 默认无超时，网络挂起时线程会永远等下去
	with smtplib.SMTP_SSL(email_cfg.smtp_server, email_cfg.smtp_port, timeout=30) as server:
		server.login(email_cfg.email_user, email_cfg.email_pass)
		server.send_message(msg)


async def monitor_loop(config: MonitorStartRequest, service: MonitorService | None = None):
	"""监控主循环"""
	svc = service_of(service)
	deps = deps_of(svc)
	interval_seconds = config.interval_hours * 3600
	_log(
		f'监控启动：间隔 {config.interval_hours}h，阈值 ${config.threshold}，共 {len(config.accounts)} 个账号', svc
	)

	while svc.monitor_state['running']:
		st = svc.monitor_state
		st['last_check'] = _now(svc).strftime('%Y-%m-%d %H:%M:%S')
		_log('开始检测余额...', svc)

		try:
			waf_cookies = await deps._get_waf_cookies_if_needed()()
			if not waf_cookies :
				_log('WAF cookies 获取失败，跳过本次检测', svc)
			else:
				sem = asyncio.Semaphore(deps.ANYROUTER_CONCURRENCY())

				async def limited_query(acc):
					async with sem:
						return await deps.query_balance()(acc, waf_cookies)

				tasks = [limited_query(acc) for acc in config.accounts]
				results = await asyncio.gather(*tasks)

				low_balance = []
				all_balances = []  # 所有账号余额
				total_quota = 0
				total_used = 0

				for r in results:
					if not r.get('success'):
						_log(f'{r["name"]}: 查询失败 - {r.get("error", "")}', svc)
						all_balances.append({'name': r['name'], 'success': False, 'error': r.get('error', '')})
						continue

					all_balances.append(r)
					total_quota += r['quota']
					total_used += r['used']

					if r['quota'] < config.threshold:
						if r['name'] not in svc.monitor_state['alerted_accounts']:
							low_balance.append(r)
							svc.monitor_state['alerted_accounts'].add(r['name'])
							_log(f'{r["name"]}: 余额 ${r["quota"]} 低于阈值 ${config.threshold}', svc)
					else:
						# 余额恢复，移除告警标记，下次再低于阈值会重新告警
						svc.monitor_state['alerted_accounts'].discard(r['name'])

				if low_balance:
					subject = f'⚠️ AnyRouter 余额告警：{len(low_balance)} 个账号余额不足'
					lines = [f'⚠️ 以下账号余额低于 ${config.threshold}：', '']
					for r in low_balance:
						lines.append(f'  ❗ {r["name"]}：${r["quota"]}')
					lines.extend(['', '=' * 40, '', '📊 所有账号余额汇总：', ''])
					for r in all_balances:
						if r.get('success', True) and 'quota' in r:
							marker = '⚠️' if r['quota'] < config.threshold else '✅'
							lines.append(f'  {marker} {r["name"]}：余额 ${r["quota"]}，已用 ${r["used"]}')
						else:
							lines.append(f'  ❌ {r["name"]}：查询失败')
					lines.extend(
						[
							'',
							f'📈 总计：余额 ${round(total_quota, 2)}，已用 ${round(total_used, 2)}',
							f'⏰ 检测时间：{svc.monitor_state["last_check"]}',
						]
					)
					body = '\n'.join(lines)

					try:
						# smtplib 是纯同步 IO，直呼会冻结整个事件循环（所有 API/签到全卡住）。
						# R04-c：不落在 asyncio 默认 executor 上，改为提交到**明确登记的独立同步
						# 设施**（`backend.infra.pool.submit_independent`，容量固定、关停时序可
						# 核对），经 asyncio.wrap_future 等待；这个 await 被取消**不会**撤销已经
						# 开始的发送（见模块文档的「停止与在途发送的显式规则」）。
						# R06.1/R14：登记与提交是**一个边界** —— `send_tracker.submit` 先登记
						# 再提交（停止与提交并发时不出现「已提交未登记」的缝隙）；`stop` 之后
						# 拒绝登记，排队项由 `begin_stop` 尝试 `raw.cancel()` 并报告事实。
						accepted, raw, _ = svc.send_tracker.submit(
							pool_infra.submit_independent,
							deps.send_alert_email(), config.email, subject, body,
						)
						if not accepted:
							_log('收到停止指令，跳过本次邮件发送', svc)
						else:
							await asyncio.shield(asyncio.wrap_future(raw))
							_log(f'告警邮件已发送：{len(low_balance)} 个账号', svc)
					except Exception as e:
						_log(f'邮件发送失败：{str(e)[:80]}', svc)
				else:
					_log('所有账号余额正常', svc)
		except Exception as e:
			_log(f'检测出错：{str(e)[:80]}', svc)

		# 计算下次检测时间
		next_time = _now(svc).timestamp() + interval_seconds
		svc.monitor_state['next_check'] = deps.datetime().fromtimestamp(next_time).strftime('%Y-%m-%d %H:%M:%S')

		# 分段睡眠，便于及时响应停止
		for _ in range(int(interval_seconds)):
			if not svc.monitor_state['running']:
				break
			await asyncio.sleep(1)

	_log('监控已停止', svc)


async def monitor_start(req: MonitorStartRequest, service: MonitorService | None = None):
	"""启动余额监控"""
	svc = service_of(service)
	deps = deps_of(svc)
	st = svc.monitor_state
	if st['running']:
		return {'success': False, 'error': '监控已在运行中'}

	st['running'] = True
	st['alerted_accounts'] = set()
	st['logs'] = []
	st['config'] = {
		'interval_hours': req.interval_hours,
		'threshold': req.threshold,
		'account_count': len(req.accounts),
		'email_to': req.email.email_to,
	}
	# 新一轮重新打开发送登记入口（上一轮 stop 关过它；就地复位，不重绑 tracker 对象）
	svc.reopen()

	st['task'] = deps._spawn()(deps.monitor_loop()(req))
	return {'success': True, 'message': '监控已启动'}


async def monitor_stop(service: MonitorService | None = None):
	"""停止余额监控。

	`running=False` + 取消调度协程；同时**关掉新发送的登记入口**（§R06.4 第 1 条：
	停止 scheduler/monitor 新业务），因此停止之后不会再调度任何新的邮件；
	已开始的同步发送仍在 `send_tracker` 里可见（不撤销、也不等待）。
	"""
	svc = service_of(service)
	st = svc.monitor_state
	if not st['running']:
		return {'success': False, 'error': '监控未在运行'}

	st['running'] = False
	report = svc.begin_stop()
	# 取消事实写进既有日志诊断面（不新增 HTTP 字段）：成功取消=未执行；失败=按在途追踪。
	if report.get('cancelled_not_started') or report.get('in_flight'):
		_log(
			f'停止时发送队列：取消未开始 {report.get("cancelled_not_started", 0)} 个，'
			f'在途 {report.get("in_flight", 0)} 个',
			svc,
		)
	if st['task']:
		st['task'].cancel()
		st['task'] = None

	_log('收到停止指令', svc)
	return {'success': True, 'message': '监控已停止'}


async def monitor_status(service: MonitorService | None = None):
	"""获取监控状态。

	契约例外：与迁移前一致，**不带 `success` 外层**（前端直接读顶层字段）。
	"""
	st = service_of(service).monitor_state
	return {
		'running': st['running'],
		'config': st['config'],
		'last_check': st['last_check'],
		'next_check': st['next_check'],
		'alerted_accounts': list(st['alerted_accounts']),
		'logs': st['logs'][-20:],
	}
