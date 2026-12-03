# API Manager：领域上下文与统一术语

本文件是项目领域术语的唯一维护入口，供开发者与 AI 模型共同使用。先读本文件，再读 [架构决策索引](docs/adr/README.md)。README 介绍使用方法；ADR 记录决策理由与状态；开发计划描述待实施内容，不替代当前实现。

术语与协议边界核对日期：2026-10-07；各阶段验收结论的日期与证据分别见下文。技术现状以当前代码为证据；发现术语、历史文档与实现冲突时，说明差异并更新对应资料，不根据旧注释推断行为。

## 1. 项目在解决什么问题

API Manager 是多站点、多账号的个人管理工具：集中管理 New API、Sub2API 等站点的余额、签到、健康记录、用量和调用密钥。

项目对外名称于 2026-11-08 从 New API Manager 更名为 **API Manager**。历史报告中的旧名称保留其记录时点含义；Git 仓库地址、Go module、可执行文件、数据目录、锁文件及备份格式中的旧标识继续作为兼容名称，不随品牌更名迁移。

当前生产后端为 `go-backend/`，已于2026-11-07按用户授权编译并部署到本机Docker，保持 `http://127.0.0.1:8003`；前端为React/TypeScript，持久化为本地JSON，按单实例运行。原Python/FastAPI实现保留为迁移参考和回退源码，旧服务已退出运行入口。部署位置、备份、登录沿用与真实上游边界见 [生产部署报告](docs/reviews/go-management/20261107-deployment/report.md)。以下历史阶段的“未切换”描述以本次部署记录为后续状态。

产品方向是先做好管理功能，再扩展统一模型 API 转发。Python 拆分重构（PY-00—PY-08，M0—M1）已实施，执行过 R01—R08 修复；2026-09-24 的完成声明曾被[独立审查](docs/reviews/deepseek-python-refactor-review.md)否定，2026-09-29 的 [R08 通过声明](docs/reviews/remediation/20260928/R08/report.md)又被同版源码上的[独立复验](docs/reviews/deepseek-python-refactor-remediation-independent-review.md)反证（F01—F09 共 7 个 P1、2 个 P2）。**R09—R16 已按[修复执行方案](docs/reviews/deepseek-python-refactor-followup-remediation-plan.md)实施：9 个确认问题全部关闭，PY08-A—F 六项门槛在冻结源码（`source-final`，616 文件）上重新裁定通过，PY-08 通过，Go 的 Python 硬前置满足。** 结论、矩阵与未验证边界见[R16 总报告](docs/reviews/remediation/20261001-r09-r16/R16/report.md)。Go 管理后端已获授权在独立工作树实现，并于 2026-11-06 补齐管理兼容能力及离线验证；Python/FastAPI 仍是生产入口，未执行生产切换。SQLite 与迁移方式仍处于方案阶段；签到页面 UX-03 已于 2026-10-03 交付，跨页隐藏（UX-02）、M2 密钥体验和 M3 Playwright 原站任务仍未实施。当前没有 SQLite 数据层或聚合转发服务。顺序与原实施规格见 [开发执行方案](docs/development-plan.md)和 [ADR 0006](docs/adr/0006-python-refactor-before-go.md)，工作状态见[路线图](docs/development-roadmap-go-sqlite.md)第 9.1.1 节。

Turnstile 域名限制的回退方向已选定为本机 Playwright 有界面浏览器，优先 PAT 账号，需人工验证时由用户在原站窗口完成；当前仅完成规划，尚未实现。参见 [ADR 0005](docs/adr/0005-playwright-original-site-checkin.md)。

需求来源约定：用户提供的 New API 接口清单是模型辅助生成的能力调研资料，不是逐项实现需求。先明确用户实际要完成的场景，再从报告中选择接口；配置的 PAT 能满足该场景时优先使用其合法管理能力，不无故增加登录。报告中的“重点”或完整功能列表不自动构成项目范围，且清单包含仍需会话/安全验证的能力，不能笼统认定全部可由 PAT 完成。

历史阶段记录（2026-09-30，已由 2026-10-01 完成记录取代）：当时完成了资源归属、取消收尾、出口恢复、跨 app 回收和实例持久化回调难点子集，F01、F02、F07、F08 及其余门槛尚未结束，因此当时 PY-08 未通过。详见[难点修复交接](docs/reviews/deepseek-python-refactor-hard-parts-handoff.md)。该交接保留中间阶段事实，不代表当前验收结论。

R09—R16 完成记录（2026-10-01）：在上述难点子集之上关闭 F01（密钥代次贯穿）、F02（显式 app 密钥依赖）、F06（恢复失败责任移交与门禁）、F07（配置导入边界）、F08（正常查询最终 flush），补齐 F09 的轮次 token/日期感知接线与 SMTP 停止/关闭接管；R12/R13 的 F03—F05 以独立探针在修复后源码上复验（缺陷断言全部失败、正确行为成立）。最终冻结源码全量 **752 passed**（正常与 hostile 各一次）、Ruff 0、Node 8/8、tsc/vite 0、ESLint 与既有基线逐项一致、52 条显式路由 0 重复、真实 lifespan/HTTP 数据往返 0 差异、六个批次逐批回退演练通过。**未验证**：真实站点、真实代理、真实邮件投递、真实 8003 服务、真实上游限流；旧 R02—R05-cont 回退包未重跑。证据与矩阵见 [R16 总报告](docs/reviews/remediation/20261001-r09-r16/R16/report.md)。

