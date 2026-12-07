# API Manager：系统说明与统一术语

## 项目定位与运行结构

API Manager 是个人服务器上的多站点、多账号管理工具，管理 New API、Sub2API 等站点的认证、余额、签到、用量、调用密钥和报价。
系统按单用户、单实例运行，长期使用本地 JSON 文件；不做 SQLite 迁移或模型 API 聚合转发。
日常管理已可用；服务器自动签到增强和定时价格监控按阶段实施，当前价格功能是手动查询。

| 容器 | 工作 |
| --- | --- |
| `manager` | Go 后端和 React 静态页面，主镜像为 `FROM scratch`，仅它挂载 `/data` |
| `browser` | Go rod 控制 Chromium，Xvfb/noVNC 提供网页桌面；当前用于 Sub2API 浏览器登录 |
| `captcha-ocr` | 独立 Python/ONNX 服务，识别 4–8 位字母数字图形验证码 |

根 `compose.yaml` 启动主服务，叠加 `compose.server.yaml` 启动三容器。部署和开发命令见 [README](README.md)。
浏览器签到尚未接入；当前签到仍使用 HTTP、内嵌 Turnstile、图形验证码弹窗或原站人工确认。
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

`Authorization: Bearer`、`token`、`key` 和 `sk-` 前缀都不能单独说明凭据用途。模型计量中的 token 数也不是凭据。
上游 `/api/token/` 管理调用密钥；本管理器旧 `/api/token/accounts` 管理 PAT 账号配置，两者含义不同。
有效 PAT 可直接执行其支持的管理操作，无需先登录；无刷新令牌的 Sub2API 静态 JWT 不能自动续期。
Sub2API 续期核对账号后保存新的令牌对；后台续期随服务启动，不受每日任务开关影响。
账号 JSON 编辑和数据备份包含完整凭据；列表遮蔽只影响显示。日志不输出凭据，复制调用密钥会跳过脱敏值。

## 核心业务规则

### 站点与账号

统一方向是 `Site -> Account`：站点注册表为 `newapi_sites.json`，当前站点账号默认保存在 `<site_id>_accounts.json`，也支持已有自定义文件名；`accounts/<site_id>.json` 是 Phase 2 的目标目录。
当前仍有 AnyRouter PAT/Cookie 和 AgentRouter 账密三个旧账号桶；它们的删除和 AgentRouter 合并属于 Phase 2，尚未实施。
`system` 表示上游协议（`newapi` / `sub2api`），`auth` 表示认证方式，`checkin_provider` 表示签到方式，`tier` 表示公益或付费分类。
New API 账号用 PAT 或 Cookie；Sub2API 用会话或邮箱密码，可通过 TOTP、浏览器登录取得会话。
`ref` 定位当前账号数组下标，现有格式为 `site:<site_id>:<i>` 及旧 `token:i`、`cookie:i`、`login:i`；它不是永久账号 ID。
`identity` 是上游用户身份：Cookie 取 `api_user`，其他依次取 `user_id`、邮箱或用户名，并结合所属站点使用。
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
打开原站或验证框变绿不算签到完成。用户主动确认后，记录为今日已签并保留人工确认来源。
图形码签到弹窗会回填 OCR 候选，仍由用户提交；Sub2API 浏览器登录可自动提交一次高置信度候选，低置信度只填入待核对。
健康圆点表示最近一次余额查询结果：`healthy`、`warning`、`error`、`unknown`，不代表所有模型调用都可用。

### 用量与价格

`quota` 是换算后的余额，`used` 是上游累计已用量，`used0` 是当日首次取得的累计用量。后续刷新保留 `used0`。
今日消耗按 `used - used0` 计算，不按余额差计算；本地保留最近 90 天快照，用量键为 `<站点归属>:<账号名>`。
Sub2API 余额单位为 USD，累计用量读取 `total_actual_cost`。这些是查询快照，不是逐次调用流水。
模型基础价是上游报价，分组价按适用倍率换算；账号专属倍率优先于默认倍率。调用密钥当前有效倍率与目录倍率分别展示。
token 单价统一为 USD / 百万 token，按次、图片等计费另标单位；缺失值与明确零价分开。
长上下文计费按输入长度分档：`marginal` 只对超出部分加价，`whole_tier` 按命中档位计算整次请求；动态表达式或插件计费不能直接按固定单价估算。
当前公开价与账号报价分别查询，阶梯及动态计费提示来自上游；自动巡检、价格变化历史和推送尚未实现。

## 当前代码地图

| 职责 | 目录或文件 |
| --- | --- |
| 主服务、备份工具、浏览器服务入口 | `go-backend/cmd/newapi-manager/`、`go-backend/cmd/newapi-data/`、`go-backend/cmd/newapi-browser/` |
| HTTP 接口、鉴权、账号模型 | `go-backend/internal/server/`、`go-backend/internal/auth/`、`go-backend/internal/model/` |
| JSON、数据锁、备份恢复 | `go-backend/internal/store/`、`go-backend/internal/datalock/`、`go-backend/internal/migration/` |
| 上游协议、会话、价格和浏览器连接 | `go-backend/internal/upstream/`、`go-backend/internal/browserworker/` |
| 签到、用量、余额、定时与邮件 | `go-backend/internal/checkin/`、`go-backend/internal/usage/`、`go-backend/internal/query/`、`go-backend/internal/scheduler/`、`go-backend/internal/monitor/` |
| OCR 客户端、备份导入、现有脚本注册表 | `go-backend/internal/captchaocr/`、`go-backend/internal/allapihub/`、`go-backend/internal/scripts/` |
| 页面与业务组件 | `frontend/src/features/` |
| 路由、共享请求、登录与类型 | `frontend/src/app/`、`frontend/src/shared/`、`frontend/src/types/` |

决策见 [ADR 索引](docs/adr/README.md)。退役 Python 源码和旧报告保存在 Git 标签 `archive/pre-simplification`。
