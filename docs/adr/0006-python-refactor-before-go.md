# ADR 0006：完成 Python 拆分后再启动 Go 重构

日期：2026-09-21。

状态：已采纳（开发顺序）。

实现情况：Python 拆分及 R01—R08 修复已实施；2026-09-29 的[独立复验](../reviews/deepseek-python-refactor-remediation-independent-review.md)
在同版源码复现了缓存、app 接线和资源收尾缺陷（F01—F09，7 个 P1、2 个 P2），反证了 R08 的全部通过声明。
按[R09—R16 执行方案](../reviews/deepseek-python-refactor-followup-remediation-plan.md)完成整改后，**F01—F09 九个确认问题全部关闭**：
每项都有「修复前失败 → 修复后通过」的成对证据，原独立探针的缺陷断言在修复后源码上全部失败。
冻结源码（616 文件）上后端全量 **752 passed**（正常与 hostile 各一次）、Ruff 0、Node 8/8、`tsc -b`/`vite build` 0、
ESLint 与既有基线逐项一致、52 条显式路由 0 重复、真实 lifespan/HTTP 数据往返 0 差异、六个批次逐批回退演练通过。
**PY08-A—F 六项门槛全部通过，PY-08 通过，Python 前置满足。**
矩阵与未验证边界见 [R16 总报告](../reviews/remediation/20261001-r09-r16/R16/report.md)；本轮证据根为
`C:/Users/ytz/.codex/remediation/20260930-r09-r16`。[R08 原报告](../reviews/remediation/20260928/R08/report.md)保留为历史；实际状态登记在[路线图第 9.1.1 节](../development-roadmap-go-sqlite.md)。
**未验证**：真实站点、真实代理、真实邮件投递、真实 8003 服务、真实上游限流；旧 R02—R05-cont 回退包未重跑。
PY-08 通过只说明 Python 前置满足，不自动替代 Go/SQLite 的数据切换验收。用户于 2026-10-08 授权启动独立 `go-backend/` 首轮管理后端实现，并于 2026-11-06 授权继续补齐管理兼容能力；实现与离线验证见 [本轮报告](../reviews/go-management/20261106/report.md)。Python 仍是生产入口，生产切换、SQLite 数据层及迁移均未执行；M2、M3、UX-02 仍未实施。

## 背景

本决策提出时，后端虽已抽出配置、模型、部分适配器和服务，入口仍承载多数路由与编排。此前 ADR 0003 提议把 Python 投入限制在必要维护，并允许较早验证 Go 基座。用户现在明确要求：先完成 Python 的拆分重构，再开始 Go 重构。

## 决策

1. 将 Python 剩余拆分纳入 P0，先固定基线，再逐域迁移路由、业务编排、仓储与资源所有权。
2. 以 [开发执行方案](../development-plan.md)的 PY-08 门槛定义完成：薄入口、路由和行为兼容、单一状态所有权、生命周期完整、数据与验证证据齐备。
3. PY-08 通过前，不启动新的 Go 原型、Go 工程实现或 Go 数据迁移；已有 Octopus 调研继续作为参考保存。
4. 完成 Python 结构拆分不要求更换 JSON 为 SQLite，也不要求实现全部候选性能优化或能力报告中的接口。
5. 密钥、页面和 Playwright 等已明确体验需求以独立批次在 Python 模块边界上交付；建议先形成稳定的自用版本再进入 Go。用户确定的硬前置仅是 Python 拆分完成，不将无限扩展功能列为 Go 前置。

本决策取代 ADR 0003 中“Python 只做有限维护/收尾”和“Go 无需等待 Python 完整拆分”的顺序建议。ADR 0003 的 SQLite 与生产迁移方案仍为提议；后续已授权采用独立 Go 管理实现，接口兼容和单写入方约束继续适用。

## 取舍

完成 Python 拆分会增加 Go 启动前的投入，但可以先稳定正在使用的版本，并为 Go 提供业务边界、HTTP 契约和迁移样例。保持纯迁移与功能修改分批，降低同时改语言、存储、状态和 UI 的验证成本。

立即全面重写 Go 不采用；为了缩短入口而仅搬入另一个大文件也不满足完成标准。保留必要的短期兼容转发，但不允许它继续持有第二份业务状态。

## 验收与资料

实际完成状态和报告链接统一登记在 [路线图第 9 节](../development-roadmap-go-sqlite.md)。通过门槛必须有与当前源码绑定的执行证据。R08 的命令结果保留在[原报告](../reviews/remediation/20260928/R08/report.md) §3；独立复跑也确认后端 660 passed、Ruff 与 Node 通过，但新增反例证明它们未覆盖全部强制场景，不能据此宣称拆分完成。修复后须按原阶段及 PY08-A—F 重新裁定，不以测试数量替代实际所有权和生命周期证据。

- [开发执行方案](../development-plan.md)
- [当前重构记录](../../REFACTOR_NOTES.md)
- [ADR 0003：保留的 Go/SQLite 技术提议](0003-management-first-go-and-sqlite.md)
- [ADR 0005：Playwright 回退方向](0005-playwright-original-site-checkin.md)
