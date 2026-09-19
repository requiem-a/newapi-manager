# 将 main 的修复整合进重构版：DeepSeek 执行方案

日期：2026-09-19。状态：已调研，尚未实施合并。

目标：以现有模块化代码为基础，补齐本地 `main` 的全部功能与修复，保留已经完成的性能优化，补上整合所需的回归测试，产出可审查、可回退的整合提交。

本方案默认执行到**重构分支完成整合并通过验收**。将主工作树切换到该提交的命令单列在第 9 节；服务重启、推送、删除工作树和继续完成整个后端重构不在默认执行范围内。

## 1. 固定基线，避免拿错版本

| 对象 | 路径或提交 |
| --- | --- |
| 主工作树 | `C:\Users\ytz\.zcode\workspace\default\newapi-checkin-anx` |
| 重构工作树，即实施目录 | `C:\Users\ytz\.zcode\workspace\default\newapi-checkin-anx-refactor` |
| 主分支 | `main`，`b39d913503c7a2f2b3faa6cc22e581b16503a75d` |
| 重构分支 | `codex/backend-refactor`，`2a47918c6ccf008d16bb25b2cc4725bfe3163096` |
| 共同祖先 | `2e330113b9b76e002050cf577db5a76337ba0cf0` |

本地 `main` 是这次的功能基线，不能用落后的 `fork/main` 替代。两棵树共享 Git 仓库，但配置和运行数据各自独立。

`main` 在共同祖先之后有 4 个提交，均须纳入：

1. `fa2bdeb`：账号分类、站点 Cookie 认证、禁用对象、健康记录等。
2. `e1aa66d`：保留浏览器签到成功结果，调整密钥功能。
3. `949dd50`：公益/付费密钥侧栏范围。
4. `b39d913`：签到状态并发与身份校验、密钥刷新/复制、配置保存等审计修复。

重构分支有 12 个独立提交。`balance_server.py` 当前仍有 3,898 行，已抽出配置、模型、存储、三个 provider、鉴权/签到状态/用量服务；尚未完成全部路由拆分。`backend/api/auth.py` 已存在，但当前应用仍在入口注册鉴权路由，不要在本次整合中再接入一次导致重复路由。

调研时两棵树均无已跟踪文件的未提交改动；均有未跟踪的 `BUG2_PLAN_B.md`、`BUGREPORT.md`、`backend-refactor-plan.md`。本方案是新增文档。保留这些文件，不能用 `git clean` 或批量覆盖来整理目录。

## 2. 已验证的事实与尚未通过的项目

| 检查 | 实测或静态证据 | 对执行的影响 |
| --- | --- | --- |
| Git 合并预演 | `git merge-tree --write-tree codex/backend-refactor main` 仅在入口产生 6 个冲突块 | 这只是文本冲突；不能据此认定其他模块无需更新 |
| main 后端变化 | 32 个顶层函数/类有新增或修改，另有模块级状态和导入变化 | 必须逐项映射到拆分后的归属 |
| 重构版已有回归 | 上一轮在同一提交执行：277 passed、1 skipped；跳过的是手动 WAF 脚本 | 保留这套覆盖；不是整合后的验证结果 |
| 重构版生产代码 Ruff | `ruff check --no-fix backend/ balance_server.py` 通过 | 整合后这两个范围须继续零错误 |
| main 后端离线复核 | 临时源码副本中加入重构版网络守卫：172 passed、2 failed；给两条快照测试补 WAF 替身后 174 passed | 两个失败是漏配网络替身，不可关闭守卫或删测试；产品代码未修改 |
| main 前端 Node 回归 | `node --test tests/*.mjs`：8 个脚本全部通过 | 合并后保留并全部执行 |
| main 全量 ESLint | 2 errors、3 warnings，见第 7 节 | 作为既存基线列出，不能虚报全量 lint 通过 |
| 重构版同步用量持久化 | 隔离副本执行 `site_checkin_sync`，响应成功、内存 1 条，但 `daily_usage.json` 不存在；手工 `usage.flush()` 后才出现 | 必须补调用链持久化测试，不能只断言内存结果 |
| 重构版 90 天裁剪 | 隔离副本预置连续 100 天，再记录今日并 flush，磁盘仍有 101 天 | 必须先补失败用例，再做最小修正 |

