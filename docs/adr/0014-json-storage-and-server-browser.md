# ADR 0014：长期使用 JSON 与服务器浏览器

日期：2026-12-07。状态：已采纳，按阶段实施。

## 背景

API Manager 用于个人国内服务器自托管，单用户、单实例。日常需要管理账号、余额、调用密钥和用量，后续自动完成签到并监控站点价格。现有 Go 与 JSON 已能承接这些功能。

## 决定

1. 长期使用本地 JSON 文件，保留数据目录独占锁、临时文件写入后重命名和备份恢复工具；不做 SQLite 迁移，不为数据库预留抽象层。
2. 不做模型 API 聚合转发网关，工作集中在个人管理、签到和价格监控。
3. 服务器运行三容器：`manager` 使用 Go 和 React 静态前端，主镜像保持 `FROM scratch`；`browser` 使用 Go rod、Chromium、Xvfb 和 noVNC；`captcha-ocr` 使用 Python 与 ONNX。
4. rod 是统一的浏览器控制方式，取代 Playwright 规划。浏览器按任务隔离账号资料，任务结束关闭连接、进程和临时目录；需要人工验证时通过 noVNC 操作。
5. 保留站点代理开关和 Mihomo 节点切换。Go 目录继续使用 `go-backend/`。

本决定取代 [ADR 0003](0003-management-first-go-and-sqlite.md) 的 SQLite/网关提议与 [ADR 0005](0005-playwright-original-site-checkin.md) 的 Playwright 方向。术语见 [CONTEXT.md](../../CONTEXT.md)。

## 当前实现

已有 Go 主服务、JSON 锁与备份、OCR 服务、rod 浏览器边车及三容器编排。Sub2API 登录可以通过服务器浏览器完成，未配置边车时仍可使用本机 Chromium。

站点和账号通过 `/sites` 管理，原 AgentRouter 账密在启动时迁入标准站点。站点可以配置同源页面的普通签到按钮。浏览器只在页面明确显示签到结果时记为已签。遇到人机验证时，用户可使用内嵌弹窗或进入原站桌面完成验证，并回面板核对结果。

## 取舍与后续验证

JSON 便于单实例部署与备份；浏览器和 OCR 依赖放在独立容器，主容器保持简单。新增功能直接围绕已有业务组织，不增加通用脚本引擎或未使用的扩展框架。

后续逐阶段运行 Go race/vet、前端 lint/build、Node 回归；涉及容器时运行隔离容器测试。新增浏览器任务需验证超时、取消和资源清理。

## 实现入口

- [主容器](../../Dockerfile)、[基础编排](../../compose.yaml)、[服务器编排](../../compose.server.yaml)
- [浏览器边车](../../go-backend/internal/browserworker/handler.go)、[Sub2API 浏览器登录](../../go-backend/internal/upstream/sub2api_browser.go)
- [JSON 仓储](../../go-backend/internal/store/json.go)、[数据锁](../../go-backend/internal/datalock/lock.go)、[备份工具](../../go-backend/internal/migration/migration.go)
- [OCR 服务](../../ocr-service/service.py)
