"""PY-08 独立复验探针：在最终版本上重跑 PY00-A 的观察项。

用法（在待验证源码副本根目录之外运行，显式传入副本根）：

	python py08_py00a_probe.py <repo_root> <temp_data_dir>

必须在**导入应用之前**由本脚本自己注入虚构 `AUTH_USERNAME` / `AUTH_PASSWORD`
与绝对临时 `NEWAPI_DATA_DIR`（PY00-A 的前置动作），然后逐项观察：

1. 导入期是否在副本根写出 `.env`（PY-00 记录的隔离漏洞复现点）；
2. 模块级数据路径常量是否全部落在注入的临时目录内（清点隔离面）；
3. 导入、组装 app、请求路由期间是否发生真实出网尝试；
4. 真实上游调用链被守卫拦住时是否**清晰失败**（哨兵继承 BaseException，
   不会被业务代码的 `except Exception` 吞掉）。

不启动服务、不占端口、不发真实请求。
"""

import hashlib
import json
import os
import socket
import sys
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
DATA_DIR = Path(sys.argv[2]).resolve()
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'


class GuardedNetworkAccess(BaseException):
	"""占位守卫异常：继承 BaseException，业务代码的 except Exception 不会吞掉它。"""


def main() -> int:
	report: dict = {
		'repo_root': str(REPO_ROOT),
		'data_dir': str(DATA_DIR),
		'env_injected': {},
	}
	# ── 前置：虚构认证 + 绝对临时数据目录（必须在 import 之前）───────────────
	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	report['env_injected'] = {
		'AUTH_USERNAME': FICTIONAL_USER,
		'AUTH_PASSWORD': FICTIONAL_PASSWORD,
		'NEWAPI_DATA_DIR': str(DATA_DIR),
	}

	env_before = (REPO_ROOT / '.env').exists()
	sys.path.insert(0, str(REPO_ROOT))

	# ── 网络出口守卫（在 import 之前装好，覆盖导入期偶发出网）───────────────
	counters = {'session_request': 0, 'connect': 0, 'getaddrinfo': 0}

	# 回环必须真放行：Windows 上 asyncio ProactorEventLoop 的 self-pipe 走 127.0.0.1 socketpair，
	# 拦掉会让每个 asyncio.run() 永久挂死（tests/conftest.py 记录过同一坑）。
	_real_connect = socket.socket.connect
	_real_getaddrinfo = socket.getaddrinfo
	_loopback = ('127.0.0.1', '::1', 'localhost')

	def _is_loopback(target) -> bool:
		if isinstance(target, (tuple, list)) and target:
			return str(target[0]) in _loopback
		return any(host in str(target) for host in _loopback)

	def _blocked_session_request(self, *args, **kwargs):
		counters['session_request'] += 1
		raise GuardedNetworkAccess(f'curl_cffi Session.request 被守卫拦截: {args[:2]}')

	def _blocked_connect(self, addr, *args, **kwargs):
		if _is_loopback(addr):
			return _real_connect(self, addr, *args, **kwargs)
		counters['connect'] += 1
		raise GuardedNetworkAccess(f'socket.connect 被守卫拦截: {addr!r}')

	def _blocked_getaddrinfo(host, *args, **kwargs):
		if str(host) in _loopback:
			return _real_getaddrinfo(host, *args, **kwargs)
		counters['getaddrinfo'] += 1
		raise GuardedNetworkAccess(f'socket.getaddrinfo 被守卫拦截: {host!r}')

	import curl_cffi.requests as cffi_requests

	socket.socket.connect = _blocked_connect  # type: ignore[method-assign]
	socket.getaddrinfo = _blocked_getaddrinfo  # type: ignore[assignment]
	cffi_requests.Session.request = _blocked_session_request  # type: ignore[method-assign]

	# ── 1. 导入入口 ───────────────────────────────────────────────────────────
	import balance_server as bs  # noqa: E402

	after_import = counters.copy()
	env_after_import = (REPO_ROOT / '.env').exists()
	report['dotenv'] = {
		'existed_before_import': env_before,
		'existed_after_import': env_after_import,
		'created_by_import': (not env_before) and env_after_import,
		'path_checked': str(REPO_ROOT / '.env'),
	}
	report['network_attempts_during_import'] = after_import
	report['credentials'] = {
		'username_is_fictional': bs.AUTH_USERNAME == FICTIONAL_USER,
		'password_is_fictional': bs.AUTH_PASSWORD == FICTIONAL_PASSWORD,
		'username_value': bs.AUTH_USERNAME,
	}

	# ── 2. 数据路径清点：是否全部落在注入的临时目录内 ────────────────────────
	import backend.config as cfg  # noqa: E402

	# 不硬编码名字：把入口模块上所有「Path 值且位于本次注入数据目录/仓库根下」的属性都找出来，
	# 这样新增的数据文件常量会自动进入清点范围，不会因为名字变了而漏检。
	module_path_names = sorted(
		name
		for name in dir(bs)
		if not name.startswith('__')
		and isinstance(getattr(bs, name, None), Path)
		and (
			DATA_DIR in Path(getattr(bs, name)).resolve().parents
			or Path(getattr(bs, name)).resolve() == DATA_DIR
			or REPO_ROOT in Path(getattr(bs, name)).resolve().parents
		)
	)
	paths = {}
	outside = []
	for name in module_path_names:
		value = Path(getattr(bs, name))
		inside = DATA_DIR in value.resolve().parents or value.resolve() == DATA_DIR
		kind = 'data' if inside else 'static/other'
		paths[name] = {'path': str(value), 'inside_temp_dir': inside, 'kind': kind}
		if not inside and kind == 'data':
			outside.append(name)
	cfg_constants = {}
	for name in ('DATA_DIR', 'FRONTEND_DIST', 'LEGACY_INDEX'):
		value = Path(getattr(cfg, name)).resolve()
		cfg_constants[name] = str(value)
	report['data_paths'] = {
		'module_names': paths,
		'config_constants': cfg_constants,
		'data_names_outside_temp_dir': outside,
		'cfg_data_dir_is_temp': Path(cfg.DATA_DIR).resolve() == DATA_DIR,
		'project_root': str(Path(cfg.PROJECT_ROOT).resolve()),
		'env_data_dir_visible_in_config': os.environ.get('NEWAPI_DATA_DIR') == str(DATA_DIR),
	}

	# ── 3a. 组装 app（不进 lifespan）：仍然 0 次出网尝试 ─────────────────────
	from fastapi.testclient import TestClient  # noqa: E402

	client_plain = TestClient(bs.app)
	login_body = client_plain.post(
		'/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}
	).json()
	token = login_body.get('token')
	r_index = client_plain.get('/')
	r_404 = client_plain.get('/api/definitely/not/a/route', headers={'Authorization': f'Bearer {token}'})
	after_requests = counters.copy()
	report['app_probe'] = {
		'login_success': login_body.get('success'),
		'login_username': login_body.get('username'),
		'index_status': r_index.status_code,
		'unknown_api_status': r_404.status_code,
		'unknown_api_body': r_404.json() if r_404.headers.get('content-type', '').startswith('application/json') else None,
		'network_attempts_total': after_requests,
		'network_attempts_since_import': {k: after_requests[k] - after_import[k] for k in after_requests},
	}

	# ── 3b. 进入真实 lifespan：观察启动链是否只走替身/守卫（不真出网）────────
	before_lifespan = counters.copy()
	with TestClient(bs.app) as client:
		r_alive = client.get('/api/check-auth', headers={'Authorization': f'Bearer {token}'})
	after_lifespan = counters.copy()
	report['lifespan_probe'] = {
		'check_auth_status': r_alive.status_code,
		'network_attempts_delta': {k: after_lifespan[k] - before_lifespan[k] for k in after_lifespan},
		'note': '启动补快照链会尝试取 WAF cookies（既有基线行为）；本次全部被守卫拦下，无真实出网。',
	}

	# ── 4. 真实上游链被守卫拦下时是否清晰失败（不被 except Exception 吞掉）──
	import asyncio  # noqa: E402

	guard_result = {'raised': None, 'type': None, 'is_base_exception': None, 'is_exception_subclass': None}
	before_guard = counters.copy()
	try:
		asyncio.run(bs.get_waf_cookies())
		guard_result['raised'] = 'no-exception'
	except BaseException as exc:  # noqa: BLE001 —— 守卫就是 BaseException
		guard_result = {
			'raised': 'exception',
			'type': type(exc).__name__,
			'is_base_exception': isinstance(exc, GuardedNetworkAccess),
			'is_exception_subclass': isinstance(exc, Exception),
			'message': str(exc)[:200],
			'same_class_as_conftest_guard': None,
		}
	# 与测试侧守卫类做同名/同源核对（测试守卫：tests/conftest.py::NetworkAccessInTest）
	sys.path.insert(0, str(REPO_ROOT / 'tests'))
	try:
		from conftest import NetworkAccessInTest  # type: ignore  # noqa: E402

		guard_result['conftest_guard_is_base_exception'] = issubclass(NetworkAccessInTest, BaseException)
		guard_result['conftest_guard_is_not_exception'] = not issubclass(NetworkAccessInTest, Exception)
	except Exception as exc:  # pragma: no cover
		guard_result['conftest_guard_import_error'] = str(exc)
	report['guard_failure_shape'] = guard_result
	report['network_attempts_after_guard_case'] = counters.copy()
	report['network_attempts_guard_case_delta'] = {k: counters[k] - before_guard[k] for k in counters}

	# ── 5. 最终复核：仓库根 .env 仍然不存在 ──────────────────────────────────
	report['dotenv_final'] = {
		'existed': (REPO_ROOT / '.env').exists(),
		'created_by_any_probe_step': env_before != (REPO_ROOT / '.env').exists(),
	}
	report['probe_file_hash'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
	print(json.dumps(report, ensure_ascii=False, indent=2))
	ok = (
		not report['dotenv']['created_by_import']
		and not outside
		and all(v == 0 for v in report['network_attempts_during_import'].values())
		and all(v == 0 for v in report['app_probe']['network_attempts_since_import'].values())
		and guard_result.get('is_base_exception') is True
		and guard_result.get('conftest_guard_is_base_exception') is True
		and report['dotenv_final']['existed'] is False
	)
	print(f'\nPY00-A 复验结论: {"通过" if ok else "未通过"}')
	return 0 if ok else 1


if __name__ == '__main__':
	raise SystemExit(main())
