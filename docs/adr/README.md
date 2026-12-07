# 架构决策记录

先读 [CONTEXT.md](../../CONTEXT.md)。这里记录为什么这样设计；当前代码和后续计划分开写。

| 编号 | 决策 | 状态与当前情况 |
| --- | --- | --- |
| 0001 | [统一领域语言与凭据区分](0001-domain-language-and-credentials.md) | 已采纳，CONTEXT 是唯一术语表 |
| 0002 | [用量、健康与签到结果](0002-observations-and-checkin-results.md) | 已采纳，保留当日基线和已确认的签到成功 |
| 0003 | [管理优先的 Go 与 SQLite 提议](0003-management-first-go-and-sqlite.md) | 已被 0014 取代，当前不做 SQLite 和网关 |
| 0004 | [站点隐藏与业务停用](0004-site-visibility-and-disable.md) | 停用已有实现；跨页手动隐藏仍为提议 |
| 0005 | [Playwright 原站签到规划](0005-playwright-original-site-checkin.md) | 已被 0014 的 rod 浏览器方案取代 |
| 0006 | [先拆 Python，再实现 Go](0006-python-refactor-before-go.md) | 顺序已完成，Python 代码已归档 |
| 0007 | [配置与上游协议的分工](0007-provider-protocol-boundaries.md) | 已采纳，协议流程放在 Go 适配器 |
| 0008 | [Go 签到适配器与脚本注册表](0008-go-checkin-providers-and-script-registry.md) | 当前两者仍在；旧脚本系统后续删除 |
| 0009 | [数据目录锁与备份恢复](0009-data-ownership-and-verified-backups.md) | Go 服务与备份工具已有实现 |
| 0010 | [站点中心与逐站签到入口](0010-multi-system-site-center.md) | New API/Sub2API 管理已实现；站点页与账号页尚未合并 |
| 0011 | [New API 图形验证码签到](0011-newapi-graphic-checkin-captcha.md) | 已实现逐账号获取、填写和提交 |
| 0012 | [本地验证码 OCR](0012-local-captcha-ocr.md) | 独立识别服务已实现，签到候选可人工修改 |
| 0013 | [认证续期与 All API Hub 导入](0013-unified-site-auth-and-all-api-hub-import.md) | 已实现；Sub2API 浏览器登录可使用服务器边车 |
| 0014 | [长期使用 JSON 与服务器浏览器](0014-json-storage-and-server-browser.md) | 已采纳；三容器基础已具备，自动签到与价格监控继续分阶段实施 |

## 使用方式

- **已采纳**表示选择已经确定，实现情况另写。
- **提议**表示还在讨论，不代表要立即开发。
- **被取代**的记录保留原来的选择过程，并链接到新决定。
- 修改技术方向时新增 ADR；修正链接和过时状态可直接编辑。

每份 ADR 写清日期、状态、原因、决定、取舍和当前实现。领域词只在 CONTEXT 定义，接口说明放在 [前端契约](../frontend-contract.md) 等对应资料中。测试结果在对话中汇报，不新增过程报告。

## 历史资料

旧 Python 后端、开发路线图和过程报告保存在只读归档标签 `archive/pre-simplification`。例如：

```sh
git show archive/pre-simplification:backend/app.py
git show archive/pre-simplification:docs/development-roadmap-go-sqlite.md
git show archive/pre-simplification:docs/reviews/remediation/20261001-r09-r16/R16/report.md
```

这些文件描述当时的实现和验证，当前运行方式以 CONTEXT、README 与当前代码为准。
