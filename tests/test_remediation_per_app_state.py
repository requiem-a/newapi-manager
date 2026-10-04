"""R04-b 门槛：仓储显式路径 + usage/health/keys 状态迁到服务实例后，两实例交错不串。

对应执行手册 §R04.3 的 R04-b 行（「两实例交错 load/reset/flush 不串；R02 保持」）。
本文件的判据全部落在**实际文件位置与内容**上，不只比较 `Path` 值：

- P01 两数据根下的用量服务交错记账/flush：各自的磁盘文件只含自己的条目；
- P02 交错 reset：在 B 上 reset 不影响 A 已加载的内存与磁盘；
- P03 健康服务交错 record：两文件各写各的，字段结构逐字保持；
- P04 密钥服务交错 load/put/reset/flush：列表/明文/会话/熔断状态不互串；
- P05 站点仓储两实例：同 site.id 的账号文件落在各自根下，内容互不覆盖；
- P06 隔离自检：conftest 的重定向守卫对「逃出 tmp_path」的持有者必须失败；
- P07 本轮虚构数据不得出现在另一个根或仓库根目录。

R02 的保持由既有用例证明（`tests/test_keys.py`、`tests/test_py04_keys_service.py`、
`tests/test_remediation_cache_identity.py`、`tests/test_remediation_exit_contract.py`），
本文件不重复实现缓存归属语义，只证明「状态在哪、是否互串」。
"""

import json
import time
from pathlib import Path

import pytest

import balance_server as bs
from backend.models import NewapiAccountItem, NewapiSite
from backend.repositories import sites as sites_repo
from backend.services import health as health_service
from backend.services import keys as keys_service
from backend.services import usage as usage_service
from backend.storage.paths import DataPaths

REPO_ROOT = Path(bs.__file__).resolve().parent

# 虚构标记：任何出现在另一个根/仓库根都说明隔离或归属失效
MARK_A = 'FICT-R04B-ROOT-A-ONLY'
MARK_B = 'FICT-R04B-ROOT-B-ONLY'


@pytest.fixture
def two_roots(tmp_path):
	"""两个互不相干的虚构数据根。"""
	root_a = tmp_path / 'root-a'
	root_b = tmp_path / 'root-b'
	root_a.mkdir()
	root_b.mkdir()
	return root_a, root_b


def _repo_root_snapshot() -> dict:
	"""仓库根下可能被误写的业务文件名 -> (存在与否, 内容)。用于前后对比。"""
	names = (
		'daily_usage.json', 'newapi_health.json', 'keys_cache.json', 'newapi_sites.json',
		'agentrouter_sessions.json', 'checkin_state.json', 'anyrouter_checkin_state.json',
		'checkin_settings.json', 'saved_config.json', 'new_accounts_config.json',
		'agentrouter_accounts.json',
	)
	snapshot = {}
	for name in names:
		path = REPO_ROOT / name
		snapshot[name] = path.read_text(encoding='utf-8') if path.exists() else None
	return snapshot


# ═══════════════════════════════════════════════════════════════════════════
# P01 / P02：用量服务两实例交错 load / reset / flush
# ═══════════════════════════════════════════════════════════════════════════


def test_P01_两数据根的用量服务交错记账flush不串(two_roots):
	root_a, root_b = two_roots
	a = usage_service.build_usage_service(root_a)
	b = usage_service.build_usage_service(root_b)

	# 交错：A 记一条 → B 记一条 → A 再记一条 → 先 flush A → 再 flush B
	a.record('site-a', 'alice', 1.0, 10.0)
	b.record('site-b', 'bob', 2.0, 20.0)
	a.record('site-a', 'alice', 3.0, 30.0)

	assert not (root_a / 'daily_usage.json').exists(), 'flush 之前不得落盘'
	assert not (root_b / 'daily_usage.json').exists()

	a.flush()
	file_a = root_a / 'daily_usage.json'
	assert file_a.exists(), 'A 的 flush 必须写 A 的文件'
	assert not (root_b / 'daily_usage.json').exists(), 'A 的 flush 不得创建 B 的文件'

	b.flush()
	file_b = root_b / 'daily_usage.json'
	assert file_b.exists()

	day_a = next(iter(json.loads(file_a.read_text(encoding='utf-8')).values()))
	day_b = next(iter(json.loads(file_b.read_text(encoding='utf-8')).values()))
	assert set(day_a) == {'site-a:alice'}, f'A 文件串入了别的根的数据：{sorted(day_a)}'
	assert set(day_b) == {'site-b:bob'}, f'B 文件串入了别的根的数据：{sorted(day_b)}'
	# used0 基线语义（R04-b 要求逐字保留）：当天第一次观测固定，used 取最新
	assert day_a['site-a:alice'] == {'used': 3.0, 'quota': 30.0, 'used0': 1.0, 'tier': 'public'}


