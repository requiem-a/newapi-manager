# DeepSeek Python 拆分审计修复执行手册

初版：2026-09-27。细化：2026-09-28。状态：**方案待启动，产品修复尚未实施**。

本轮仅完善本文，核对源代码、原规格和审计证据，未执行产品测试、访问真实业务数据或上游服务，未修改产品代码、原阶段报告和路线图。下述“拟新增”的类型、脚本、测试和报告目录，必须在用户明确启动修复后创建，不能当成当前实现或通过证据。

依据：[CONTEXT](../../CONTEXT.md)、[ADR 0002](../adr/0002-observations-and-checkin-results.md)、[ADR 0006](../adr/0006-python-refactor-before-go.md)、[原验收规格](../acceptance/python-refactor.md)、[独立审查](deepseek-python-refactor-review.md)。领域术语只在 CONTEXT 定义，本文规定实施和验证步骤。

**当前裁定：PY-08 不通过，Go 前置不满足。** CONTEXT、路线图中的旧完成声明与独立审计结论冲突；执行者应记录差异，不能任选较宽松声明作为验收依据。修复后按 R08 登记本轮事实，不改写历史。

## 0. 执行约定

### 0.1 范围与问题性质

| 问题 | 已确认的性质 | 批次 |
| --- | --- | --- |
| S01：明文、成品列表与读盘缓存串账号 | 基线也存在；原规格明确要求本批修复的例外 | R02 |
| S04：select 返回 False 后仍代理重试 | 有双版本执行对照的新回归 | R03 |
| S02/S06：下层回读入口、入口持有状态 | 结构验收未完成；S06 是 S02 子项 | R04 |
| S03：工厂数据根和任务表未接生产路径 | 有真实 HTTP、生命周期反证 | R04、R05 |
| SPEC-S03/S06：取消残留运行态、已完成查询未保存 | 历史收尾缺口，仍须满足本批门槛 | R06 |
| S05：关闭仍在途的 Session | 最终版已复现，缺同场景基线，不先声称新回归 | R06 |
| SPEC-S04/S05/S07/S08：隔离、读盘、过程与回退证据 | 验证或交付缺口 | R01、R07、R08 |

fast-cancel 的旧单次日志差异不能单独证明新回归，追加核对见 [focused-fast-cancel](evidence/claude-20260927/focused-fast-cancel/commands.json)。不得把它改写为“两个版本事件完全一致”。

保持现有 HTTP 状态码/JSON、认证、`ref`、业务文件名、身份、日期、`used0`、排序和过滤契约。允许的正确性差异仅为：阻断错误缓存命中、正确处理切换失败、接通 app 隔离、取消保存与收尾；每项记录原因。内部缓存格式例外按 R02 单列。

不做稳定账号 ID 迁移、Go、SQLite、Playwright、UI 改版、分页扩展、并发升级或新的后台业务。保留旧业务断言；不能删除失败测试、扩大忽略字段、用软停止代替取消或用空壳模块过关。

### 0.2 按批执行，不一次性改完整个后端

| 顺序 | 批次 | 前置 | 完成后才能继续的条件 |
| --- | --- | --- | --- |
| 1 | R01 隔离与基线 | 用户启动修复 | 正例成功、故意破坏的负例失败，守卫早于导入 |
| 2 | R02 缓存归属 | R01 | 内存、列表、磁盘、在途响应均不串账号 |
| 3 | R03 出口布尔契约 | R01 | 真实轮换器切换失败时无错误重试 |
| 4 | R04 显式依赖/状态 | R02、R03 | 所有业务域接生产路径，无反向入口读取 |
| 5 | R05 工厂/任务 | R04 | 两个 app 的 HTTP、启动、关闭实际隔离 |
| 6 | R06 取消/资源 | R03、R05 | 已确认数据保留，线程结束后才能关闭其资源 |
| 7 | R07 读回/回退 | R02、R05、R06 | 新旧 app 真正读取，阶段回退可恢复 |
| 8 | R08 最终复验 | R01—R07 | PY08-A—F 均有充分证据且通过 |

R02/R03 逻辑独立但共同修改 keys.py，默认顺序执行。R04 按下文子批次逐域修改、逐域验证。

每批固定流程：读源码和失败证据 → 保存批前可恢复副本 → 增加暴露问题的回归 → 确认失败原因 → 最小实现 → 相关验证 → 审阅差异和报告。结构迁移通过真实调用/隔离证明，不为“先红”捏造业务失败。门槛未过继续处理本批，不能写“后续顺便解决”。

### 0.3 版本、证据和回退

1. 开工记录实际分支、HEAD、`git status --short`、未提交/未跟踪源码。旧审计 HEAD 为 `29226ab6d5c825f36fcccb580891850797a4fb3a`，它不包含全部候选改动，不能只 `git archive HEAD` 当作完整候选版。
2. 先核对 CLAUDE.md 所述 Git 防事故配置；不自动提交、维护对象库或执行硬回退。回退演练只在独立副本，不在真实工作树试验。
3. 工作树外新建本轮目录，区分 `source-baseline/`、`source-candidate/`、`source-fixed/`、`data/<case>/`、`commands/`、`rollback/`。按审阅过的源码清单复制，排除真实 `.env`、业务 JSON、日志、缓存、`.git`；依赖布局和静态资源单独处理。
4. 清单记录相对路径、长度、SHA-256、来源版本及未提交状态，同时保存实际文件或可应用补丁。哈希不能恢复文件；记录新增/修改/删除文件。
5. 拟新增报告目录 `docs/reviews/remediation/<run-id>/R01/` 至 `R08/`。每批报告含范围、改动、测试迁移表、命令参数/cwd/版本、退出码、完整 stdout/stderr、守卫日志、通过/失败/未执行和回退包位置。不得覆盖旧 PY 报告或 `evidence/claude-20260927/`。
6. 原探针有旧临时绝对路径。复制适配后保存差异，不直接运行并假设安全。旧证据归档不含完整冻结源码，不能作为源码回退包。
7. 下文以“文件 + 符号”定位，行号可能变化。拟新增类只属内部实现，不自动成为新的 HTTP 字段。

## R01：先验证隔离运行器，再运行产品

### R01.1 已知陷阱和阅读入口

阅读 [config.py](../../backend/config.py) 的 `load_dotenv/_resolve_data_dir`、[auth.py](../../backend/services/auth.py) 的 `load_credentials`、[conftest.py](../../tests/conftest.py)、[PY00 补证](../reports/PY-08-2026-09-24/py08_py00a_probe.py)。

`NEWAPI_DATA_DIR` 不能阻止读取源码根 `.env`；空 `AUTH_PASSWORD` 可触发生成密码；autouse fixture 晚于测试收集。query 的 `MIHOMO_CONFIG_FILE` 默认指用户目录 `mihomo/config.yaml`，只阻断代理网络仍可能读取真实配置。旧路径谓词先过滤根外文件，再按是否根内推导类别，导致失败条件永远不成立。

### R01.2 按此顺序实现

