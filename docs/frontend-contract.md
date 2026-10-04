# 前端功能契约（重构验收基准）

领域术语统一见 [CONTEXT.md](../CONTEXT.md)，决策状态见 [ADR 索引](adr/README.md)。本文包含历史契约快照，路由数量和行号对应整理时的版本，当前行为需以代码和测试核对；界面中的旧 Token 标签与调用密钥的区别按统一术语解释。

> 重构后功能一个都不能丢，本文是验收基准。
> 来源：完整读取 `templates/index.html`(3855行)、`balance_server.py`(4335行)、
> `tests/test_site_frontend.mjs`(445行) 后逐项整理，行号对应整理时的版本。
>
> 整理日期：2026-08-26

## 2026-10-03：签到中心增量契约

UX-03 已交付，见[设计与验收](reviews/checkin-ui/20261003/report.md)。以下章节保留历史快照；固定平台卡片及“筛选未接通”的历史描述已由新页面取代。

- 站点列表按实际账号配置显示；Handle 的 Cookie/PAT 归入同一站点行。启用账号的今日概览独立于搜索和筛选，旧日期记录不计今日完成，停用对象不计入。
- 站点账号和状态独立读取，局部错误可重试；运行中轮询、展开详情、日志、间隔设置与手动操作保留。
- Cookie 后台签到使用 `/api/anyrouter/checkin/start`；`/api/checkin` 仍是需要 accounts 请求体的旧批量接口。PAT 手动签到使用 `/api/token/checkin`，结果只在本次页面保留。
- 自动开关使用 `anyrouter_auto` / `agentrouter_auto` / `<site_id>_auto`，间隔使用 `agentrouter_gap_min/max`；成功保存后更新本地视图，失败保留可回读的旧设置。
- 通用站点批量签到先核对同一身份的当日结果，未知结果留待核对。需要浏览器验证时由用户继续，已有验证窗口不会被另一站点的准备请求替换。
- 原站入口、内嵌验证与脚本回退继续存在；新增页面没有接入 M3 的 Playwright 原站任务服务。

---

## 一、后端 API 全清单

共 **47 个路由** + 1 个鉴权中间件（`:106`）+ 1 个 startup 钩子（`:4210`）。
全部是 `@app.get` / `@app.post`，**无 put/delete**。

图例：✅ 前端有调用 ｜ ⛔ 端点存在但**前端从未调用**

### 认证（中间件白名单内，无需 Bearer）

| 方法 路径 | 行 | 用途 | 请求 | 响应 | |
|---|---|---|---|---|---|
| POST `/api/login` | 75 | 登录换 token（30 天） | `{username,password}` | `{success,token}` | ✅ |
| POST `/api/logout` | 84 | 吊销 token | — | `{success}` | ⛔ |
| GET `/api/check-auth` | 93 | 校验 token | — | `{authenticated}` | ✅ |

中间件（`:106`）：除白名单外所有 `/api/*` 强制 `Authorization: Bearer`，否则 401。

### 配置与预热

| GET/POST `/api/config` | 2009/2021 | 读写 saved_config.json | POST 任意 dict，前端固定发 `{accounts,email,monitor}` | `{success,data}` | ✅ |
| GET `/api/waf/warmup` | 509 | 预热阿里云 WAF cookie | — | `{success,message}` | ✅ |

### AnyRouter · Cookie 方式

| POST `/api/query` | 2031 | 批量查余额 | `{accounts:[{name,cookies:{session},api_user}]}` | `{success,results,summary}` | ✅ |
| POST `/api/checkin` | 2062 | 批量签到 | 同上 | `{success,results,summary}` | ⛔ 被 anyrouter/checkin/start 取代 |

### AnyRouter · Access Token 方式

| GET/POST `/api/token/accounts` | 2095/2105 | 读写 new_accounts_config.json | `{accounts:[{name,access_token,user_id,provider}]}` | — | ✅ |
| POST `/api/token/query` | 2119 | 批量查余额 | `{accounts?}` 不传则读文件 | `{success,results,summary}` | ✅ |
| POST `/api/token/checkin` | 2159 | 批量签到 | 同上 | `{success,results,summary}` | ⛔ **UI 无按钮，见缺口 #2** |

