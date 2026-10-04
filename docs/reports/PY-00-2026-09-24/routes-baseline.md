# PY-00 路由基线（静态枚举 + 隔离 TestClient 对账）

- 源码：`balance_server.py`（基线提交 `29226ab6d5c825f36fcccb580891850797a4fb3a`）
- 显式路由合计：**52** 条（API 50 + 页面 2）
- 隔离 TestClient 实际注册：**52** 条；框架自动路由：**4** 条（单列，不计入 52）

## 对账结论

- 静态 / 实际集合差异：缺失 0，多余 0
- 重复路由：静态 0，注册 0
- handler 名不一致：0
- 未归入任一 PY 批次：0
- 批次计数不符：0

## 框架自动路由（不混进 52 条基线）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET、HEAD | `/docs` | FastAPI 内置文档/OpenAPI，非业务路由 |
| GET、HEAD | `/docs/oauth2-redirect` | FastAPI 内置文档/OpenAPI，非业务路由 |
| GET、HEAD | `/openapi.json` | FastAPI 内置文档/OpenAPI，非业务路由 |
| GET、HEAD | `/redoc` | FastAPI 内置文档/OpenAPI，非业务路由 |

## PY-01（3 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| POST | `/api/login` | `login` | 108 | ✓ |
| POST | `/api/logout` | `logout` | 116 | ✓ |
| GET | `/api/check-auth` | `check_auth` | 122 | ✓ |

## PY-02（11 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| GET | `/api/config` | `get_config` | 1606 | ✓ |
| POST | `/api/config` | `save_config` | 1618 | ✓ |
| GET | `/api/token/accounts` | `get_token_accounts` | 1692 | ✓ |
| POST | `/api/token/accounts` | `save_token_accounts` | 1702 | ✓ |
| GET | `/api/login-accounts/accounts` | `get_login_accounts` | 1796 | ✓ |
| POST | `/api/login-accounts/accounts` | `save_login_accounts` | 1803 | ✓ |
| GET | `/api/site/{site_id}/accounts` | `get_site_accounts` | 2687 | ✓ |
| POST | `/api/site/{site_id}/accounts` | `post_site_accounts` | 2696 | ✓ |
| GET | `/api/sites` | `get_sites` | 2623 | ✓ |
| POST | `/api/sites` | `save_sites` | 2629 | ✓ |
| POST | `/api/sites/probe` | `probe_site` | 2651 | ✓ |

## PY-03（1 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| GET | `/api/waf/warmup` | `waf_warmup` | 370 | ✓ |

## PY-04（3 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| POST | `/api/keys/list` | `keys_list` | 3631 | ✓ |
| POST | `/api/keys/create` | `keys_create` | 3659 | ✓ |
| POST | `/api/keys/delete` | `keys_delete` | 3702 | ✓ |

## PY-05（19 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| POST | `/api/checkin` | `checkin` | 1659 | ✓ |
| POST | `/api/token/checkin` | `checkin_with_token` | 1754 | ✓ |
| POST | `/api/login-accounts/checkin/fast` | `login_checkin_fast` | 1842 | ✓ |
| POST | `/api/login-accounts/checkin/start` | `login_checkin_start` | 1951 | ✓ |
| POST | `/api/login-accounts/checkin/stop` | `login_checkin_stop` | 1965 | ✓ |
| GET | `/api/login-accounts/checkin/status` | `login_checkin_status` | 2013 | ✓ |
| GET | `/api/checkin/settings` | `get_checkin_settings` | 2031 | ✓ |
| POST | `/api/checkin/settings` | `update_checkin_settings` | 2037 | ✓ |
| POST | `/api/anyrouter/checkin/start` | `anyrouter_checkin_start` | 2505 | ✓ |
| GET | `/api/anyrouter/checkin/status` | `anyrouter_checkin_status` | 2522 | ✓ |
| GET | `/api/anyrouter/cookie-status` | `anyrouter_cookie_status` | 2528 | ✓ |
| POST | `/api/anyrouter/renew` | `anyrouter_renew` | 2544 | ✓ |
| POST | `/api/site/{site_id}/checkin/start` | `site_checkin_start` | 2758 | ✓ |
| GET | `/api/site/{site_id}/turnstile` | `site_turnstile` | 2785 | ✓ |
| GET | `/api/site/{site_id}/checkin/status` | `site_checkin_status` | 2808 | ✓ |
| POST | `/api/site/{site_id}/checkin/confirm` | `site_checkin_confirm` | 2881 | ✓ |
| POST | `/api/site/{site_id}/checkin/cookie` | `site_cookie_checkin` | 2900 | ✓ |
| POST | `/api/site/{site_id}/checkin/sync` | `site_checkin_sync` | 2934 | ✓ |
| GET | `/api/site/{site_id}/checkin/info` | `site_checkin_info_all` | 3069 | ✓ |

## PY-06（12 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| POST | `/api/query` | `query` | 1628 | ✓ |
| POST | `/api/token/query` | `query_with_token` | 1714 | ✓ |
| POST | `/api/login-accounts/query` | `query_login_accounts` | 1815 | ✓ |
| GET | `/api/login-accounts/balances` | `login_accounts_balances` | 2456 | ✓ |
| POST | `/api/site/{site_id}/query` | `query_site` | 2710 | ✓ |
| GET | `/api/sites/health` | `sites_health` | 2798 | ✓ |
| POST | `/api/monitor/start` | `monitor_start` | 3729 | ✓ |
| POST | `/api/monitor/stop` | `monitor_stop` | 3749 | ✓ |
| GET | `/api/monitor/status` | `monitor_status` | 3764 | ✓ |
| GET | `/api/usage/today` | `get_today_usage` | 4094 | ✓ |
| GET | `/api/usage/history` | `get_usage_history` | 4126 | ✓ |
| POST | `/api/usage/snapshot` | `manual_snapshot` | 4142 | ✓ |

## PY-07（3 条）

| 方法 | 路径 | handler | 源行 | 注册 |
| --- | --- | --- | --- | --- |
| GET | `/api/system/proxy-info` | `get_proxy_info` | 4183 | ✓ |
| GET | `/` | `index` | 1593 | ✓ |
| GET | `/{full_path:path}` | `frontend_catch_all` | 4227 | ✓ |