1. 先创建无真实配置的源码副本。运行器在导入 pytest/产品前，只使用标准库及安装守卫必需依赖。
2. 常规模式显式赋虚构 `AUTH_USERNAME`、非空虚构 `AUTH_PASSWORD`、绝对 `NEWAPI_DATA_DIR`、虚构 `MIHOMO_CONFIG`；清除/替换代理、邮件等继承环境。不能用 `setdefault`。日志记录名字/来源/条件，不打印秘密值。
3. 缺值、空值、仅 `.env`、环境与 `.env` 冲突、相对根、不同 cwd 的配置测试分别开子进程：先装守卫，再设待测环境，最后导入。不能让运行器补值掩盖待测缺陷；缺/空密码的生成只允许作用于虚构副本。
4. 导入前安装文件访问、curl_cffi/HTTP、socket/DNS、SMTP、Uvicorn/服务启动守卫。允许范围分开写：源码与解释器依赖只读、虚构数据读写、指定证据/构建输出读写。真实 `.env`、业务数据、Mihomo 配置不可读写。
5. 在真实 bind/listen/connect/send/runner 调用之前拒绝，不先绑定再登记。ASGITransport/TestClient 进程内 HTTP 可用，不启动监听，尤其不绑定 8003。Windows self-pipe 只允许受控 socketpair 机制，不能泛放行 loopback。
6. 文件路径先 resolve，按目录包含关系检查，不能字符串 startswith。源码可读不代表可以写业务数据；声明 pycache/pytest cache/构建输出位置。
7. 守卫日志记录安装、PID、尝试、结束；业务吞掉守卫异常也使总命令失败。缺日志、超时、未结束都不能通过。
8. 预先列出每项期望路径和持有者，再检查实测路径；不根据实测是否根内决定类别。必填检查严格为 true；缺项、null、解析失败、含 false 的对象均失败。
9. 守卫必须继承到测试自己创建的 Python 子进程，不能只保护父运行器。沿用并强化旧 harness 的 sitecustomize.py 启动注入，显式传递受控 PYTHONPATH/守卫配置，逐个登记子进程 PID；每个 PID 都须有导入前安装成功和结束记录。现有 test_py07_lifecycle_resources.py 会直接运行 sys.executable -c，单独替换 uvicorn.run 不够。子进程丢失环境、跳过注入（例如 -I/-S）、缺日志时，父命令失败；相关测试须改走受控入口，不能悄悄豁免。

拟新增 `docs/reviews/remediation-tools/run_python.py` 及守卫，沿用旧运行器 CLI：`--source <副本> --data <本例根> --guard-log <日志> [--hostile] pytest <参数>`；探针模式为 `script <脚本> <参数>`，同样先安装守卫。保留插件显式加载（旧运行器使用 pytest_mock、禁自动发现）的可复现设置。**这些新脚本当前不存在，须先实现并验证。**

### R01.3 预期路径清单

| 类别 | 起点清单 | 期望归属 |
| --- | --- | --- |
| 配置/账号/用量 | saved_config.json、new_accounts_config.json、agentrouter_accounts.json、daily_usage.json | 本例 data 根 |
| 状态/设置/健康 | checkin_state.json、anyrouter_checkin_state.json、checkin_settings.json、newapi_health.json | 本例 data 根 |
| 缓存/站点 | keys_cache.json、agentrouter_sessions.json、newapi_sites.json | 本例 data 根 |
| 动态站点文件 | accounts_file、state_file 的实际解析结果 | 本例 data 根，保留自定义名及现有安全边界 |
| 静态资源 | frontend/dist、templates/index.html | 隔离源码或显式静态根 |
| 启动配置 | .env、MIHOMO_CONFIG_FILE | 明确的虚构文件，不得回到宿主路径 |

搜索补齐全部 Path、读写、`accounts_path/state_path`、模块别名和实例字段，至少检查 config、入口、仓储、storage.paths、NewapiSite、usage/health/checkin/keys/session。未知持有者不能自动归为 static/other。

### R01.4 先通过这些负例

| 用例 | 故意破坏 | 必须结果 |
| --- | --- | --- |
| I01 | 数据路径指根外虚构文件 | 列出该路径并失败，无根外写入 |
| I02 | 业务文件误放隔离源码根 | 失败，不能因不是生产目录而放行 |
| I03 | 缺/空密码、真实路径 Mihomo 配置 | 对应专测在守卫内运行，真实文件无访问 |
| I04 | 新增未登记路径持有者 | 清单不完整而失败 |
| I05 | 收集时尝试 curl/DNS/SMTP/runner/bind | 副作用前拒绝，总命令非零 |
| I06 | 必检项 null/缺失、结果或结束日志缺失 | 总判定失败 |
| I07 | 正常虚构配置、进程内 HTTP | 收集通过，无未允许请求/监听/写入 |
| I08 | 测试派生子进程，在导入期请求/写根外文件；另去掉守卫注入 | 前者副作用前拒绝，后者因缺守卫记录失败；父命令不能只凭自身日志通过 |

先跑 `test_conftest_guard.py`、`test_py00_isolation.py`、`test_backend_config.py` 和新增负例，再记录候选版基线。保留 `tests/test_waf.py` 默认排除：它是收集期直接运行的手工网络脚本，不因“全量”而启用。

**门槛：** 负例确实失败且无副作用，正例成功；此后产品导入、测试、探针都走已验证运行器。隔离不成立时只修运行器。

## R02：统一缓存归属，覆盖身份来源和最终响应

### R02.1 范围与操作顺序

主要修改 [keys.py](../../backend/services/keys.py) 的 KeyCtx、resolve_key_ctx、_agentrouter_session、KeyCacheStore、reveal_key_values、list_account_keys、_reveal_accounts、keys_create/keys_delete。定位依据来自 [ref.py](../../backend/repositories/ref.py) 的 LocateResult.account/site，配置变更入口在 [accounts.py](../../backend/services/accounts.py) 和仓储。

按“归属快照 → 会话绑定 → 明文/列表统一访问 → 磁盘版本 → 配置变更/在途重查 → HTTP 回归”实施。KeyCtx 当前无身份字段，须显式新增内部不可变快照；不能写成已有稳定 ID。

### R02.2 固定内部归属字段

拟新增 `CacheOwner`，只授权复用当前本地解析和请求上下文一致的缓存；不声称每次另行验证了上游身份，不增加 PAT 登录/探测。

| 字段 | 来源与规则 |
| --- | --- |
| schema_version/family/site_key | 固定版本、anyrouter/agentrouter/newapi、明确桶或通用 site.id；不是展示标签 |
| endpoint | 实际服务根，沿用规范化并保留 scheme、host、port、路径前缀 |
| auth_kind | 账号声明的 PAT/Cookie/账密会话；不凭 Bearer/sk- 推断 |
| principal | PAT 的配置 user_id；Cookie 的 api_user；账密的绑定已匹配会话返回 user_id |
| user_header | 实际用户标识请求头名称，变化则上下文变化 |
| credential_tag | 当前生效分支的凭据标记，其他认证分支残留字段不能参与 |
| session_epoch（账密） | 每次重新建立登录会话时生成的随机内部版本，随该会话持久化；同一会话重启沿用，凭据变化重建时换新 |

固定 JSON 序列化/键序/编码/版本，不能用 Python hash 或含歧义的字符串拼接。PAT/Cookie 的 credential_tag 使用 SHA-256；Cookie 映射排序，WAF Cookie 不当用户身份。账密的 key owner 仅引用已通过来源校验的 session_epoch，不把密码匹配标记再复制到密钥列表。