签到页面升级记录（2026-10-03）：已交付今日概览、稳定站点列表、筛选/搜索、按需展开账号/日志/设置，空平台按配置收起；修正 Cookie 签到入口与旧设置字段，并保留当日已确认成功。通过 105 项签到相关后端回归、9 组 Node 回归、16 组离线浏览器验收、类型检查与修改目录 lint。设计、截图和边界见[UX-03 交付报告](docs/reviews/checkin-ui/20261003/report.md)。当时跨页隐藏（UX-02）、Playwright 原站任务（M3）及 Go 均未实施；Go 后续进展见下文，UX-02 与 M3 仍未实施。

Provider 加固记录（2026-10-07）：已增加装配器所导入 provider 与上下文清单的启动校验，显式 app 的 WAF/Turnstile 缓存及 WAF singleflight 锁独立，同 app 内共享，默认入口保留兼容缓存。通过低层缓存绑定接口保持依赖向下；没有模块克隆或新增每 app 传输 hook API。签到 POST 与 GET 核对收紧为布尔成功证据，旧协议“今日已签到”仅作完整文案兼容，未知/失败文案不再因包含“已签”误报成功。纯源码副本 **791 passed**、9 组 Node 回归和独立正式路由/线程池/持久化探针通过，未发现本轮阻断问题。版本、守卫、边界与完整证据见[交付审计报告](docs/reviews/provider-hardening/20261007/report.md)；协议扩展边界见 [ADR 0007](docs/adr/0007-provider-protocol-boundaries.md)。

Go 管理后端状态（2026-11-06）：用户已授权继续独立 `go-backend/` 的管理兼容开发。本轮补齐 AgentRouter 登录会话与出口轮换、Cookie 续期、调用密钥归属与缓存、签到及取消收尾、SMTP 监控通知、真实查询驱动的用量快照和 HTTP 契约接线；使用临时数据、本地 HTTP/SMTP/代理控制器替身完成离线验证。保留 JSON 文件与既有 `ref`、响应外层；脚本资产只校验和下发，不在服务端执行。Python/FastAPI 仍是生产入口，未切换真实数据或服务。SQLite 数据层及迁移、M2 密钥页提速/布局、M3 Playwright 原站任务、UX-02 跨页隐藏和聚合转发仍未实施。真实站点、真实人机验证、真实 SMTP 投递与真实代理轮换未作为本轮验收执行；细节和最终验证边界见 [Go 管理兼容交付报告](docs/reviews/go-management/20261106/report.md)。

迁移准备补充（2026-11-06）：已实现 Go 与升级后 Python 共用的 OS 数据目录独占锁、带清单的备份/恢复 CLI，并关闭独立审计发现的空 JSON、损坏签到状态、停用确认及备份遗漏问题。Go race 172 个顶层测试与53个子例、Python 隔离全量794项通过；跳过及平台边界见[后续交付报告](docs/reviews/go-management/20261106-followup/report.md)。旧版本和绕过 app 生命周期的脚本不受新锁约束；生产仍未切换。决策见 [ADR 0009](docs/adr/0009-data-ownership-and-verified-backups.md)。

前端更新恢复（2026-11-08，已部署）：HTML 入口不缓存；长期打开的页面遇到退役路由脚本时，每个标签及构建最多自动刷新一次，持续失败显示中文恢复入口。旧版本标签须先刷新以载入该机制，验证见 [更新后加载修复记录](docs/reviews/site-center/20261108-chunk-recovery/report.md)。

可靠性对抗测试（2026-11-08，已部署）：补齐接口响应格式/超时/取消、迟到401与登录返回、浏览器存储不可用降级、余额查询范围及失败覆盖提示。发布构建保留上一版静态资源并检查完整性，自动运行Go/Node回归和隔离容器冒烟。单账号选择查询不替换整站健康快照。255条Go race测试/子例和故障浏览器场景通过；场景、跳过、并发编辑等边界见 [对抗测试报告](docs/reviews/site-center/20261108-adversarial/report.md)。

Go 局部精简（2026-11-09，工作树内完成，未部署）：单账号、同步批量与后台批量共用签到执行结果判定；页面从后端取得按指定/激活版本选择的原站脚本，PAT 仅绑定到本次响应；站点和账号读取统一前端缓存；密钥 HTTP 路由归属 `server`；移除无调用的调度设置与签到包装入口。脚本协议见 [ADR 0008 补充](docs/adr/0008-go-checkin-providers-and-script-registry.md)，验证见 [交付记录](docs/reviews/go-management/20261109-local-simplification/report.md)。

