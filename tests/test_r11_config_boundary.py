"""R11-a 配置边界回归（F07）：导入只定义；`.env` 只在默认入口的显式边界被读取。

全部用例在**独立子进程**里对源码根的**虚构副本**执行（子进程只 import / create_app，
不进入 lifespan、不发请求、不监听端口、不读工作树真实数据）：

  · 副本根内的 `.env` 全为虚构值，可自由读写 —— 工作树的真实 `.env` 不会被创建或修改；
  · 子进程环境先清掉 `NEWAPI_DATA_DIR` / `AUTH_*` / `*_PROXY`，再由用例显式注入；
  · 子进程用当前解释器（`.venv`），`PYTHONPATH` 指向副本根，`R11_SOURCE_ROOT` 显式
    指向副本根（因此换 cwd 也不影响「源码根」判定）。

覆盖 R11-a 要求的六类场景：只 import；显式 AppDeps 与冲突 `.env`；默认入口解析
`.env` 并真实落盘；环境变量优先于 `.env`；缺密码只写虚构副本；相对数据根与 cwd 无关。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SENTINEL_KEY = 'R11_DOTENV_SENTINEL'
SENTINEL_VALUE = 'r11-fictional-sentinel'

# 子进程必须继承的变量之外的都保留；这几个由用例显式控制，绝不能让调用方环境漏进来。
_SCRUBBED_ENV = (
	'NEWAPI_DATA_DIR',
	'AUTH_USERNAME',
	'AUTH_PASSWORD',
	'HTTPS_PROXY',
	'HTTP_PROXY',
	'ALL_PROXY',
	'PYTHONPATH',
	'PYTHONHOME',
	'PYTHONSTARTUP',
)

_PREAMBLE = r'''
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ['R11_SOURCE_ROOT']).resolve()
ENV_PATH = (ROOT / '.env').resolve()
SENTINEL = 'R11_DOTENV_SENTINEL'
READS = []
_ORIG_READ_TEXT = Path.read_text


def _observed_read_text(self, *args, **kwargs):
    try:
        hit = self.resolve() == ENV_PATH
    except OSError:
        hit = False
    if hit:
        READS.append(str(self))
    return _ORIG_READ_TEXT(self, *args, **kwargs)


Path.read_text = _observed_read_text


def _files(base=None):
    base = ROOT if base is None else Path(base)
    return sorted(
        str(p.relative_to(base)) for p in base.rglob('*')
        if p.is_file() and '__pycache__' not in p.parts
    )


def _dotenv_bytes():
    return ENV_PATH.read_bytes().decode('utf-8') if ENV_PATH.exists() else None


def _origin():
    return str(Path(sys.modules['backend'].__file__).resolve())


BEFORE = _files()
DOTENV_BEFORE = _dotenv_bytes()
'''

# 场景 1：只 import。`R11_IMPORT_MODE` 决定 import backend.config 还是 backend.app。
_IMPORT_ONLY = _PREAMBLE + r'''
mode = os.environ['R11_IMPORT_MODE']
if mode == 'config':
    import backend.config as cfg
    data_dir = str(cfg.DATA_DIR)
else:
    import backend.app as app_mod
    from backend import config as cfg
    data_dir = str(cfg.DATA_DIR)
from backend.infra import http as http_mod
from backend.infra import pool as pool_mod

print(json.dumps({
    'mode': mode,
    'origin': _origin(),
    'data_dir': data_dir,
    'reads': list(READS),
    'sentinel_in_env': os.environ.get(SENTINEL),
    'files_before': BEFORE,
    'files_after': _files(),
    'dotenv_before': DOTENV_BEFORE,
    'dotenv_after': _dotenv_bytes(),
    'pool_created': pool_mod._pool is not None,
    'sessions_created': bool(http_mod._sessions_by_thread),
}))
'''

# 场景 2：显式 AppDeps（源码根故意有冲突 `.env`）。
_EXPLICIT_DEPS = _PREAMBLE + r'''
import backend.app as app_mod
from backend.app import AppDeps, create_app

explicit = Path(os.environ['R11_EXPLICIT_ROOT']).resolve()
deps = AppDeps(
    data_dir=explicit,
    auth_username='r11-user',
    auth_password='r11-pass',
    frontend_dist=ROOT / 'frontend' / 'dist',
    legacy_index=ROOT / 'templates' / 'index.html',
)
app = create_app(deps)
print(json.dumps({
    'reads': list(READS),
    'origin': _origin(),
    'sentinel_in_env': os.environ.get(SENTINEL),
    'runtime_data_dir': str(app.state.runtime.data_dir),
    'state_data_dir': str(app.state.data_dir),
    'explicit_files': _files(explicit),
    'files_before': BEFORE,
    'files_after': _files(),
    'dotenv_before': DOTENV_BEFORE,
    'dotenv_after': _dotenv_bytes(),
    'default_root_exists': (ROOT / 'default-root').exists(),
}))
'''

# 场景 3/4/6：默认入口。`R11_DOTENV_ROOT` 是本用例期望解析出的数据根。
_DEFAULT_ENTRY = _PREAMBLE + r'''
import balance_server as bs
from backend import config as cfg
from backend.providers import newapi as newapi_provider
from backend.repositories import accounts as accounts_repo
from backend.services import health as health_service
from backend.services import usage as usage_service

expected = Path(os.environ['R11_DOTENV_ROOT']).resolve()
bs.save_newapi_sites([bs.NewapiSite(id='r11-site', label='R11', domain='https://r11.invalid')])
bs.record_account_usage('r11-provider', 'r11-account', 1.5, 9.0)
bs._usage_service().flush()
site_disk = json.loads((expected / 'newapi_sites.json').read_text(encoding='utf-8'))
usage_disk = json.loads((expected / 'daily_usage.json').read_text(encoding='utf-8'))
boundary_again = cfg.load_default_config_boundary()
usage_day = sorted(usage_disk.keys())[-1]
print(json.dumps({
    'reads': list(READS),
    'origin': _origin(),
    'expected': str(expected),
    'sentinel_in_env': os.environ.get(SENTINEL),
    'cfg_data_dir': str(cfg.DATA_DIR),
    'bs_data_dir': str(bs.DATA_DIR),
    'state_data_dir': str(bs.app.state.data_dir),
    'runtime_root': str(bs._runtime().root()),
    'proxy': bs._PROXY,
    'cfg_proxy': cfg.PROXY,
    'local_proxy': bs._LOCAL_PROXY,
    # 下层模块在导入期快照的常量（R11-a 的关键风险点）：必须同样是 .env 的最终值
    'snapshots': {
        'usage_service.USAGE_FILE': str(usage_service.USAGE_FILE),
        'usage_default_path': str(usage_service._default.path()),
        'health_service.NEWAPI_HEALTH_FILE': str(health_service.NEWAPI_HEALTH_FILE),
        'health_default_path': str(health_service._default.path()),
        'accounts_repo.NEW_ACCOUNTS_FILE': str(accounts_repo.NEW_ACCOUNTS_FILE),
        'checkin_domain.CHECKIN_STATE_FILE': str(bs.checkin_domain.CHECKIN_STATE_FILE),
        'sites_repo.NEWAPI_SITES_FILE': str(bs.sites_repo.NEWAPI_SITES_FILE),
        'newapi_provider.PROXY': newapi_provider.PROXY,
        'keys_service_cache_path': str(bs._keys_service().keys_cache.path()),
    },
    'boundary_again_data_dir': str(boundary_again.data_dir),
    'boundary_again_proxy': boundary_again.proxy,
    'site_disk_ids': [s.get('id') for s in site_disk],
    'usage_days': sorted(usage_disk.keys()),
    'usage_entry': usage_disk.get(usage_day, {}).get('r11-provider:r11-account'),
    'tasks': len(bs._task_registry.tasks),
    'round_tasks': len(bs.app.state.task_registry.tasks),
    'pool_created': __import__('backend.infra.pool', fromlist=['x'])._pool is not None,
    'files_after': _files(),
}))
'''

# 场景 5a：缺密码 + 默认入口（虚构副本可写）。
_MISSING_PASSWORD_ENTRY = _PREAMBLE + r'''
import balance_server as bs

print(json.dumps({
    'reads': list(READS),
    'origin': _origin(),
    'auth_username': bs.AUTH_USERNAME,
    'auth_password': bs.AUTH_PASSWORD,
    'dotenv_after': _dotenv_bytes(),
    'files_before': BEFORE,
    'files_after': _files(),
    'cfg_data_dir': str(bs._cfg.DATA_DIR),
}))
'''

# 场景 5b：缺密码 + 显式 AppDeps（默认根完全不被触碰）。
_MISSING_PASSWORD_EXPLICIT = _PREAMBLE + r'''
import backend.app as app_mod
from backend.app import AppDeps, create_app

explicit = Path(os.environ['R11_EXPLICIT_ROOT']).resolve()
deps = AppDeps(
    data_dir=explicit,
    auth_username='r11-user',
    auth_password='r11-pass',
    frontend_dist=ROOT / 'frontend' / 'dist',
    legacy_index=ROOT / 'templates' / 'index.html',
)
app = create_app(deps)
print(json.dumps({
    'reads': list(READS),
    'origin': _origin(),
    'dotenv_exists': ENV_PATH.exists(),
    'files_before': BEFORE,
    'files_after': _files(),
    'state_username': app.state.auth_username,
    'state_password': app.state.auth_password,
    'credential_source_is_none': app.state.credential_source is None,
    'explicit_files': _files(explicit),
}))
'''


def _make_source_copy(tmp_path: Path) -> Path:
	"""把工作树源码复制成一份虚构副本根（不含 `.env`、`.git`、`__pycache__`）。

	用**逐文件读/写**而不是 `shutil.copytree`：R01 守卫把 `shutil.copy*`/`copytree`
	的**源路径**当作写入点校验，副本源码根是只读的，用 copytree 会被守卫拒绝
	（守卫对只读副本的保护是对的，这里改用普通读+写到本用例 tmp 根）。
	"""
	root = tmp_path / 'fictional-source'
	for path in (REPO_ROOT / 'backend').rglob('*'):
		if not path.is_file() or '__pycache__' in path.parts:
			continue
		dest = root / path.relative_to(REPO_ROOT)
		dest.parent.mkdir(parents=True, exist_ok=True)
		dest.write_bytes(path.read_bytes())
	entry = REPO_ROOT / 'balance_server.py'
	(root / 'balance_server.py').write_bytes(entry.read_bytes())
	return root


def _run_probe(script: str, *, source_root: Path, extra_env: dict | None = None, cwd: Path | None = None) -> dict:
	"""在独立子进程里跑探针脚本，返回最后一行 JSON（断言失败时带上 stderr）。

	子进程必须**继承 R01 守卫注入**（`REVIEW_OFFLINE` / `REVIEW_GUARD_DIR` /
	`REVIEW_GUARD_LOG` / `sitecustomize` 的 PYTHONPATH 段）：未注入的 Python 子进程会被
	运行器判成 `unguarded-python-child` 而让父命令失败（R01 I08 的要求）。
	因此这里只替换 `PYTHONPATH` 的**源码副本段**，守卫目录与产品隔离环境原样保留。
	"""
	env = {key: value for key, value in os.environ.items() if key not in _SCRUBBED_ENV}
	guard_dir = os.environ.get('REVIEW_GUARD_DIR', '')
	path_parts = [str(source_root)] + ([guard_dir] if guard_dir else [])
	env.update({
		'R11_SOURCE_ROOT': str(source_root),
		'PYTHONPATH': os.pathsep.join(path_parts),
		'PYTHONIOENCODING': 'utf-8',
	})
	if extra_env:
		env.update(extra_env)
	proc = subprocess.run(
		[sys.executable, '-X', 'utf8', '-c', script],
		cwd=str(cwd or source_root),
		env=env,
		capture_output=True,
		text=True,
		timeout=180,
	)
	assert proc.returncode == 0, f'子进程探针失败（{proc.returncode}）：{proc.stderr[-3000:]}'
	lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
	assert lines, f'子进程探针没有输出：stdout={proc.stdout!r} stderr={proc.stderr[-2000:]!r}'
	result = json.loads(lines[-1])
	origin = result.get('origin')
	assert origin is not None and Path(origin).is_relative_to(source_root.resolve()), (
		f'子进程加载的不是虚构副本源码：{origin}（期望在 {source_root} 下）'
	)
	return result


def _write_fictional_dotenv(root: Path, *lines: str) -> None:
	(root / '.env').write_text('\n'.join(lines) + '\n', encoding='utf-8')


# ═══════════════════════════════════════════════════════════════════════════
# 1. 只 import：不读 `.env`、不写 `.env`、不建池、不登记任务
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize('mode', ['config', 'app'])
def test_R11a_只import不读env不写盘不建池(tmp_path, mode):
	"""`import backend.config` / `import backend.app` 只定义：`.env` 不可见、文件不变。"""
	root = _make_source_copy(tmp_path)
	_write_fictional_dotenv(root, f'{SENTINEL_KEY}={SENTINEL_VALUE}', 'NEWAPI_DATA_DIR=default-root')

	probe = _run_probe(_IMPORT_ONLY, source_root=root, extra_env={'R11_IMPORT_MODE': mode})

	assert probe['reads'] == [], f'导入期读取了源码根 .env：{probe["reads"]}'
	assert probe['sentinel_in_env'] is None, '导入期把 .env 写进了 os.environ'
	# `.env` 里的 NEWAPI_DATA_DIR 不得影响导入期常量（兼容名字只有明确默认语义）
	assert probe['data_dir'] == str(root), probe['data_dir']
	assert probe['files_before'] == probe['files_after'], '导入期创建/修改了文件'
	assert probe['dotenv_before'] == probe['dotenv_after'], '导入期修改了 .env'
	assert probe['pool_created'] is False, '导入期创建了上游线程池'
	assert probe['sessions_created'] is False, '导入期创建了上游 Session'


# ═══════════════════════════════════════════════════════════════════════════
# 2. 显式 AppDeps：不读源码根 `.env`，不触碰默认根
# ═══════════════════════════════════════════════════════════════════════════


def test_R11a_显式AppDeps不读env也不触碰默认根(tmp_path):
	"""源码根故意有冲突 `.env`；`create_app(AppDeps(...))` 只用显式根。"""
	root = _make_source_copy(tmp_path)
	_write_fictional_dotenv(
		root,
		f'{SENTINEL_KEY}={SENTINEL_VALUE}',
		'NEWAPI_DATA_DIR=default-root',
		'HTTPS_PROXY=http://dotenv.invalid:1',
	)
	explicit = tmp_path / 'explicit-data'

	probe = _run_probe(_EXPLICIT_DEPS, source_root=root, extra_env={'R11_EXPLICIT_ROOT': str(explicit)})

	assert probe['reads'] == [], f'显式 AppDeps 读取了源码根 .env：{probe["reads"]}'
	assert probe['sentinel_in_env'] is None, '显式 AppDeps 把 .env 写进了 os.environ'
	assert probe['runtime_data_dir'] == str(explicit)
	assert probe['state_data_dir'] == str(explicit)
	assert probe['explicit_files'] == [], 'create_app 本身不得读写显式数据根'
	assert probe['default_root_exists'] is False, '显式 AppDeps 触碰了 .env 指向的默认根'
	assert probe['files_before'] == probe['files_after'], '显式 AppDeps 在源码根创建/修改了文件'
	assert probe['dotenv_before'] == probe['dotenv_after'], '显式 AppDeps 修改了源码根 .env'
	for name in ('saved_config.json', 'newapi_sites.json', 'daily_usage.json', 'keys_cache.json', 'newapi_health.json'):
		assert not (root / name).exists(), f'显式 AppDeps 在默认根写出了 {name}'


# ═══════════════════════════════════════════════════════════════════════════
# 3/4. 默认入口：显式边界解析 `.env`；环境变量优先
# ═══════════════════════════════════════════════════════════════════════════


def test_R11a_默认入口经显式边界解析env并真实落盘(tmp_path):
	"""`.env` 的路径与代理对默认入口生效，数据文件真实写在 `.env` 指定的根下。"""
	root = _make_source_copy(tmp_path)
	dotenv_root = tmp_path / 'from-dotenv'
	dotenv_root.mkdir()
	_write_fictional_dotenv(
		root,
		f'{SENTINEL_KEY}={SENTINEL_VALUE}',
		f'NEWAPI_DATA_DIR={dotenv_root}',
		'HTTPS_PROXY=http://dotenv.invalid:1',
	)

	probe = _run_probe(
		_DEFAULT_ENTRY,
		source_root=root,
		extra_env={
			'R11_DOTENV_ROOT': str(dotenv_root),
			'AUTH_USERNAME': 'r11-entry-user',
			'AUTH_PASSWORD': 'r11-entry-pass',
		},
	)

	assert probe['sentinel_in_env'] == SENTINEL_VALUE, '默认入口必须读取 `.env`'
	# 读盘证据：默认入口确实在显式边界上读了副本根的 `.env`（不是靠环境变量侥幸通过）
	assert probe['reads'], '默认入口没有读取 `.env`，`.env` 值不可能生效'
	assert all(str(root) in read for read in probe['reads']), probe['reads']
	assert probe['cfg_data_dir'] == str(dotenv_root)
	assert probe['bs_data_dir'] == str(dotenv_root)
	assert probe['state_data_dir'] == str(dotenv_root)
	assert probe['runtime_root'] == str(dotenv_root)
	assert probe['proxy'] == 'http://dotenv.invalid:1'
	assert probe['cfg_proxy'] == 'http://dotenv.invalid:1'
	assert probe['local_proxy'] == 'http://127.0.0.1:7890'
	assert probe['boundary_again_data_dir'] == str(dotenv_root), '重复执行边界必须幂等'
	assert probe['boundary_again_proxy'] == 'http://dotenv.invalid:1'
	# 下层模块导入期快照必须同样看到 `.env` 的最终值（否则默认 app 会读写源码根）
	for name, value in probe['snapshots'].items():
		if name.endswith('PROXY'):
			assert value == 'http://dotenv.invalid:1', f'{name} 未看到 .env 的代理：{value}'
		elif name.endswith('_FILE') or name.endswith('path'):
			assert Path(value).parent == dotenv_root, f'{name} 未指向 .env 数据根：{value}'
	# 真实读盘（不是比较 Path 对象）：默认 app 的数据文件写在 `.env` 指定的根下
	assert probe['site_disk_ids'] == ['r11-site'], probe['site_disk_ids']
	assert probe['usage_days'], '默认入口的用量文件必须真实落盘'
	assert probe['usage_entry']['used'] == 1.5, probe['usage_entry']
	assert probe['tasks'] == 0 and probe['round_tasks'] == 0, '导入组装不得登记后台任务'
	assert probe['pool_created'] is False, '导入组装不得创建线程池'
	assert not (root / 'newapi_sites.json').exists(), '默认入口不得把数据写在源码根'
	assert not (root / 'daily_usage.json').exists(), '默认入口不得把数据写在源码根'


def test_R11a_环境变量优先于env(tmp_path):
	"""同一个 key 同时出现在环境与 `.env` 时，环境变量必须赢（.env 仍然被读取）。"""
	root = _make_source_copy(tmp_path)
	dotenv_root = tmp_path / 'from-dotenv'
	env_root = tmp_path / 'from-env'
	dotenv_root.mkdir()
	env_root.mkdir()
	_write_fictional_dotenv(
		root,
		f'{SENTINEL_KEY}={SENTINEL_VALUE}',
		f'NEWAPI_DATA_DIR={dotenv_root}',
		'HTTPS_PROXY=http://dotenv.invalid:1',
	)

	probe = _run_probe(
		_DEFAULT_ENTRY,
		source_root=root,
		extra_env={
			'R11_DOTENV_ROOT': str(env_root),
			'NEWAPI_DATA_DIR': str(env_root),
			'HTTPS_PROXY': 'http://env.invalid:2',
			'AUTH_USERNAME': 'r11-entry-user',
			'AUTH_PASSWORD': 'r11-entry-pass',
		},
	)

	assert probe['sentinel_in_env'] == SENTINEL_VALUE, '`.env` 的非冲突项仍应加载'
	assert probe['cfg_data_dir'] == str(env_root), '环境变量必须优先于 .env 的数据根'
	assert probe['bs_data_dir'] == str(env_root)
	assert probe['state_data_dir'] == str(env_root)
	assert probe['proxy'] == 'http://env.invalid:2', '环境变量必须优先于 .env 的代理'
	assert probe['cfg_proxy'] == 'http://env.invalid:2'
	assert probe['site_disk_ids'] == ['r11-site']


# ═══════════════════════════════════════════════════════════════════════════
# 5. 缺密码：只写虚构副本；显式 AppDeps 完全不碰默认根
# ═══════════════════════════════════════════════════════════════════════════


def test_R11a_缺密码时默认入口只写虚构副本的env(tmp_path):
	"""`AUTH_PASSWORD` 未设置：生成值只落进虚构副本根的 `.env`，不产生其它文件。"""
	root = _make_source_copy(tmp_path)
	assert not (root / '.env').exists()
	assert not (REPO_ROOT / '.env').exists(), '测试开始前工作树根不应存在真实 .env'

	probe = _run_probe(_MISSING_PASSWORD_ENTRY, source_root=root)

	password = probe['auth_password']
	assert password, '默认入口必须生成一个可用的密码'
	assert len(password) >= 32, '生成的密码强度不得退化'
	assert probe['auth_username'] == 'admin'
	assert probe['dotenv_after'] is not None, '生成的密码必须写进虚构副本的 .env'
	assert f'AUTH_PASSWORD={password}' in probe['dotenv_after']
	assert set(probe['files_after']) - set(probe['files_before']) == {'.env'}, (
		f'缺密码只允许新增副本根 .env：{set(probe["files_after"]) - set(probe["files_before"])}'
	)
	assert not (REPO_ROOT / '.env').exists(), '不得触碰工作树根的真实 .env'
	for name in ('saved_config.json', 'newapi_sites.json', 'daily_usage.json', 'keys_cache.json'):
		assert name not in probe['files_after'], f'导入不得写出数据文件 {name}'


def test_R11a_缺密码时显式AppDeps不碰默认根(tmp_path):
	"""`AUTH_PASSWORD` 未设置 + 显式 AppDeps：不生成密码、不建 `.env`、不写任何文件。"""
	root = _make_source_copy(tmp_path)
	assert not (root / '.env').exists()
	explicit = tmp_path / 'explicit-data'

	probe = _run_probe(
		_MISSING_PASSWORD_EXPLICIT,
		source_root=root,
		extra_env={'R11_EXPLICIT_ROOT': str(explicit)},
	)

	assert probe['reads'] == [], '显式 AppDeps 读取了源码根 .env'
	assert probe['dotenv_exists'] is False, '显式 AppDeps 凭空创建了 .env（默认根被触碰）'
	assert probe['files_before'] == probe['files_after'], '显式 AppDeps 在源码根创建/修改了文件'
	assert probe['state_username'] == 'r11-user'
	assert probe['state_password'] == 'r11-pass', '显式凭据不得被生成逻辑覆盖'
	assert probe['credential_source_is_none'] is True
	assert probe['explicit_files'] == []
	assert not (REPO_ROOT / '.env').exists()


# ═══════════════════════════════════════════════════════════════════════════
# 6. 相对数据根：按项目根解析，与 cwd 无关
# ═══════════════════════════════════════════════════════════════════════════


def test_R11a_相对数据根按项目根解析且与cwd无关(tmp_path):
	"""`NEWAPI_DATA_DIR=rel-data`（相对）必须解析到源码根下，换 cwd 结果一致。"""
	root = _make_source_copy(tmp_path)
	relative_root = root / 'r11-rel-data'
	relative_root.mkdir()
	_write_fictional_dotenv(
		root,
		'NEWAPI_DATA_DIR=r11-rel-data',
		'AUTH_USERNAME=r11-entry-user',
		'AUTH_PASSWORD=r11-entry-pass',
	)
	other_cwd = tmp_path / 'somewhere-else'
	other_cwd.mkdir()

	from_root = _run_probe(_DEFAULT_ENTRY, source_root=root, extra_env={'R11_DOTENV_ROOT': str(relative_root)})
	from_elsewhere = _run_probe(
		_DEFAULT_ENTRY,
		source_root=root,
		extra_env={'R11_DOTENV_ROOT': str(relative_root)},
		cwd=other_cwd,
	)

	for probe in (from_root, from_elsewhere):
		assert probe['cfg_data_dir'] == str(relative_root), probe['cfg_data_dir']
		assert probe['bs_data_dir'] == str(relative_root)
		assert probe['state_data_dir'] == str(relative_root)
		assert probe['site_disk_ids'] == ['r11-site']
		assert probe['usage_days']
		assert (relative_root / 'newapi_sites.json').exists(), '相对根必须真实落盘到源码根下'
	assert from_root['cfg_data_dir'] == from_elsewhere['cfg_data_dir']
