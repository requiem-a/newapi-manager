# 本面板的前端接口

凭据和业务字段见 [CONTEXT.md](../CONTEXT.md)。以下路径都带 `/api` 前缀，由 Go 服务提供。

## 登录和页面

面板通过 `POST /login` 登录，随后用自己的 Bearer 令牌访问管理接口。`GET /check-auth` 核对登录，`POST /logout` 退出。前端只在当前令牌对应的本地请求收到 HTTP 401 时清除会话。

`/sites` 是登录后的默认页面。「站点与账号」支持站点探测、编辑、启停、按站管理账号、跨站查余额、认证管理、All API Hub 导入和报价查询。`/accounts` 跳转到 `/sites`。签到、价格监控、密钥、总览、用量和设置有各自页面。

## 站点、账号和查询

| 方法与路径 | 用法 |
| --- | --- |
| GET / POST `/sites` | 读取或保存 `{sites}`；逐站记录协议、分区、代理、停用等设置 |
| POST `/sites/probe` | 按地址识别协议并探测签到能力 |
| GET `/sites/health` | 各站上一次查询结果和进度 |
| GET / POST `/site/{id}/accounts` | 读取或保存该站的 `{accounts}` |
| POST `/site/{id}/accounts/add` | 追加 `{account}`，返回 `ref` 和 `identity` |
| POST `/site/{id}/connect-login` | 用 New API 账密取得并核对 Cookie 后添加账号 |
| POST `/site/{id}/query` | 查询启用账号余额，传 `{names}` 可限制范围 |
| POST `/site/{id}/account-overview` | 查看选定账号的余额、分组、密钥数量和报价 |
| GET `/site/{id}/pricing` | 查看公开报价，传 `ref` 时按所选账号查报价 |
| POST `/import/all-api-hub/preview`、`/import/all-api-hub/apply` | 先预览再应用，默认只新增 |

AgentRouter 通过 `/site/agentrouter/...` 使用同一套接口。账号引用统一为 `site:<site_id>:<index>`，是当前站点的数组下标。认证、账号概况、账号报价、密钥分组和远程签到等操作可用 `expected_identity` 核对选中的账号。

账号列表缓存按站点保存原始数组。写入后刷新对应站点及依赖页面。JSON 编辑的 `provider` 指向已注册站点，序列化保留认证字段与停用标记。站点或账号停用后跳过相应业务操作。

健康点显示最近一次余额查询。站点点取最严重的账号结果，优先级为红、黄、灰、绿。切换代理后会清除上一出口的健康结果，账号行复用已有查询结果。提示只带状态、失败原因和时间。

## 上游账号认证

以下接口以 `/auth/sessions` 为前缀。POST `/validate` 核对身份，POST `/refresh` 续期，GET `/automatic` 查看后台续期情况。Sub2API 支持 POST `/login`、POST `/login/2fa`，也可使用 POST `/login/browser`、GET `/login/browser/status` 和 POST `/login/browser/cancel`。认证结果只向页面返回状态、账号身份和到期时间等信息。

## 签到

| 方法与路径 | 用法 |
| --- | --- |
| GET `/checkin/providers` | 返回已注册的签到方式 `{providers}`，供站点表单使用 |
| GET / POST `/checkin/settings` | 每站自动签到开关和 AgentRouter 慢签间隔 |
| GET `/site/{id}/checkin/status` | 批次进度、账号结果和最近日志 |
| POST `/site/{id}/checkin/start`、`/stop` | 启停该站批次，AgentRouter 支持 `{mode:"slow"}` |
| GET `/site/{id}/checkin/info` | 读取上游签到信息 |
| POST `/site/{id}/checkin/sync`、`/confirm` | 核对上游状态或保存用户主动确认 |
| GET `/site/{id}/turnstile` | 获取内嵌验证设置 |
| POST `/site/{id}/checkin/cookie` | 提交所选 Cookie 账号的 Turnstile 证明 |
| POST `/site/{id}/checkin/captcha` | 获取图形码或提交用户填好的答案 |
| POST `/site/{id}/checkin/browser` | 传 `{ref, expected_identity}` 打开原站，返回 `desktop_url` |

网页按钮方式为 `browser_click`，站点保存 `checkin_url` 和 `checkin_selector`。页面须与站点同源，账号须有已保存的 Session Cookie。自动签到的 `next_at` 表示下次尝试时间。

内嵌验证遇到域名限制时，用户打开远程桌面，在原站完成签到后回面板同步。明确提交 `source: "user"` 的确认会记作用户确认。今日汇总只计启用站点和启用账号当天的结果。

## 价格监控

| 方法与路径 | 用法 |
| --- | --- |
| GET `/pricing/monitor` | 返回 `data`，含巡检状态和时间、频率和关键词、已开监控的站点快照及最近 1000 条变动 |
| POST `/pricing/monitor/settings` | 保存正整数 `interval_hours` 和关键词数组 `keywords` |
| POST `/pricing/monitor/run` | 后台开始巡检，随后轮询状态。已有巡检时返回 `started: false` |
| POST `/pricing/monitor/site` | 用 `{site_id, enabled}` 修改一个站点的 `price_monitor` 开关 |

快照的报价结构和逐站报价接口一致，带 `scope`、`groups` 和按组列出的模型。模型带 `has_long_context`、`long_context_mode` 和 `tiers`。变动记录包含 `kind`、`model`、`groups`、`before` 和 `after`。保存的关注关键词只用于通知。

## 密钥、用量和设置

- 密钥使用 POST `/keys/list`、`/keys/groups`、`/keys/create`、`/keys/delete`。密钥带完整值时可复制。创建使用本次读取的账号分组绑定，页面分别显示写入结果和随后刷新结果。
- GET `/usage/today` 返回今日用量基线，GET `/usage/history` 返回历史快照。快照使用 `<site_id>:<账号名>`，当天消耗根据 `used0` 计算。
- GET / POST `/config` 读写系统设置。余额监控使用 POST `/monitor/start`、POST `/monitor/stop` 和 GET `/monitor/status`，启动时选择站点。GET `/system/proxy-info` 读取代理和 Mihomo 配置状态。
- GET / POST `/notify/settings` 读取或更新 `email`、`onebot` 和 `webhook`。响应只返回 `has_password`、`has_access_token` 和 `has_url` 表示凭据已保存。更新时凭据留空会沿用保存值。POST `/notify/test` 向已启用的渠道发送测试消息。

上游的接口名称可与本面板重名。接入上游时以站点版本和所用凭据为准。[上游 New API 参考](API_REFERENCE.md)