图形验证码签到（2026-11-09，工作树实现，未部署）：按用户指定账号接入 SheApi 已声明的 New API 图形验证码协议。管理器页面获取图片、逐账号提交，挑战绑定身份/配置/日期且一次使用，提交前先读上游状态；后台自动任务遇到图形验证码转人工验证。独立 API Manager 已完成一个真实 PAT 账号签到，并由生产管理器同步确认。范围和验证见 [ADR 0011](docs/adr/0011-newapi-graphic-checkin-captcha.md)。

本地 OCR（2026-11-09，工作树实现，未部署）：独立 CPU 识别服务以 `ddddocr 1.5.6`、ONNX Runtime 和颜色通道增强识别图形字码，Go 仅传递验证码图片，页面回填候选并保留人工修改与显式提交。未启用、失败或低置信均有手动路径，不自动执行真实签到。12 张开发样本中 10 张正确候选；验证与限制见 [ADR 0012](docs/adr/0012-local-captcha-ocr.md)。

## 2. 凭据：首先分清 PAT 与 sk-key

**管理访问令牌（PAT）用于管理上游用户及其调用密钥；调用密钥（sk-key）用于调用模型。它们不能互换。** 写文档、接口和变量时，必须同时说明凭据所属系统与用途。

| 统一名称 | 所属系统与用途 | 当前代码或协议位置 | 不得混同 |
| --- | --- | --- | --- |
| 管理访问令牌（PAT） | 上游站点签发给用户的管理凭据；查询余额、管理调用密钥等，具体能力由上游鉴权决定 | 账号配置中的 `access_token`；`auth: "token"`；`TokenAccountItem` / `NewapiAccountItem` | 不是 sk-key，也不是本管理器的登录令牌 |
| 调用密钥（sk-key） | 上游用户创建的模型调用凭据，可附带额度、有效期、模型、IP 和分组限制 | 上游 `/api/token/` 返回的记录；前端 `ApiKey.key`；本地 `/api/keys/*` 管理的对象 | 上游也称“调用令牌 / API Token”；不是账号配置中的 PAT |
| 上游登录会话 | 用户登录上游后取得的认证状态；旧站点常用 Session Cookie，新版可能使用短期 JWT 与 Refresh Cookie | `cookies`、`api_user`、AgentRouter 会话缓存；新版登录响应的 `access_token` | 登录响应中同名 `access_token` 字段不自动等于 PAT |
| 签到专用凭据（尚未实现接入） | 上游另行签发、明确限定供其签到接口使用的凭据；来源与权限必须由该上游协议确认 | 当前账号模型、存储和请求流程没有此类凭据的独立字段或接入实现 | 不自动映射到现有 `access_token` 或 `cookies`；不是 PAT、sk-key、上游登录会话或 Turnstile 一次性证明 |
| 本管理器登录令牌 | 登录 API Manager 后，由本管理器签发，用于访问本地管理 API | 本地 `/api/login`；浏览器 `auth_token`；`go-backend/internal/auth/` | 不能发给上游当 PAT 或 sk-key 使用 |
| Turnstile 验证令牌 | 浏览器完成验证后取得的一次性证明，用于该次受保护操作 | `turnstile` / `turnstile_token` | 不是登录会话，不是长期访问凭据，不得重放 |
| 图形验证码挑战 | 上游为特定验证场景签发的临时图片及挑战 ID，用户输入图中字码完成验证 | 上游 `captcha_id/captcha_code`；管理器 `challenge_id` 仅定位当前进程中绑定账号的挑战 | 不等于 PAT、上游会话或 Turnstile 证明；答案和挑战不作为长期凭据保存 |
| OCR 服务密钥 | 本管理器配置的本地识别服务共享密钥，只授权图片识别请求 | `CAPTCHA_OCR_TOKEN`，独立于 `CAPTCHA_OCR_URL` | 不是上游 PAT、调用密钥或本管理器登录令牌，不发给上游站点 |
| 站点防护 Cookie | CDN/WAF 对浏览器访问防护层的状态，例如 `cf_clearance` | 原站浏览器 Cookie 或受控浏览器的防护上下文 | 不是上游用户登录 Session，也不替代业务 Turnstile 令牌或 PAT |
| 网关访问密钥（规划中） | 将来由本项目签发给模型客户端，用于访问本项目的聚合转发入口 | 尚未实现 | 必须与上游 sk-key、上游 PAT 分开建模 |

补充约定：

