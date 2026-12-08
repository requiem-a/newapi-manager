# API Manager：系统说明与统一术语

## 项目定位与运行结构

API Manager 是个人服务器上的多站点、多账号管理工具，管理 New API、Sub2API 等站点的认证、余额、签到、用量、调用密钥和报价。
系统按单用户、单实例运行，长期使用本地 JSON 文件；不做 SQLite 迁移或模型 API 聚合转发。
日常管理包括按站查询和巡检报价、按计划签到和记录用量。

| 容器 | 工作 |
| --- | --- |
| `manager` | Go 后端和 React 静态页面，主镜像为 `FROM scratch`，仅它挂载 `/data` |
| `browser` | Go rod 控制 Chromium，给网页按钮签到和 Sub2API 登录使用，并通过 noVNC 提供人工操作桌面 |
| `captcha-ocr` | 独立 Python/ONNX 服务，识别 4–8 位字母数字图形验证码 |

根 `compose.yaml` 启动主服务，叠加 `compose.server.yaml` 启动三容器。部署和开发命令见 [README](README.md)。
签到方式有 New API 接口、AgentRouter 账密、网页按钮和原站手动签到。站点表单从服务端读取可用方式。
站点 `use_proxy` 决定是否走配置代理；Mihomo 用于已支持的出口轮换。任务结束后恢复原节点。
数据目录全程持有操作系统文件锁，JSON 通过同目录临时文件加重命名写入。备份恢复使用 `newapi-data`。
Go module、程序名和旧 JSON 字段中的 `newapi` 标识保持兼容，项目目录仍叫 `go-backend/`。

## 凭据：先看签发方和用途

| 名称 | 来源与用途 | 当前字段或位置 |
| --- | --- | --- |
| 管理 PAT | 上游站点签发，用于查余额、管理该账号的调用密钥等管理操作 | New API 账号的 `access_token`，`auth: token` |
| 调用密钥 `sk-key` | 上游账号创建，供模型客户端调用模型；某些上游允许查询该密钥自身用量 | 密钥页 `ApiKey.key`，本管理器 `/api/keys/*` 管理的对象 |
| 上游 Cookie 会话 | 用户登录上游后取得，用于该站管理操作 | `cookies`、`api_user`；AgentRouter 会话由账密登录取得 |
| Sub2API 访问会话 | 上游签发的短期 JWT，用于该站管理接口 | `upstream_session_token` |
| Sub2API 刷新令牌 | 上游签发，用于续期配套的访问会话 | `upstream_refresh_token`、`upstream_session_expires_at` |
| 本面板登录令牌 | 登录 API Manager 后签发，只用于本管理器接口 | 浏览器 `auth_token`；服务重启后需重新登录 |
| 一次性验证证明 | Turnstile 令牌、图形码挑战或 TOTP，用于当次验证 | `turnstile_token`、`captcha_id/captcha_code`、短时 `challenge_id` |
| 站点防护 Cookie | CDN/WAF 访问防护状态，如 `cf_clearance` | 不等于上游用户会话，也不证明签到成功 |
| 边车服务密钥 | 管理器访问浏览器或 OCR 服务的凭据 | `BROWSER_WORKER_TOKEN`、`CAPTCHA_OCR_TOKEN`；桌面另用 `BROWSER_VNC_PASSWORD` |
| 通知凭据 | 邮箱服务签发的 SMTP 授权码、OneBot 服务的访问令牌、通知平台签发的 Webhook 网址 | 通知设置，保存在 `monitor_settings.json` |

`Authorization: Bearer`、`token`、`key` 和 `sk-` 前缀都不能单独说明凭据用途。模型计量中的 token 数也不是凭据。
上游 `/api/token/` 管理调用密钥。本面板通过 `/api/site/{id}/accounts` 管理包括 PAT 在内的账号凭据。
有效 PAT 可直接执行其支持的管理操作，无需先登录；无刷新令牌的 Sub2API 静态 JWT 不能自动续期。
Sub2API 续期核对账号后保存新的令牌对；后台续期随服务启动，不受每日任务开关影响。
账号 JSON 编辑和数据备份包含完整凭据；列表遮蔽只影响显示。日志不输出凭据，复制调用密钥会跳过脱敏值。

## 核心业务规则

### 站点与账号

`newapi_sites.json` 保存站点，`accounts/<site_id>.json` 保存各站账号。首页「站点与账号」负责管理两者。
首次启动时合并旧 AgentRouter 账号到 `agentrouter` 站点，原始文件备份为 `legacy-agentrouter.bak.json`，原用量键继续使用。
`system` 表示上游协议（`newapi` / `sub2api`），`auth` 表示认证方式，`checkin_provider` 表示签到方式，`tier` 表示公益或付费分类。
New API 账号用 PAT 或 Cookie，Sub2API 用会话或邮箱密码，AgentRouter 用用户名和密码（`auth: login`）。Sub2API 支持通过 TOTP 或浏览器登录取得会话。
`ref` 格式为 `site:<site_id>:<i>`，下标会随账号列表变化。按下标操作已有账号时可用 `expected_identity` 核对身份。
`identity` 是上游用户身份。Cookie 取 `api_user`，其他依次取 `user_id`、邮箱或用户名，并结合所属站点使用。
同名换身份后不继承原签到结果或密钥缓存。停用的站点和账号跳过日常查询、签到和对应统计。
All API Hub 导入先预览，再合并；默认只新增，用户选中替换时才更新匹配账号的凭据。