两条缺 WAF 替身的测试位于 `tests/test_newapi_sites.py`：

- `test_cookie_snapshot_and_disabled_accounts_are_isolated`
- `test_禁用站点或账号不参与每日快照`

它们调用的 `take_daily_snapshot()` 会先走 `_get_waf_cookies_if_needed()`，仅替换 `newapi_request` 不够。显式用异步替身返回空 Cookie，并保留原有 Cookie/禁用断言。不要为通过测试临时允许访问真实 AnyRouter。

以上研究没有合并分支、修改应用代码、启动真实业务服务或迁移用户数据。持久化复现和 main 后端复核使用 `git archive` 导出的临时源码及虚构凭据。

## 3. 本次修改边界

### 3.1 允许修改

| 范围 | 本次职责 |
| --- | --- |
| `balance_server.py` | 接入 main 新流程，保留兼容包装；补调用链末尾的持久化边界 |
| `backend/models/__init__.py` | 双认证账号、禁用字段、三种新增签到请求模型 |
| `backend/providers/newapi.py` | 认证头、错误分类、带一次性 Turnstile token 的签到 |
| `backend/services/checkin_state.py` | `manual` 骨架及恢复兼容，不重写三种签到策略 |
| `backend/config.py` | 新健康文件路径与数据目录配置一致 |
| 新增 `backend/services/health.py` | 小范围承接 main 的健康记录函数和唯一缓存；不做通用存储框架 |
| `backend/services/usage.py` | 修复已经复现的保留天数问题，保住批量写入语义 |
| 测试及测试配置 | 合并现有测试、修复隔离替换点、增加本方案指定的行为测试 |
| `REFACTOR_NOTES.md`、本方案、必要契约文档 | 记录真实完成状态和验证证据 |

前端采用 `main` 的完整内容，包括 `.tsx`、类型、帮助函数与 Node 测试。此轮不主动改 UI；若集成测试证明需要额外修改，先写清复现和原因，再限于该缺陷。默认要求 `git diff <main基线> -- frontend/` 为空。

### 3.2 保持的边界

- 不把模型、HTTP 协议、用量存储重新搬回大文件；不整文件选择 `ours`/`theirs`，不使用 `-X ours`、`-X theirs` 掩盖差异。
- 不实施旧重构方案里余下的 `create_app`、全量 APIRouter 拆分、共享代理协调器、全局请求预算、跨站并行、请求去重或数据库迁移。
- 不重写 AnyRouter/AgentRouter 的登录、限流、WAF、出口轮换和密钥协议。其记账调用点的 flush 适配属于本次允许范围。
- 不改账号索引、`_ref` 格式、站点 ID、JSON 文件名、自定义文件路径、`provider:name` 用量键、金额换算和 `tier` 口径。
- 不复制任一工作树的 `.env`、真实 `*.json`、备份或日志到另一棵树，不提交凭据，不在测试报告里打印真实配置内容。
- 不停止/重启现有服务，不占用正在使用的端口，不对真实站点签到、创建/删除密钥或操作 Mihomo。
- 不靠删断言、改为宽泛成功、新增 skip/xfail、关闭 lint 规则或移除网络守卫来取得绿色结果。

健康进度本次沿用 main 的可观察行为：查询开始、逐账号完成、查询结束都可读到进度，最终记录可重新加载。main 当前每批约写 `N + 2` 次健康文件，且反复构造结果列表；把它记为后续优化对象。不要把“用量批量写一次”的指标误套到健康记录，更不要在本次暗中引入 500ms 定时器或牺牲进度刷新。

## 4. 按语义迁移，不只处理冲突标记

### 4.1 六个冲突块的处理表

| 冲突位置 | 正确处理 |
| --- | --- |
| 顶部导入 | 保留 `backend.*` 拆分结构；Pydantic 的 `Field`、`model_validator` 放模型模块；Cookie 编码放 provider；入口只导入需要的模型/包装 |
| `_ar_session_key` 后的原模型区 | 保留 `http.session_key(base)`；把 main 模型增量迁到 `backend/models/`，不能把旧整片模型重新贴回来 |
| `_blank_checkin_state` | 入口继续委托 `checkin_state_service.blank_state()`；在服务骨架加入 `manual: 0` |
| `_newapi_headers` | 入口继续委托 `newapi_provider.headers_for()`；在 provider 实现 Token/Cookie 分流 |
| `query_balance_newapi` | 保留包装；把新增 `reason` 与错误分类迁到 provider |
| `sign_in_newapi` | 包装与 provider 同时支持 `turnstile_token: str = ''`，并完整转发第三参数 |

