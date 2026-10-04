"""站点健康记录：最近一次余额查询的结论（事实），持久化到 newapi_health.json。

健康点原先只存组件本地，刷新/切页就丢（BUG#1）；落盘后站点页/账号页一进来就能
看到「上次检查时间 + 上次结论」。颜色推导仍在前端 site-health.ts 做——后端只存
事实（原始结果、时间、出口），不在 Python 里重复实现一遍健康判定。

字段结构与 main 一致：{site_id: {time, use_proxy, running, total, results, error}}。
results 只存展示需要的事实，不落盘 access_token、Cookie、密码、验证码 token。

main 的实现每查完一个账号就整文件写一次（100 个账号 ≈ N+2 次写、反复重建列表），
这是已记录的后续优化对象；本轮保持 main 的可观察行为不变——查询开始、逐账号完成、
查询结束都可读到进度，最终记录可重新加载。

## 状态归属（R04-b）

内存缓存（`_newapi_health`）与绑定路径都在 **`HealthService` 实例**上：
一个 app 一个实例，两个实例交错 `load/reset/record` 只碰自己的文件与自己的 dict。
实例的 `cache` 是**同一个 dict 对象**（永不重绑），`load()` 就地 `update()`，
因此「持有该 dict 的人」与服务读写的是同一份。

模块级同名函数是**默认实例**（组合层当前使用的 app 服务）的薄转发；
默认实例的路径现读模块名 `NEWAPI_HEALTH_FILE`，既有夹具的按名重定向继续有效。
"""

import json
from datetime import datetime

from backend import config as cfg
from backend.storage import json_store

NEWAPI_HEALTH_FILE = cfg.NEWAPI_HEALTH_FILE


class HealthService:
	"""一个 app 的站点健康记录服务（内存缓存 + 绑定文件路径的唯一持有方）。

	`path` 可以是 `Path`，也可以是返回 `Path` 的可调用对象（组合层按 app 绑定路径）。
	缓存无路径校验（与迁移前一致）：`load()` 只要内存非空就返回内存；切换数据根
	必须显式 `reset_cache()`（conftest 与各夹具都这么做）。按 app 隔离后，
	两个实例各自持有自己的 dict，不再需要靠「清同一份全局」防串。
	"""

	def __init__(self, path):
		self._path = path
		# 唯一缓存：同一实例从创建到结束都不重绑这个 dict。
		self.cache: dict = {}

	def path(self):
		"""当前绑定的健康文件路径（现读 provider）。"""
		return self._path() if callable(self._path) else self._path

	def reset_cache(self) -> None:
		"""清空内存缓存（测试与数据目录切换时用）。之后第一次 load 会重新读文件。"""
		self.cache.clear()

	def load(self) -> dict:
		"""读站点健康记录（内存优先）。结构：{site_id: {time, use_proxy, running, total, results, error}}"""
		if self.cache:
			return self.cache
		try:
			self.cache.update(json.loads(self.path().read_text(encoding='utf-8')))
		except FileNotFoundError:
			pass
		except Exception as e:
			print(f'[HEALTH] 读取健康记录失败，从空开始: {e}')
		return self.cache

	def save(self) -> None:
		"""整文件落盘（每次 record 都写，保持 main 的逐账号增量可读进度）。"""
		json_store.atomic_write_json(self.path(), self.cache, indent=2)

	def record(
		self,
		site,
		results: list[dict],
		running: bool = False,
		site_error: str | None = None,
		total: int | None = None,
	):
		"""记下某站点最近一次查询的结论。query_site 每查完一个账号就增量调一次，
		前端轮询能拿到实时进度；每日快照跑完也会调一遍。"""
		rec = self.load().get(site.id, {})
		rec.update(
			{
				'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
				'use_proxy': site.use_proxy,
				'running': running,
				'total': total if total is not None else rec.get('total', len(results)),
				'results': [
					{
						'name': r.get('name'),
						'success': bool(r.get('success')),
						'error': r.get('error'),
						'reason': r.get('reason'),
						'quota': r.get('quota'),
						'used': r.get('used'),
					}
					for r in results
				],
			}
		)
		if site_error is not None:
			rec['error'] = site_error
		self.load()[site.id] = rec
		self.save()


def build_health_service(data_dir) -> HealthService:
	"""按 app 数据根构造独立的健康服务实例（状态与默认实例完全隔离）。"""
	from pathlib import Path

	return HealthService(Path(data_dir) / 'newapi_health.json')


# ── 默认实例（当前组合层使用的 app 服务）────────────────────────────────────
# 路径 provider 现读模块名 `NEWAPI_HEALTH_FILE`；`_newapi_health` 保持为
# 「默认实例缓存 dict」的兼容别名（同一对象，永不重绑）。
_default = HealthService(lambda: NEWAPI_HEALTH_FILE)
_newapi_health: dict = _default.cache


def reset_cache() -> None:
	"""清空内存缓存（测试与数据目录切换时用）。之后第一次 load 会重新读文件。"""
	_default.reset_cache()


def load_newapi_health() -> dict:
	"""读站点健康记录（内存优先）。结构：{site_id: {time, use_proxy, running, total, results, error}}"""
	return _default.load()


def save_newapi_health():
	"""整文件落盘（保持 main 的逐账号增量可观察行为）。"""
	_default.save()


def record_site_health(
	site,
	results: list[dict],
	running: bool = False,
	site_error: str | None = None,
	total: int | None = None,
):
	"""记下某站点最近一次查询的结论（默认实例）。"""
	_default.record(site, results, running, site_error, total)
