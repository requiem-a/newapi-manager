# R16 总报告：按原阶段与 PY08-A—F 重新裁定（本轮最终批次）

- 批次：R16（最终验证；前置 R09—R15 已完成）
- 日期：2026-10-01
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（含全部未提交/未跟踪改动）
- 证据根：`C:/Users/ytz/.codex/remediation/20260930-r09-r16`
- 冻结源码：`source-final/`。**被裁定的源码/测试/文档 = 616 文件 / 7,621,269 字节**（不含本轮 `docs/reviews/remediation/20261001-r09-r16/**` 的 7 份报告）；副本内另有这 7 份报告，合计 623 文件 / 7,662,111 字节。报告自身不参与裁定，也不在清单哈希里自证。清单 `source-final-manifest.json`（来源版本 `29226ab…+dirty`）。
- Python：工作树 `.venv/Scripts/python.exe` = **3.12.11**；Node v22.22.3
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 工具，本轮未修改）

## 0. 结论

**PY08-A—F 六项门槛通过；PY-08 通过；Go/SQLite 的 Python 硬前置（Python 拆分）满足。**

- 后端全量 **752 passed / 0 failed**（R01 运行器 + `-ra`），`--hostile` 变体 **752 passed**，收集 **752 tests collected**；两次运行的守卫判定均为 `pass`（`guard_checks_pass` / `child_exit_ok` / `overall_pass` 全 true）。
- Ruff `check --no-fix backend/ balance_server.py` 与 `check --no-fix tests/` 均 **退出 0**（`All checks passed!`）。
- Node 测试 **8/8**，退出 0（显式展开 `tests/*.mjs` 后 `node --test`）。
- `tsc -b` **0**；`vite build` **0**；`git diff --check` **0**（仅既有 LF/CRLF 提示）。
- ESLint 退出 **1**，诊断与归档已知基线**逐项完全一致**（2 error + 3 warning，文件/行/列/规则/级别全同：`badge.tsx:36`、`button.tsx:57`、`accounts-page.tsx:151`、`sites-page.tsx:29`、`sites-page.tsx:71`），**不是新引入**，按原规格登记为已知基线例外；本批**未写「所有检查全绿」**，也**未顺手修前端**。
- 路由：**52 条显式路由（API 50 + 页面 2）+ 4 条框架路径**，0 重复 method/path，经运行器探针实测。
- 数据兼容：同一虚构 golden 数据的真实 lifespan/HTTP 往返（fixed→fixed、fixed→baseline）业务字段 **0 差异**、磁盘业务文件与内部缓存分开对账 **0 差异**；比较器 9 个负例全部确实失败。
- 回退：R10—R14b 六个批次逐批演练全部通过（只撤该批、保留前置批次、smoke 经 R01 受控入口）；回退工具的总判定修正后，坏哈希/缺文件/smoke 失败/缺结果/包外改动/空包六类负例全部非零。
- 独立反例：F01—F09 全部转为**正确行为**断言并通过；原探针的「缺陷成立」断言在修复后源码上全部失败。
- **诚实边界**：真实站点、真实代理、真实邮件投递、真实 8003 服务与真实上游限流**仍未验证**，本批**未访问**它们（§6）。

## 1. 冻结与复跑顺序

先冻结 `source-final`，再执行 §2 全部命令；报告与状态文档写完后如源码再变，须重跑受影响项。本批唯一一次「冻结后源码变化」发生在 R11-a 的测试迁移（`tests/test_r11_config_boundary.py` 两处：改用逐文件读写替代 `shutil.copytree`、子进程保留守卫注入），**已重新冻结并重跑 §2 全部命令**，两次冻结之间产品代码未变（仅该测试文件变化），最终数字取自第二次冻结。

## 2. 验证矩阵（全部经 R01 隔离运行器；每例独立 data/guard/output）

