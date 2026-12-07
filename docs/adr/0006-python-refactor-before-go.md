# ADR 0006：完成 Python 拆分后再启动 Go 重构

日期：2026-09-21。状态：已采纳，开发顺序已完成。

## 背景

当时 Python 入口仍承担多数路由和业务流程。用户要求先完成 Python 拆分、核对既有行为，再实现 Go 后端，避免同时改变语言、存储和界面。

## 决策与结果

1. 先固定 Python 的 HTTP、JSON、账号引用和用量基线，再拆分路由、服务、仓储和资源管理。
2. Python 最终验收通过后才开始 Go 实现；这项顺序已执行完毕。Go 已成为当前管理后端。
3. Python 拆分不要求更换存储，也不要求实现调研报告列出的全部功能。
4. Python 源码与当时的报告已移出当前目录，保存在 `archive/pre-simplification` 标签中。

本记录曾取代 [ADR 0003](0003-management-first-go-and-sqlite.md) 中较早开始 Go 的建议。当前存储和浏览器方向见 [ADR 0014](0014-json-storage-and-server-browser.md)。

## 取舍

先稳定原有实现增加了前期工作，但提供了可对照的业务行为和数据样例。历史阶段的通过结论只说明当时验证过的内容，当前修改仍需运行 Go 与前端测试。

## 历史资料

原 Python 完成记录可通过以下命令查看，其他资料同样使用归档标签读取：

```sh
git show archive/pre-simplification:docs/reviews/remediation/20261001-r09-r16/R16/report.md
git show archive/pre-simplification:docs/development-plan.md
git show archive/pre-simplification:REFACTOR_NOTES.md
```
