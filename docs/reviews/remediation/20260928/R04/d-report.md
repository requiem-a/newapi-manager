# R04-d 报告：keys HTTP 接实例；移除入口对 resolve_key_ctx/_KeysExitRotator 的覆盖

- 批次：R04-d（R04 的第四个子批次；与 R04-c 同一次实施、同一次验证，报告分开写）
- 日期：2026-09-28
- 工作树 / 分支 / HEAD / Python / 运行器：同 `c-report.md`（`codex/python-refactor-deepseek` @
  `29226ab6d5c825f36fcccb580891850797a4fb3a`，`.venv` 3.12.11）
- **运行器 quirk**：同 R04-c —— 显式 `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`
  覆盖运行器默认的带 `external-controller` 虚构配置；未改 R01 工具。

## 1. 范围（执行手册 §R04.3 的 R04-d 行 + §R04-a §5.3）

> 「keys HTTP 接实例；移除入口对 resolve_key_ctx/_KeysExitRotator 的覆盖」
> 门槛：「真实 HTTP 注入捕获，R02/R03 通过；**不得删除认证/缓存/额度/重试断言**」

## 2. 改动文件与旧符号 → 新所有者映射

| 旧符号（位置） | 新所有者（R04-d 后） | 迁移方式 |
| --- | --- | --- |
| `_install_entry_hooks()` 的两处**生产函数覆盖**：`keys_service.resolve_key_ctx = _resolve_proxy`、`keys_service._KeysExitRotator = _rotator_proxy` | **删除**（函数本身也删除） | §R04.2 禁止的形态；改为服务实例可注入字段（下两行） |
| 入口按名现读 `resolve_key_ctx`（`_SERVICE_RESOLVE_KEY_CTX` + 包装） | `KeysService.resolve_key_ctx_impl`（实例字段，可注入替身）+ `KeysService.resolve(ref)` 实例方法 | `resolve_key_ctx(ref, service=None)` 是模块级兼容入口，实例方法优先调注入实现 |
| 入口按名现读 `_KeysExitRotator`（`_SERVICE_ROTATOR` + `_rotator_proxy`） | `KeysService.exit_rotator_factory`（实例字段，可注入替身）+ `KeysService.make_exit_rotator()` | 默认构造真实 `_KeysExitRotator(get_deps(self))`（绑定本实例依赖） |
| `_SERVICE_KEYS_LIST` / `_SERVICE_KEYS_CREATE` / `_SERVICE_KEYS_DELETE` 槽位 | **删除**；`KeysService.keys_list/keys_create/keys_delete` 实例方法 | 路由直接调 `app.state.keys_service` 的实例方法 |
| `_sync_key_deps()`（每次密钥入口调用前重装全局 `_deps`，R04-a §5.6 item 3 点名） | **删除**；`_build_key_deps(service=None)` 只在组装期为**指定实例**构造一次 | 模块级 `configure(deps)` 不再被反复重写；两个 app 互不覆盖 |
| `keys._deps`（模块级单例依赖） | `KeysService.deps`（实例字段）；`configure(deps, *, service=)` / `get_deps(service=None)` | 模块级函数是默认实例的薄转发 |
| `keys._owner` / `_owner_attr` / `keys_list_cache_items`（U-1） | R04-b 已删除；本批**核对**：无残留、`configure` 签名干净（无 `owner` 参数） | — |
| 入口 `_key_session_io()`（捕获 `_upstream_pool()` 的 lambda） | `_key_session_io(service)`：`run_in_pool` 走 `svc.current_lease()` 的租约；新增 `session_scope` 防串号 | U-5 + §R06.3 |
| `keys.KeyDeps.pool_executor` | 删除（R04-c）；`KeyDeps.lease` / `.run` / `.submit` | keys 不持旧 executor |
| `balance_server._keys_service()` | 新增：取 `app.state.keys_service`，缺省退回模块默认实例 | 路由/启动加载/会话落盘统一从它取实例 |
| `AppDeps.keys_service` / `app.state.keys_service` | 新增字段（`backend/app.py`） | 组合层在组装时挂当前 app 的服务实例 |
| 入口 `keys_list` / `keys_create` / `keys_delete` | 改为 `_keys_service().keys_list(req)` 等实例方法薄转发 | 路由表注册的仍是这三个入口 handler（路径/方法/契约不变） |

