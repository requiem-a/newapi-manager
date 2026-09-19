"""阶段4：用量记账服务的离线用例。

记账规则里最要紧的是 `used0` 基线：它是当天第一次记录到的已用量，写入后当天不再改动。
签到成功会再记一次余额，若让新值覆盖基线，今日用量就永远算成 0。
另外 key 必须带站点前缀，否则跨站重名账号会互相覆盖（实测有 15 个同名账号）。
"""

import json
from datetime import datetime, timedelta

import pytest

from backend.services import usage
from backend.storage import json_store


@pytest.fixture
def usage_file(tmp_path, monkeypatch):
	path = tmp_path / 'daily_usage.json'
	monkeypatch.setattr(usage, 'USAGE_FILE', path)
	usage.reset_cache()
	yield path
	usage.reset_cache()


def today() -> str:
	return datetime.now().strftime('%Y-%m-%d')


# ===== key 与合并规则 =====


def test_key必须带站点前缀():
	"""账号名只在站点内唯一，跨站重名很常见。"""
	assert usage.usage_key('gorouter', '5') == 'gorouter:5'
	assert usage.usage_key('agentrouter', '5') != usage.usage_key('gorouter', '5')


def test_used0写入后当天不再改动():
	day = {}
	usage.merge_entry(day, 'a:1', used=10.0, quota=100.0)
	usage.merge_entry(day, 'a:1', used=25.0, quota=90.0)

	assert day['a:1']['used0'] == 10.0, 'used0 是当天基线，被覆盖后今日用量永远算成 0'
	assert day['a:1']['used'] == 25.0, 'used 始终取最新值'
	assert day['a:1']['quota'] == 90.0


def test_老数据没有used0时回退用used当基线():
	day = {'a:1': {'used': 7.0, 'quota': 50.0}}
	usage.merge_entry(day, 'a:1', used=9.0, quota=40.0)
	assert day['a:1']['used0'] == 7.0


def test_tier写入后保留():
	day = {}
	usage.merge_entry(day, 'a:1', used=1.0, quota=1.0, tier='paid')
	assert day['a:1']['tier'] == 'paid'
	usage.merge_entry(day, 'a:1', used=2.0, quota=1.0)
	assert day['a:1']['tier'] == 'paid', '未显式传 tier 时不该退回默认值'


def test_记账写入当天条目并落盘(usage_file):
	usage.record_account_usage('gorouter', '5', 170.18, 106.33)
	usage.flush()
	data = json.loads(usage_file.read_text(encoding='utf-8'))
	assert data[today()]['gorouter:5']['used'] == 170.18


def test_记账只保留90天(usage_file):
	"""90 天之外的日期必须真正从缓存与磁盘消失。

	早期版本只生成 31 天历史，触发不了 `_cache.update(_trim(...))` 只覆盖、
	不删除旧键的问题（100 天历史记录今日后磁盘仍有 101 天）。
	"""
	# 100 个有效且连续的日期（今天往前 100~1 天）
	history = {
		(datetime.now() - timedelta(days=i)).strftime('%Y-%m-%d'): {'old:1': {'used': float(i), 'quota': 10.0, 'used0': float(i), 'tier': 'paid'}}
		for i in range(100, 0, -1)
	}
	usage_file.write_text(json.dumps(history), encoding='utf-8')
	usage.reset_cache()

	usage.record_account_usage('site', 'new', 5.0, 10.0, 'public')
	usage.flush()

	# 磁盘：恰好最新 90 天
	data = json.loads(usage_file.read_text(encoding='utf-8'))
	assert len(data) == 90, f'磁盘应只剩 90 天，实际 {len(data)}'
	oldest_kept = (datetime.now() - timedelta(days=89)).strftime('%Y-%m-%d')
	oldest_dropped = (datetime.now() - timedelta(days=100)).strftime('%Y-%m-%d')
	assert oldest_dropped not in data, '最老的日期确实消失'
	assert oldest_kept in data
	t = today()
	assert data[t]['site:new']['used0'] == 5.0 and data[t]['site:new']['tier'] == 'public', '最新条目完整'
	assert data[oldest_kept]['old:1']['used0'] == 89.0 and data[oldest_kept]['old:1']['tier'] == 'paid', '保留条目的既有 used0/tier 不动'

	# 重新加载后的内存（模拟重启）：同样只有 90 天
	usage.reset_cache()
	reloaded = usage.load_usage_data()
	assert len(reloaded) == 90, f'重载后内存应只剩 90 天，实际 {len(reloaded)}'
	assert oldest_dropped not in reloaded
	assert reloaded[t]['site:new']['used'] == 5.0


# ===== 损坏文件保护 =====


def test_损坏文件先留档再从空开始(usage_file):
	"""绝不能读失败后拿空 dict 继续跑：下一次保存会把 90 天历史一次抹掉。"""
	usage_file.write_text('{ 这不是 json', encoding='utf-8')
	usage.reset_cache()
	data = usage.load_usage_data()

	assert data == {}
	backups = list(usage_file.parent.glob('daily_usage.json.corrupt-*'))
	assert len(backups) == 1, '坏文件必须留档，历史还能人工抢救'


# ===== 合并写入（阶段6 的写放大优化）=====


def test_批量记账只落盘一次(usage_file, monkeypatch):
	"""逐账号写整个 90 天文件是主要写放大来源；一批只该落盘一次。"""
	writes = []
	real = json_store.atomic_write_json
	monkeypatch.setattr(usage.json_store, 'atomic_write_json', lambda *a, **kw: (writes.append(1), real(*a, **kw))[1])

	for i in range(50):
		usage.record_account_usage('site', str(i), float(i), 100.0)
	usage.flush()

	assert len(writes) == 1, f'50 个账号应合并成一次落盘，实际 {len(writes)} 次'


def test_批量记账不丢条目(usage_file):
	for i in range(20):
		usage.record_account_usage('site', str(i), float(i), 100.0)
	usage.flush()

	data = json.loads(usage_file.read_text(encoding='utf-8'))
	day = data[today()]
	assert len(day) == 20
	for i in range(20):
		assert day[f'site:{i}']['used'] == float(i)


def test_批量记账仍然确定used0基线(usage_file):
	"""合并写入不能推迟确定 used0 或日期 —— 否则基线会漂移到整批结束时的值。"""
	usage.record_account_usage('site', '1', 5.0, 100.0)
	usage.record_account_usage('site', '1', 50.0, 100.0)
	usage.flush()

	day = json.loads(usage_file.read_text(encoding='utf-8'))[today()]
	assert day['site:1']['used0'] == 5.0
	assert day['site:1']['used'] == 50.0


def test_flush后再次记账会重新计一次落盘(usage_file, monkeypatch):
	writes = []
	real = json_store.atomic_write_json
	monkeypatch.setattr(usage.json_store, 'atomic_write_json', lambda *a, **kw: (writes.append(1), real(*a, **kw))[1])

	usage.record_account_usage('site', '1', 1.0, 1.0)
	usage.flush()
	usage.record_account_usage('site', '2', 2.0, 1.0)
	usage.flush()
	assert len(writes) == 2


def test_未flush时不落盘但内存可见(usage_file, monkeypatch):
	"""调用方在整批结束前读到的必须是合并后的内存值，不能是旧文件。"""
	writes = []
	monkeypatch.setattr(usage.json_store, 'atomic_write_json', lambda *a, **kw: writes.append(1))

	usage.record_account_usage('site', '1', 1.0, 1.0)
	assert writes == []
	assert usage.load_usage_data()[today()]['site:1']['used'] == 1.0