def test_P02_在一个根上reset不影响另一个根的内存与磁盘(two_roots):
	root_a, root_b = two_roots
	a = usage_service.build_usage_service(root_a)
	b = usage_service.build_usage_service(root_b)

	a.record('site-a', 'alice', 5.0, 50.0)
	a.flush()
	b.record('site-b', 'bob', 6.0, 60.0)
	b.flush()

	loaded_a = a.load()
	assert set(loaded_a) == {_today()}

	# 在 B 上 reset：只清 B 自己的缓存与脏标记
	b.reset_cache()
	assert b.load() == {_today(): {'site-b:bob': {'used': 6.0, 'quota': 60.0, 'used0': 6.0, 'tier': 'public'}}}

	# A 的内存缓存仍然有效（同一对象、内容不变），磁盘也还在
	assert a.load() is loaded_a, 'A 的内存缓存不得被 B 的 reset 清掉'
	assert loaded_a[_today()]['site-a:alice']['used0'] == 5.0
	assert 'site-b:bob' not in json.dumps(loaded_a)
	on_disk = json.loads((root_a / 'daily_usage.json').read_text(encoding='utf-8'))
	assert on_disk == {_today(): {'site-a:alice': {'used': 5.0, 'quota': 50.0, 'used0': 5.0, 'tier': 'public'}}}

	# 反向：在 A 上 reset 后 A 重新从**自己的**文件加载，仍看不到 B 的数据
	a.reset_cache()
	assert set(a.load()[_today()]) == {'site-a:alice'}


def test_P02b_未flush的脏数据不会漏进另一个实例(two_roots):
	root_a, root_b = two_roots
	a = usage_service.build_usage_service(root_a)
	b = usage_service.build_usage_service(root_b)

	a.record('site-a', 'alice', 7.0, 70.0)  # 只标脏，不 flush
	b.load()
	assert b._cache is not a._cache, '两实例的内存缓存必须是不同的对象'
	assert b._dirty is False
	assert (root_b / 'daily_usage.json').exists() is False


# ═══════════════════════════════════════════════════════════════════════════
# P03：健康服务两实例交错
# ═══════════════════════════════════════════════════════════════════════════


