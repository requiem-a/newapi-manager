# 架构决策记录

先读 [CONTEXT.md](../../CONTEXT.md)。术语和凭据定义以它为唯一来源；本目录记录为何选择某种边界、约束与实现方向。

| 编号 | 决策 | 状态 | 实现情况 |
| --- | --- | --- | --- |
| 0001 | [统一领域语言与凭据边界](0001-domain-language-and-credentials.md) | 已采纳 | 本次建立文档规范，现有接口与字段未改名 |
| 0002 | [按观测保存用量、健康与签到结果](0002-observations-and-checkin-results.md) | 已采纳（记录现有约定） | 已有对应实现；不表示全部历史字段或边缘场景都已统一 |
| 0003 | [管理优先的 Go 与 SQLite 演进方案](0003-management-first-go-and-sqlite.md) | 技术提议；顺序部分由 0006 取代 | PY-08 已通过；独立 Go 管理后端已获授权实现，2026-11-06 补齐兼容能力并离线验证。SQLite 与生产迁移未实施，Python 仍是生产入口 |
| 0004 | [站点可见性与业务停用分别建模](0004-site-visibility-and-disable.md) | 提议 | UX-03 签到布局已交付；跨页隐藏偏好与对应后台规则仍为方案 |
| 0005 | [Playwright 有界面浏览器的原站签到回退](0005-playwright-original-site-checkin.md) | 已采纳（方案方向） | 优先本机、PAT 账号；仅完成规划，原型与应用接入均未实施 |
| 0006 | [完成 Python 拆分后再启动 Go 重构](0006-python-refactor-before-go.md) | 已采纳（开发顺序） | PY 拆分及 R01—R08 已实施；R09—R16 关闭 F01—F09 九个确认问题，PY-08 在冻结源码上重新裁定**通过**，Python 前置满足（见 [R16 报告](../reviews/remediation/20261001-r09-r16/R16/report.md)）。Go 已获授权并完成管理兼容实现及离线验证，生产切换未执行 |
| 0007 | [配置承载已支持的 HTTP 形状，provider 承载协议流程](0007-provider-protocol-boundaries.md) | 已采纳（扩展边界） | 记录现有配置与适配器边界；不表示已新增协议、签到专用凭据、OCR 或 Playwright 原站任务 |
| 0008 | [Go 统一签到 provider 与脚本资产注册表](0008-go-checkin-providers-and-script-registry.md) | 已采纳（Go 管理后端首轮实现） | Go provider registry 与不可执行脚本版本注册表已实现；后续兼容补齐见 [2026-11-06 报告](../reviews/go-management/20261106/report.md)，Python 仍是生产入口 |
| 0009 | [数据目录独占与可校验备份](0009-data-ownership-and-verified-backups.md) | 已采纳并实现 | Go/Python 协作锁与备份恢复完成离线验收；生产切换未执行 |
| 0010 | [综合站点中心与独立签到入口](0010-multi-system-site-center.md) | 已采纳并实现 | Sub2API / New API 管理与逐站人工签到通过离线验证，已部署到本机 8003；见 [部署记录](../reviews/site-center/20261108-deployment/report.md) |
| 0011 | [New API 图形验证码签到](0011-newapi-graphic-checkin-captcha.md) | 已采纳，工作树实现 | 通过独立 API Manager 完成一个真实 PAT 账号签到，结果已同步生产；验证码接入代码尚未部署到 8003 |
| 0012 | [本地验证码 OCR 候选识别](0012-local-captcha-ocr.md) | 已采纳，工作树实现 | 本地模型、Go 接线、候选回填与人工修正验证通过；生产未部署，独立 OCR 容器构建受 Docker Hub 连接问题阻断 |
| 0013 | [统一站点认证生命周期与 All API Hub 备份导入](0013-unified-site-auth-and-all-api-hub-import.md) | 已采纳，Go 工作树实现 | 认证类型、Sub2API JWT 轮换、预览和合并导入完成；真实站点交互未验收，生产 8003 未修改 |

## 状态与使用方式

- **提议**：候选方案，可讨论和修改，不能据此宣称已实现或自动开始开发。
- **已采纳**：明确采用的决策，或经代码和测试核对的既有约定；另行记录实现情况。
- **被取代**：保留历史，链接到接替它的新决策。
- **未采纳**：保留方案与未采用的理由。

修改技术方向时新建编号递增的 ADR，并回链旧记录。修正文档错误可以直接修订，但不能把已实施的历史选择改写成仿佛从未发生。用户对具体工作的授权不由 ADR 状态代替。

## 新记录的结构

每份 ADR 至少包含：日期、状态、实现情况、背景、决策或提议、备选方案与取舍、影响、验收/后续动作及证据链接。

领域定义链接到 `CONTEXT.md`，不复制第二份术语表。工作状态放在 [路线图](../development-roadmap-go-sqlite.md)，优先级、依赖和实施规格见 [开发执行方案](../development-plan.md)，接口明细放在对应契约文档。

需要交给其他模型执行时，从 [DeepSeek 开发交接](../deepseek-handoff.md)进入，按其链接的阶段验收与报告格式交付；验收规格本身不改变 ADR 的采纳状态或授权范围。