### 4.2 模型与认证

在 `backend/models/__init__.py` 定义唯一版本：

- `NewapiAccountItem`：`auth` 默认 `token`；保留 `access_token`、`user_id`；新增 `cookies`、`api_user`、`disabled=False`、凭据验证及 `identity`。
- `NewapiSite`：新增 `disabled=False`，但保留重构版 `accounts_path()`/`state_path()` 对存储层的调用。不能恢复 main 的 `Path(__file__)` 路径计算。
- `SiteCheckinConfirmation`：`name/auth/user_id/status/checked_at`；`status` 只允许 `signed/already`。
- `SiteCheckinSyncRequest`：`confirmed` 用独立的 `Field(default_factory=list)`；sync 请求体仍允许省略。
- `SiteCookieCheckinRequest`：`name/turnstile`。

入口导入并继续暴露这些名字，使现有 `bs.NewapiAccountItem`、`bs.SiteCheckinSyncRequest` 等调用仍可用。不要留两套同名类。

认证规则：Token 只发 `Authorization` 和站点配置的用户头；Cookie 只发编码后的 `Cookie` 和用户头。残留的另一种凭据不得混发。显式 `auth` 优先，旧站点账号缺失 `auth` 时默认 Token，Cookie 账号的身份取 `api_user`。

### 4.3 Provider 与共享资源

在 `backend/providers/newapi.py` 承接：

1. `headers_for` 使用 `SimpleCookie` 编码，并使用 `account.identity` 和 `site.api_user_key`。
2. 查询错误包含 `reason`：401/403 → `auth_rejected`，429 → `rate_limited`，5xx/网络异常 → `site_down`，HTTP 200 但业务失败 → `api_error`，其他 → `unknown`。
3. 分类函数由 provider 持有；如果保留入口 `_classify_query_error` 名字，只留委托，不能让 provider 反向 import 入口。
4. `sign_in(..., turnstile_token='')`：已有查询参数时追加 `&turnstile=`，无参数时用 `?`，值正确 URL 编码；带 token 的 POST 即使网络异常也只发一次。不带 token 时保留原有重试策略。
5. 先判断 HTTP 状态再识别 `success/已签`；保留 `already_signed` 与 `turnstile_blocked`。

保留 `set_session_getter`、`set_request_sender`、`set_status_cache` 等现有注入点、同一份 `waf_cache`、每线程 Session 复用与取用前清 Cookie，以及代理模式隔离。既要测 provider 本身，也要测经入口包装的请求确实到达同一实现，不能只修包装让模块仍停留在旧语义。

### 4.4 不冲突但必须检查的业务流程

下列函数暂留入口，按 main 的修复语义承接；不趁机另拆整个路由体系：

| 组别 | 函数/状态 | 必须保留 |
| --- | --- | --- |
| 调度与启动 | `daily_checkin_scheduler`、`site_checkin_start`、`run_newapi_checkin`、启动补签路径 | 禁用站点/账号不发上游请求；Turnstile 记 `manual`；同日同身份的成功不降级 |
| 状态筛选 | `_confirmed_checkin`、`_current_checkin_records`、`_recount_checkin`、`_newapi_checkin_status_payload`、`anyrouter_checkin_state` | 日期、认证类型、用户身份匹配；删除/禁用/替换身份后不继承成功；`manual` 及统计口径一致 |
| 浏览器确认 | `_persist_checkin_confirmations`、`site_checkin_confirm` | 先验证整批，幂等保存；无需等待上游；确认时间按现有秒级时间戳处理 |
| Cookie 验证签到 | `site_cookie_checkin` | 使用服务器保存的账号凭据，只兑换一次 token；回写前重检站点/账号；区分新签与已签 |
| 只读核对 | `site_checkin_sync`、`site_checkin_info_all` | GET 失败是未知；先保存已确认成功；返回值与持久化状态一致；await 后重检日期、站点域名与身份 |
| 查询与健康 | `query_site`、`sites_health`、`take_daily_snapshot` | 禁用过滤；逐账号进度；保留错误分类；快照也写健康事实 |
| 统计 | `active_newapi_accounts`、`disabled_usage_keys`、`get_today_usage`、`get_usage_history` | 统计输出过滤禁用对象，但不能为了过滤输出删除历史原始条目 |