def test_P03_两数据根的健康服务交错record不串(two_roots):
	root_a, root_b = two_roots
	a = health_service.build_health_service(root_a)
	b = health_service.build_health_service(root_b)
	site_a = NewapiSite(id='health-a', label='A', domain='https://a.invalid', use_proxy=True)
	site_b = NewapiSite(id='health-b', label='B', domain='https://b.invalid', use_proxy=False)

	a.record(site_a, [{'name': 'alice', 'success': True, 'quota': 1.0, 'used': 0.5}], running=True, total=1)
	b.record(site_b, [{'name': 'bob', 'success': False, 'error': 'boom'}], running=False, total=1)
	a.record(site_a, [{'name': 'alice', 'success': True, 'quota': 2.0, 'used': 1.5}], running=False, total=1)

	file_a = root_a / 'newapi_health.json'
	file_b = root_b / 'newapi_health.json'
	assert file_a.exists() and file_b.exists(), '每次 record 都整文件落盘（增量可读，逐字保持）'

	disk_a = json.loads(file_a.read_text(encoding='utf-8'))
	disk_b = json.loads(file_b.read_text(encoding='utf-8'))
	assert set(disk_a) == {'health-a'}, f'A 文件串入了别的站点：{sorted(disk_a)}'
	assert set(disk_b) == {'health-b'}, f'B 文件串入了别的站点：{sorted(disk_b)}'
	# 字段结构逐字保持：{site_id: {time, use_proxy, running, total, results, error}}
	assert set(disk_a['health-a']) == {'time', 'use_proxy', 'running', 'total', 'results'}
	assert disk_a['health-a']['use_proxy'] is True and disk_a['health-a']['running'] is False
	assert disk_a['health-a']['results'][0]['quota'] == 2.0, '后一次 record 覆盖同一站点的事实'
	assert disk_b['health-b']['use_proxy'] is False and disk_b['health-b']['results'][0]['error'] == 'boom'

	# 内存缓存是各自实例的 dict，互不影响；reset 只清自己（之后重新读**自己的**文件）
	assert a.load() is not b.load()
	a.reset_cache()
	assert set(a.load()) == {'health-a'}, 'A 的 reset 后只从 A 自己的文件重载'
	assert set(b.load()) == {'health-b'}, 'B 的缓存不受 A 的 reset 影响'
	assert b.load()['health-b']['results'][0]['error'] == 'boom'


# ═══════════════════════════════════════════════════════════════════════════
# P04：密钥服务两实例交错（列表/明文/会话/熔断/代次）
# ═══════════════════════════════════════════════════════════════════════════


def _owner(family='newapi', site_key='demo', principal='u1', tag='t1'):
	return keys_service.CacheOwner(
		keys_service.CACHE_OWNER_SCHEMA_VERSION, family, site_key,
		'https://demo.invalid', 'pat', principal, 'new-api-user', tag,
	)


def test_P04_两数据根的密钥服务交错读写与flush不串(two_roots):
	root_a, root_b = two_roots
	a = keys_service.build_keys_service(root_a)
	b = keys_service.build_keys_service(root_b)
	owner_a = _owner(site_key='demo-a', principal='alice', tag='A')
	owner_b = _owner(site_key='demo-b', principal='bob', tag='B')

	# 交错写列表缓存与明文
	a.put_list(owner_a, {'success': True, 'keys': [{'id': 1, 'key': 'SK-A'}]})
	b.put_list(owner_b, {'success': True, 'keys': [{'id': 1, 'key': 'SK-B'}]})
	a.put_value(owner_a, 1, 'PLAIN-A')
	b.put_value(owner_b, 1, 'PLAIN-B')

	file_a = root_a / 'keys_cache.json'
	file_b = root_b / 'keys_cache.json'
	assert file_a.exists() and file_b.exists(), 'put_list 落各自根下的 keys_cache.json'

	disk_a = json.loads(file_a.read_text(encoding='utf-8'))
	disk_b = json.loads(file_b.read_text(encoding='utf-8'))
	assert disk_a['version'] == keys_service.KEYS_CACHE_FORMAT_VERSION
	assert list(disk_a['entries']) == [owner_a.digest()], f'A 文件串入别的 owner：{list(disk_a["entries"])}'
	assert list(disk_b['entries']) == [owner_b.digest()]

	# 内存互不串：A 实例读不到 B 的 owner，反之亦然
	assert a.get_value(owner_a, 1) == 'PLAIN-A'
	assert a.get_value(owner_b, 1) is None, 'A 实例不得命中 B 的明文'
	assert b.get_value(owner_b, 1) == 'PLAIN-B'
	assert b.get_list(owner_a) is None, 'B 实例不得命中 A 的列表'
	assert a.get_list(owner_a) is not None

	# reset 只清自己，对象同一性不变（R02 的强制项在实例上继续成立）
	live_a, live_b = a.keys_cache.items, b.keys_cache.items
	a.keys_cache.reset()
	assert a.keys_cache.items is live_a and a.get_list(owner_a) is None
	# 列表缓存 reset 不碰明文缓存（既有语义：明文只在删除/身份变化时按 owner 精确失效）
	assert a.get_value(owner_a, 1) == 'PLAIN-A'
	a.invalidate_owner(owner_a)
	assert a.get_value(owner_a, 1) is None, '按 owner 失效只清 A 自己的明文'
	assert b.keys_cache.items is live_b, 'B 的缓存对象不受 A 的 reset 影响'
	assert b.get_list(owner_b) is not None and b.get_value(owner_b, 1) == 'PLAIN-B'