### AgentRouter（账号密码）

| GET/POST `/api/login-accounts/accounts` | 2201/2208 | 读写 agentrouter_accounts.json | `{accounts:[{name,username,password}]}` | — | ✅ |
| POST `/api/login-accounts/query` | 2222 | 旧式顺序查询 | — | — | ⛔ 被 balances 取代 |
| GET `/api/login-accounts/balances` | 2836 | 查余额（出口 IP 轮换绕 WAF）`?live=&names=` | — | `{success,results,summary}` | ✅ |
| POST `/api/login-accounts/checkin/fast` | 2249 | 一键全签（~1-2 分钟，已签跳过） | — | `{success,summary{total,new_signed,already,failed,aborted},status}` | ✅ |
| POST `/api/login-accounts/checkin/start` | 2348 | 缓慢签到（随机顺序+间隔） | — | `{success,message,status}` | ✅ |
| POST `/api/login-accounts/checkin/stop` | 2362 | 停止缓慢签到 | — | `{success,message}` | ✅ |
| GET `/api/login-accounts/checkin/status` | 2410 | 签到进度 | — | `{success,status}` | ✅ |

### 自动签到开关

| GET/POST `/api/checkin/settings` | 2428/2434 | 读写开关（含各站点 `<id>_auto`） | `{anyrouter_auto?,agentrouter_auto?,agentrouter_gap_min?,agentrouter_gap_max?,<site_id>_auto?}` | `{success,settings}` | ✅ |

### AnyRouter 签到 / 续期

| POST `/api/anyrouter/checkin/start` | 2884 | 并发签到 cookie 账号 | — | `{success,message,status}` | ✅ |
| GET `/api/anyrouter/checkin/status` | 2901 | 签到进度 | — | `{success,status}` | ✅ |
| GET `/api/anyrouter/cookie-status` | 2907 | cookie 剩余天数 | — | `{success,accounts}` | ⛔ 前端改本地解码 |
| POST `/api/anyrouter/renew` | 2923 | 续期 session +30 天 | `{names?}` | `{success,results,summary,notice?}` | ✅ |

### 通用 new-api 站点（`{site_id}` 路径参数，加站点零改代码）

> 后续变更（不影响上表的验收结论）：`NewapiSite` 增加了 `tier: 'public' | 'paid'` 字段
> （公益站 / 付费站分区，缺省 `public`），由前端把额度拆成公益、付费两条余额曲线。
> 它只参与统计展示，不改变任何抓取与签到行为，也不影响 `_ref` 寻址协议。
> 见 `shared/lib/site-tier.ts`。

| GET/POST `/api/sites` | 3002/3008 | 站点清单读写 | `{sites:[NewapiSite]}` | `{success,sites}` | ✅ |
| POST `/api/sites/probe` | 3032 | 探测域名是否 new-api | `{domain}` | `{success,info{version,system_name,checkin_enabled,turnstile_check,quota_per_unit}}` | ✅ |
| GET/POST `/api/site/{id}/accounts` | 3067/3076 | 站点账号读写 | `{accounts:[{name,access_token,user_id}]}` | — | ✅ |
| POST `/api/site/{id}/query` | 3090 | 并发查余额 | — | `{success,results,summary}` | ✅ |
| POST `/api/site/{id}/checkin/start` | 3120 | 服务端一键签到 | — | `{success,message,status}` | ✅ |
| GET `/api/site/{id}/turnstile` | 3141 | Turnstile 探测（5 分钟缓存） | — | `{success,turnstile{enabled,site_key,probed}}` | ✅ |
| GET `/api/site/{id}/checkin/status` | 3154 | 签到进度 | — | `{success,status}` | ✅ |
| POST `/api/site/{id}/checkin/sync` | 3163 | 浏览器签到后核对状态+查余额；可带已收到的成功确认 | `{confirmed:[{name,auth,user_id,status,checked_at}]}` | `{success,results,checked_in,total,status}` | ✅ |
| POST `/api/site/{id}/checkin/confirm` | — | 逐账号保存浏览器已收到的成功，不请求上游 | 同 sync 的 confirmed | `{success,status}` | ✅ |
| GET `/api/site/{id}/checkin/info` | 3240 | 只读签到状态与奖励区间 | — | `{success,accounts:[{name,enabled,min_reward,max_reward,checked_in_today,total_checkins,total_reward}]}` | ⛔ |

