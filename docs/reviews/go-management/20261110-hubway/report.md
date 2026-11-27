# Hubway 每日福利接入

日期：2026-11-10。实现位置为 Go 工作树 `go-management-backend/newapi-checkin-anx`；凭据术语见 [CONTEXT.md](../../../../CONTEXT.md)。

## 行为与范围

用户要求把 Hubway 接入现有 API Manager 并通过项目签到。沿用已存在的 Sub2API 账号认证：`auth: session`、`upstream_session_token` 与 `user_id`；没有迁入曾在错误 Python 工作树中试写的 JWT 模型或登录入口。

- 新增 `checkin_provider: hubway`，注册在现有 `checkin.Registry`，继续使用 `Service` 的批次、取消、状态保存及同日成功保留。
- 协议实现在 `go-backend/internal/checkin/hubway.go`，通过既有 `upstream.Client.Request` 复用 Sub2API 会话与身份核对。
- 先读取当日概览，已签到则跳过领取；只提交一次 POST；结果不明时只读核对，不重放写请求。
- 业务成功要求 `code: 0`、明确的非沙盒活动和领取字段；日期按北京时间核对。查询失败、错误身份、过期会话或格式错误都不冒充已签到。
- 成功领取后读取余额与累计实际消费并接入现有用量观测；余额读取失败不丢弃已确认的签到结果。
- 站点中心新增「接入 Hubway 每日福利」按钮；已有 Sub2API 站点也可在本站签到设置选择该接口。默认不启用自动任务。

此签到接口属于 Hubway 的部署扩展，不是所有 Sub2API 站点的标准能力。其他站点的人工确认、New API 签到和图形验证码行为保持原有实现。

## 上游协议证据

Hubway 公开前端于 2026-11-09—10 核对：`index-DBOYpPGv.js`、`dailyBenefitsAccess-BbOOm8Vv.js`、`LiveBenefits-i5nhJN6T.js`、`usage-BGMJfpiS.js`。

| 操作 | 上游接口与证据 |
| --- | --- |
| 身份/余额 | `GET /api/v1/auth/me`，Bearer 上游会话；沿用 Sub2API 用户 ID 校验 |
| 累计实际消费 | `GET /api/v1/usage/dashboard/stats`，`total_actual_cost` |
| 签到核对 | `GET /api/v1/checkins/overview`；`sandbox`、`today`、`portal.rules.enabled`、`state.checkins[].date` |
| 领取 | `POST /api/v1/checkins/claim`，JSON `{}`；`sandbox`、`alreadyClaimed`、`awardedCents` |

Hubway 配置的身份/用量请求携带原前端使用的 `X-User-UI-Request: 1`；没有 New API 用户头、PAT 或 Cookie 混发。响应错误不在签到日志中回显 JWT。

## 验证

- `go test -race -count=1 ./...`、`go vet ./...`、Windows Go 二进制构建通过。
- Hubway 专项覆盖首次领取、已签跳过、身份不符、401、严格信封、旧日期、暂停活动、沙盒、缺失成功字段、写响应丢失后的核对及取消。
- 真实管理 HTTP 路由使用本地替身完成：站点保存、已有 session 账号保存、只读同步、probe、后台签到、结果持久化、用量观测及失败核对不降级。
- 所有现有 Node 回归及新增 Hubway 预设/会话 JSON 往返通过，TypeScript 与 Vite 构建通过。
- 修改目录 lint 中的站点页 `set-state-in-effect` 错误和 `exhaustive-deps` 警告已与本次修改前快照对照，均为既有问题；新增文件与签到设置表单没有新增诊断。

## 运行与真实验证状态

独立 Go 实例使用 `.container-build/hubway/data`，仅配置 Hubway，监听 `127.0.0.1:8004`，未传 `-automatic`。已验证真实页面显示 API Manager、Sub2API 上游会话表单及已注册 Hubway provider。

真实账号 JWT 尚待用户填写，尚未提交真实签到。生产 `127.0.0.1:8003` 容器与数据未修改；本记录不声明已部署。
