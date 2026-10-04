"""PY-04 三条密钥路由的对账脚本（隔离环境，不发真实网络）。

核对内容：
1. `POST /api/keys/list`、`POST /api/keys/create`、`POST /api/keys/delete` 三条路由
   **只注册一次**，方法/路径与基线一致，handler 就是入口的三个兼容包装；
2. 三条路由的 endpoint 调用的**是服务实现**：入口包装持有 `_SERVICE_KEYS_*`，
   服务模块里同名函数是 import 时的同一对象；
3. 全量显式路由数量仍为 52（API 50 + 页面 2），与规格 §2 的静态起点一致 —— 本批只搬实现、
   不改路由集合（框架自动路由单列）。
"""

import json
import os
import sys
import tempfile

os.environ.setdefault('AUTH_USERNAME', 'py04-route-user')
os.environ.setdefault('AUTH_PASSWORD', 'py04-route-pass')
os.environ.setdefault('NEWAPI_DATA_DIR', tempfile.mkdtemp(prefix='py04-route-'))

# 脚本位于 docs/reports/... 下，仓库根不在 sys.path，显式补上。
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

import balance_server as bs  # noqa: E402
from backend.services import keys as keys_service  # noqa: E402

KEYS_ROUTES = {
    ('POST', '/api/keys/list'): ('keys_list', bs._SERVICE_KEYS_LIST),
    ('POST', '/api/keys/create'): ('keys_create', bs._SERVICE_KEYS_CREATE),
    ('POST', '/api/keys/delete'): ('keys_delete', bs._SERVICE_KEYS_DELETE),
}
SERVICE_IMPLS = {
    'keys_list': keys_service.keys_list,
    'keys_create': keys_service.keys_create,
    'keys_delete': keys_service.keys_delete,
}

# 框架自动路由（OpenAPI / 文档 / swagger 静态资源）单独列出，不混进 52 条基线。
FRAMEWORK_PREFIXES = ('/openapi.json', '/docs', '/redoc')

actual = {}
for r in bs.app.routes:
    path = getattr(r, 'path', None)
    if path is None:
        continue
    for m in tuple(sorted(getattr(r, 'methods', None) or ())):
        actual.setdefault((m, path), []).append(getattr(r, 'endpoint', None))

explicit = sorted((m, p) for (m, p) in actual if not p.startswith(FRAMEWORK_PREFIXES))
framework = sorted((m, p) for (m, p) in actual if p.startswith(FRAMEWORK_PREFIXES))

report = {
    'newapi_data_dir_env': os.environ['NEWAPI_DATA_DIR'],
    'entry_KEYS_CACHE_FILE': str(bs.KEYS_CACHE_FILE),
    'data_dir_isolated': str(tempfile.gettempdir()) in os.environ['NEWAPI_DATA_DIR'],
    'explicit_count': len(explicit),
    'api_count': len([1 for m, p in explicit if p.startswith('/api/')]),
    'page_count': len([1 for m, p in explicit if not p.startswith('/api/')]),
    'framework_routes': [{'method': m, 'path': p} for m, p in framework],
    'explicit': [{'method': m, 'path': p} for m, p in explicit],
}

problems = []
for key, (handler_name, service_impl) in KEYS_ROUTES.items():
    fns = actual.get(key) or []
    entry = {
        'method': key[0],
        'path': key[1],
        'registrations': len(fns),
        'handler': [getattr(f, '__name__', None) for f in fns],
        'endpoint_is_entry_wrapper': len(fns) == 1 and fns[0] is getattr(bs, handler_name, None),
        'entry_holds_service_impl': getattr(bs, '_SERVICE_' + handler_name.upper()) is service_impl,
        'service_impl_is_module_attr': getattr(keys_service, handler_name, None) is service_impl,
    }
    report.setdefault('keys_routes', []).append(entry)
    if entry['registrations'] != 1 or not entry['endpoint_is_entry_wrapper'] or not entry['entry_holds_service_impl']:
        problems.append(entry)

if len(explicit) != 52:
    problems.append({'reason': 'explicit route count != 52', 'count': len(explicit)})

report['keys_route_problems'] = problems
print(json.dumps(report, ensure_ascii=False, indent=2))
sys.exit(0 if not problems else 1)
