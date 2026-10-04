"""用量记账：今日快照的合并规则、key 归属与落盘。

两条必须守住的语义：

1. **`used0` 是当天基线**，取当天第一次记录到的已用量，写入后当天不再改动。
   签到成功会再记一次余额，若让新值覆盖基线，今日用量就永远算成 0。
2. **key 必须带站点前缀**。账号名只在站点内唯一，跨站重名很常见（实测 agentrouter
   与 gorouter 有 15 个账号同名，anyrouter 的 cookie 账号又与 gorouter 撞了 `0`/`16`）。
   按裸名字存会让两个站点的余额互相覆盖。

落盘采用合并写入：逐账号写整个 90 天文件是主要写放大来源（100 个账号 = 100 次全量写），
因此内存先合并、由调用方在整批结束时 flush 一次。`used0` 与日期在记账当刻就确定，
推迟的只是持久化 —— 这保证了合并不会让基线漂移。

## 状态归属（R04-b）

内存缓存（`_cache` / `_cache_path` / `_dirty`）与绑定路径都在 **`UsageService` 实例**上，
不再是模块级全局：一个 app 一个实例，`load/reset/flush` 只碰自己的文件与自己的 dict，
两个实例交错调用互不串（见 `tests/test_remediation_per_app_state.py`）。

纯函数 `usage_key` / `merge_entry` / `_trim` 保持无状态、可独立测试。

模块级同名函数是**默认实例**（组合层当前使用的那个 app 的服务）的薄转发，
既有调用方与测试夹具（`monkeypatch.setattr(usage, 'USAGE_FILE', ...)`）继续有效：
默认实例的路径是现读模块名 `USAGE_FILE` 的 provider，改名字即改落盘目标。
"""

import json
import os
from datetime import datetime

from backend import config as cfg
from backend.storage import json_store

# 默认实例的路径（既有夹具/conftest 按模块名重定向；改名字立即改变落盘目标）。
USAGE_FILE = cfg.USAGE_FILE

_KEEP_DAYS = 90


def usage_key(provider: str, name: str) -> str:
	"""今日用量快照的 key：`站点:账号名`。"""
	return f'{provider}:{name}'


def merge_entry(day: dict, key: str, used: float, quota: float, tier=None) -> None:
	"""把一个账号的余额并入某天的快照条目。

	`used`/`quota` 始终是最新值（余额展示靠它）；`used0` 是当天第一次记录到的已用量，
	写入后当天不再改动。老数据没有 used0，回退用它的 used 当基线。
	"""
	prev = day.get(key)
	prev = prev if isinstance(prev, dict) else {}
	day[key] = {
		'used': used,
		'quota': quota,
		'used0': prev.get('used0', prev.get('used', used)),
		'tier': tier or prev.get('tier') or 'public',
	}


def _trim(usage_data: dict) -> dict:
	"""只保留最近 90 天（纯函数，无环境状态）。"""
	sorted_dates = sorted(usage_data.keys(), reverse=True)[:_KEEP_DAYS]
	return {d: usage_data[d] for d in sorted_dates}


