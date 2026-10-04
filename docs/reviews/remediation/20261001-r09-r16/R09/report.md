# R09：冻结、验证工具与反例转换

- 批次：R09（本轮起点；前置为 2026-09-30 难点修复交接）
- 日期：2026-10-01
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（含全部未提交/未跟踪改动）
- 证据根：`C:/Users/ytz/.codex/remediation/20260930-r09-r16`
- 依据：[修复执行方案](../deepseek-python-refactor-followup-remediation-plan.md) §3（R09）、[独立复验](../deepseek-python-refactor-remediation-independent-review.md)、[难点修复交接](../deepseek-python-refactor-hard-parts-handoff.md)

## 1. 范围与结论

R09 只做四件事：冻结真实批前源码、验证 R01 隔离运行器（正/负例）、修正回退工具的总判定、把独立反例转成正式回归。**结论：R09 全部条件满足。**

## 2. 冻结（方案 §3.1—§3.3）

- 先核对 HEAD、分支、全部未提交/未跟踪源码与 `CLAUDE.md` 的 Git 防事故约束；未执行 `git archive`、reset、clean、自动提交或对象库维护。
- 批前冻结副本：`source-before/`（609 文件，7,412,239 字节），清单 `source-before-manifest.json` 逐文件记录相对路径、字节数、SHA-256 与未提交状态；来源版本 `29226ab…+dirty`。
- 排除真实 `.env`、业务 JSON、日志、缓存、`.git`、`.venv`、`frontend/node_modules`（由 `build_source_copy.py` 的排除清单保证，并在副本内自检排除项未泄漏）。
- 依赖沿用既有版本：未安装/升级任何依赖，未改 `uv.lock`。

## 3. 运行器验证（方案 §3.4）

对 `docs/reviews/remediation-tools/run_python.py`（R01 工具，本轮未修改）执行 I01—I08 全部门槛，逐例独立 data/guard/output，命令与退出码见 `commands/run_r09_gate.sh` 与 `commands/r09-*`。

| 用例 | 期望 | 实际 |
| --- | --- | --- |
| `r09-i05`（收集期网络/服务/子进程拒绝） | 通过且出现拒绝 | exit 0，VERDICT=pass |
| `r09-i01i02i03`（根外写入/业务文件误放/缺密码） | 通过且出现拒绝 | exit 0，VERDICT=pass |
| `r09-i04`（路径清单正例） | 通过，无拒绝 | exit 0，VERDICT=pass |
| `r09-i06`（必检项严格 true） | 通过且出现拒绝 | exit 0，VERDICT=pass |
| `r09-i08`（受控子进程继承守卫） | 通过且出现拒绝 | exit 0，VERDICT=pass |
| `r09-i08-breaks`（未注入/`-I`/`-S` 子进程） | **必须失败** | exit 1，VERDICT=fail |
| `r09-i07-positive`（正例：禁止 fs/net/http/smtp/runner 拒绝、无监听） | 通过 | exit 0，VERDICT=pass |
| `r09-brk-pytest-abort`（守卫中断 pytest） | **必须失败** | exit 1，VERDICT=fail |
| `r09-brk-remove-log` / `-omit-finish` / `-null-check` / `-drop-child` / `-unguarded-child` | **必须失败** | 全部 exit 1，VERDICT=fail |

即：**正例通过、7 个故意破坏负例全部按预期失败**；守卫自检（install/finish/子进程记录/环境/副本只读）在正例中为 pass。

## 4. 回退工具修正（方案 §3.5）

上一轮 `20260928/rollback/R07/tools/r07_rollback_drill.py` 的总判定存在门槛问题：`main()` 不因 problems/mismatch/smoke 失败返回非零，smoke 也未走 R01 受控入口。本轮在工作树外重写为 `tools/rollback_drill.py`：

1. **总判定**：`verdict()` 对「批前副本问题 / 恢复内容不符 / 包外文件被改动 / 空包 / smoke 未通过 / 必填结果非 true」六类逐项判定，任一不满足即 `main()` 返回 1。
2. **smoke 走 R01 受控入口**：真实 `create_app` + lifespan + 登录 + `/api/sites` + `/api/token/accounts` HTTP 读取，经 `run_python.py` 的 `script` 模式执行；smoke 的必填结果要求 `runner-summary.json` 的 `overall_pass` / `guard_checks_pass` / `child_exit_ok` 严格 true 且 `guard_verdict == 'pass'`。
3. **副本只读**：回退副本写出 `.review-source-version` 与 `.review-source-snapshot.json`（两个标记文件不进快照，与 `build_source_copy.py` 约定一致）。

**负例（方案 §3.5 要求：分别造坏哈希、缺文件、smoke 失败、缺结果，确认失败判定有效）**