`configure(deps)` 的签名核对（U-1）：`keys_service.configure(deps=None, *, service=None)`，
**没有** `owner` 参数；`grep -n "_owner_attr\|keys_list_cache_items" backend/` 只命中注释。

## 3. 门槛证据

### 3.1 真实 HTTP 注入捕获（新增 4 用例，`tests/test_py04_keys_service.py` 尾部）

| 用例 | 断言（实际文件位置与内容） |
| --- | --- |
| `test_R04D_真实HTTP命中服务实例的解析器注入` | `monkeypatch.setattr(service, 'resolve_key_ctx_impl', fake)`（`service is bs.app.state.keys_service`）后，`POST /api/keys/list` 的响应 `name == 'injected-account'`，且 fake 被以 `'site:demo:0'` 调用一次 |
| `test_R04D_真实HTTP命中服务实例的轮换器工厂注入` | 替换 `service.exit_rotator_factory` 后，真实 HTTP 撞 429 → 替身被构造 1 次、`prepare/next_exit/restore` 各 1 次，响应拿到全量 key |
| `test_R04D_入口不再有函数覆盖与槽位机制` | `_install_entry_hooks` / `_sync_key_deps` / `_SERVICE_KEYS_*` / `_SERVICE_RESOLVE_KEY_CTX` / `_SERVICE_ROTATOR` 全部 `hasattr` 为假；`keys.resolve_key_ctx.__module__ == 'backend.services.keys'`（不是代理） |
| `test_R04D_服务实例状态与默认实例隔离` | 真实 HTTP 列密钥后条目落在 `service.keys_cache.items`，且它就是 `keys.keys_cache`（组合层当前默认实例同一对象） |

`test_py07_routes_static.py::test_PY07A_五十二条路由的真实HTTP分发到已迁移实现` 的三条密钥
路由现在替换的是**服务实例方法**（`monkeypatch.setattr(bs._keys_service(), 'keys_list', probe)`），
52 条路由逐条断言全部保留。

### 3.2 R02 / R03 保持

| 测试文件 | 结果 | 保留的关键断言 |
| --- | --- | --- |
| `test_remediation_cache_identity.py` | 29 passed | owner digest、v2 envelope、login_binding、session_epoch、在途复核、跨站点不串 |
| `test_remediation_exit_contract.py` | 15 passed | `select_node` 只有 `True` 算成功、失败不计代理重试、从未成功不发恢复 PUT、成功恢复才 bump、事件序列与基线一致 |
| `test_keys.py` | 41 passed | 认证/额度换算/分页/截断/限流熔断/建删缓存精确失效 |
| `test_py04_keys_service.py` | 48 passed | 四类账号 HTTP、缓存身份、补取等待策略常量、撞限流换出口/熔断、互斥 |

### 3.3 业务断言未被删除的证据（迁移对照）

| 旧用例 | 处置 | 业务断言是否保留 |
| --- | --- | --- |
| `test_PY04_入口resolve_key_ctx仍按模块名字现读四类桶` | 替换为 `test_PY04_四类账号经真实HTTP解析且依赖按模块名字现读` | **是**：真实 HTTP 解析 `token:0` → `t9`；重绑 `bs.load_token_accounts` 后同一 ref 解析到 `t10`（反空转） |
| `test_PY04_三条路由的endpoint实际是入口包装且落到服务实现` | 改断言实例方法与 `app.state` 绑定 | **是**：路由 handler 同一性、服务实例方法同一性、provider 标签常量 |
| `test_PY04A_create与delete也实际调用服务实现` | 改断言 `service.keys_create.__func__ is KeysService.keys_create` | **是**：`list_account_keys` 被调用两次（refresh=True、reveal=True）的记录断言保留 |
| `test_py07_routes_static.py` 的 `_SERVICE_KEYS_*` 替换点 | 改为实例方法替换 | **是**：三条路由的真实 HTTP 响应体仍等于探针值 |
| `test_PY04A_agentrouter登录的连接池key带出口代数` | 断言 `endswith(':gN')` + 前缀含租约/账号上下文 | **是**：换出口必须换 key；顺带固定 R06.3 的 scope 语义 |

