# 综合站点中心实施记录

范围由用户确认：统一管理 Sub2API 与 New API 站点的账号、余额、调用密钥、用量及逐站签到。基于 Go 工作树 `cf5aa69`，保留 JSON 数据与现有 HTTP 契约。

## 已确认的签到场景

Sub2API 的签到属于站点自行扩展，用户在原站页面点击完成；不能据官方 Sub2API 没有通用签到接口认定所有站点都不支持签到。首批允许逐站配置原站地址、说明和人工确认，开启页面不产生成功记录。

- 慧慧云：`https://api.huihuiyun.top/affiliate`
- Chatflows：`https://ai.chatflowsai.com/custom/daily-checkin`
- abin：`https://www.abinapi.com/custom/checkin_menu`

以上为可选配置示例，不自动写入用户数据。公开页面可达只确认入口存在，未登录或执行签到。

## 接口依据

官方 `Wei-Shaw/sub2api` 源码快照：`6b4b37db43443b5e88e424fe3c69602cc3810dfb`。

- `backend/internal/server/routes/auth.go`、`user.go`：`/api/v1/auth/login`、`auth/me`、`keys`、`usage/dashboard/stats`、`settings/public`。
- `backend/internal/server/middleware/jwt_auth.go`：面板管理使用会话 JWT，调用密钥不能替代。
- `backend/internal/handler/api_key_handler.go` 与 `dto/mappers.go`：调用密钥列表直接返回 key；额度按 USD，创建期限按天。
- `backend/internal/pkg/response/response.go`：显式 `code: 0` 成功信封。
- `frontend/src/api/usage.ts`：`total_actual_cost` 为累计实际扣除，`total_cost` 为标准计费；不混用。

## 实施检查表

- [x] 站点系统、独立签到选择及凭据模型；旧数据默认兼容。
- [x] Sub2API 会话/账密接入，余额和实际用量；密钥列表、创建、删除。
- [x] 逐站原站签到，按账号、日期确认；自动任务不提交原站手工流程。
- [x] 站点中心列表/筛选/快捷入口、账号表单、密钥页和签到页接线。
- [x] 代表性协议替身、错误/关闭/身份变化、Go race/vet、前端构建与离线浏览器验收。

2026-11-08：实现与离线验证完成，随后按用户要求部署到本机 8003，保留原数据、账密与自动任务设置。完整实现验证见 [交付报告](reviews/site-center/20261108/report.md)，生产切换与备份见 [部署记录](reviews/site-center/20261108-deployment/report.md)。