不要仅根据 `main...分支` 的文件差异机械复制函数。要同时检查它调用的模型、provider、缓存、持久化行为是否已迁移。

### 4.5 健康记录的归属与路径

新增 `backend/config.py` 中的 `NEWAPI_HEALTH_FILE = DATA_DIR / 'newapi_health.json'`；入口沿用同名兼容引用。`NEWAPI_DATA_DIR` 覆盖必须同时影响账号、状态、用量和健康文件。

建议新增约一个小模块 `backend/services/health.py`，承接 `load_newapi_health`、`save_newapi_health`、`record_site_health` 的实现与唯一缓存。入口保留薄包装和必要的共享字典别名；两边不得各建一份字典。测试改为替换真正持有路径/缓存的模块，并验证入口与服务看到同一份状态。

字段保持 main 的 `time/use_proxy/running/total/results/error`。结果只包含展示需要的事实，不落盘 `access_token`、Cookie、密码、验证码 token。验证清缓存后能读回，而不只检查当前内存。

## 5. 与整合同时完成的两项持久化修复

它们已经在重构版本中复现，是“重构版成为主版本”前必须补齐的正确性问题。用独立后续提交承载，便于区分合并适配与既存缺陷修复。

### 5.1 记账调用链必须有最终提交点

`usage_service.record_account_usage()` 只更新内存。这是性能设计，不能改回每调用一次就写整份历史。要在调用者的业务边界提交：

| 调用者 | 当前重构版 | 应采用的边界 |
| --- | --- | --- |
| `run_newapi_checkin` | 正常批次末尾已有 flush | 保留；补异常/取消时已成功条目的收尾保存 |
| `site_checkin_sync` | 有记账，无 flush | 全部有效结果合并后、正常返回前 flush；不在每账号循环中 flush |
| `login_accounts_balances` | 有记账，无 flush | 一批结果完成后 flush |
| `login_checkin_fast` | 回调中记账，无最终 flush | 轮换批次完成或中止后 flush |
| `run_login_checkin` | 有记账，无 flush | 慢速模式账号之间可等待 30–60 分钟，每个成功账号在进入长等待前持久化，并有退出收尾；不能等数小时后整轮完成 |
| `take_daily_snapshot` | 通过 `save_usage_data` 整批保存 | 保留，检查与已有内存增量合并不会丢条目或重设 `used0` |
| `run_anyrouter_checkin` | 已有 flush，但当前无直接记账调用 | 不把它误当成其他流程的提交保障 |

异常/取消收尾不能只机械添加 `finally: flush()`：如果本轮子任务还能继续写，flush 后仍会遗留脏数据。先收束本轮自己创建的任务，再保存已成功写入的内存结果；取消仍应传播，不吞掉异常，不向失败账号伪造结果。进程内共享用量缓存只有一个所有者，flush 不清空其他批次的成功条目。

当前 `_lifespan` 只有 startup/yield，不能声称正常退出已保证落盘。以最小改动补用量最终 flush，并在会继续记账的受管任务收束后执行；不要扩展成完整应用工厂重构。测试应用退出用假的 startup/任务，不启动真实定时作业。强制结束进程/断电不承诺未提交内存的持久性。

### 5.2 真正裁掉 90 天之外的数据

`backend/services/usage.py` 当前 `_cache.update(_trim(usage_data))` 只覆盖保留项，不删除旧键。原 `test_记账只保留90天` 只生成 31 天，触发不了问题。

先把测试数据改成至少 100 个**有效且连续**的日期，再记录今日。验收：磁盘和重新加载后的内存均只保留最近 90 个日期，最新条目/既有 `used0`/`tier` 完整，最老的日期确实消失。对缓存进行真正的裁剪，注意不要在计算保留内容之前清空与之同一对象的字典。

本修正是恢复已声明的保留策略，不是新增数据迁移，不得在真实文件上试验。

## 6. 测试隔离必须先完成