### 签到与健康

| 账号状态 | 含义 |
| --- | --- |
| `pending` | 待处理 |
| `signed` | 本次已确认签到成功 |
| `already` | 已确认今天已签过 |
| `failed` | 本次失败，页面显示原因 |
| `manual` | 需要用户完成验证或原站操作 |

只有 `signed` / `already` 算已签；日期和身份必须对应。后续查询超时不会抹掉同日同身份的成功结果。
`running` 表示批次运行，`done` 表示已处理数，都不是成功数；重启恢复历史结果并清除运行标记。
自动批次中的普通失败，最多在 1、3、5 分钟后分别重试一次。有明确结果才会重复提交。批次结束后，仍失败的账号由统一通知模块汇总发送。
网页按钮签到使用已保存的 New API Session Cookie，在同源页面按按钮文字或 CSS 选择器点击，以页面明确的签到结果为准。
内嵌验证完成后会提交签到。远程桌面打开原站供用户操作，用户签到后回面板同步。原站手动签到也支持由用户确认并保留确认来源。
人机验证和结果不明会显示为待人工处理。网页按钮签到在原站完成后可由用户主动确认。
图形码签到弹窗会回填 OCR 候选，仍由用户提交；Sub2API 浏览器登录可自动提交一次高置信度候选，低置信度只填入待核对。
健康圆点表示最近一次余额查询结果：`healthy`、`warning`、`error`、`unknown`，不代表所有模型调用都可用。

### 用量与价格

`quota` 是换算后的余额，`used` 是上游累计已用量，`used0` 是当日首次取得的累计用量。后续刷新保留 `used0`。
今日消耗按 `used - used0` 计算，不按余额差计算；本地保留最近 90 天快照，用量键为 `<站点归属>:<账号名>`。
Sub2API 余额单位为 USD，累计用量读取 `total_actual_cost`。这些是查询快照，不是逐次调用流水。
模型基础价是上游报价，分组价按适用倍率换算，账号专属倍率优先于默认倍率。上游只给账号实际倍率时，页面显示该倍率。调用密钥当前有效倍率与目录倍率分别展示。
token 单价统一为 USD / 百万 token，按次、图片等计费另标单位；缺失值与明确零价分开。
长上下文计费按输入长度分档：`marginal` 只对超出部分加价，`whole_tier` 按命中档位计算整次请求；动态表达式或插件计费不能直接按固定单价估算。
价格巡检按站开启，默认每 6 小时跑一次，也可手动触发。有可用账号时用一个账号查询，没配账号时查公开价。账号报价查失败时保留原快照，页面显示出错原因。
网页保留最近 1000 条价格变动。倍率变化直接推送，模型变动按关注关键词筛选。模型连续两次定时巡检都没查到才发下架提醒，手动巡检不计次数。

### 通知

签到失败、报价变化和低余额共用 SMTP 邮件、OneBot QQ 和 Webhook。设置页保存渠道配置并发送测试消息。已保存的授权码、访问令牌和 Webhook 网址不会返回给页面。

## 当前代码地图

| 职责 | 目录或文件 |
| --- | --- |
| 主服务、备份工具、浏览器服务入口 | `go-backend/cmd/newapi-manager/`、`go-backend/cmd/newapi-data/`、`go-backend/cmd/newapi-browser/` |
| HTTP 接口、鉴权、账号模型 | `go-backend/internal/server/`、`go-backend/internal/auth/`、`go-backend/internal/model/` |
| JSON、数据锁、备份恢复 | `go-backend/internal/store/`、`go-backend/internal/datalock/`、`go-backend/internal/migration/` |
| 上游协议、会话、价格和浏览器连接 | `go-backend/internal/upstream/`、`go-backend/internal/browserworker/` |
| 签到、用量、余额和定时 | `go-backend/internal/checkin/`、`go-backend/internal/usage/`、`go-backend/internal/query/`、`go-backend/internal/scheduler/`、`go-backend/internal/monitor/` |
| 价格巡检、对比和通知 | `go-backend/internal/pricemonitor/`、`go-backend/internal/notify/` |
| 会话续期、OCR 客户端、备份导入 | `go-backend/internal/sessionmaint/`、`go-backend/internal/captchaocr/`、`go-backend/internal/allapihub/` |
| 页面与业务组件 | `frontend/src/features/` |
| 路由、共享请求、登录与类型 | `frontend/src/app/`、`frontend/src/shared/`、`frontend/src/types/` |

决策见 [ADR 索引](docs/adr/README.md)。退役 Python 源码和旧报告保存在 Git 标签 `archive/pre-simplification`。
