"""PY-02 路由集合对账（隔离 TestClient，不发真实网络）。

只核对 PY-02 归属的 11 条路由是否仍注册在同一 app 上，方法/路径与真实 handler 一致。
"""
import os, sys, tempfile, json
os.environ.setdefault('AUTH_USERNAME', 'py02-route-user')
os.environ.setdefault('AUTH_PASSWORD', 'py02-route-pass')
os.environ.setdefault('NEWAPI_DATA_DIR', tempfile.mkdtemp(prefix='py02-route-'))

# 脚本位于 docs/reports/... 下，仓库根不在 sys.path，显式补上。
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

import balance_server as bs

PY02_ROUTES = {
    ('GET', '/api/config'), ('POST', '/api/config'),
    ('GET', '/api/token/accounts'), ('POST', '/api/token/accounts'),
    ('GET', '/api/login-accounts/accounts'), ('POST', '/api/login-accounts/accounts'),
    ('GET', '/api/site/{site_id}/accounts'), ('POST', '/api/site/{site_id}/accounts'),
    ('GET', '/api/sites'), ('POST', '/api/sites'),
    ('POST', '/api/sites/probe'),
}

actual = {}
for r in bs.app.routes:
    methods = tuple(sorted(getattr(r, 'methods', None) or ()))
    path = getattr(r, 'path', None)
    if path is None:
        continue
    for m in methods:
        actual.setdefault((m, path), []).append(getattr(r, 'endpoint', None))

registered = {k for k in actual if k in PY02_ROUTES}
missing = sorted(PY02_ROUTES - registered)
dupes = sorted(k for k, v in actual.items() if k in PY02_ROUTES and len(v) > 1)

# handler 名称核对（外部契约：业务仍在入口实现，注册名不变）
expected_handlers = {
    ('GET', '/api/config'): 'get_config',
    ('POST', '/api/config'): 'save_config',
    ('GET', '/api/token/accounts'): 'get_token_accounts',
    ('POST', '/api/token/accounts'): 'save_token_accounts',
    ('GET', '/api/login-accounts/accounts'): 'get_login_accounts',
    ('POST', '/api/login-accounts/accounts'): 'save_login_accounts',
    ('GET', '/api/site/{site_id}/accounts'): 'get_site_accounts',
    ('POST', '/api/site/{site_id}/accounts'): 'post_site_accounts',
    ('GET', '/api/sites'): 'get_sites',
    ('POST', '/api/sites'): 'save_sites',
    ('POST', '/api/sites/probe'): 'probe_site',
}
mismatch = []
for k, names in expected_handlers.items():
    fns = actual.get(k) or []
    if len(fns) != 1 or getattr(fns[0], '__name__', None) != names:
        mismatch.append((k, names, [getattr(f, '__name__', None) for f in fns]))

explicit_total = len({k for k in actual})
print(json.dumps({
    'py02_route_count': len(PY02_ROUTES),
    'registered': len(registered),
    'missing': missing,
    'duplicates': dupes,
    'handler_mismatch': mismatch,
    'all_explicit_routes': explicit_total,
}, ensure_ascii=False, indent=2))
sys.exit(0 if not (missing or dupes or mismatch) else 1)