### 密钥管理

| POST `/api/keys/list` | 3826 | 批量列出/补取全量密钥 | `{refs:[...],refresh?}` | `{success,accounts:[{ref,name,provider,success,keys,total,truncated,warning?,cached?}]}` | ✅ |
| POST `/api/keys/create` | 3854 | 建密钥 | `{ref,name,unlimited_quota?,remain_quota?,expired_time?,group?}` | `{success,account}` | ✅ |
| POST `/api/keys/delete` | 3897 | 删密钥 | `{ref,id}` | `{success,account}` | ✅ |

### 监控

| POST `/api/monitor/start` | 3924 | 启动余额监控 | `{accounts,email{smtp_server,smtp_port,email_user,email_pass,email_to},interval_hours=6,threshold=10}` | `{success,message}` | ✅ |
| POST `/api/monitor/stop` | 3944 | 停止 | — | `{success,message}` | ✅ |
| GET `/api/monitor/status` | 3959 | 状态 | — | `{running,config,last_check,next_check,alerted_accounts,logs}` ⚠️**不带 success 外层** | ✅ |

### 用量统计

| GET `/api/usage/today` | 4284 | 今日用量基线 | — | `{success,date,baseline{"provider:name":used0}}` | ✅ |
| GET `/api/usage/history` | 4315 | **近 90 天历史** | — | `{success,history}` | ✅ |
| POST `/api/usage/snapshot` | 4327 | 手动触发快照 | — | `{success,message}` | ⛔ |

---

## 二、`_ref` 寻址协议（前后端必须严格一致）

```
token:<i>            AnyRouter access_token 账号
cookie:<i>           AnyRouter session cookie 账号
login:<i>            AgentRouter 账号密码账号
site:<site_id>:<i>   通用 new-api 站点账号
```

前端 `resolveRef()`(`index.html:1427`) 与后端 `resolve_key_ctx()`(`balance_server.py:3408`)
是两处独立实现，**格式必须严格一致**。

不用全局下标是为了避免「删站点/删账号后引用错位」——账号卡 / 密钥管理 / 编辑表单
三处共享这一个定位协议。测试对此有两条专门断言。

---

## 三、关键交互行为

### 可视化 ↔ JSON 双模式（`switchTab`, `:1205`）

JSON→可视化：先 `syncFromJsonView()` 解析校验，**失败则拒绝切换**。
可视化→JSON：`syncToJsonView()` 序列化四类账号。

账号界面一级分类为 **AgentRouter / New API 站点 / Handle 旧账号**，二级为认证方式。
AgentRouter 使用账号密码；New API 站点与 Handle 均支持 Token / Cookie。
存储桶与 `_ref` 协议不变，缺省 `auth` 的站点账号仍按 Token 读取。

JSON 数组按字段特征分流：
- 有 `cookies` 且 `provider` 命中已注册站点 id → 该站点 Cookie 账号
- 有 `access_token` 且 `provider` 命中已注册站点 id → 该站点 Token 账号
- 已显式标记 `auth:cookie` 的孤立站点记录 → Handle Cookie，保留来源和凭据
- 有 `access_token`（其它）→ Handle Token
- 有 `username`+`password` → AgentRouter
- 其余 → Handle Cookie