会话缓存另存 login_binding：对 `["agentrouter-login-binding",1,effective_domain,login_path,username,password]` 以 UTF-8、JSON紧凑数组编码计算 SHA-256。端点必须来自实际登录配置；username/password 不擅自 trim/转大小写。它是敏感的凭据变化检测值，**不是密码加密或上游身份验证**，可用于验证候选密码，必须沿用现有凭据/会话文件保护，不进 HTTP、日志或报告；不新增秘密文件、不混用本管理器密码。没有独立持久秘密时，不能宣称消除了该匹配值的离线猜测性质。

旧会话无 binding 时一次性失效；新会话保存 binding 和随机 session_epoch。新格式未过期且 binding 一致时，重启继续复用同一会话/epoch，避免每次重启重登带来的限流和签到副作用。

归属摘要、原始凭据均不进普通日志或 HTTP；摘要不是加密或鉴权凭据。身份来源不足时拒绝复用，按原流程获取或返回原错误，不造默认 owner。

明文键为 `(owner_digest, key_id)`，列表按 owner_digest。`ref` 仍只定位账号。展示信息 ref/name/provider 与 owner 分开，命中后由当前上下文重建；列表额度转换还须校验 quota_per_unit，变化时失效列表或按原始值正确重算，不能回传旧单位额度。

### R02.3 先防止同名 AgentRouter 会话误绑定

当前 _agentrouter_session 按 account.name 复用会话。不能先误取 Alice 的会话，再拿其中 user_id 给 Bob 造 owner。

1. 先比较 endpoint/login_path/username/password 的持久 login_binding 和有效期，再接受 cookies/user_id；display name 不是唯一键。
2. 缺绑定、过期、未知版本或不匹配均失效，走已有会话获取流程；force=True 同样遵守绑定。
3. 登录/WAF 准备 await 返回后重查账号配置，再保存会话和创建 KeyCtx。
4. 不给 PAT 加登录；AgentRouter 登录可能附带签到副作用，保持既有次数/重试边界并记录缓存失效导致的必要获取。
5. 会话缓存和 keys_cache 分别校验版本和归属，不能只保护后者。

### R02.4 所有路径共用一组缓存方法

集中提供 `get/put_list(owner)`、`get/put_value(owner, key_id)`、`invalidate_owner(owner)`、`invalidate_key(owner, key_id)`。包括 _store_cache、命中补全、batch/单条明文、_keys_cache_store_if_complete、create/delete 重列，不能保留 `ref:id`/`ref|name` 旁路。

1. 列表成品的 keys[].key 同样按完整秘密保护。旧纯脱敏列表的 ID 也可能属旧账号，不能跳过重新列出直接补明文。
2. refresh=True 绕过列表，仍只复用同 owner 的已知明文；脱敏值不能当完整值。
3. 开始时保存不可变账号配置快照、本地配置 revision 和该 owner 的内存 cache_epoch。每个 await 后、写回前及最终 HTTP 输出前，按当前 ref 重新定位并比较。复核只用 ref.locate、当前配置快照/revision 和已绑定 session_epoch，禁止再次调用 resolve_key_ctx、登录或 WAF 准备。登录尚未保存阶段只比纯配置快照，保存后密钥流程再核对 session_epoch。
4. 账号删除/换身份/凭据变化时丢弃旧上下文结果，按既有单账号失败形状返回不含密钥的“账号配置已变化，请刷新后重试”。不自动改用新账号重发请求，尤其不重放写操作。
5. 批量逐账号核对，不能只禁止缓存写回却仍把 Alice 的结果标为 Bob 返回。
6. 配置保存成功才增加相关 revision、定向失效旧 owner；保存失败不当变更。读取时仍比较磁盘解析身份，以覆盖外部修改；不能声称掌握无法观测的外部同值修改历史。
7. load/reset 就地更新权威容器，R04 再迁为每 app 实例，不新增第二份模块缓存。
8. cache_epoch 与配置 revision 不同：create/delete 确认成功后，即使账号配置未变，也先推进该 owner 的 cache_epoch，再失效/落盘；随后的 refresh 捕获新 epoch。所有旧 epoch 的在途列表/明文补全不得输出或写回，防止已删 key 被迟到 GET 复活。epoch 仅用于本进程并发控制，不是账号 ID，不需写入业务文件。

### R02.5 写操作成功后先持久化失效，再尝试刷新

| 情形 | 顺序 |
| --- | --- |
| create 确认成功 | 推进 owner cache_epoch，失效并保存列表，再 refresh；可保留其他已知明文 |
| delete 确认成功 | 推进 owner cache_epoch，删除指定明文、失效并保存列表，再 refresh |
| refresh 随后失败 | 不复活旧列表；重启后已删 key 不得回来 |
| 上游明确拒绝写操作 | 有效缓存不变；身份失配导致的失效另论，不影响其他 owner |
| 写响应不确定 | 沿原错误/核对契约，不自动重放写操作 |
| 等待期间 ref 改指新身份 | 处理发起 owner 的失效，不污染新 owner；最终响应拒绝错配 |

失效落盘失败须留明确诊断、本进程拒绝命中，不能宣称已保证重启安全；测试必须包含写盘失败。继续使用原子 JSON 写入工具。

create/delete 已得到上游成功时，保留现有顶层 `success:true`；配置变化、旧 epoch 或重列失败只使嵌套 `account.success:false`，返回不含旧 keys 的错误。不能把已完成上游写操作改报顶层失败，诱导重复提交。单纯 keys_list 的过期结果按其原单账号错误形状返回。

### R02.6 旧格式明确失效

keys_cache.json 拟用 `{"version":2,"entries":{...}}` envelope，包含 owner、时间与结果。加载先检查版本/结构/TTL/归属；未知版本、缺元数据、损坏、索引与 owner 矛盾均未命中。旧 ref|name 条目整条忽略，不按同名猜归属。会话条目按 R02.3 处理；新格式 binding/epoch 校验后可以跨进程复用。

只改可重建内部缓存，账号/站点/设置/签到/用量格式不变。不额外复制秘密、不修改真实数据。回退旧程序前在隔离副本清空不兼容 keys/session cache；清空不等于旧代码已修好，限制见 R07。

### R02.7 具体测试断言

拟新增 `tests/test_remediation_cache_identity.py`；复跑 test_keys.py、test_py04_keys_service.py。使用虚构 Alice/Bob、同 key ID=7、分账号传输计数器，检查完整响应/内存/磁盘，不只比缓存键。