class UsageService:
	"""一个 app 的用量记账服务：内存缓存、脏标记与绑定文件路径的唯一持有方。

	`path` 可以是 `Path`，也可以是返回 `Path` 的可调用对象（组合层用它把路径绑定到
	当前 app 的数据根，同时让既有测试按名字替换路径仍然生效）。

	缓存语义（逐字保留迁移前行为）：

	- `load()` 命中缓存的条件是 `_cache is not None and _cache_path == 当前路径`；
	  路径一变缓存自然失效（两个实例因此不会互相读到对方的 dict）；
	- 损坏文件先备份再清空，备份失败时**拒绝覆盖**（把 `_cache_path` 置空并抛错）；
	- `record()` 只改内存并标脏；`flush()` 是唯一落盘点（一批一次整文件写）。
	"""

	def __init__(self, path):
		self._path = path
		self._cache: dict | None = None
		self._cache_path = None
		self._dirty = False

	def path(self):
		"""当前绑定的用量文件路径（现读 provider）。"""
		return self._path() if callable(self._path) else self._path

	def reset_cache(self) -> None:
		"""清掉内存缓存与脏标记（测试与数据目录切换时用）。"""
		self._cache = None
		self._cache_path = None
		self._dirty = False

	def load(self) -> dict:
		"""读取用量历史（带内存缓存）。"""
		current = self.path()
		if self._cache is not None and self._cache_path == current:
			return self._cache
		self._cache_path = current
		if current.exists():
			try:
				self._cache = json.loads(current.read_text(encoding='utf-8'))
			except Exception as e:
				# 绝不能读失败后拿空 dict 继续跑 —— 下一次保存会把 90 天历史一次抹掉。
				# 把坏文件留档再从空开始，历史还在备份里可人工抢救。
				backup = current.with_name(f'{current.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}')
				try:
					os.replace(current, backup)
					print(f'[USAGE] daily_usage.json 损坏，已备份为 {backup.name} 后从空开始: {e}')
				except OSError:
					print(f'[USAGE] daily_usage.json 损坏且备份失败（拒绝覆盖）: {e}')
					self._cache_path = None
					raise
				self._cache = {}
		else:
			self._cache = {}
		return self._cache

	def save(self, data: dict) -> None:
		"""立即落盘（原子写 + 同步内存缓存）。"""
		# 运行期解析，便于替换 storage 层与测试统计落盘次数
		json_store.atomic_write_json(self.path(), data, indent=2)
		self._cache = data
		self._cache_path = self.path()
		self._dirty = False

	def record(self, provider: str, name: str, used: float, quota: float, tier=None) -> None:
		"""把单个账号的余额记入今日快照。

		只改内存并标脏，由调用方在整批结束时 `flush()` —— 逐账号落盘会把整个 90 天文件
		重写几十上百次。
		"""
		today = datetime.now().strftime('%Y-%m-%d')
		usage_data = self.load()
		day = usage_data.get(today, {})
		merge_entry(day, usage_key(provider, name), used, quota, tier)
		usage_data[today] = day
		# 真正裁剪：_trim 先基于完整数据算出保留项，再把缓存原地替换成保留项。
		# 只 update 不删除的话，90 天之外的旧键会永远留在磁盘上。
		# _cache 与 usage_data 是同一个对象，必须在算完保留项之后再清空，否则丢数据。
		trimmed = _trim(usage_data)
		usage_data.clear()
		usage_data.update(trimmed)
		self._dirty = True

	def flush(self) -> None:
		"""把未落盘的改动写一次。整批结束、异常退出、正常退出都要调用。"""
		if not self._dirty:
			return
		self.save(self._cache)


def build_usage_service(data_dir) -> UsageService:
	"""按 app 数据根构造独立的用量服务实例（状态与默认实例完全隔离）。"""
	from pathlib import Path

	return UsageService(Path(data_dir) / 'daily_usage.json')


# ── 默认实例（当前组合层使用的 app 服务）────────────────────────────────────
# 路径 provider 现读模块名 `USAGE_FILE`：既有 `monkeypatch.setattr(usage, 'USAGE_FILE', ...)`
# 与 conftest 的按名重定向因此继续有效，且实例状态（缓存/脏标记）只有一份。
_default = UsageService(lambda: USAGE_FILE)


def reset_cache() -> None:
	"""清掉内存缓存与脏标记（测试与数据目录切换时用）。"""
	_default.reset_cache()


def load_usage_data() -> dict:
	"""读取用量历史（带内存缓存）。"""
	return _default.load()


def save_usage_data(data: dict) -> None:
	"""立即落盘（原子写 + 同步内存缓存）。"""
	_default.save(data)


def record_account_usage(provider: str, name: str, used: float, quota: float, tier=None) -> None:
	"""把单个账号的余额记入今日快照（默认实例）。"""
	_default.record(provider, name, used, quota, tier)


def flush() -> None:
	"""把未落盘的改动写一次（默认实例）。"""
	_default.flush()