站点 JSON 输出带 `auth`，保留 `disabled`、所有 Cookie 键和身份字段。
**站点被删除后其账号不会丢**：账号文件保留，JSON 记录退回对应 Handle 桶并保留 `provider`。
用量 key 沿用后端真实协议：Handle 为 `anyrouter:名称`，AgentRouter 为 `agentrouter:名称`，
两种站点认证均为 `站点ID:名称`。不迁移旧桶或改写已有历史。

### ID 去重（`dedupeAccounts`, `:1100`）

按 `_acctKey()` 分组：同站点同 `user_id` 算重复；token/cookie 共享 `anyrouter:` 命名空间；
login 按 username；站点账号按 `site_id:auth:identity`，Token 取 `user_id`，Cookie 取 `api_user`。
重复时**优先保留有效期最长的 cookie**，否则保留第一个。confirm 二次确认后持久化。

### 浏览器签到脚本（`buildSiteScript`, `:2606`）— 测试重点覆盖

生成在目标站点 Console 执行的自包含脚本，五条硬约束：

1. **`credentials:'omit'`** — 不能带 session cookie，否则 new-api 鉴权优先信任浏览器登录态，
   导致除当前登录账号外**全部 401**
2. **用站点自己配置的相对路径** — 绝对路径会引入 CORS
3. **sitekey 绝不硬编码** — 来自探测结果，拿不到就自我拒绝，不能拿空值渲染
4. **只用 `createElement`**，不用 innerHTML — 规避 Trusted Types
5. **Turnstile widget 用 `seq`+`settle()` 序号隔离** — 防上一账号超时打断下一账号

另：账号名含引号 / `</script>` 不能破坏脚本（XSS 与语法注入防护）。
`copySiteScript` 会先跑 `checkin/sync` 把今日已签的账号从脚本里剔除（`filterPendingAccounts`）。

内嵌 Turnstile 兑换成功后立即调用 `checkin/confirm`，取消/关闭弹窗时幂等重试；本轮结束的
`checkin/sync` 也携带确认。POST 响应丢失时先只读核对，未知结果显示待核对。
同步结果更新弹窗的账号标签和汇总；同日同身份的明确成功不会被后续 GET 失败或延迟降级。
确认和回写都校验日期、启用状态和账号身份，昨天、无日期、已删除或被替换账号的成功不复用。

### 密钥分区与刷新

侧栏「密钥」只展开/收起「公益」「付费」子入口，`/keys?scope=public|paid` 控制当前分区。
密钥请求、计数、全选、复制、刷新仅限当前分区；站点和账号可以折叠。
所有账号表格共享固定列宽，小屏时表格内部横向滚动。

用户点击刷新时请求带 `refresh:true`，直接展示这次响应（含账号级失败及脱敏提示），
不能再读后端旧缓存把失败覆盖掉。列表请求失败有明确错误与重试入口，不展示为「暂无密钥」。
JSON 复制输出可直接解析的数组，脱敏及空密钥跳过并计数。

上述浏览器脚本只支持 Token 账号。站点 Cookie 正常查询、签到和密钥管理共用服务器的
Cookie 请求头；内嵌 Turnstile 解出的验证结果通过 `POST /api/site/{id}/checkin/cookie`
以 `{name,turnstile}` 提交，由后端取该站点已保存且未禁用的 Cookie 账号兑换一次。
浏览器无法设置跨站 Cookie 头，Cookie 账号不能回退为 Token 脚本。站点若校验出口 IP，
后端出口与浏览器不一致可能导致验证失败，需登录目标站点完成签到。
同步结果带 `auth` 与身份值，两种认证同 ID 的账号分别匹配。

### 一键全签 vs 缓慢签到（互斥）

- **一键全签**（`:2533`）：仅 AgentRouter，服务端轮换出口 IP 分批登录，~1-2 分钟，已签跳过
- **缓慢模式**（`:2503`）：随机顺序，账号间隔 30~60 分钟（可配 1~1440），跑后台可关页面
- 任一运行中点另一个都会被拦截提示「正在运行中」

### 站点 / 账号健康点（`shared/components/health-dot.tsx`）