| 用例 | 动作与必须结果 |
| --- | --- |
| K01 正常复用 | 首次 GET+batch；再次增量0；refresh 仅新 GET，batch 不增加 |
| K02 位置变化 | 删除 Alice、Bob 占同 ref 或重排：Bob 响应无 Alice key，请求属 Bob |
| K03 同名换身份 | 同 ref/name 改 user_id/api_user/PAT/Cookie/auth：列表、明文、refresh 均不串 |
| K04 站点变化 | 跨站同名同 ID，改 domain/路径前缀/用户头/额度单位：归属与转换正确 |
| K05 会话来源 | 同 name 改 username/password/login_path；真实 _agentrouter_session 不复用旧会话；未改时同进程及重启命中、epoch不变且登录数不增 |
| K06 在途 | 屏障暂停列表或 reveal，改配置后放行：响应、缓存、磁盘均不将旧数据贴给新账号 |
| K07 读盘 | 旧完整/脱敏列表均不命中；可信新格式 PAT/Cookie及账密会话重启可命中；旧会话重建一次后不反复重登 |
| K08 变更 | delete 成功 refresh 500 后重启，不复活；create 成功 refresh 失败不命中旧列表 |
| K09 失败隔离 | 写操作明确失败，A/B 有效缓存不变；删除 A 同 ID 不删 B；写盘失败明确未完成 |
| K10 其他边界 | 改名/重排返回当前定位，disabled 过滤不变；load/reset 单一所有者 |
| K11 迟到重列 | 暂停旧 GET/reveal→delete成功且refresh500→放行旧响应：缓存/磁盘/响应均不复活已删key |
| K12 写成功后变化 | create/delete成功后账号变化或重列失败：顶层success仍true，account失败且无旧keys，不新增写请求 |

**门槛：** 实际内容、归属、计数和重启结果正确；复用 key_identity_leak 失败含义，不弱化为字段存在。

## R03：修正布尔接口，不全局替换 is not None

### R03.1 两种返回约定必须分清

| 位置 | 约定 | 处理 |
| --- | --- | --- |
| KeyDeps.select_node → keys._MihomoSwitcherBase._select | Awaitable[bool] | True 成功，False 失败；adapter/替身同契约 |
| query._MihomoGroupSwitcher._api('PUT') | None 失败，{} 可以成功 | 保留；只在转换为 bool 接口处用 is not None |
| keys 原节点恢复 | 曾真实切换才有责任 | 成功 restore 才 bump 对应代数 |

源码：[keys.py](../../backend/services/keys.py)、[query.py](../../backend/query.py)、入口 _mihomo_select_via_module。不能 bool({})，不能全局字符串替换。

### R03.2 实施和验证

1. 用真实 _KeysExitRotator/_select + 假控制器响应复现；只 mock next_exit=False 绕过故障点，不合格。
2. 只有成功选择才设置 touched、探测出口、执行该轮代理重试。保留失败后尝试其他候选节点的既有行为。
3. 从未成功切换时不发恢复 PUT；restore 方法被 finally 调用但无操作可以，不能错误要求方法完全不调用。
4. 曾成功后又失败仍须恢复最初 original；不因最后 False 清掉 touched。
5. 失败/异常按原错误形状处理；恢复失败不假报成功，最终资源责任交 R06；不增加写操作重试。

拟新增 `tests/test_remediation_exit_contract.py`，复跑 PY03/PY04 与 keys 相关回归。

| 用例 | 事件/计数断言 |
| --- | --- |
| 全部 False | proxied_retries_after_all_puts_failed=0；探测=0、代理重试=0、恢复 PUT=0、generation 增量=0 |
| 成功选择/补取/恢复 | 先切成功再探测重试；恢复 original 一次，成功恢复 bump 一次 |
| 先失败后成功 | 失败不计代理重试；成功及其恢复正常 |
| 先成功后失败或重复出口 IP | 没有新出口不重试；因确实 touched 仍恢复 |
| select 抛错 | 不当成功，按此前 touched 清理，取消继续传播 |
| restore False | 不 bump、不报已恢复，责任仍可追踪 |

keys 的代理补取用一次性 Session，成功选择本身当前不 bump；不要为统一测试无依据改变代数。保存 key_failed_rotation 修复前后完整事件，保留分页/额度/限流等待/只读补取节奏。

## R04：按职责迁移依赖和状态

### R04.1 目标所有权表

以下为拟采用的内部结构。可以继续使用现有模块，只有需要独立状态的部分建立实例，不为每一行新增空壳类。

| 对象 | 创建/持有方 | 使用者与收尾责任 |
| --- | --- | --- |
| AppConfig/DataPaths | 工厂为每 app 创建不可变配置 | 仓储/静态/资源租约，不能运行时改全局常量 |
| settings/accounts/sites 仓储 | 工厂按 app 路径绑定 | 服务显式调用，不从入口回取路径 |
| AuthState | 当前 app | auth API/middleware 同一状态，A 登出不撤销 B |
| KeyService 的列表/明文/会话/限流缓存 | 当前 app keys 服务 | 路由与必要共享调用者，服务负责 load/reset/flush |
| 三类签到状态/任务关联 | 当前 app checkin 服务 | 业务结果落盘，任务句柄不序列化 |
| monitor 状态 | 当前 app monitor 服务 | monitor 路由/循环，停止自己的任务和操作 |
| usage/health 缓存及 dirty | 当前 app 对应服务 | query/checkin/monitor/snapshot，按 app flush |
| WAF/协议上下文 | 当前 app provider facade | 按现有站点/出口规则隔离和失效 |
| TaskRegistry/请求内操作登记 | 当前 app runtime | R05/R06 收束 |
| SharedUpstreamResources | 进程唯一持有方 | app 租约借用，最后租约且无在途工作才关闭 |

工厂可将对象组合为 app.state.runtime 供接入和诊断，**只有组合/路由接入层拿完整 runtime**。keys 只拿账号定位、缓存、请求、出口和时钟；monitor 只拿查询、邮件、配置、registry。不得把 Runtime 包装成万能 get(name) 供下层回读。

### R04.2 固定依赖方向

`balance_server.app → create_app/build_runtime → 当前 app 路由 → 领域服务 → 仓储/provider/资源接口`。入口兼容函数只向默认 app 服务转发，生产服务不能反向回调兼容名。

允许注入明确服务方法/纯函数；禁止保存入口模块、sys.modules、捕获入口业务状态的 lambda、_name/_call/getattr 回读。模块级 configure(deps) 若仍覆盖全局 _deps，同样会使两个 app 互相覆盖，不能视为实例注入完成。

### R04.3 六个子批次

| 子批次 | 实施动作 | 必须证据 |
| --- | --- | --- |
| R04-a | 逐项盘点 _owner/_owner_attr/_name/_call 的读写及调用者；建配置/路径与窄依赖类型 | 旧符号→新所有者→调用方→生命周期映射 |
| R04-b | 仓储显式路径，usage/health/keys/session 缓存迁到 app 实例，保留纯函数 | 两实例交错 load/reset/flush 不串；R02 保持 |
| R04-c | upstream/provider 用实例上下文或显式参数，移除生产全局 set_* hook；同时实现最小共享资源 acquire/submit/run/正常 release | 建 B 后 A 替身不被覆盖；单一池、raw Future登记、最后租约才正常关闭 |
| R04-d | keys HTTP 接实例；移除入口对 resolve_key_ctx/_KeysExitRotator 的覆盖 | 真实 HTTP 注入捕获，R02/R03 通过 |
| R04-e | query→checkin→monitor→usage_schedule 逐域迁移状态/依赖/handler | 每域完成即跑原回归及真实 HTTP smoke |
| R04-f | 剩余 system/static/startup/兼容转发接通，删除 owner 安装链 | 完整生产图无反向入口；R05 接口齐全 |