1. 默认 Python 测试显式排除 `tests/test_waf.py`。该文件安装 Playwright 后会在模块底部直接 `asyncio.run(test())`，收集阶段即可出网，autouse fixture 来不及阻止。将其整理成只在手动执行时启动的脚本，或由 pytest 收集配置排除；不要因为本机缺依赖而认为它天然离线。
2. 在导入应用前提供虚构 `AUTH_USERNAME/AUTH_PASSWORD` 和临时 `NEWAPI_DATA_DIR`。仅在 fixture 里改认证常量发生得太晚：导入入口会读 `.env`，缺密码时可能写 `.env`。推荐从不含真实配置的源码副本运行验收，见第 8 节。
3. 保留网络守卫对 `curl_cffi.Session`、DNS、socket 和本机代理端口的拦截；扩展检查模块级 `curl_cffi.requests.request` 这类入口。保留 Windows `socketpair` 所需的真实回环建连，禁止用空返回冒充成功。
4. `_DATA_FILE_NAMES` 补 `NEWAPI_HEALTH_FILE`，并同时覆盖实际存在的 `AGENTROUTER_SESSION_FILE`（单数）及配置中的 `AGENTROUTER_SESSIONS_FILE`（复数）。当前守卫只列复数，入口使用单数；检查真实路径所有者而非只检查变量名字。
5. 用量测试替换 `backend.services.usage.USAGE_FILE` 并调用 `reset_cache()`；只改 `bs.USAGE_FILE`、给 `bs._usage_cache` 赋值不等于重置新服务缓存。健康服务同理。跨午夜测试需要替换真正读取时钟的服务与入口，不可只改入口时间。
6. HTTP 契约测试用 `TestClient` 发实际请求，替换 startup/上游/数据，关闭后回收本测试创建的任务。业务断言不应被 mock 掉；例如持久化测试不能把 `record_account_usage` 替成空函数。

## 7. 验收矩阵

已有测试是起点，不以“总数够多”或“无冲突”为验收依据。保留两边的有效测试；main 已明确更正的旧行为断言（例如 Turnstile 从失败改为 manual）采用 main 语义，并在变更说明里注明。

| 编号 | 必测场景 | 观察点/现有基础 |
| --- | --- | --- |
| T01 | 旧 Token 记录、新 Cookie 记录、非法 auth/缺凭据、disabled 往返 | `test_backend_models.py`、main 的 `test_cookie_account_roundtrip_and_validation`；实际序列化与读回 |
| T02 | Token 带残留 Cookie、Cookie 带残留 Token，自定义用户头与额度单位 | provider 直接调用和入口包装各测；验证发出的头，不只检查返回成功 |
| T03 | 401/403、429、502、418、HTTP 200 业务失败、网络异常 | `reason` 分类完整，保留重试次数及等待替身 |
| T04 | 带 token 的签到已有 query、特殊字符、网络异常、HTTP 拒绝但正文称成功 | provider 与 Cookie HTTP 入口覆盖；一次性 token 只兑换一次，失败不会重放 |
| T05 | 浏览器确认先落盘，GET 返回 false/失败，重复确认和并发晚失败 | main 的 confirmation/eventual/late_sync/late_server 测试；响应、计数、磁盘记录一致 |
| T06 | 无日期/前一天成功，删除/禁用/换认证或用户身份，await 期间域名变化，跨午夜 | main 的筛选和午夜测试；旧结果不得污染新身份/新一天 |
| T07 | 禁用站点和账号的查询、自动签到、启动补签、同步、info、快照、用量输出 | 上游调用次数为 0；不删除历史文件中的旧条目；账号整表索引不重排 |
| T08 | manual 状态保存、清缓存后恢复、旧状态文件没有 manual | 默认 0，正确恢复历史值；`running/task/current/next_at` 按原有规则复位 |
| T09 | 健康进度、重新加载、错误分类、数据目录覆盖、凭据不泄漏 | `query_site` 在运行中仍有进度；结束为 `running=False`；目标路径在临时数据目录 |
| T10 | 所有第 5 节记账入口完成后模拟重启读取 | 清服务缓存或新解释器重新加载，记录仍在磁盘；特别覆盖 `site_checkin_sync`，不能先由测试手工 flush |
| T11 | 100 个账号批处理、慢速签到、异常/取消/退出收尾 | 对目标用量文件统计真实 writer 调用；正常批次 1 次而非 100 次；慢速按账号检查点；成功条目不丢 |
| T12 | 同账号连续记账、跨站同名、交错批次、跨午夜后才 flush | `used0` 在首次观测时确定；日期在记账时确定；`tier` 和命名空间保留 |
| T13 | 100 天历史裁剪、损坏 JSON 备份失败、未 flush 内存可见 | 裁剪后准确为最新 90 天；备份失败拒绝覆盖；验证磁盘和重新加载结果 |
| T14 | 新增三个路由及 sync 可选请求体，通过真实 HTTP 调用 | 见下表；无认证 401、模型错误 422、业务失败维持 main 的 HTTP/JSON 契约 |
| T15 | 鉴权、密钥、用量和 SPA 旧契约 | 现有 HTTP、keys、usage、AnyRouter/AgentRouter provider 测试继续通过；路由无重复 |
| T16 | 前端全部 Node 脚本、类型检查、构建；ESLint 基线对照 | 8 个既有 Node 脚本都执行；不能只跑旧 HTML 的 `test_site_frontend.mjs` |