站点卡片标题行与账号表格行各有一颗存活状态圆点。它和站点身份色点（`shared/lib/site-color.ts`
哈希出的 `--site-N`）、分区点（`site-tier.ts` 的 `--tier-*`）是三件事，**并排出现且互不顶替**：
身份色点答「哪个站」，分区点答「额度从哪来」，健康点答「现在通不通」。

**四色定义**（推导逻辑全在 `shared/lib/site-health.ts`，纯函数、可单测）：

| 后端返回 | 健康态 | 颜色 |
|---|---|---|
| `success: true` | `healthy` | 绿 `bg-checkin-done` |
| `error` 是 `HTTP 4xx`（401/403/404/429） | `warning` | 黄 `bg-checkin-pending` |
| `error` 是 `HTTP 5xx`（500/502/503：源站挂了） | `error` | 红 `bg-checkin-failed` |
| `error` 以 `API 返回失败` 开头（上游 200 但 `success:false`） | `warning` | 黄 |
| `error` 命中网络关键字（`timeout` / `连接` / `failed to connect` …） | `error` | 红 `bg-checkin-failed` |
| 其它 `error`、配置类整站失败（站点不存在 / 无账号 / 重名被拒） | `warning` | 黄 |
| 还没查过（`undefined`） | `unknown` | 灰 |

判定顺序不可颠倒：**先看 `HTTP {状态码}` 前缀，再扫网络关键字**。反过来的话
`HTTP 429: too many requests, timeout` 这类混合文案会被关键字抢走判成红点——它其实是连上了被限流。

状态码内部还要再分一层：**4xx 是「连上了被拒绝 / 限流」，5xx 是「对面服务本身坏了」**。
后者典型就是 Cloudflare 活着、后面源站挂掉返回的 502——请求确实发出去了，但效果上等同连不上，
必须标红，否则一个死掉的站会一直显示成温和的黄色。

网络关键字表按 curl_cffi 的真实异常文案补过（后端会把异常拼成 `{类型名}: {原文}`，
停代理是 `ConnectionError: ... Failed to connect`、解析失败是 `DNSError: ... Could not resolve`），
只按最早约定的 6 个词扫的话，这些「连不上」会被判成黄色。

整站级失败（`{success:false}` + HTTP 200，被 `client.ts` 的 `unwrapEnvelope` 抛成 `ApiError`）
不是网络故障，前端把它按同一套文案规则分流，tooltip 原样展示后端原文（如「同一站点内账号
name 不能重复，请使用唯一名称」），不要显示成网络红点。

**最严重聚合**：站点卡片的点取该站点所有账号里最严重的一颗，严重程度严格是
红 > 黄 > 灰 > 绿（`HEALTH_SEVERITY`）。`unknown` 刻意排在 `healthy` 之上——「有个账号还没查过」
比「有个账号正常」更该被看见；站点没有账号时聚合结果也是灰，不能是绿。tooltip 里的失败原文
（`worstFailureText`）必须取**同一条最严重**的账号，不能取第一条失败——否则会出现红点配
`HTTP 401` 文案的自相矛盾，用户照文案去查 401，红点暗示的却是连不上。

**代理切换置灰**：`onToggleProxy` 成功后该站点的健康必须重置为灰。健康天然与出口绑定
（后端 Turnstile 缓存键就是 `turnstile:{id}:{domain}:{proxy|direct}`），留着上一出口的结论就是错的。

其它约束：

- 健康态只存在组件本地 `useState`，**不落盘**（刷新页面回到灰是可接受的），也**绝不复用**
  `["accounts","site-accounts"]` / `["accounts","site-account-counts"]` 两个 queryKey——
  那两个键存数组和数字，污染会让账号页 `(1 ?? []).entries()` 崩溃
- 账号行的数据源是已有的 `balances`，不新增请求；整站查询被拒的站点其账号行保持灰
- 站点页不做页面加载自动探测，只有点击健康点才重查**对应那一个**站点
- tooltip 只出现状态文案、失败原因原文、上次同步时间，绝不携带 `access_token` 等凭据

### 其它