- `Authorization: Bearer ...` 只是承载方式；PAT、模型调用凭据、会话 JWT 都可能使用它。不能凭请求头判断凭据种类。
- Cookie 同样只是承载方式。浏览器通过防护页获得的 Cookie 与上游登录 Session 需要分别处理，不能因为有 `cf_clearance` 就判定账号已登录或业务验证已完成。
- `sk-` 是常见调用密钥前缀，不是可靠的权限检测规则；不能仅凭字符串形状或字段名推断授权。以凭据来源、声明用途和上游接口鉴权为准。
- 模型计费中的 **token 数** 是计量单位，不是任何一种认证凭据。
- 旧界面的“Token 账号”表示采用 PAT 认证的上游账号；“密钥页”管理的是该账号拥有的 sk-key。一个上游账号可以有多枚 sk-key。
- 部分上游允许 sk-key 查询该密钥自身的用量或日志，这种有限能力不等于账号级管理权限，不能据此把它当成 PAT。
- `user_id` / `api_user` 是上游用户标识，站点的 `api_user_key` 是用户标识请求头名称；它们不是密钥。
- 脱敏值不能用于模型调用或当作完整密钥导出。明文未取得时保留明确的缺失/脱敏状态。

新文档和新字段优先使用 `management_pat`、`inference_key`、`manager_session_token`、`upstream_session`、`turnstile_token` 等明确名称。现有 JSON 字段、路由与类型名称属于兼容契约，本次术语整理不触发批量重命名或数据迁移。

### 2.1 同名路径必须先分清本地与上游

| 服务与接口 | 凭据/用途 |
| --- | --- |
| 本管理器 `POST /api/keys/list` | 前端携带本管理器登录令牌；后端按账号配置使用 PAT 或上游会话查询 sk-key |
| 上游 `GET /api/token/` | 列出该上游账号的 sk-key 记录；使用上游用户管理鉴权，例如 PAT |
| 上游 `POST /api/token/:id/key`、`POST /api/token/batch/keys` | 读取指定调用密钥的明文，受上游权限和限流约束；不是生成 PAT |
| 上游 `PUT /api/token/` | 修改调用密钥的属性；不能据此修改管理 PAT |
| 上游 `/v1/chat/completions` 等模型接口 | 使用调用密钥；仅为上游接口示例，本管理器当前尚不提供这类转发 |
| 上游 `GET /api/user/token/status` | 当前主分支中查询 PAT 状态；旧站点未必提供 |
| 上游 `GET` 或 `POST /api/user/token` | 当前主分支中生成新 PAT，具有写入副作用，需要安全验证；不得用于只读探测 |
| 上游 `DELETE /api/user/token` | 撤销 PAT，不能与删除某枚 sk-key 混淆 |

本地 `/api/token/accounts` 中的 `token` 指旧 PAT 账号配置桶；上游 `/api/token/` 中的 `token` 指调用密钥资源。讨论路由时标明“本管理器”或“上游”。

### 2.2 什么时候需要登录

通用 New API 账号配置有效 PAT 时，当前实现直接携带 PAT 查询，无需先调用登录接口。统一认证管理入口会按站点协议核验身份。PAT 不进行登录或通用续期；New API Cookie 不会自动转换成其他认证，AnyRouter Cookie 仍使用其专用续期和身份校验流程。账密型 AgentRouter 需要换取或复用上游会话；旧 AnyRouter 路径还可能做 WAF 验证预热。不要概括为“查密钥必须登录”。

PAT 不保证具有上游面板会话的全部能力。核对的 New API 主分支中，改密码、注销账号、重新生成 2FA 备用码、生成/撤销 PAT、部分 Passkey 操作依赖会话和安全验证；Passkey 还受浏览器域名约束。不同站点和版本需要分别核对能力。

Go 站点认证管理支持 Sub2API 邮箱/密码登录、站点原生 TOTP 和自动续期。直接 API 登录遇到浏览器验证码时，可打开隔离的本机 Chromium 窗口。管理器仅捕获配置站点的登录及 `/api/v1/auth/me` 响应，核对身份后保存 JWT 对，不向页面返回令牌，也不要求手工复制 refresh token。Turnstile、滑块和选图挑战需要用户在原站处理。New API PAT/Cookie 不需要登录；无 refresh token 的静态 Sub2API JWT 无法自动续期。

Sub2API 登录页面提供 4–8 位字母数字图形验证码时，管理器可把验证码图片发送给已配置的本机 OCR 服务。高置信度候选会在隔离浏览器内自动填写并单次提交，低置信度候选只填入供人工核对；不确定时不自动重试。此流程不适用于 Turnstile、滑块或选图挑战。