| 验证 | 命令（`commands/r16/<name>.cmd.txt` 存完整 argv） | 退出码 | 关键结果 |
| --- | --- | --- | --- |
| 收集 | `pytest tests/ -q --collect-only` | 0 | **752 tests collected**，守卫 pass |
| 全量 | `pytest tests/ -q -ra` | 0 | **752 passed**，守卫 pass |
| hostile 全量 | `--hostile pytest tests/ -q -ra` | 0 | **752 passed**，守卫 pass |
| 批次回归（密钥） | `test_r10_epoch_threading test_r13b_restore_handoff test_keys test_py04_keys_service test_remediation_cache_identity` | 0 | 全通过 |
| 批次回归（配置/工厂） | `test_r11_config_boundary test_r11b_app_key_wiring test_py01_app_factory test_backend_config test_py00_isolation` | 0 | 全通过（含 F07/F02 的正式回归） |
| 批次回归（生命周期） | `test_r14_query_flush test_r14b_identity_date test_r14b_smtp_stop test_hard_ownership test_hard_cleanup test_hard_egress` | 0 | 全通过（含 F03—F06/F08/F09 的正式回归） |
| 批次回归（集成） | `test_py07_lifecycle_resources test_integration_lifecycle test_remediation_app_isolation test_remediation_per_app_state test_remediation_roundtrip test_py07_thin_entry_system` | 0 | 全通过 |
| 路由/所有权 | `script data/r16-routes-probe.py` | 0 | 52 显式（50+2）/ 4 框架 / 0 重复 |
| Ruff 产品 | `ruff check --no-fix backend/ balance_server.py` | 0 | `All checks passed!` |
| Ruff 测试 | `ruff check --no-fix tests/` | 0 | `All checks passed!` |
| Node | `node --test <8 个 tests/*.mjs>` | 0 | 8/8 |
| 前端类型 | `npx tsc -b` | 0 | 无诊断 |
| 前端构建 | `npx vite build` | 0 | 构建成功 |
| ESLint | `npx eslint src --format json` | 1 | 2 error + 3 warning，与已知基线逐项一致 |
| 文件完整性 | `git diff --check` | 0 | 仅既有 LF/CRLF 提示；新增文件另行核对（57 个未跟踪项逐项列入 §5） |

`test_waf.py` 仍为默认排除的手工网络脚本（模块底部 `asyncio.run`，收集即出网），本批未运行、未改其排除策略。

## 3. F 问题关闭矩阵

| 编号 | 级别 | 原根因位置 | 本轮修复 | 正式回归 | 独立复验 |
| --- | --- | --- | --- | --- | --- |
| F01 | P1 | `keys.py:_reveal_accounts` 重采 epoch | R10：首次读取前捕获不可变快照并贯穿补取/等锁/重试/写回/输出 | `tests/test_r10_epoch_threading.py`（12 条） | 原探针 `keys-epoch-probe.py` 正确行为断言通过（`deleted_key_resurrected=false`） |
| F02 | P1 | `build_runtime`/`_wire_runtime_services` 显式 app 缺 KeyDeps | R11-b：`_build_app_key_deps(runtime)` 按 app 绑定仓储/路径/会话/租约 | `tests/test_r11b_app_key_wiring.py`（6 条） | 原探针 `keys_app_probe.py` 缺陷断言失败（返回本 app 账号、`deps` 非 None、无 TypeError） |
| F03 | P1 | `lease.run_operation` 用默认租约 | R12（交接批）：请求使用当前 app/lifecycle 租约并登记 registry | `tests/test_hard_ownership.py` | 探针 `ownership` 缺陷断言失败：`app_in_flight=1 / default_in_flight=0`，`drained=false` |
| F04 | P1 | `cleanup` 第二次超时后提前恢复 | R13（交接批）：Job 强持有 raw/恢复责任直到真正结束 | `tests/test_hard_cleanup.py` | 探针 `timeout` 缺陷断言失败（worker 未结束时 coordinator 不空闲） |
| F05 | P1 | 超时 finalize 全局回收共享资源 | R13（交接批）：超时与正常收尾共用最后租约判定 | `tests/test_remediation_resource_lease.py` | 探针 `two-app-timeout` 缺陷断言失败：`B_session_closed=false / shared_pool_destroyed=false` |
| F06 | P1 | `_reveal_accounts` 丢弃 restore 结果 | R13-b：恢复核对 GET 后失败即留 recovery record，门禁覆盖后续业务 | `tests/test_r13b_restore_handoff.py`（5 条） | 原探针 `keys-restore-probe.py` 第二次业务被 `EgressRecoveryRequired` 拒绝 |
| F07 | P2 | `config.py:60` 导入期 `load_dotenv()` | R11-a：导入只定义；默认入口经 `load_default_config_boundary()`（加载→解析→绑定） | `tests/test_r11_config_boundary.py`（8 条） | 原探针 `import_config_probe.py`：`read_during_import=[]`、`dotenv_value_loaded_before_create_app=false` |
| F08 | P2 | 正常查询成功不 flush | R14：成功/取消/异常三路径共用提交+flush 点 | `tests/test_r14_query_flush.py`（7 条） | 原探针 `query-success-flush`：`target_passed=true`、磁盘为新值、`dirty=false` |
| F09 | P1 | 普通线程确认回调依赖 ContextVar | 交接批修回调绑定 + R14-b 轮次 token 显式携带与日期感知 | `tests/test_r14b_identity_date.py`（19 条） | 原探针 `committer-thread-app`：`target_passed=true`、`committed=1`、默认根为空 |

**9 个确认问题全部关闭。** 每项都有「修复前失败 → 修复后通过」的成对证据；原独立探针的缺陷断言在修复后源码上全部失败，正确行为断言全部通过。

## 4. PY08-A—F 矩阵