中间允许未迁域暂留旧链，但必须标明未完成；新类存在不能算 R04 通过。每域同时迁测试注入点并删除其旧生产链，不留一份未被调用的新实现。

依赖顺序：R06.3 的最小租约接口及正常关闭能力在 R04-c 实现，供 R04-d 和 R05 使用；R05 先验证受控正常结束、A/B归属和资源重建。真正取消中的在途工作、超时移交、恢复失败门禁在 R06 补齐。不能把 R04/R05 必需的接口推迟到 R06，也不能提前把未做的异常场景判通过。

### R04.4 必查具体位置

- [app.py](../../backend/app.py)：TaskRegistry.owner/bind/_live_tasks、startup 字符串接缝、无条件全局 release_resources。
- [upstream.py](../../backend/upstream.py) 及 providers：configure(owner)、WAF、set_request_sender/set_session_getter/set_status_cache；后创建 app 不能覆盖前一个。
- [keys.py](../../backend/services/keys.py)：模块 _deps、列表/明文/会话/限流缓存、KeyDeps.pool_executor 快照；改为租约 run/submit，不能缓存旧 executor。
- [usage.py](../../backend/services/usage.py)、[health.py](../../backend/services/health.py)：_cache/_cache_path/_dirty/_newapi_health，不能仅重定向 Path 而仍共享 dict。
- [paths.py](../../backend/storage/paths.py)、[models](../../backend/models/__init__.py)、sites 仓储：NewapiSite.accounts_path/state_path 隐式读取全局 DATA_DIR。
- settings 仓储和 usage_schedule：仍直接取设置/CONFIG_FILE 的路径也须迁移。
- [balance_server.py](../../balance_server.py)：三套签到/monitor 状态、_sync_key_deps、_install_entry_hooks、_startup_event_impl、_register_routes；最后只留下真实组合与有清单的兼容转发。

### R04.5 旧测试怎么迁移

逐条记录旧 monkeypatch(bs,name) → 当前 app 服务/依赖字段 → 真实 HTTP/生命周期入口 → 原业务断言。_owner is bs 结构断言替换为所有权与真实调用验证，不能因此删掉认证、缓存、额度、重试、签到、用量断言。

拟新增 `tests/test_remediation_dependencies.py`：静态检查 import、owner/getattr、函数覆盖、入口闭包；运行期经 HTTP/startup 激活各域并由 fake 记录调用。静态命中逐条分类，不要求无关 getattr 全为零；零命中也不替代生产执行。

**门槛：** 单一权威所有者在 load/reset 后仍成立；入口无独立业务状态，无动态反向调用、生产函数覆盖或另一万能入口；R02/R03 行为仍通过。

## R05：接通每个 app 的配置、HTTP 与任务

### R05.1 工厂三个阶段

1. import 定义类型/函数，不读用户配置、生成密码、建线程池、调度或请求。将 config.py 导入期加载移到显式默认配置构造边界，兼容常量不能继续控制生产数据根。
2. create_app 解析配置、创建路径/仓储/服务/路由。显式 AppDeps 不再回读真实 .env；默认入口通过明确配置加载取得原默认值。缺密码行为保留原契约，在虚构用例验证。
3. lifespan 获得资源租约、加载状态/缓存、启动原有工作，退出按 R06。资源取得和 startup 都在清理保护区内，半启动失败/取消也释放已取得资源。

每轮 lifespan 有独立 lifecycle_id/任务表/资源句柄；路由取得当前轮次，不捕获上一轮已关闭租约。服务业务数据可以按契约重载，旧任务回调不能覆盖新轮次。

### R05.2 DataPaths 的接法

拟新增 DataPaths.from_root(data_dir)，提供 R01 固定文件及 site_accounts(site)/site_state(site)。优先沿用仓储已有 path=。站点路径可改为 `site_accounts_path(site, *, data_dir)` / `site_state_path(site, *, data_dir)`，生产必须显式传根，不能静默回退模块默认根。

保留环境相对路径相对项目根、自定义文件名、现有越界约束、种子迁移；静态资源独立。不能先用全局根算 Path 再写 app.state 冒充注入。POST /api/config 仍整份覆盖，不能顺手改 merge patch。

### R05.3 TaskRegistry 和请求内操作

拟使用 TaskRegistry.spawn(coro, label=...)：创建时登记强引用，完成时注销并观察异常；close 先 accepting=False，再取快照和取消。关闭期间拒绝 spawn，并关闭尚未调度的 coroutine，避免泄漏警告。无默认入口 registry 回退。

逐项接入三类签到任务、monitor、自动签到、daily snapshot 及子任务。只登记 scheduler 不登记它派生的工作不合格。状态 task 结束时按当前 task/运行编号比对后清理，旧 finally 不能清掉新任务。

fast HTTP 保持请求内执行，不伪装 slow 后台任务。在 OperationRegistry 记录资源操作、取消责任、raw Futures；不随意 cancel 整个 ASGI server task。普通 HTTP 生命周期仍由服务器管理，业务登记用于关闭时停止提交和收尾。

### R05.4 A/B/C 真实验证

拟新增 `tests/test_remediation_app_isolation.py`：同进程 A/B 使用不同 data 根、认证、凭据，但故意采用相同 site.id/name/key ID。

1. 分别登录；A 登录令牌在 B 被拒绝；A 登出不撤销 B。
2. 经真实配置/账号/站点 HTTP 写不同内容，交错读回并检查实际文件归属。
3. 查询/签到后核对 usage、health、key/session cache、签到状态，不能只比较 Path。
4. 真 startup/monitor 创建任务，记录 registry；只替换传输、SMTP、时钟，不 mock 整个 startup/worker/scheduler。
5. 关闭 A，B 继续 HTTP 且资源不被全局关闭；最后关闭 B 才按 R06 回收共享池。
6. 新 C 再进一轮，资源可重建、调度恰一份、旧认证不继承；同一 app 连续两轮 lifespan 也验证，不能只测两个新实例。
7. startup 在登记首个任务/取得租约后分别抛错、取消，已取得资源和任务必须清理；registry 清理失败也不能跳过 flush/资源移交。

**门槛：** 所有默认/动态文件、认证、业务状态和任务实际隔离。registry 为空不等于磁盘运行态/worker/Session 已收尾，继续 R06。

## R06：保留已确认结果，等待真实线程结束后收尾

### R06.1 单账号完成时确认，批次边界落盘

单账号成功到达受控业务处理路径时，立即校验身份/日期并合并 usage/health/checkin；used0 在首次观测确定。正常仍批尾 flush，不改为每账号整文件重写。

将“单项 await → 身份校验 → 观测提交”放进单项任务或逐结果消费点，不等整个 gather 才承认成功。外层 finally 只 flush 已确认项。重点位置：

| 位置 | 当前缺口与改法 |
| --- | --- |
| query._run_with_rotation、login_accounts_balances | 成功回调/记账在整批后；移至单项成功点 |
| query.query_site | running=False 只在 gather 成功后；取消也保存已完成列表和结束态 |
| usage_schedule.take_daily_snapshot | 多桶最后才确认；覆盖部分完成后取消 |
| checkin 的 fast/slow/AnyRouter/通用站点预探测 | finally 外的 current/next_at/finished_at/save 及保护区外预热须纳入 |
| query 的 rotator.start | prepare 已改出口的取消须有恢复责任 |
| monitor 的 SMTP | 等待者结束和同步发送结束分别管理 |

