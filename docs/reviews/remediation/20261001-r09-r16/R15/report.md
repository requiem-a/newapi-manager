# R15：同版数据往返与逐批回退

- 日期：2026-10-01；前置：R10—R14
- 依据：修复执行方案 §9（R15）、§R07 六动作与严格比较器

## 六动作（沿用原 R07 探针与比较器，本轮在最终 fixed 上重跑）

驱动：`commands/run_r15.sh`；证据：`commands/r15/*`、`data/r15-*`、`guard/r15-*`。

| 动作 | 结果 |
| --- | --- |
| 1 版本冻结 | 三版本（重构前 baseline / 本轮 before / 本轮 final fixed）实际源码与哈希记录在 `commands/r15/r15-a1-versions.json` |
| 2 baseline 与 fixed 真实 lifespan/HTTP 初始读回 | 两者与各自 expected 比较 **0 差异**（`r15-a2-*-compare` exit 0） |
| 3 fixed 产生确定性结果并冻结 | 写前/写后比较 **0 差异**（`business_diffs: 0, disk_diffs: 0, passed: true`）；`lifespan_closed: true`，无缺失业务文件 |
| 4 fixed → fixed（新进程真实加载 + HTTP 读回） | **0 差异**（`r15-a4-compare` exit 0） |
| 5 fixed → baseline（旧代码读回同一数据） | 按旧 R02 失效不兼容缓存后读回成功（exit 0）；不代表旧版可安全部署回退 |
| 6 比较器负例 ×9 | `drop-success / identity / used0 / date / order / disabled / wrong-root / missing-file / null` **全部确实失败**（exit 1，逐项 `business_diffs` 非空） |

golden 数据为同一份虚构副本派生（覆盖账号桶、跨站同名、同名换身份、disabled、自定义文件名、五种签到状态、今日/昨日/90 天、used0、email/monitor 与未修改字段），来自 `data/r15-golden/`；业务文件与内部缓存分开比较；读回值来自 HTTP 响应而非 `read_json`。

## 逐批回退演练

工具：`tools/rollback_drill.py`（R09.5 修正版，总判定严格、smoke 走 R01 受控入口）。

| 批次 | 恢复 | 删除本批新增 | 恢复不符 | 包外改动 | smoke | 总判定 |
| --- | --- | --- | --- | --- | --- | --- |
| R10 | 1 | 1 | 0 | 0 | pass | **true** |
| R11a | 5 | 1 | 0 | 0 | pass | **true** |
| R11b | 1 | 1 | 0 | 0 | pass | **true** |
| R14 | 1 | 1 | 0 | 0 | pass | **true** |
| R14b | 7 | 2 | 0 | 0 | pass | **true** |
| R13b | 1 | 1 | 0 | 0 | pass | **true** |

每个包从**该批完成后的真实冻结源码**（`source-fixed-wave1`）创建隔离副本，只撤该批、保留前置批次，再用对应 app 走真实 lifespan + 登录 + HTTP smoke。

**R14b 的包额外包含入口接线文件**（`balance_server.py` 的默认提交点 `usage_service` 与 SMTP 关闭接线、`backend/app.py` 的 `handoff_context()` 调用）：这些接线与 R14b 能力同批，必须一起回退，否则留下悬空调用；包内 `MANIFEST.json` 记录重建方式与逐文件哈希。

## 未闭合

旧 R02—R05-cont 批次的回退包**未在本轮重跑**（方案 §R15 第 4 条要求补演练）。包在 `20260928/rollback/` 存在；如实登记为未闭合门槛，不倒造历史包。回退演练不覆盖用户真实成功记录，也不代表旧版本可安全部署回退。