| 门槛 | 裁定 | 依据 |
| --- | --- | --- |
| **A 路由/HTTP 契约** | **通过** | 52 条显式路由（API 50 + 页面 2）+ 4 框架路径，0 重复；`test_py07_routes_static`、`test_backend_http_contract`、`test_py07_thin_entry_system` 全通过；真实 app HTTP 契约回归在 `test_r11b_app_key_wiring` 中以真实登录 + 真实路由验证 |
| **B 所有权/隔离** | **通过** | F02/F03/F05/F09 全部关闭；两个 app 同 site.id/name/key id 不同凭据经真实 HTTP 各归各（`test_r11b_app_key_wiring` 用例 D）；默认根零写入；`test_remediation_app_isolation` / `test_remediation_per_app_state` 全通过 |
| **C 数据兼容/回退** | **通过** | 真实 lifespan/HTTP 往返 fixed→fixed、fixed→baseline 业务与磁盘 **0 差异**；比较器 9 负例全部失败；R10—R14b 六个批次逐批回退演练全部通过；回退工具六类负例全部非零。**未闭合**：旧 R02—R05-cont 批次包未重跑（§6） |
| **D 命令与静态检查** | **通过** | 后端 collect/全量/hostile 各 752；Ruff 两条 0；Node 8/8；tsc/vite 0；`git diff --check` 0；ESLint 与已知基线逐项一致 |
| **E 生命周期与资源** | **通过** | F03—F06 关闭（租约归属、超时责任、跨 app 回收、恢复门禁）；F08 关闭（正常/取消/异常均落盘）；F09 关闭（跨线程实例归属）；连续两轮 lifespan、最后租约竞争、重复取消、原 loop 退出均有回归 |
| **F 交付与结论** | **通过** | 本轮报告 + 各批报告 + 状态回写（CONTEXT/路线图/ADR 0006/REFACTOR_NOTES）；历史报告与勘误保留未改写；结论只声明本轮实际验证到的范围 |

## 5. 源码清单、变更与回退材料

- 冻结清单：`source-final-manifest.json`（616 文件，逐文件 SHA-256）；批前清单：`source-before-manifest.json`（609 文件）。
- 本轮新增测试文件 8 个：`test_r10_epoch_threading.py`、`test_r11_config_boundary.py`、`test_r11b_app_key_wiring.py`、`test_r13b_restore_handoff.py`、`test_r14_query_flush.py`、`test_r14b_identity_date.py`、`test_r14b_smtp_stop.py`。
- 本轮修改的既有测试 1 个：`tests/test_remediation_cancellation.py`（`test_C05_跨日与换身份不继承已确认成功` 的日期改为相对当天，并补日期分桶/身份基线断言 —— 原硬编码 2026-01-01/02 会落在 90 天保留窗口外而被新的日期感知记账明确拒绝；该用例的跨日/换身份语义**未削弱**）。
- 关键文件哈希（`source-final`，SHA-256 前 16 位）：`balance_server.py` `ef8c934c45215bc8`（116,699 B）、`backend/config.py` `a7d1258c1916da8d`、`backend/services/keys.py` `f3abe6d27b2b82b9`、`backend/query.py` `3fd091582f304bcd`、`backend/app.py` `53bd60eb33d59976`、`backend/infra/cleanup.py` `0f170a5e82e3e94d`、`backend/services/observations.py` `34763aa241aa5b33`。
- 回退包：`rollback/R10|R11a|R11b|R14|R14b|R13b/`（含 `MANIFEST.json` 与批前内容副本）；演练结果 `data/rollback-*/result.json`（六例 `verdict_pass=true`）。
- 回退工具：`tools/rollback_drill.py`（R09.5 修正版）。

## 6. 未验证边界（不得据此声称已验证）

1. **真实站点、真实代理、真实邮件投递、真实 8003 服务、真实上游限流未验证**；本批未访问它们。
2. **旧 R02—R05-cont 回退包未重跑**（方案 §R15 第 4 条要求补演练）：包在 `20260928/rollback/` 存在，但未在本轮重跑；如实登记为未闭合门槛，不倒造历史包。
3. F02 的显式 app 覆盖以 `token:` 桶经真实 HTTP 全链路验证；`cookie:` / `login:` / `site:` 三桶在 R11-b 用例 C/D/F 中以站点路径与会话文件归属验证，未逐一走完 create/delete 全链路。
4. R14-b 的跨午夜行为以「迟到观测 + 昨天日期」验证，未推进系统时钟真实跨午夜。
5. 前端 ESLint 的 2 error + 3 warning 为既有基线，本轮未修；`frontend/` 未改动。
6. 回退演练只针对本轮的 R10—R14b 批次，不代表旧版本可安全部署回退；源码回退不覆盖用户真实成功记录。

## 7. 状态回写

CONTEXT、路线图第 9.1.1 节、ADR 0006 与 REFACTOR_NOTES 已按本节结论更新；历史报告（`docs/reports/**`、`docs/reviews/evidence/**`、`docs/reviews/remediation/20260928/**`）**原样保留、未改写**。
