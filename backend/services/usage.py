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
"""

import json
import os
from datetime import datetime

from backend import config as cfg
from backend.storage import json_store

USAGE_FILE = cfg.USAGE_FILE

_KEEP_DAYS = 90

# 内存缓存：本服务是单进程独占该文件，无外部写入方
_cache: dict | None = None
_cache_path = None
# 有未落盘的改动
_dirty = False


def reset_cache() -> None:
	"""清掉内存缓存与脏标记（测试与数据目录切换时用）。"""
	global _cache, _cache_path, _dirty
	_cache = None
	_cache_path = None
	_dirty = False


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


def load_usage_data() -> dict:
	"""读取用量历史（带内存缓存）。"""
	global _cache, _cache_path
	if _cache is not None and _cache_path == USAGE_FILE:
		return _cache
	_cache_path = USAGE_FILE
	if USAGE_FILE.exists():
		try:
			_cache = json.loads(USAGE_FILE.read_text(encoding='utf-8'))
		except Exception as e:
			# 绝不能读失败后拿空 dict 继续跑 —— 下一次保存会把 90 天历史一次抹掉。
			# 把坏文件留档再从空开始，历史还在备份里可人工抢救。
			backup = USAGE_FILE.with_name(f'{USAGE_FILE.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}')
			try:
				os.replace(USAGE_FILE, backup)
				print(f'[USAGE] daily_usage.json 损坏，已备份为 {backup.name} 后从空开始: {e}')
			except OSError:
				print(f'[USAGE] daily_usage.json 损坏且备份失败（拒绝覆盖）: {e}')
				_cache_path = None
				raise
			_cache = {}
	else:
		_cache = {}
	return _cache


def save_usage_data(data: dict) -> None:
	"""立即落盘（原子写 + 同步内存缓存）。"""
	global _cache, _cache_path, _dirty
	# 运行期解析，便于替换 storage 层与测试统计落盘次数
	json_store.atomic_write_json(USAGE_FILE, data, indent=2)
	_cache = data
	_cache_path = USAGE_FILE
	_dirty = False


def _trim(usage_data: dict) -> dict:
	"""只保留最近 90 天。"""
	sorted_dates = sorted(usage_data.keys(), reverse=True)[:_KEEP_DAYS]
	return {d: usage_data[d] for d in sorted_dates}


def record_account_usage(provider: str, name: str, used: float, quota: float, tier=None) -> None:
	"""把单个账号的余额记入今日快照。

	只改内存并标脏，由调用方在整批结束时 `flush()` —— 逐账号落盘会把整个 90 天文件
	重写几十上百次。
	"""
	global _dirty
	today = datetime.now().strftime('%Y-%m-%d')
	usage_data = load_usage_data()
	day = usage_data.get(today, {})
	merge_entry(day, usage_key(provider, name), used, quota, tier)
	usage_data[today] = day
	# 真正裁剪：_trim 先基于完整数据算出保留项，再把缓存原地替换成保留项。
	# 只 update 不删除的话，90 天之外的旧键会永远留在磁盘上。
	# _cache 与 usage_data 是同一个对象，必须在算完保留项之后再清空，否则丢数据。
	trimmed = _trim(usage_data)
	usage_data.clear()
	usage_data.update(trimmed)
	_dirty = True


def flush() -> None:
	"""把未落盘的改动写一次。整批结束、异常退出、正常退出都要调用。"""
	global _dirty
	if not _dirty:
		return
	save_usage_data(_cache)