必须通过 HTTP 覆盖的新接口：

| 方法与路径 | 关键断言 |
| --- | --- |
| `GET /api/sites/health` | `{success, health}`，无凭据，受鉴权保护 |
| `POST /api/site/{site_id}/checkin/confirm` | 合法 confirmed 真正落盘且不调用上游；同日同身份幂等 |
| `POST /api/site/{site_id}/checkin/cookie` | `{name,turnstile}` 经模型校验并正确传到 provider，区分外层接口成功与内层签到结果 |
| `POST /api/site/{site_id}/checkin/sync` | 省略请求体仍有效；带 confirmed 也有效；不是意外 422/404 |

main 当前有 52 个显式 GET/POST 注册，重构版有 49 个；新增即 health/confirm/cookie 三个。以 `(method, path)` 集合和实际可达性对账；不要为了凑数量注册两套鉴权路由。

前端已确认的 ESLint 基线：

- errors：`accounts-page.tsx:151`、`sites-page.tsx:71`，均为 `react-hooks/set-state-in-effect`。
- warnings：`badge.tsx:36`、`button.tsx:57` 的 `react-refresh/only-export-components`；`sites-page.tsx:29` 的 `react-hooks/exhaustive-deps`。

合并后的前端默认与 main 相同，因此本轮门槛是**不新增诊断，完整披露这些既存项**。若额外修改了相应组件，需另给行为依据和测试；不能通过关闭规则消除报告。Python 应用代码 Ruff 必须通过；新增/实质修改的测试文件也做对应静态检查，既存测试格式问题单列。

## 8. 执行顺序和可复用命令

以下使用 PowerShell。每个外部命令都检查 `$LASTEXITCODE`；PowerShell 的 `$ErrorActionPreference = 'Stop'` 本身不能保证 Git/pytest 失败后停止。

### A. 确认现场，留本地回退引用

```powershell
$mainTree = 'C:\Users\ytz\.zcode\workspace\default\newapi-checkin-anx'
$refactorTree = 'C:\Users\ytz\.zcode\workspace\default\newapi-checkin-anx-refactor'
Set-Location -LiteralPath $refactorTree
git status --short --branch
git -C $mainTree status --short --branch
git rev-parse main codex/backend-refactor
git merge-base main codex/backend-refactor
git worktree list
```

SHA 应与第 1 节一致。若已前进，重新获取增量并更新本方案基线，不回退别人的提交。若有本轮之外的已跟踪改动，先辨明归属，不自动 stash/提交它们。

确认无进行中的 merge/rebase 后创建本地备份引用；若名字已存在，核对其指向，不用 `-f` 覆盖：

```powershell
git branch codex/backup-refactor-before-main-sync-20260919 2a47918c6ccf008d16bb25b2cc4725bfe3163096
git branch codex/backup-main-before-refactor-sync-20260919 b39d913503c7a2f2b3faa6cc22e581b16503a75d
```

这保存代码提交，不备份未跟踪或忽略的运行数据；因此全过程仍须遵守数据边界。

### B. 合并 main 到重构分支，先不提交

```powershell
git merge --no-commit --no-ff b39d913503c7a2f2b3faa6cc22e581b16503a75d
git status --short
git diff --name-only --diff-filter=U
```

这一步因预期冲突退出非零是正常的，应检查具体错误。按第 4 节处理六处冲突、模块增量与自动合并区。不要删除重构模块，不要从 main 整文件覆盖入口。