- **Cookie 续期**（`:2846`）：仅 cookie 类账号，撞站点限流会显示 notice 提示条
- **自动签到开关**：键名 `<provider>_auto`，乐观更新 UI，失败回滚。
  站点开着 Turnstile 时提示文案变琥珀色警告
- **认证**：唯一 localStorage key 是 `auth_token`；`authFetch()`(`:985`) 统一注入 Bearer，
  401 时清 token + 弹登录层。**无 sessionStorage**

---

## 四、必须保留的纯函数（30 项测试直接覆盖）

测试原理：正则抓最大的 `<script>` 块，按函数名+括号计数截取源码，在带最小 DOM 替身的
沙箱里 `new Function` eval——**不起浏览器、不发请求**，只测纯函数逻辑。

| 函数 | 行 | 职责 |
|---|---|---|
| `esc(s)` | 3364 | HTML 转义 |
| `cssId(ref)` | 3361 | `_ref` → 合法 DOM id |
| `tsDate(ts)` / `tsDateTime(ts)` | 3367/3372 | 秒级时间戳格式化，`ts<0` 或空返回 `-`（永不过期） |
| `maskToken(token)` | 1236 | 前 6…后 4 掩码 |
| `sessionDaysLeft` / `cookieExpiryBadge` | 2454/2466 | 本地解码 gorilla cookie 算剩余天数 |
| `resolveRef(ref)` | 1427 | `_ref` → `{arr,idx,type,siteId,save}` |
| `providerAccounts()` | 1245 | 当前 provider 的账号列表（挂 `_ref`） |
| `accentOf(site)` | 1051 | 站点 → 主题色 token（未知回退 orange） |
| `buildKeyText(accounts,format)` | 3552 | 密钥批量复制三种格式，**都带 `sk-` 前缀** |
| `filterPendingAccounts` | 2667 | 按同步结果剔除今日已签账号 |
| `_acctKey` / `_acctTypeLabel` / `_acctId` | 1079/1085/1095 | 去重分组键 / 类型名 / 按类型取 ID |
| `syncToJsonView` / `syncFromJsonView` | 1161/1170 | 四类账号 ↔ JSON 双向序列化 |
| `todayUsedOf` / `getTodayUsed` / `sumTodayUsage` | 1861/1870/2231 | 今日用量（AgentRouter 快照特判返回 null） |

30 项断言分组：站点识别与主题 4 项 / `_ref` 定位 3 项 / JSON 往返 3 项 /
去重分组键 4 项 / 浏览器脚本生成 7 项 / 密钥管理 9 项。

---

## 五、现状缺口（重构决策点，不能默默处理）

| # | 缺口 | 说明 |
|---|---|---|
| 1 | **无登出功能** | `/api/logout` 端点存在，前端从未调用，UI 无入口 |
| 2 | **token 模式 AnyRouter 账号签不了到** | `/api/token/checkin` 存在但无按钮触发；`anyrouterCheckin()` 只处理 cookie 账号；自动签到调度器同样只签 cookie 账号。这类账号**手动自动都签不了，只能查余额** |
| 3 | **筛选框形同虚设** | `#checkinFilter` 切 all/checked/unchecked 只触发重渲染，但 `hasCheckedIn(r)`(`:1877`) **硬编码返回 `null`**（注释写明「暂无法通过 stat API 判断是否已签到」），UI 在但功能未接通 |
| 4 | **`/api/usage/history` 已接入** | 用量页与总览使用近 90 天历史 |
| 5 | `/api/monitor/status` 响应结构不一致 | 唯一不带 `{success:...}` 外层包装的端点 |
| 6 | `keyManagerModal` 不响应 ESC | `:3707` 只监听 monitorModal / siteManagerModal |
| 7 | `/api/anyrouter/cookie-status` 未使用 | 前端本地解码算剩余天数，两边逻辑理论等价但无一致性测试 |
| 8 | 删站点保留数据 | `removeSite()` 只摘 `newapi_sites.json`，账号与签到状态文件保留，重加同 id 站点即恢复——**有意设计，非 bug** |
