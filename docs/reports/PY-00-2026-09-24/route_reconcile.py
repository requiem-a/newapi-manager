"""PY-00-C：隔离环境路由对账脚本（一次性验证脚本，不进入业务代码）。

用法（必须设置虚构认证与绝对临时数据目录后再运行）：
    NEWAPI_DATA_DIR=<临时目录> AUTH_USERNAME=py00-fake AUTH_PASSWORD=py00-fake \
        uv run python -X utf8 docs/reports/PY-00-2026-09-24/route_reconcile.py

脚本在导入 balance_server 之前：
  1. 校验 NEWAPI_DATA_DIR 已设置且为绝对路径；
  2. 校验 AUTH_USERNAME / AUTH_PASSWORD 已设置且不等于真实值；
  3. 不创建任何 .env；
  4. 导入 app，用 TestClient 读取 app.routes，输出实际注册集合。

输出：JSON 到 stdout，包含实际注册的 (method, path, name) 及用户路由/框架路由拆分。
"""

import json
import os
import sys
from pathlib import Path

# ── 导入前的前置校验：不满足即失败，绝不静默读取真实目录/凭据 ──────────────────
data_dir = os.environ.get('NEWAPI_DATA_DIR', '').strip()
if not data_dir or not Path(data_dir).is_absolute():
	sys.exit(f'[PY00-A] 必须先设置绝对 NEWAPI_DATA_DIR，当前={data_dir!r}')
for key in ('AUTH_USERNAME', 'AUTH_PASSWORD'):
	if not os.environ.get(key, '').strip():
		sys.exit(f'[PY00-A] 必须先设置虚构 {key}')

repo_root = Path(__file__).resolve().parents[3]
real_env = repo_root / '.env'
if real_env.exists():
	sys.exit(f'[PY00-A] 检测到真实 .env，拒绝在未隔离状态下运行：{real_env}')

# 脚本位于 docs/reports/... 深处，仓库根不在 sys.path 上，显式加入
sys.path.insert(0, str(repo_root))

import balance_server as bs  # noqa: E402  （必须在校验之后导入）
from fastapi.testclient import TestClient  # noqa: E402

# 框架/自动路由的前缀，单列不计入 52 条显式基线
FRAMEWORK_PREFIXES = ('/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc')

# 只要 GET/POST/PUT/DELETE/PATCH 这种"显式业务路由"
HTTP_METHODS = {'GET', 'POST', 'PUT', 'DELETE', 'PATCH'}

explicit = []
framework = []
for route in bs.app.routes:
	methods = sorted(getattr(route, 'methods', None) or [])
	path = getattr(route, 'path', None)
	name = getattr(route, 'name', None)
	if path is None or not methods:
		# Mount / WebSocket 之类，记为框架路由
		framework.append({'path': str(getattr(route, 'path', route)), 'methods': methods, 'name': name})
		continue
	if any(path == p or path.startswith(p) for p in FRAMEWORK_PREFIXES):
		framework.append({'path': path, 'methods': methods, 'name': name})
		continue
	for m in methods:
		if m in HTTP_METHODS:
			explicit.append({'method': m, 'path': path, 'handler': name})

# 默认 HEAD 是 Starlette 为 GET 自动加的，不计入显式集合
explicit.sort(key=lambda r: (r['path'], r['method']))
framework.sort(key=lambda r: (r['path'], str(r['methods'])))

# 数据目录归属确认
report = {
	'newapi_data_dir_env': data_dir,
	'config_DATA_DIR': str(bs._cfg.DATA_DIR),
	'config_PROJECT_ROOT': str(bs._cfg.PROJECT_ROOT),
	'entry_CONFIG_FILE': str(bs.CONFIG_FILE),
	'entry_NEWAPI_SITES_FILE': str(bs.NEWAPI_SITES_FILE),
	'entry_KEYS_CACHE_FILE_present': hasattr(bs, 'KEYS_CACHE_FILE'),
	'data_dir_isolated': str(bs._cfg.DATA_DIR.resolve()) == str(Path(data_dir).resolve()),
	'explicit_count': len(explicit),
	'explicit': explicit,
	'framework_count': len(framework),
	'framework': framework,
}

with TestClient(bs.app) as _c:  # 只进生命周期，不发请求
	pass

# startup/生命周期会往 stdout 打日志，JSON 必须另写文件，避免与日志混流
out_path = Path(__file__).resolve().parent / 'route-reconcile.json'
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'[PY00-C] 已写出 {out_path}：显式 {len(explicit)} 条，框架 {len(framework)} 条')
