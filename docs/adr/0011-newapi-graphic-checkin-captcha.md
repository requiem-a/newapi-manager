# ADR 0011：New API 图形验证码签到

日期：2026-11-09。状态：已采纳并实现，曾完成单账号真实签到验证。当前运行方式见 [ADR 0014](0014-json-storage-and-server-browser.md)。

## 背景

用户要求使用 API Manager 完成 SheApi 指定账号的签到。真实 `/api/status` 返回 `checkin_captcha_enabled: true`、`turnstile_check: false`；原有管理器仅探测 Turnstile，提交后收到“图形验证码不能为空”。原站页面提供的静态代码与真实只读请求确认了以下协议：

- `GET /api/captcha?scene=checkin` 返回 `data.captcha_id`、PNG data URL `data.image` 和秒数 `data.expires_in`。
- `POST /api/user/checkin` 的 JSON 请求体包含 `captcha_id`、`captcha_code`；PAT 管理鉴权可用，不需要换取上游登录会话。
- `GET /api/user/checkin` 返回 `data.stats.checked_in_today` 布尔结果。

协议来源为 `https://www.sheapi.top` 的状态接口及页面加载的 `54126.1296dcc4fd.js`、`68669.ded3a2d34d.js`；核对版本为 `2611082352`。不根据旧字段名称推断凭据类型，术语仍以 [CONTEXT.md](../../CONTEXT.md) 为准。

## 决策

1. 扩展已有 New API provider 的可选图形验证码能力，保持其他 provider 的接口与流程。状态探测保留 Turnstile 的 `enabled` 含义，另返回 `checkin_captcha_enabled`。后台批量遇到此能力转入 `manual`，不发送无验证码的签到请求。
2. 图形验证码的获取、请求体和只读核对归属上游适配层。编排层负责将本地随机 `challenge_id` 绑定到完整站点/账号配置、日期和到期时间；不保存验证码答案或挑战到磁盘。
3. 刷新使该账号旧挑战失效，提交消耗一次本地挑战，即使响应失败也不能重放。配置变化、身份变化、跨日、过期或跨账号挑战均拒绝。每进程最多保留 256 个未过期挑战，关闭服务时释放。
4. 管理器 `POST /api/site/<site>/checkin/captcha` 在不带 `challenge_id` 时获取挑战，携带 `challenge_id/captcha_code` 时只提交指定 `name/user_id`。沿用共享鉴权、HTTP 方法检查、单账号任务互斥与持久化流程，响应不缓存。
5. 页面显示账号选择与验证码输入，每次只提交一个账号。服务端先核对当日结果；已签返回已完成，未知则拒绝新 POST。失败后不会自动重新提交。

## 范围与取舍

只接入已验证的 New API PAT 图形验证码协议。Cookie 账号、同时要求 Turnstile 和图形验证码的站点、其他验证码协议保持原站回退；不增加 OCR 服务、自动解题任务、任意请求模板或脚本执行器。

后续：用户另行授权 OCR 接入，已按 [ADR 0012](0012-local-captcha-ocr.md) 实现本地候选识别与人工修正；上述“不增加 OCR”是本记录首轮交付范围，不代表当前工作树仍无 OCR。

本次从 Go 工作树构建独立 API Manager，使用仅含目标账号的数据与关闭自动任务的本机实例完成真实签到；随后由原生产管理器只读同步结果。临时实例已停止、临时凭据副本已删除。没有更改原站安全设置或部署生产新版本。

## 验证

上游与 HTTP 测试覆盖挑战请求、PAT/Cookie 隔离、提交字段、已签避免重复 POST、挑战跨账号/刷新/配置变化/重复提交拒绝，以及目标账号独立落盘。当前实现见 [图形验证码协议](../../go-backend/internal/upstream/captcha.go)、[挑战管理](../../go-backend/internal/checkin/captcha.go) 与 [回归测试](../../go-backend/internal/upstream/captcha_test.go)。

真实验证中，API Manager 页面返回签到成功，上游再次核对 `checked_in_today: true`，原生产管理器保存为当日 `already`。原始验证码、PAT 与用户资料不进入仓库。