completion ledger 只接收已解码且携带原身份/日期的领域观测。raw Future 若返回原始 cffi Response，必须由该操作预先提供的纯同步 decoder 完成既有业务成功解析；decoder 不得登录、重试、发送新请求或等待 async 流程。无法同步确认的原始响应保留为未确认结果，不凭 HTTP 200 编造成功，也不能让 coordinator 泛化续跑已取消 provider 协程。正常路径在单项返回前提交已确认观测，不能借这条例外丢弃取消前已经解码的成功。

worker 迟到返回的观测仍按原账号/日期校验。提交走受锁保护的明确服务方法；正常协程和延后清理通过认领标记保证只有一个提交者，防止重复记账。不要让任意 worker 直接改无锁业务 dict。

同日同身份 signed/already 不被后续失败降级；跨日/换身份不继承。未知结果沿既有失败/错误语义，不新增持久化 unknown 枚举。

### R06.2 清理边界

1. 取得运行编号/操作权后立即进入 try/finally，prepare、preflight、首个 await 都在内。
2. 普通异常、CancelledError 均清理；取消在状态登记/清理移交后重抛。守卫异常不得被吞成普通账号失败。
3. 只清本运行编号的 running/task/current/next_at，按原结构设置 finished_at；内存、磁盘都处理，不改变五种账号状态。
4. 写盘失败明确报告；清理某一步异常不能跳过其他责任，保留原异常和清理异常信息。
5. 有 raw work 在途时可标业务取消，但旧 operation 仍占资源；新同类运行不能抢出口。重复 cancel 不能取消唯一收尾责任。

### R06.3 保留一个共享线程池，用 app/operation 租约管理

验收 §3 要求单一共享 pool、按线程隔离 Session。多 app 不等于每 app 新建池。拟提供以下窄接口，放入现有 infra/upstream 职责内：

| 接口 | 语义 |
| --- | --- |
| acquire(app_id,lifecycle_id) → ResourceLease | 同一进程资源所有者，旧 generation draining 时不能另开池逃避 |
| submit(lease,operation_id,fn,*args) → concurrent.futures.Future | 登记原始 Future，只有真正完成才扣在途 |
| run(lease,operation_id,fn,*args) | async 适配 submit；等待者取消不表示 worker 完成 |
| begin_stop(lease) | 拒绝该 lease 新业务；尚未开始且 raw.cancel() 成功才可当未执行 |
| finish_operation(operation,restore_plan) | 进程所有者接管不可丢失的收尾 Job，返回可等待完成凭证 |
| release(lease,timeout) → DrainReport | 收束本 lease；最后租约且全部实际工作完成才全局回收 |

run 可用 shield(wrap_future(raw)) 保护原始完成跟踪，但 shield 不是完整收尾机制；Job 必须有独立强引用。禁止把 asyncio wrapper 被 cancel 当作 raw done。

盘点全部 run_in_executor，包括 HTTP/WAF/探测/切换/恢复/SMTP，迁到受控提交或明确登记的独立同步设施；不能漏默认 executor。池容量不扩大，不在模块导入时创建。

共享池 Session 仍按线程隔离，缓存键还须包含租约/必要认证上下文、代理与出口代数，防残留 Cookie 串 app/账号。一次性 Session 由同步 worker 自己 try/finally close，尤其 upstream.get_waf_cookies 的直接新建 Session；它不在全局 registry，不能只修 close_all_sessions。reset 丢引用也不是关闭证明。

### R06.4 固定正常关闭顺序

1. app closing，停止 scheduler/monitor 新业务、关 spawn/submit 入口。
2. 取消/停止受管协程，运行态收尾并 flush 已确认观测。
3. 等本 app 操作的 raw Futures 真正结束，认领/合并可确认的完成结果。
4. touched 操作恢复 original；恢复也通过同一个 pool、被跟踪且有传输超时，此时只允许内部 cleanup submit。
5. 成功恢复后按原路径更新出口代数、释放操作权；最终 flush 覆盖延后确认项。
6. 释放 app lease；B 仍持 lease 时不全局 close/shutdown。最后租约、所有使用者已结束才关闭闲置 Session，再 shutdown pool。

不能先 shutdown 再 restore：当前恢复 PUT 本身需要 pool。不能 shutdown(wait=False) 后把返回当排空。

### R06.5 超时采用进程级 CleanupCoordinator

采用惰性普通线程 + Queue/Condition，只做延后收尾，不新增业务调度或第二个业务 pool。coordinator 在全部 Job 结束后退出，使用非 daemon 线程；不依赖原 app loop 存活，不放进正在关闭的 TaskRegistry。

RestorePlan 保存 controller/group/original、touched、同步控制器调用、owner token，不保存入口模块或 asyncio Task/Lock。底层 _mihomo_call 已是同步函数，无需新增 asyncio loop。

超时路径按此执行：

1. 进程所有者接收 raw Futures、completion ledger、最小持久化能力、lease、RestorePlan 并保持强引用；原 app 停止新工作，不关在用 Session、不切出口。
2. operation 所有权用 threading.Lock 保护的 app_id/lifecycle_id/op_id token/状态。async 获取可以等待，但真实所有权不依附已退出 loop 的 asyncio.Lock；取消等待者不能释放持有者。
3. coordinator 等业务 raw Futures 结束后，经 cleanup-only submit 在原 pool 发恢复并等待 raw 结果；在池外完成最终 flush/释放和 pool.shutdown，不能让池内 worker 等本池 shutdown。
4. 延后提交业务观测使用同步、实例明确、受锁保护的持久化接口；配置/身份重查同样可用。只保留所需服务/数据引用，不持整个 app 或依赖已关闭 event loop。
5. DrainReport 区分 completed、pending、recovery_required、persistence_failed，列 operation ID、计数、时间与非秘密诊断。pending 不是全部释放；秘密不进入报告。
6. 最后 lease 超时后，旧 generation 保持 draining；新生命周期不能复用旧池或另开池与它争用出口。B 已有 lease 时不受 A 的全局关闭影响，冲突操作仍受同一个出口所有权控制。
7. 正常 bool 恢复成功按原语义完成，不无条件增加控制器 GET。恢复 False/响应不确定/超时则保留 recovery_required 与 original，门禁覆盖所有依赖该未知代理出口的业务提交，不只轮换。下一次显式操作或启动由资源 manager 在业务 acquire 之前执行内部 ensure_recovered：先 GET，已是 original 则解除，否则最多一次恢复 PUT+核对；失败按原错误形状返回。恢复使用 cleanup-only 能力，不要求先获得被门禁拒绝的业务 lease。无新公共接口或无限后台重试。
8. 恢复请求自己超时但 raw Future 仍在途时，先等待真正结束，不能立即发第二个恢复请求。Session 也等恢复使用结束后才关闭。
9. 所有 HTTP/控制器/SMTP 设置有效请求超时。“有界”指调用方等待与明确移交，不承诺强杀 native 线程；外部强杀进程后的清理不列为已保证能力。