| 负例 | 构造 | 结果 |
| --- | --- | --- |
| `bad-hash` | 篡改包内批前副本字节 | exit 1，`批前副本哈希与清单不符` |
| `missing-copy` | 删除包内批前副本 | exit 1，`批前副本缺失` |
| `broken-smoke` | 用语法错误的源码作批前内容（哈希同步更新） | exit 1，smoke 退出码非零 |
| `no-runner` | 把包目录当源码副本（无 runner-summary） | exit 1，`必填项 {}` |
| `untouched-mismatch` | 回退基底预置与当前源码不一致的包外文件 | exit 1 |
| `empty-package`（判定函数级） | 恢复与删除均为空 | exit 1，`回退包为空/无效` |
| `restore-content-mismatch`（判定函数级） | 恢复内容不符 | exit 1 |
| `required-result-not-true` / `guard-failed`（判定函数级） | 必填项/守卫判定非 true | exit 1 |

判定函数 8 个分支（1 正 7 负）全部符合预期；详见 `commands/r16` 之外的 `data/rollback-negatives/` 与本节执行记录。

**逐批回退演练（方案 §R15 第 4 条，在本轮各批完成后进行）**：R10、R11a、R11b、R14、R14b、R13b 六个批次包各自从**该批完成后的真实源码**（`source-fixed-wave1`）创建隔离副本，应用该批回退包、只撤该批、保留前置批次，并用对应 app 走真实 lifespan/HTTP smoke。六例全部 `verdict_pass=true`（`restore_mismatch=[]`、`untouched_mismatch=[]`）。其中 R14b 的回退包额外包含入口接线文件（`balance_server.py` 的 `usage_service`/SMTP 关闭接线与 `backend/app.py` 的 `handoff_context()` 调用）——这些接线与 R14b 能力同批，必须一起回退，否则会留下悬空调用；该包的重建方式与哈希记录在 `rollback/R14b/MANIFEST.json` 的 `note` 与逐文件 `reconstructed` 字段。

**未演练**：旧 R02—R05-cont 批次的回退包（方案 §R15 第 4 条要求补演练）。上一轮已有 `20260928/rollback/R02…R06` 包，但本轮未对它们逐一重跑；如实登记为**未闭合门槛**，不倒造历史包。

## 5. 反例转正式回归（方案 §3.6）

F01—F09 的独立脚本已冻结为本轮证据，并以「产品正确行为」为目标重写为正式回归（详见各批报告）：

| 缺陷 | 原脚本 | 正式回归 |
| --- | --- | --- |
| F01 | `keys-probe/keys-epoch-probe.py`（退出 0 = 缺陷成立） | `tests/test_r10_epoch_threading.py`（12 条，正确行为断言） |
| F02 | `evidence-probe/keys_app_probe.py`（退出 0 = 缺陷成立） | `tests/test_r11b_app_key_wiring.py`（6 条） |
| F03—F05 | `lifecycle-probe/lifecycle_probe.py`（断言缺陷事实） | 既有 `tests/test_hard_ownership.py` / `test_hard_cleanup.py` / `test_remediation_resource_lease.py` + 本轮探针复跑（缺陷断言失败） |
| F06 | `keys-probe/keys-restore-probe.py`（断言失败 = 缺陷成立） | `tests/test_r13b_restore_handoff.py`（5 条） |
| F07 | `evidence-probe/import_config_probe.py`（退出 0 = 缺陷成立） | `tests/test_r11_config_boundary.py`（8 条） |
| F08 | `lifecycle-probe/py06_adjacent_probe.py query-success-flush` | `tests/test_r14_query_flush.py`（7 条） |
| F09 | `lifecycle-probe/py06_adjacent_probe.py committer-thread-app` | 既有 `tests/test_hard_ownership.py::test_production_committer_keeps_app_when_called_from_thread` + R14b 轮次契约测试 |

每个反例的「修复前失败」记录在各批报告的验证章节；缺陷断言（以缺陷成立为目标）在修复后的源码上全部失败，正确行为断言全部通过。

## 6. 既有 660/691 项事实的保留（方案 §3.7）

`660 passed` 作为**修复前事实**保留在历史报告与状态文档中，未为了数字重跑；本轮各批只跑相关测试，最终在 R16 对同一冻结版本跑全量。

## 7. 未验证边界

- 未对旧 R02—R05-cont 回退包逐一重跑（见 §4）。
- 未访问真实站点、代理、邮件、8003 服务与真实上游限流。
- 本轮未修改 R01 运行器与守卫本身（`run_python.py` / `review_guard.py` / `sitecustomize.py` / `path_inventory.py` / `build_source_copy.py` 的哈希与 R01 报告一致）。
