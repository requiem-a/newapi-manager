# R11：配置边界与显式 app 密钥接线（F07/F02）

- 日期：2026-10-01；前置：R10
- 依据：修复执行方案 §5（R11-a / R11-b）、独立复验 §2 F02、后续方案 §1.1 F07

## R11-a 配置时序（F07）

**变更**：`backend/config.py` 不再在导入期调用 `load_dotenv()`；新增显式边界 `load_default_config_boundary()`（`load_dotenv()` → `load_default_config()` → `bind_default_config()`），把兼容名字绑定到冻结配置。`backend/services/auth.py::load_credentials(project_root=None)` 支持显式写回目标。默认入口 `balance_server.py` 在导入任何 provider/服务模块**之前**调用该边界，并在其后解析凭据；显式 `AppDeps` 完全不经过这条路径。

**验证**：`tests/test_r11_config_boundary.py`（8 条，独立子进程、虚构副本、覆盖只 import / 显式 AppDeps 与冲突 `.env` / 默认入口真实落盘 / 环境优先 / 缺密码只写虚构副本 / 相对数据根与 cwd）。原 `test_PY01C_dotenv在config常量求值之前加载` 的结构断言迁移为环境/.env 优先级与实际路径断言（原行为目标保留）。独立复验：原 `import_config_probe.py` 现在 `read_during_import=[]`、`dotenv_value_loaded_before_create_app=false`（修复前分别为 `['.../.env']` 与 `true`）。

## R11-b 每 app 密钥依赖（F02）

**变更**（`balance_server.py`，未改 `backend/services/keys.py`）：

- 新增 `_build_app_key_deps(runtime)`：`keys_cache_path` 用该 app 的 `PathBinder`；四类账号桶与站点查找用该 app 的仓储（`load_site_accounts` 显式传该 app 根）；传输/轮换仍按模块级兼容名现读（既有 monkeypatch 替换点继续生效）；`lease` 不传，`run`/`submit` 绑 `svc.current_lease()` 取**当前轮**租约。
- 新增 `_AppAgentrouterSessionIO` / `_save_app_agentrouter_sessions`：`session_scope` 每次现读当前轮租约（不在构造期快照），会话落盘写该 app 自己的 `agentrouter_sessions.json`。
- `_wire_runtime_services` 的显式 app 分支调用 `keys_service.configure(_build_app_key_deps(runtime), service=runtime.keys)`。
- 启动加载会话的路径改走当前 app 绑定；6 处配置保存后的 revision/invalidate 调用改走 `_keys_service()` 实例方法。

**验证**：`tests/test_r11b_app_key_wiring.py`（6 条，真实 `create_app` + lifespan + 真实登录 + 真实 HTTP + 假上游）：F02 反例转正、`token:` 桶 list/create/delete 全链路、站点路径解析、两 app 同 id 不同凭据互不越界、连续两轮 lifespan 租约轮换、AgentRouter 会话归属。独立复验：原 `keys_app_probe.py` 现在返回本 app 的 `EXPLICIT-ROOT-ACCOUNT`、`deps is not None`、无 `TypeError`，两 ref 均解析。

## 未验证

`cookie:`/`login:`/`site:` 三桶未逐一走完 create/delete 全链路；真实上游未访问。