def test_P04b_会话与熔断状态按实例隔离(two_roots):
	root_a, root_b = two_roots
	a = keys_service.build_keys_service(root_a)
	b = keys_service.build_keys_service(root_b)

	a.agentrouter_sessions['acc'] = {'version': 2, 'cookies': {'session': 'S-A'}, 'user_id': '1'}
	a.reveal_until['site:demo-a'] = time.time() + 60
	a.advance_cache_epoch(_owner(site_key='demo-a', tag='A'))

	b.agentrouter_sessions['acc'] = {'version': 2, 'cookies': {'session': 'S-B'}, 'user_id': '2'}
	b.advance_cache_epoch(_owner(site_key='demo-b', tag='B'))

	assert a.agentrouter_sessions['acc']['cookies']['session'] == 'S-A'
	assert b.agentrouter_sessions['acc']['cookies']['session'] == 'S-B'
	assert a.reveal_until == {'site:demo-a': pytest.approx(a.reveal_until['site:demo-a'])}
	assert b.reveal_until == {}, 'B 实例不得看到 A 的熔断时间戳'
	assert a.cache_epoch(_owner(site_key='demo-a', tag='A')) == 1
	assert a.cache_epoch(_owner(site_key='demo-b', tag='B')) == 0, 'A 的代次登记不得串到 B 的 owner'
	assert b.cache_epoch(_owner(site_key='demo-b', tag='B')) == 1
	assert a.config_revision('newapi:demo-a') == 0

	# 会话落盘走各自实例的 envelope（同一格式，不同文件）
	(root_a / 'agentrouter_sessions.json').write_text(
		json.dumps(a.session_cache_payload(), ensure_ascii=False), encoding='utf-8'
	)
	loaded = keys_service.build_keys_service(root_a)
	loaded.load_agentrouter_sessions(root_a / 'agentrouter_sessions.json')
	assert loaded.agentrouter_sessions == {}, '缺 login_binding/session_epoch 的条目整体失效（R02 口径保持）'


def test_P04c_默认实例与新实例状态互不影响(two_roots):
	"""模块级默认实例（组合层当前 app）与新建实例是两套状态。"""
	root_a, _ = two_roots
	fresh = keys_service.build_keys_service(root_a)
	assert fresh.keys_cache.items is not keys_service.keys_cache.items
	assert fresh.key_value_cache is not keys_service._key_value_cache
	assert fresh.agentrouter_sessions is not keys_service._agentrouter_key_sessions
	assert fresh.reveal_until is not keys_service._keys_reveal_until
	assert fresh.reveal_lock is not keys_service._keys_reveal_lock
	assert fresh.login_lock is not keys_service._agentrouter_login_lock


# ═══════════════════════════════════════════════════════════════════════════
# P05：站点仓储两实例（显式路径，同 id 不同根）
# ═══════════════════════════════════════════════════════════════════════════