先整理测试隔离，再运行定向行为测试。已自动合入的前端和主线测试保留；新模型与 provider 测试直接验证模块，HTTP 测试验证装配。暂时保留纯合并之外的持久化问题为单独失败证据。

### C. 验证合并适配，形成整合 merge commit

模型/provider/状态/健康/HTTP/前端的合并测试必须通过，确认两边有效测试没有丢失。第 5 节已复现的既存问题尚未修复时，不宣称最终验收通过，但可在此建立清晰的 merge commit，再用后续提交修复。

显式暂存本轮文件。示意清单应随实际新增测试补全，不使用 `git add .`：

```powershell
git add -- balance_server.py backend/models/__init__.py backend/providers/newapi.py backend/services/checkin_state.py backend/config.py backend/services/health.py
# 逐个加入实际修改/新增的测试、配置和文档；不要漏掉未跟踪的新测试。
git diff --cached --stat
git diff --cached --check
git ls-files -u
```

`git ls-files -u` 必须为空；人工确认所有冲突块已经语义处理。新增文档可纳入提交，但不要把三个既有个人笔记顺手提交。

### D. 用失败用例驱动两项持久化修复

先落实 T10/T11/T13，确认未修复时会失败；再按第 5 节修复最小范围，单独提交。禁止改为每条写盘来使落盘测试通过。完成后执行全量验收。

### E. 验证的是当前候选代码，不是旧 HEAD

建议从**已经审查、无冲突、包含全部本轮代码/测试的索引**导出临时副本。`git archive HEAD` 会漏掉尚未提交的修改，不能据此验收。

```powershell
# 前置：所有本轮代码/测试都已明确暂存；未跟踪清单只剩已知个人文件。
$pythonExe = Join-Path $refactorTree '.venv\Scripts\python.exe'
$candidateTree = (git write-tree).Trim()
if ($LASTEXITCODE -ne 0) { throw '索引不能生成候选快照' }
$verifyRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('newapi-integration-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $verifyRoot | Out-Null
$sourceRoot = Join-Path $verifyRoot 'source'
$dataRoot = Join-Path $verifyRoot 'data'
New-Item -ItemType Directory -Path $dataRoot | Out-Null
git archive --format=zip --output (Join-Path $verifyRoot 'source.zip') $candidateTree
if ($LASTEXITCODE -ne 0) { throw '候选源码导出失败' }
Expand-Archive -LiteralPath (Join-Path $verifyRoot 'source.zip') -DestinationPath $sourceRoot

$savedEnv = @{}
foreach ($name in @('AUTH_USERNAME', 'AUTH_PASSWORD', 'NEWAPI_DATA_DIR', 'PYTHONUTF8')) {
    $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    $env:AUTH_USERNAME = 'offline-test'
    $env:AUTH_PASSWORD = 'offline-placeholder-not-a-real-secret'
    $env:NEWAPI_DATA_DIR = $dataRoot
    $env:PYTHONUTF8 = '1'
    Push-Location -LiteralPath $sourceRoot
    try {
        & $pythonExe -X utf8 -m pytest tests/ -q --ignore=tests/test_waf.py
        if ($LASTEXITCODE -ne 0) { throw 'Python 验收失败' }
        & $pythonExe -m ruff check --no-fix backend/ balance_server.py
        if ($LASTEXITCODE -ne 0) { throw 'Python 静态检查失败' }
        node --test tests/*.mjs
        if ($LASTEXITCODE -ne 0) { throw '前端 Node 回归失败' }
    } finally {
        Pop-Location
    }
} finally {
    foreach ($name in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnv[$name], 'Process')
    }
}
```

副本只含 Git 候选树的文件，无真实 `.env`、账号和历史数据。若需要依赖，使用现有虚拟环境；缺依赖时按 `uv.lock` 用锁定方式准备，不能顺便升级依赖。Node 当前为 v22.22.3，支持现有测试用到的 TypeScript 导入和 `registerHooks`；不要换成不支持这些特性的旧 Node。

前端类型检查与构建使用候选副本的相同源码，按 `frontend/pnpm-lock.yaml` 准备依赖后执行：