未删除任何认证、缓存、额度、重试、分页、排序、过滤断言。

## 4. 命令、退出码与结果

命令、环境、退出码、输出位置与守卫日志**与 `c-report.md` §5 完全同一批**（R04-c 与
R04-d 在同一次实施中完成，共享同一次验证）：

- 运行器门槛文件：`commands/r04cd-runner-gate.txt`（16 passed，exit 0，守卫 pass）
- 运行器必需集（11 文件）：`commands/r04cd-runner-required.txt`（218 passed，exit 0，守卫 pass）
- 运行器全量：`commands/r04cd-runner-full.txt`（**599 passed**，exit 0，守卫 pass）
- 守卫日志：`guard/r04cd-gate.jsonl`、`guard/r04cd-required.jsonl`、`guard/r04cd-full.jsonl`
- 逐文件：`commands/r04cd-perfile/*.txt`（11 个文件全部 exit 0）
- venv 全量：`commands/r04cd-post-full-pytest.txt`（599 passed）
- ruff：`commands/r04cd-ruff-product.txt`（exit 0）、`commands/r04cd-ruff-tests.txt`（exit 0）

## 5. 未执行 / 偏离说明

1. **未执行**：`tests/test_waf.py`（手工网络脚本，保持排除）。
2. **偏离（最小替代）**：`KeysService` 新增两个可注入字段
   （`resolve_key_ctx_impl` / `exit_rotator_factory`）承载原来两处「入口按名现读」的
   替换点。这不是「给服务加万能入口」：字段是**实例属性**、类型单一（一个解析器、一个
   工厂），且默认值分别是本模块的 `resolve_key_ctx` 与真实轮换器 —— 与 §R04.1
   「不得把 Runtime 包装成万能 get(name)」不冲突。
3. **模块级兼容函数仍在**：`resolve_key_ctx(ref, service=None)` / `keys_list(req, service=None)`
   等模块级名字保留（既有调用方、`test_py02_repositories.py`、`test_newapi_sites.py` 按名
   引用），但它们**不再被入口重装**，且实例方法优先。R04-f 收缩兼容转发时再评估。
4. **默认实例仍是模块级**：`keys_service._default` 与 `app.state.keys_service` 当前是同一个
   实例（组合层只有一个 app）。「每个 app 一套实例」的完整切换属 R05（`build_runtime`），
   本批已把状态/依赖/路由全部改为**可实例化**并在实例字段上运行。
5. **未做**：`checkin.py`/`monitor.py`/`usage_schedule.py` 的域迁移（R04-e）、入口状态字典
   与 owner 安装链的删除（R04-f）、R06 的异常收尾。

## 6. 回退包

同 `c-report.md` §7：`C:/Users/ytz/.codex/remediation/20260928/rollback/R04cd/`
（23 个批前文件 + `MANIFEST.json`，含 R04-d 改动的 `backend/services/keys.py`、
`balance_server.py`、`backend/app.py` 与 4 个测试文件）。

## 7. 结论

- R04-d 门槛**通过**：
  - **真实 HTTP 注入捕获**：`resolve_key_ctx_impl` 与 `exit_rotator_factory` 两处实例字段
    经真实 `POST /api/keys/list` 证明生效（§3.1）；
  - **R02/R03 通过**：29 + 15 + 41 + 48 全部通过，且业务断言按 §3.3 逐条保留；
  - 生产函数覆盖（`keys_service.resolve_key_ctx` / `_KeysExitRotator` 被入口替换）、
    `_SERVICE_*` 槽位、`_sync_key_deps()` 每次重装**整体删除**（不是改名）。
- 全量：**599 passed**（批前 579）；ruff 两命令 `--no-fix` 退出码 0。
- 未完成项已在 §5 逐条标明并指向 R04-e/R04-f/R05/R06，未声称已通过。