def test_P05_两数据根的站点仓储同id账号文件互不覆盖(two_roots):
	root_a, root_b = two_roots
	repo_a = sites_repo.SitesRepository(
		data_dir=root_a, sites_file=root_a / 'newapi_sites.json', seed=[],
	)
	repo_b = sites_repo.SitesRepository(
		data_dir=root_b, sites_file=root_b / 'newapi_sites.json', seed=[],
	)
	site = NewapiSite(id='shared', label='S', domain='https://shared.invalid')

	repo_a.save_accounts(site, [NewapiAccountItem(name='alice', access_token=MARK_A, user_id='1')])
	repo_b.save_accounts(site, [NewapiAccountItem(name='alice', access_token=MARK_B, user_id='2')])

	file_a = root_a / 'shared_accounts.json'
	file_b = root_b / 'shared_accounts.json'
	assert file_a.exists() and file_b.exists(), '同 id 站点必须落在各自根下的文件'
	assert MARK_A in file_a.read_text(encoding='utf-8')
	assert MARK_B not in file_a.read_text(encoding='utf-8'), 'A 的文件不得出现 B 的凭据'
	assert MARK_B in file_b.read_text(encoding='utf-8')
	assert MARK_A not in file_b.read_text(encoding='utf-8')

	assert repo_a.load_accounts(site)[0].access_token == MARK_A
	assert repo_b.load_accounts(site)[0].access_token == MARK_B

	# 自定义文件名（gorouter 历史名）在两个根下同样各自解析
	legacy = NewapiSite(id='gorouter', label='G', domain='https://g.invalid',
	                    accounts_file='gorouter_accounts.json', state_file='gorouter_checkin_state.json')
	repo_a.save_accounts(legacy, [NewapiAccountItem(name='legacy', access_token=MARK_A, user_id='9')])
	assert (root_a / 'gorouter_accounts.json').exists()
	assert not (root_b / 'gorouter_accounts.json').exists()
	paths_a, paths_b = DataPaths.from_root(root_a), DataPaths.from_root(root_b)
	assert paths_a.site_state(legacy) != paths_b.site_state(legacy)

	# 仓储的 data_dir 是绑定值，不受另一个实例影响
	assert Path(repo_a.data_dir) == root_a and Path(repo_b.data_dir) == root_b


# ═══════════════════════════════════════════════════════════════════════════
# P06 / P07：隔离自检与仓库根不被写入
# ═══════════════════════════════════════════════════════════════════════════


def test_P06_conftest重定向守卫能发现逃出隔离的持有者(tmp_path):
	"""守卫本身必须有效：给一个不含生产路径的根，断言必须失败。

	若守卫恒真（例如持有者清单为空），R04-b 的路径迁移就可能静默破坏隔离。
	"""
	import conftest

	holders = conftest._production_path_holders(tmp_path)
	assert holders, '生产路径持有者清单不能为空（否则守卫形同虚设）'
	conftest._assert_redirect_covers_production(tmp_path)  # 当前重定向根：通过

	with pytest.raises(AssertionError):
		conftest._assert_redirect_covers_production(tmp_path / 'not-the-redirect-root')


def test_P07_本轮虚构数据不出现在仓库根或另一个根(two_roots):
	root_a, root_b = two_roots
	before = _repo_root_snapshot()

	usage_a = usage_service.build_usage_service(root_a)
	usage_a.record('repo-probe', MARK_A, 1.0, 1.0)
	usage_a.flush()
	health_a = health_service.build_health_service(root_a)
	site = NewapiSite(id='repo-probe', label='R', domain='https://r.invalid')
	health_a.record(site, [{'name': MARK_A, 'success': True}], running=False, total=1)
	keys_a = keys_service.build_keys_service(root_a)
	keys_a.put_list(_owner(site_key='repo-probe', principal=MARK_A, tag=MARK_A), {'success': True, 'keys': []})

	after = _repo_root_snapshot()
	assert after == before, '仓库根的业务文件内容不得被本轮虚构数据改变'

	# 另一个根完全干净
	assert not (root_b / 'daily_usage.json').exists()
	assert not (root_b / 'newapi_health.json').exists()
	assert not (root_b / 'keys_cache.json').exists()
	for path in root_b.rglob('*'):
		if path.is_file():
			assert MARK_A not in path.read_text(encoding='utf-8', errors='ignore'), f'{path} 串入了 A 的数据'

	# 仓库根下也不得出现标记（只扫本轮会写的那几个名字，避免全树扫描）
	for name in ('daily_usage.json', 'newapi_health.json', 'keys_cache.json', 'repo-probe_accounts.json',
	             'repo-probe_checkin_state.json'):
		path = REPO_ROOT / name
		if path.exists():
			assert MARK_A not in path.read_text(encoding='utf-8', errors='ignore'), f'仓库根 {name} 被写入虚构数据'


def _today() -> str:
	from datetime import datetime

	return datetime.now().strftime('%Y-%m-%d')