当前账号模型仍要求 PAT 搭配用户 ID，Cookie 搭配 `api_user`，请求使用站点配置的用户头。上游主分支已简化部分鉴权，并不意味着可以直接删除本项目的兼容字段。上游依据见 [鉴权文档](https://github.com/QuantumNous/new-api/blob/a5bf940220604e5b9d150e2338bf6528dfbb8be4/docs/authentication.md)和 [路由定义](https://github.com/QuantumNous/new-api/blob/a5bf940220604e5b9d150e2338bf6528dfbb8be4/router/api-router.go)。

### 2.3 账号配置输出与调用密钥复制

账号页的 JSON 模式用于编辑和往返保存账号配置，`serializeAccountsToJson` 会保留 PAT、Cookie 和账密字段；可视化列表中的 `maskToken` 只是显示遮蔽，不能据此宣称 JSON 配置已经脱敏。当前没有独立的账号配置脱敏导出实现。对外分享的诊断资料需要另行移除凭据，不能直接把可恢复的账号配置当成诊断导出。

密钥页复制的是上游 sk-key，`buildKeyText` 会跳过 `masked` 或空值，只输出已取得的完整调用密钥，并统计跳过数量。这与账号配置序列化是两个功能；调用密钥的脱敏状态不表示其所属账号的 PAT 或会话也已经脱敏。

Go 工作树于 2026-12-03 增加按账号选择分组创建调用密钥的能力。**可绑定分组**取自当前账号的上游分组目录。New API 用字符串组键，空组键表示继承账号分组。Sub2API 用数字 `group_id`，省略或传 `null` 表示不绑定。报价倍率和历史密钥的分组只供展示。创建是否已确认、列表是否已刷新、是否已取得可复制的明文，是三个独立结果。上游写入结果未知时，密钥页提供只读核对入口。实现、接口兼容和离线验收见[分组与调用密钥交付报告](docs/reviews/go-management/20261203-key-groups.md)。

## 3. 核心领域术语

### 综合站点中心扩展（2026-11-08，已部署）

Go 工作树已实现同时支持 New API 与 Sub2API 的站点中心，沿用账号、余额、调用密钥、用量及支持站点的签到；通过离线验证后按用户授权部署到 `http://127.0.0.1:8003/sites`，保留原管理账密、数据和自动任务设置。实现范围见 [实施记录](docs/site-center-implementation.md) 与 [交付报告](docs/reviews/site-center/20261108/report.md)，生产版本、备份与实际浏览器验证见 [部署记录](docs/reviews/site-center/20261108-deployment/report.md)。新增定义如下。

- **站点系统 `system`**：上游管理协议族，`newapi` 或 `sub2api`；旧站点省略时按 `newapi` 处理。与公益/付费分区、认证方式、签到方式分别建模。
- **Sub2API 上游会话 `upstream_session_token`**：用户登录该上游面板得到的会话 JWT，供该站管理接口使用；不映射到 New API PAT 的 `access_token`，也不是模型调用密钥。`auth: session` 配置已有会话，`auth: password` 使用该站邮箱/密码换取短期会话。`upstream_refresh_token` 是 Sub2API 明确签发的会话续期凭据，`upstream_session_expires_at` 记录访问会话过期时间；二者只与 Sub2API 会话配对，不映射到 PAT 或模型调用密钥。需要验证码/2FA 时仍在原站完成。
- **逐站签到入口 `checkin_url`**：在浏览器打开的原站签到页面，配合 `checkin_provider: manual`。站点中心可以从 Sub2API 公开菜单发现同源页面，用户也可以手填或修改。New API 通过公开状态声明内置签到能力。未发现入口不等于站点没有签到，发现页面也不代表账号今日已签。
- **用户确认签到**：用户在原站完成后，针对具体账号和当日进行确认；保存来源为用户确认。打开链接不代表成功，此记录不冒充上游接口核验或自动签到结果。

Hubway 每日福利（2026-11-10，历史 Go 工作树实现；2026-11-27 已按用户要求回退）：专用签到 provider、请求头、站点预设、UI 入口和专用测试已从当前 Go 工作树移除。通用 Sub2API 管理、账密登录、JWT 会话缓存与身份核验保留。遗留 `checkin_provider: hubway` 不会在保存站点清单时静默改写，后端拒绝该配置；维护者可通过站点签到设置显式改为 `manual` 并配置原站签到页面，或改为 `none` 关闭签到。2026-11-27 对工作树及已配置的数据目录只读检查未发现此类站点；本次未改动本机 8003 服务。原实现记录见 [Hubway 接入记录](docs/reviews/go-management/20261110-hubway/report.md)，其内容仅描述当时历史实现，不代表当前代码能力。

统一站点认证管理与 All API Hub 备份导入（2026-11-27，Go 工作树实现；2026-11-28 补齐后台续期及 Sub2API 两步登录）：账号管理页提供跨 New API PAT/Cookie、AgentRouter 账密和 Sub2API 账密/JWT 会话的认证核验与适配器续期入口。会话状态不回传凭据；上游身份可核验时必须与账号身份匹配。Sub2API TOTP 登录由管理器收集 6 位验证码，临时挑战令牌只保留在 Go 进程，成功后核验身份并原子保存 JWT/refresh-token 对；Cloudflare/浏览器型验证码仍需站点浏览器交互，系统不会猜测或重放挑战。Sub2API refresh JWT 账号由 Go 服务常驻调度器每分钟扫描；已知 JWT `exp` 或保存过期时间距到期两分钟内时主动刷新。没有已知过期时间时每十五分钟核验 `/api/v1/auth/me`，仅收到明确认证拒绝后才使用 refresh token。轮换后的 JWT 先核对身份再持久化，结果不明时不重放旧 refresh token；认证管理页展示自动续期状态。只有 `upstream_refresh_token` 完整配置的 Sub2API 会话参加后台自动续期，静态会话和无 refresh token 的账号不能自动续期。自动续期随 Go 服务启动，即使关闭每日签到/用量任务也会运行。All API Hub 备份导入先按 V1–V4 envelope 和 V4 `schemaVersion` 解析，再预览有效、无效、未知和重复记录。仅 `site_type: new-api` 的管理 PAT/Cookie 与 `site_type: sub2api` 的访问 JWT+刷新会话可映射；其他类型明确跳过。默认仅新增账号，替换重复凭据须选择 `replace_matching`，站点和账号采用合并写入，不替换整桶。备份解析与续期协议依据 [All API Hub 版本契约](https://github.com/qixing-jk/all-api-hub/blob/main/src/services/importExport/backupCodec.ts)、[账号导出结构](https://github.com/qixing-jk/all-api-hub/blob/main/src/features/ImportExport/utils.ts)及 [Sub2API 会话轮换实现](https://github.com/qixing-jk/all-api-hub/blob/main/src/services/apiService/sub2api/auth/tokenRefresh.ts)。

Sub2API 的余额按 USD 保存，累计用量取上游 `total_actual_cost`，不将标准计费或充值差额充当实际消耗；仍以观测快照产生本地历史。第三方站点保留日志的范围会影响其累计值，不能把它当作发票或永久账本。

站点中心支持从网址识别系统，连接账号后按当前身份读取余额、可绑定分组及目录倍率、已有调用密钥数量和模型报价。某一项不可读时保留其他观测。仅统计密钥时不补取明文。Sub2API 账密沿用已核验的面板会话流程；New API 普通登录可接入返回用户 ID 与会话 Cookie 的版本，核对用户信息后仅保存 Cookie 账号。其他已支持的 New API 管理 PAT、Cookie 可继续手动接入。分组目录可以公布倍率但没有模型单价，此时单价保持未知。

Sub2API 账号概况还用本次列表中首枚启用、未过期且已经提供完整值的调用密钥读取该 Key 的计费与可见模型。**Key 有效倍率**是计费接口返回的该 Key 当前 token 计费倍率，可以反映账号覆盖与高峰规则。它和可绑定分组的目录倍率分别展示。可见模型只反映所选 Key 能看到的清单，逐模型单价仍由模型广场或渠道报价提供。探测只对配置站点的固定 GET 路径发送调用密钥，不补取明文，不将密钥写入概况响应。模型清单查询可能刷新上游记录的密钥最近使用时间。

站点价格展示（2026-11-08，已实现并部署）：**模型基础价格**是站点返回的计费单价；**分组价格**为该单价乘该分组适用倍率，账号专属倍率存在时替代默认倍率。两者均不是充值折扣后的现金成本，也不是最终账单。Token 单价统一显示 USD / 百万 token，按次或图片计费另标单位；缺失值表示未提供，零值只在上游明确给出时显示。阶梯、分时、独立图片倍率分别处理，未知动态计费不按普通单价推算。公开报价与所选账号可见报价必须区分。站点中心与签到页的停用站点均移至底部折叠区；该折叠只整理停用对象的展示，不改变停用语义。来源与价格边界见 [价格交付记录](docs/reviews/site-center/20261108-pricing/report.md)，签到页改动见 [签到停用栏目记录](docs/reviews/site-center/20261108-checkin-fold/report.md)。

| 术语 | 项目内的含义 | 边界与注意点 |
| --- | --- | --- |
| 站点 `site` | 一个可接入的上游服务部署，由站点 ID、域名、协议配置等描述 | `NewapiSite.id` 用于寻址；`label` 是展示名；当前 AnyRouter/AgentRouter 仍有专用配置与流程 |
| 账号 `account` | 用户在某个上游站点的身份，以及本地保存的接入记录 | 同名账号可出现在不同站点；不能用展示名作为全局身份；认证方式不是站点类型 |
| 上游适配器 `provider` | 封装一个上游协议族或专用站点的 HTTP、认证、字段和错误处理 | `backend/providers/newapi.py` 可服务多个站点；适配器与站点不是一对一；部分旧字段也用 `provider` 表示站点归属或展示标签，需按字段上下文解释 |
| 账号认证方式 `auth` | 上游用户的认证方式：New API 站点使用 `token`（管理 PAT）或 `cookie`；Sub2API 站点使用 `session`（JWT 会话）或 `password`（邮箱/密码换会话）；AgentRouter 兼容账号使用登录账密 | 同一个上游用户可能有多种接入记录；`upstream_refresh_token` 是 Sub2API 会话续期凭据，不改变 `auth: session`，也不是 PAT 或调用密钥 |
| 账号引用 `ref` / `_ref` | 当前 API 定位一条本地账号记录的兼容协议 | `token:i`、`cookie:i`、`login:i`、`site:site_id:i`；`i` 为桶内数组下标，不是稳定账号 ID |
| 账号身份 `identity` | 当前通用站点模型取 `user_id` 或 `api_user` | 必须结合站点与认证上下文使用；同名但身份变化不能继承原签到成功或密钥缓存 |
| 旧账号 `Handle` | 当前界面对旧 AnyRouter Token/Cookie 配置桶的兼容分组名称 | 不是新的上游协议，也不是所有 New API 站点的总称 |
| 公益/付费 `tier` | 对站点额度来源的分类：`public` / `paid` | 用于展示、筛选和统计；不表示匿名访问权限，也不改变凭据类型 |
| 签到 `checkin` | 向上游执行该站点支持的签到动作 | 能力依站点而异；AgentRouter 的登录可能附带签到副作用 |
| 签到状态 `checkin_state` | 某类账号或某站点的一轮运行与各账号结果 | 包含日期、运行状态、结果、进度和日志；磁盘状态文件不是仍在执行的任务 |
| 同步 `sync` | 核对已有的上游状态并更新本地观测/快照 | 签到同步与执行签到是不同动作；不能因接口为 POST 就断定它会向上游签到 |
| 用量 `usage` | 按日期、站点归属、账号记录的余额与累计已用量观测 | 当前主要由观测快照推导，不是逐次模型调用日志，也不是发票或精确流水 |
| 健康 `health` | 最近一次账号余额查询的结果、时间和出口等事实，以及前端推导的展示状态 | 不是永久可用性结论，也不证明任意 sk-key/模型调用可用 |
| 余额 `quota` | 本项目查询结果中的剩余额度，通常已由适配器按站点规则换算 | 与上游原始整数额度分清；避免二次换算 |
| 累计已用 `used` | 上游报告的累计消耗，经适配器按契约转换 | 不是“今日用量”本身 |
| 当日基线 `used0` | 当天首次观测时确定的累计已用量基线 | 后续刷新或批量落盘不能覆盖它；今日用量不能简单按余额差计算 |
| 快照 `snapshot` | 某次或某日的已观测数据副本 | 必须保留时间与归属；不等于实时上游状态 |
| 缓存 `cache` | 为复用已有结果而保留的数据与其有效性策略 | 现有内存、JSON 和前端缓存均已存在；SQLite 的引入不会自动减少上游请求 |
| 刷新 `refresh` | 按具体接口约定重新观测数据 | 密钥列表刷新可绕过列表缓存并复用已知明文值；不是通用的强制登录指令 |
| 停用 `disabled` | 当前通用站点或账号不参加查询、签到、健康检查和对应总览统计 | 旧专用账号尚非统一字段实现；不要假定所有账号类型已经支持同样开关 |
| 隐藏 `hidden` / 可见性 | 规划中的界面显示偏好 | 具体范围见提议 ADR；不是当前已实现字段，不得擅自解释成删除或停用 |
| 渠道 `channel` | 未来聚合网关使用的转发目标及其调用凭据/模型配置 | 一个站点账号可提供多个调用密钥；当前项目没有完整渠道/转发模块 |

账号页停用排序补充（2026-11-08，已部署）：账号管理现将启用账号显示在上方，停用站点及账号默认收起在底部；筛选和金额排序不混组，全选按各表格范围处理，收起停用栏目时清除其中选择。原配置及账号引用不变，详见 [账号页排序修正记录](docs/reviews/site-center/20261108-account-order/report.md)。

### 3.1 归属与兼容键

当前用量键为 `usage_key(provider, name)` 生成的 `<归属>:<账号名>`。实际新写入使用 `anyrouter:<name>`、`agentrouter:<name>` 或 `<site_id>:<name>`。不要把历史文档中的抽象 `provider:` 直接当成所有站点的字面前缀。

`ref` 是记录定位，`identity` 是上游用户标识，用量键是历史记账索引，三者不可互换。现有去重也有各桶自己的规则；引入稳定 ID 时必须显式迁移并对账，不能只换显示字段或全局字符串替换。

### 3.2 站点配置与协议流程

**HTTP 形状差异**指请求路径、请求头、响应字段映射等协议表面差异；只有当前适配器已经实现并明确消费的部分，才能由站点配置表达。当前 `NewapiSite` 可配置域名、用户信息/签到/状态路径、用户标识请求头名称与额度换算单位；HTTP 方法、响应字段映射和重试策略仍写在 provider 中，没有任意请求模板或流程脚本配置能力。

**协议控制流差异**指会改变认证、请求顺序、验证交换、重试或结果确认方式的差异，例如先登录换会话、使用独立签到凭据或一次性验证证明。此类逻辑由 `backend/providers/` 承载，业务编排消费适配结果；改路径不能自动获得这些能力。具体边界与新增能力的触发条件见 [ADR 0007](docs/adr/0007-provider-protocol-boundaries.md)。

## 4. 状态词的精确定义

以下五项是当前账号签到结果枚举；`running` 是批次运行字段，不是第六个账号结果状态。

| 账号 `status` | 统一解释 |
| --- | --- |
| `pending` | 尚无已完成结果，通常待执行；不能显示为成功 |
| `signed` | 本次签到已确认成功 |
| `already` | 已确认当日此前已签到；展示上属于已完成 |
| `failed` | 本次尝试记录失败及原因；不等于账号已封禁，也不自动证明上游未执行 |
| `manual` | 需要用户参与浏览器验证；当前主要用于 Turnstile，不作为普通失败 |

**`status: "manual"` 是“需浏览器验证”；`trigger: "manual"` 是“用户手动触发”。** 用户手动点击后可以得到 `signed`，自动任务也可以得到 `manual`。`mode: fast/slow` 又是执行策略，不能与这两个字段混用。

补充状态约定：

- `signed` 和 `already` 均属于已完成；解释“今日”时必须核对记录日期、站点与账号身份。
- 批次 `done` 是已处理数量，不是成功数量。旧 AnyRouter/AgentRouter 状态响应计入 `signed`、`already`、`failed`；通用站点还计入已转为 `manual` 的账号。因此 `done == total` 或 `running == false` 均不能证明全部签到成功。
- 前端 `isCheckedStatus` 仅将 `signed`、`already` 认作已签到；签到中心还核对记录日期。状态响应中的聚合 `signed` 数量包括这两类账号，不能误解为只统计枚举值 `signed`。`manual` 只表示本轮自动处理已移交验证，仍未确认签到成功。
- 验证框变绿只表示获得浏览器验证结果，不等于签到请求已成功。
- 同日同身份的明确成功，不被后续核对超时、读取失败或延迟降级；跨日或换身份不能沿用。
- “结果未知”描述请求可能已执行但响应不可确认的情况。先核对再决定是否重试；当前持久化账号状态没有独立 `unknown` 枚举，不要凭规划文本直接新增协议字段。
- 服务重启时恢复历史结果，但 `running/task/current/next_at` 等运行标记需复位；任务句柄不持久化。

健康展示另有 `healthy/warning/error/unknown`：分别表示最近查询成功、被拒/限流等警示、网络或服务端错误、尚无可用观测。失败原因中的 `reason: unknown` 只是原因未分类。健康的 `unknown`、原因的 `unknown` 与签到结果未知不能混为一个状态机。

## 5. 事实来源与维护规则

| 核对对象 | 首选代码/文档 |
| --- | --- |
| 站点、账号、认证字段 | [后端模型](backend/models/__init__.py)、[前端类型](frontend/src/types/index.ts) |
| PAT/Cookie 请求头与上游适配 | [通用 New API 适配器](backend/providers/newapi.py)、[其他适配器](backend/providers/) |
| 本管理器登录 | [鉴权服务](backend/services/auth.py)、[前端 API 客户端](frontend/src/shared/api/client.ts) |
| 密钥查询与会话解析 | [密钥服务](backend/services/keys.py)中的 `resolve_key_ctx`、`list_account_keys`、`reveal_key_values`；入口 `balance_server.py` 只保留兼容转发名 |
| 账号配置输出与调用密钥复制 | [账号 JSON 转换](frontend/src/features/accounts/account-json.ts)、[账号列表遮蔽](frontend/src/features/accounts/account-format.ts)、[调用密钥复制](frontend/src/features/keys/key-format.ts) |
| 账号引用与去重 | [引用协议](frontend/src/shared/lib/account-ref.ts)、[纯定位仓储](backend/repositories/ref.py)、[去重规则](frontend/src/features/accounts/account-dedupe.ts) |
| 签到状态与成功保留 | [状态服务](backend/services/checkin_state.py)、[签到编排](backend/checkin.py)、[前端状态解释](frontend/src/features/checkin/checkin-format.ts)、[浏览器结果合并](frontend/src/features/checkin/checkin-results.ts) |
| 用量与健康 | [用量服务](backend/services/usage.py)、[健康记录](backend/services/health.py)、[用量调度与快照](backend/usage_schedule.py)、[健康展示](frontend/src/shared/lib/site-health.ts) |
| 应用组装与依赖注入 | [应用工厂](backend/app.py)、[组合入口](balance_server.py) |
| 上游会话与共享缓存 | [上游资源层](backend/upstream.py)、[HTTP 与会话池](backend/infra/http.py)、[线程池](backend/infra/pool.py) |
| 当前重构范围与结论 | [Python 拆分验收规格](docs/acceptance/python-refactor.md)、[独立复验](docs/reviews/deepseek-python-refactor-remediation-independent-review.md)、[后续修复方案](docs/reviews/deepseek-python-refactor-followup-remediation-plan.md)、[逐阶段报告](docs/reports/)、[重构记录](REFACTOR_NOTES.md)；R08 原通过声明保留为历史 |
| 决策与未来工作 | [ADR 索引](docs/adr/README.md)、[开发执行方案](docs/development-plan.md)、[路线图与状态](docs/development-roadmap-go-sqlite.md) |

新增术语或改变含义时，先更新本文件；ADR 引用定义并说明取舍，其他文档链接到这里。旧字段中的歧义保留映射说明，接口改名另行处理兼容性。

ADR 的“已采纳”表示决策状态，不自动表示功能已经实现；“提议”不能写入现状描述。规划讨论仅更新文档，用户明确启动实现后再修改代码或构建产物。