```powershell
pnpm --dir (Join-Path $sourceRoot 'frontend') install --frozen-lockfile
if ($LASTEXITCODE -ne 0) { throw '前端锁定依赖安装失败' }
pnpm --dir (Join-Path $sourceRoot 'frontend') build
if ($LASTEXITCODE -ne 0) { throw 'TypeScript/Vite 验收失败' }
pnpm --dir (Join-Path $sourceRoot 'frontend') lint
# lint 当前允许的既存诊断仅限第 7 节。保留输出并逐项比对，不能当作命令成功。
```

本机依赖齐全时可采用受控依赖复用，仍要保证构建源自同一候选代码、产物落在隔离目录。测试或构建后若又修改了源码，原候选树结果不再代表最终版本，必须对受影响项重新验证。

### F. 最终提交与结构对账

提交前检查：

- 已知 6 个冲突块全部处理，且第 4 节所有逻辑有归属；入口包装没有遮蔽新模块中的同名类/函数。
- 模型/provider/service 不反向导入 `balance_server`；没有第二份健康、用量或 Turnstile 缓存。
- 所有 T01–T16 有测试证据；测试替身拦住真实出网，没有增加跳过业务测试。
- 前端与固定 main 基线一致，或每个额外差异有明确缺陷和测试依据。
- 最终测试副本对应的树 SHA 与最终提交的树 SHA 相同；只有文档更新时可解释该差异，不冒充完全相同。
- `git diff --check` 通过，运行数据不在暂存区，未跟踪个人笔记保留。

建议提交结构：一个合并适配的 merge commit，加一到两个带回归测试的用量持久化修复提交，必要时再加文档提交。不要提交半解冲突、导入失败或新增用例仍失败的最终版本。

## 9. 将整合版推广到 main（独立收尾阶段）

整合验收通过后，若交接指令包含“合回 main”，先复查主工作树没有新增的已跟踪修改，且当前 `main` 是**已验证整合提交**的祖先。主分支若又有新提交，应再次同步并验证，不能强行移动分支。

```powershell
git -C $mainTree status --short --branch
git merge-base --is-ancestor main codex/backend-refactor
if ($LASTEXITCODE -ne 0) { throw 'main 又有未整合的提交，先同步并复验' }
git -C $mainTree merge --ff-only codex/backend-refactor
if ($LASTEXITCODE -ne 0) { throw 'main 快进失败，检查状态，不强制覆盖' }
git -C $mainTree rev-parse HEAD
```

快进后原主目录的 `main` 就是模块化版本，之后以它为主继续开发。Git 会更新代码，不会自动搬迁或替换忽略的账号/历史文件。正式运行继续使用原主目录的数据，并单独核对启动依赖、前端构建产物和服务切换；不要复制整棵重构工作树覆盖主目录。

本轮保留重构工作树和备份引用。实际服务运行确认完成后，再单独处理清理；不强制删除含 `.env`、JSON 或个人笔记的工作树。

## 10. 交付报告要求

DeepSeek 完成后提供：

1. 实际基线、最终分支/提交和候选树 SHA；是否执行了 main 快进。
2. 六个冲突块及模块迁移结果，说明每类 main 修复最终落在哪个模块。
3. 第 5 节两项问题的失败证据、修复和重新加载验证，不只给内存断言。
4. 后端/Node/构建/Ruff 的命令和结果；全量 ESLint 的既存诊断单列。
5. `git diff --stat`、与 main 的前端差异、未提交项、未执行的真实环境验证。
6. 确认真实配置和历史数据未迁移、未覆盖，现有服务未重启。

更新 `REFACTOR_NOTES.md`：健康持久化在 main 的后续提交中已引入，本轮予以整合；不要再保留“现行代码完全没有健康落盘”作为当前事实。旧重构计划里尚未完成的阶段继续列为后续工作。

可直接交给 DeepSeek 的指令：

> 请读取本文件，以这里固定的提交和现有代码为准，在 `C:\Users\ytz\.zcode\workspace\default\newapi-checkin-anx-refactor` 完成 main 修复与模块化版本的整合。按映射处理语义迁移，保留 main 前端和重构版已有优化；先完善离线隔离，再补齐并执行验收矩阵，修复已复现的用量落盘和 90 天裁剪问题，形成可审查的本地提交并按第 10 节交付。默认完成至重构分支整合提交；不要操作真实服务、迁移数据、推送或删除工作树。若执行指令另外明确要求合回 main，再执行第 9 节的快进收尾。