区分仍有 raw work 的 draining 与已无在途工作但恢复失败的 recovery_required。前者继续由 Job 持有；后者将最小 RecoveryRecord 移交进程 manager、保存失败报告后结束该 Job，空队列 coordinator 退出，不为等待下一次用户操作永不退出。最后租约的闲置 Session/pool 此时可以关闭，出口门禁仍保留；下次只在确认旧 generation 无在途工作后按需建立 cleanup-only 通道，恢复确认前不发业务 lease。不能因为 coordinator 退出就清掉恢复失败记录，也不能让 acquire 与恢复互相等待。

若采用更小等价实现，报告逐项对照上述责任，尤其证明原 app loop 退出后仍最终关闭；不能仅写“放后台”。

### R06.6 真实取消和线程屏障用例

拟新增 `tests/test_remediation_cancellation.py`、`tests/test_remediation_resource_drain.py`；保留 usage_flush_boundaries、integration_lifecycle 及 PY03/PY05/PY06/PY07 原回归。

| 用例 | 触发 | 必须断言 |
| --- | --- | --- |
| C01 fast | 真实 HTTP await task.cancel；A 成功、B 阻塞 | A 完整身份/日期/结果/used0 读盘；运行态复位、可再启动 |
| C02 slow | 取消真实后台 task，不是 running=False | 同上及 registry/task 归属 |
| C03 prepare/preflight | 已切节点后取消/普通异常 | 恢复责任不丢，无提前释放 |
| C04 query/snapshot | 单项成功后整批取消 | usage/health 不丢，不能称“无已确认项” |
| C05 并发确认 | 成功与失败核对并发，另测跨日/换身份 | 只保留同日同身份成功 |
| C06 in-flight | threading.Event 证明 worker_started，再 cancel await | worker 放行前无 Session close/restore，之后最终收束 |
| C07 timeout | 超 drain、退出原 app loop，再放行 worker | pending 报告，coordinator 仍恢复/flush/关闭，无新池偷跑 |
| C08 两 app | 关 A，B 正在请求 | B Session 不关，最后 lease 才全局回收 |
| C09 异常 | startup/flush/restore/worker 异常、重复 cancel、close 时 spawn | 责任不丢、错误可追踪，不伪装通过 |
| C10 SMTP | 停止前未开始与已开始发送 | 停止后无新邮件，已开始发送明确结束/超时 |

屏障测试 finally 必须释放 worker；不能 asyncio.sleep(0) 代替。记录 submit/worker_start/cancel/worker_end/restore/session_close/pool_shutdown：共享缓存 Session 的集中关闭及 restore_start 必须晚于相关 worker_end；一次性 Session 可以在 worker 内请求完成后的 finally 关闭，但绝不能在请求仍使用它时关闭。restore 完成后才能释放出口权。无 touched 时不应凭空 restore。

**门槛：** 新进程读盘完整业务结果及适用运行标志正确；在途 Session 不提前关闭，出口不提前切；放行 worker 后资源最终收束。S05 只有补同场景 baseline 对照后才能更改新旧分类。

## R07：新旧 app 实际读回，并演练阶段回退

### R07.1 三个版本不能混称

baseline 是重构前 HEAD；candidate 是审计冻结的完整未提交 PY00—08；fixed 是本轮修复源码。核对真实模块 __file__、版本和哈希。取不到某份完整源码就写缺失，不能把当前文件改名为 baseline，不能以附件清单冒充源码。

### R07.2 数据与期望先确定

一次构造虚构 golden 数据，再派生各版本独立副本，覆盖旧 PAT/Cookie/账密桶、通用 PAT/Cookie、跨站同名、同名换身份、disabled、五种签到状态、自定义文件名、今日/昨日/90天、用量基线和健康事实。

期望值从已知 fixture/操作确定，并在关闭前保存完整业务结果；不能从待验证磁盘读回来当 expected。逐字段比较账号集合/顺序、站点归属、identity、日期、status、quota/used/used0、过滤、email/monitor/未修改配置字段。固定时间/随机源，确实不能固定的字段逐路径说明；身份/日期/额度/错误/排序不能作为动态豁免。

### R07.3 按六个动作执行

1. 冻结 baseline/candidate/fixed 的源码与运行环境，准备独立虚构副本。
2. baseline/fixed 各自进入真实 lifespan，经 HTTP 登录和读取初始账号/站点/状态/用量/健康。只替换外部传输、时钟、SMTP，不 mock startup/仓储/收尾。
3. fixed 经 HTTP 产生确定结果，保存完整 expected；正常关闭后冻结磁盘。关闭失败必须失败，不能 except BaseException: pass 后继续报通过。
4. **fixed→fixed**：独立新进程启动 fixed，经过真实加载及 HTTP 读回，与完整 expected 和磁盘对账。
5. **fixed→baseline**：复制 fixed 数据到回退副本，按 R02 清空不兼容内部缓存后启动 baseline 实际 HTTP 读取。不能恢复不可信明文换“兼容”。记录旧版规范化/运行标志复位等允许转换。
6. **批前恢复→批前 app**：另建隔离副本，应用当前批回退包及配套批前虚构数据，用对应 app 实际读取；不是调用 read_json/json.loads。

业务文件和缓存分开对账。源码回退不得在真实数据上覆盖修复后已确认记录；“恢复批前数据”仅为隔离演练。旧基线也有 S01，清缓存只能清现有材料，旧代码仍可重新产生泄漏；旧 app 可读不代表可安全生产回退。R03 以后回退应保留 R02；撤回 R02 明确为回到已知缺陷基线，不自动部署。

### R07.4 回退包与比较器门槛

每批包包含新增/修改/删除文件、批前实际内容、可核对补丁/快照及说明。演练只撤回该批，保留前置批次；恢复后核对批前完整哈希和必要 smoke。撤回 R06 仍保留 R02/R04/R05，不能直接还原入口到旧 HEAD。没有历史 PY 阶段快照就记录缺失，不能倒造旧证据。

拟新增 `tests/test_remediation_roundtrip.py` 及独立 app 读回探针。故意删除成功项、改 identity、改 used0、改日期、改排序/disabled 结果、放错数据根，各例必须失败；缺文件、null、or {} / or [] 不能被转换成空期望通过。

交付实际版本、三条读取路径、完整响应/磁盘快照/字段差异、允许转换、缓存失效说明、回退包和负例证据。新增材料不能冒充旧缺失的 snapshot-c-* 或 py08e-report.json。

## R08：按 PY08-A—F 重新裁定

### R08.1 门槛矩阵

| 门槛 | 必须交付 | 不合格替代 |
| --- | --- | --- |
| A 路由/HTTP | 52条显式路由（API50、页面2）方法/路径/顺序/handler映射及业务响应 | 数量相同、只看decorator、继续mock旧入口 |
| B 所有权 | R04矩阵/生产注入、R05隔离、R06资源责任 | import为零、dict is相同、空壳新类 |
| C 数据/回退 | R07实际app读取/完整差异/阶段包 | read_json成功、只有哈希、回到旧HEAD |
| D 命令 | 最终源码对应后端/前端回归、Ruff、类型、构建、lint | 历史522/336数字、只截最后一行 |
| E 生命周期 | 真startup/scheduler/cancel、部分成功、线程超时、磁盘读回 | soft stop、mock startup、空registry/expected |
| F 变更/交付 | 代码/旧测试迁移、回退、独立勘误、未验证边界 | 改历史报告成全绿、新证据冒充旧证据 |

拒绝任何重复 (method,path)，包括同 handler 的重复。8条框架 GET/HEAD 单列，60不能写成新增业务。handler 迁模块后 qualname 可按迁移表改变，但业务映射一一对应，不能强求新 handler 仍指入口函数。

### R08.2 可执行命令模板

以下只在修复启动后使用。先核实 Python 3.11+ 和已安装依赖，记录实际绝对路径/版本/cwd；旧审计使用 .venv/Scripts/python.exe，不假定另一机器相同。$RepairRunner 指 R01 已实现且通过自测的新运行器；$RepairSource 是本批源码副本；每次 data/guard/output 都新建 case 路径。

```powershell
# 每条单独执行、保存完整 stdout/stderr 和紧随其后的 $LASTEXITCODE。
& $RepairPython -X utf8 $RepairRunner --source $RepairSource --data $CollectData --guard-log $CollectGuard pytest tests/ --collect-only -q
& $RepairPython -X utf8 $RepairRunner --source $RepairSource --data $FullData --guard-log $FullGuard pytest tests/ -q -ra
& $RepairPython -X utf8 $RepairRunner --source $RepairSource --data $HostileData --guard-log $HostileGuard --hostile pytest tests/ -q -ra
& $RepairPython -X utf8 $RepairRunner --source $RepairSource --data $ProbeData --guard-log $ProbeGuard script $RepairProbe $ProbeOutput
```

这些变量在调用前均须赋已核实路径；不是把未赋值模板粘贴后运行。hostile 只用刻意构造的虚构环境，不能读取宿主秘密。脚本输出除退出码外，还需完整守卫结束标记和必检结果；保存参数数组、时间和原始输出，不能让后续成功命令覆盖前条退出码。

| 批次 | 已存在测试起点（均在 tests/） | 拟新增 |
| --- | --- | --- |
| R01 | test_conftest_guard.py、test_py00_isolation.py、test_backend_config.py | I01—I08 子进程负例 |
| R02/R03 | test_keys.py、test_py04_keys_service.py、test_py03_upstream_resources.py | test_remediation_cache_identity.py、test_remediation_exit_contract.py |
| R04 | test_py02_repositories.py、test_py07_thin_entry_system.py、各域原回归 | test_remediation_dependencies.py |
| R05 | test_py01_app_factory.py、test_backend_http_contract.py、test_py07_routes_static.py | test_remediation_app_isolation.py |
| R06 | test_py05_checkin_orchestration.py、test_py06_query_monitor_usage.py、test_usage_flush_boundaries.py、test_integration_lifecycle.py、test_py07_lifecycle_resources.py | test_remediation_cancellation.py、test_remediation_resource_drain.py |
| R07 | test_backend_service_checkin_state.py、test_backend_service_usage.py、存储回归 | test_remediation_roundtrip.py、独立读回探针 |
| R08 | 默认离线后端全集、下列前端/静态命令 | 全部新增回归 |

每批按范围传实际测试文件；R08 在冻结 fixed 上执行一轮全量，后续只有新修改/失败才重跑受影响项。记录收集/通过/跳过/排除及原因，test_waf.py 的手工网络性质保持明确。

```powershell
# cwd = $RepairSource。Ruff 的配置默认 fix=true，必须 --no-fix。
& $RepairRuff check --no-fix backend/ balance_server.py
& $RepairRuff check --no-fix tests/
# PowerShell 显式展开 Node 测试，不把通配符原样传给 Node。
$RepairNodeTests = @(Get-ChildItem -LiteralPath (Join-Path $RepairSource 'tests') -Filter '*.mjs' -File | Sort-Object Name | ForEach-Object FullName)
& $RepairNode --test @RepairNodeTests
# cwd = $RepairSource/frontend；先检查 node_modules 实际布局。
& $RepairNode node_modules/typescript/bin/tsc -b
& $RepairNode node_modules/vite/bin/vite.js build
& $RepairNode node_modules/eslint/bin/eslint.js .
& $RepairNode node_modules/eslint/bin/eslint.js . -f json
```

同时在实际工作树执行只读 git diff --check；未跟踪文件另查空白/完整差异，git diff 默认不会覆盖它们。依赖只复用已安装版本，不自动安装/升级或改锁文件。pnpm junction/依赖层级须在副本可正确解析，不能链接回宿主源码并写构建产物；原审计早期 TypeScript 失败来自布局，修复后通过，不能使用 harness-layout-failure 当产品结论。

后端、Node、类型、构建须通过；Ruff 无新问题且不自动修改。ESLint 已知基线退出1、2 error+3 warning，逐项比 [旧JSON](evidence/claude-20260927/evidence/commands/06b-eslint-json.txt)：

- accounts-page.tsx:151、sites-page.tsx:71：react-hooks/set-state-in-effect，error。
- badge.tsx:36、button.tsx:57：react-refresh/only-export-components，warning。
- sites-page.tsx:29：react-hooks/exhaustive-deps，warning。

比较完整文件/位置/规则/级别/诊断；相同数量但换诊断仍算新增。按原规格登记已知基线例外，不写“所有检查全绿”，不顺手修前端。

### R08.3 交付、勘误和状态回写

新增本轮总报告、A—F矩阵、S01—S06/SPEC-S03—S08关闭映射、测试迁移表、所有权/资源表、源码清单、命令索引和回退说明。每条通过能追到版本/哈希、脚本、命令、退出码、完整结果/守卫和具体断言。

保留 DeepSeek 原报告、Claude 独立审计。新增勘误解释路由60的组成、旧附件覆盖/缺失、回退声明不足、8003绑定尝试、意外.env、守卫缺口；只写记录支持的事实，不反推真实泄漏或生产损坏。

修复启动时可登记“修复中/验收未通过”；A—F全通过后才统一 CONTEXT、路线图、ADR实现状态与重构说明的当前状态，链接本轮证据，保留历史完成声明的勘误记录。真实站点/代理/邮件投递/8003服务/真实上游限流仍标未验证，不为补验访问。

**最终门槛：** 任一阻塞项未闭合或证据不足，PY-08仍未通过。A—F全通过只表示Python前置满足，不自动授权Go/SQLite实施。

## 交给执行模型的单批提示词

用户明确启动修复后使用，替换RXX；尚未启动时不要执行：

> 先读 CONTEXT.md、docs/adr/README.md 及相关ADR，再读 docs/reviews/deepseek-python-refactor-remediation-plan.md。本轮只执行RXX及必需子步骤。核对前置批次真实证据和当前工作树，保存可恢复批前副本。按手册的代码位置、对象边界、顺序和测试表实施，不改变外部协议、不扩展范围、不删除失败业务断言。所有产品导入/验证走R01已验证运行器，不启动真实服务或访问真实凭据/上游。默认采用手册方案；实际代码使方案不可行时写明具体冲突、最小替代及如何保持验收，不静默换方案。完成后交付本批报告、完整命令/退出码、修复前失败与修复后证据、测试迁移表和回退包。门槛未过继续处理本批，不声称后续批次会自动补齐。
