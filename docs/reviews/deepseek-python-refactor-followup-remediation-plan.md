# Python 拆分后续修复执行方案（R09—R16）

日期：2026-09-29。状态：**方案已编写，R09—R16 尚未实施**。本轮授权为复核其他阶段、编写方案和维护文档，不据此修改产品或启动未来功能。

入口：[CONTEXT](../../CONTEXT.md)、[ADR 索引](../adr/README.md)、[ADR 0002](../adr/0002-observations-and-checkin-results.md)、[ADR 0006](../adr/0006-python-refactor-before-go.md)。验收以 [Python 原规格](../acceptance/python-refactor.md)、[前轮整改手册](deepseek-python-refactor-remediation-plan.md)及[独立复验](deepseek-python-refactor-remediation-independent-review.md)为依据。领域术语不在本文另行定义。

## 1. 先明确：不是只有 PY-08 出问题

`PY-00—PY-08` 是原开发阶段；`R01—R08` 是前轮修复批次；`F01—F06` 是独立复验发现。本方案沿用 `R09—R16` 标记后续执行批次，不能把 PY-08 与 R08 当成同一项实现。

PY-08 是汇总验收关口。它未通过的原因包含更早阶段的实现、生产依赖和生命周期未完成；**不能把修复缩成重跑测试或改一份 PY-08 报告**。

| 原阶段 | 本轮核对结论 | 修复/复验范围 |
| --- | --- | --- |
| PY-00 基线与隔离 | 当前 R01 运行器和冻结证据可用；不等于所有证据工具均完备 | 保留真实 660 项通过记录；补回退工具失败判定和受控 smoke |
| PY-01 工厂、配置、鉴权 | **配置与工厂接线未完成**；未发现独立的鉴权 HTTP 新缺陷 | F02、F07；真实资源归属随 F03—F05 复验 |
| PY-02 仓储、站点、设置、ref | **仓储本体未发现独立新缺陷**；生产调用仍受 F02 影响 | 保留文件、排序、过滤、GET→合并→POST 和 ref 语义；经真实密钥调用验证所属 app 仓储 |
| PY-03 上游、会话、资源 | **不通过** | F03/F05 的所有权；F04/F06 的恢复和取消 |
| PY-04 密钥服务 | **不通过** | F01 缓存复活、F02 HTTP 接线、F06 补取后恢复责任 |
| PY-05 签到编排 | 原业务回归通过；**取消验收受共享资源缺陷阻塞，不能判整阶段完成** | 真 fast/slow、跨日/换身份、不可变操作编号、已确认结果保存；未证明所有签到字段都错 |
| PY-06 查询、监控、用量 | **不通过**，补查确认 F08/F09 | 正常/取消提交、跨线程归属、快照健康结果、SMTP 停止；保留已通过的 used0/裁剪/过滤断言 |
| PY-07 完整接线、薄入口、关闭 | **不通过** | F02—F06；生产依赖闭环、真实 startup/关闭、最后租约回收 |
| PY-08 最终验收 | **不通过，Go 的 Python 硬前置未满足** | 修复具体阶段后，重新裁定 A—F；C/F 的回退与状态声明也须补齐 |

“未发现独立新缺陷”是有限审查结论，不是无缺陷保证。没有理由重写已正确的仓储、鉴权或前端；也不能因为其现有用例通过，就把实际依赖它们的失败服务判通过。

### 1.1 确认缺陷清单

| 编号 | 级别 / 根因位置 | 已确认事实 | 执行批次 |
| --- | --- | --- | --- |
| F01 | P1，`backend/services/keys.py:_reveal_accounts` | 补取重新采 epoch，已删 key 在零上游命中时重新返回并落盘 | R10 |
| F02 | P1，`balance_server.py:_wire_runtime_services` / `backend/runtime.py:build_runtime` | 显式 app 的 KeysService 缺 deps，真实 HTTP 读默认根并报错 | R11 |
| F03 | P1，`backend/infra/lease.py:run_operation` | provider 实际请求归默认 lease，app/OperationRegistry 在途数为 0，误报已排空 | R12 |
| F04 | P1，`backend/infra/cleanup.py:CleanupJob` | 第二次超时后在 worker 结束前恢复出口，之后 Job 结束且无最终回收者 | R13 |
| F05 | P1，`backend/infra/lease.py:_sync_finalize_sessions_and_pool` | A 超时收尾回收仍被 B 租约持有的 Session/pool | R13 |
| F06 | P1，`backend/services/keys.py:_reveal_accounts` | restore=False 被调用方忽略；失败记录未移交，后续业务仍提交 | R13 |
| F07 | P2，`backend/config.py:60` | 单独导入 app 已经读 `.env` 并写环境，显式 AppDeps 尚未创建；R05.1 配置边界未落实 | R11 |
| F08 | P2，`backend/query.py:1068—1080` | 正常查询 HTTP 成功后用量只标脏；立即读盘/新服务读回仍为旧值，只有异常分支 flush | R14 |
| F09 | P1，`balance_server.py:1236—1241` | 显式 app 的生产确认回调在普通线程提交时依赖缺失的 ContextVar，把 A 观测写入默认 app | R12/R14 |

F01—F06 的时序、结果和行号见独立复验。F07 为本次按阶段补查：`app → auth → config` 在导入期执行 `load_dotenv()`；隔离探针只对虚构源码 `.env` 路径返回哨兵文本，结果 `read_during_import` 非空、`dotenv_value_loaded_before_create_app=true`。**没有读取真实 `.env`，不据此声称发生过真实凭据泄漏。** 原 PY01-C 曾要求先加载再计算常量，R05.1 后来要求将加载移到显式默认构造入口；修复要同时满足时序与隔离，不能恢复先计算旧常量再加载配置的错误。

证据根为 `C:/Users/ytz/.codex/remediation/20260929-codex-review`。F07 脚本为 `evidence-probe/import_config_probe.py`，完整结果为 `data/evidence-import-config/out/import-config-result.json`，守卫为 `guard/evidence-import-config.jsonl`。该脚本退出 0 表示断言缺陷成立，守卫通过。

F08/F09 是本次补查的另外两个确定反例；截至本文共 **9 个确认问题：7 个 P1、2 个 P2**。

- **F08：** 真实 `/api/site/probe-site/query` 返回 200/success，内存 `used=7, quota=42, used0=2`，磁盘及新 UsageService 读回仍为 `used=2, quota=100, used0=2`，dirty=true。观测点在 HTTP 完成后、shutdown 或手工 flush 前；没有声称正常 shutdown 后仍必然丢失。证据为 `data/py06-query-success-flush/out/result.json`。
- **F09：** 真实 create_app 和生产 wiring 为 A 建立独立服务；普通线程调用 A committer 的 commit_pending 和原装配 flush 后，committed=1，A 内存/磁盘仍为空，默认根出现 `fictional-site:A-only`。这是生产回调的线程契约反例，**不是完整 coordinator shutdown 的端到端证据**；当前 coordinator 自身缺少最终 flush 的问题仍须 R14 验证。有效证据为 `data/py06-committer-thread-app-v2/out/result.json`。
- 两个有效探针均以正确行为为目标断言，脚本退出 3、runner 退出 1、守卫通过；命令/完整输出/退出码/日志与结果同 case 保存。详见 [PY06 补查报告](C:/Users/ytz/.codex/remediation/20260929-codex-review/lifecycle-probe/py06-adjacent-findings.md)。F09 的首次非 v2 case 因探针漏两个 AppDeps 必填静态路径失败，是工具用法错误，已保留且不计产品缺陷。

F07—F09 没有做历史 baseline 同场景对照，不另作“历史既有/新引入”的执行级分类；当前实现违反既定整改要求的结论不受此限制影响。

### 1.2 有限的邻接核对清单

以下列出尚需补验的邻接范围；已由 F08/F09 确证的部分单独标出，**不能冒充已经复现了每一种后果**。在相应修复批次先写最小反例，触发后修；未触发要说明观察与理由，不能为了增加测试数改无关实现。

| 核对点 | 已见代码事实 | 要验证的业务后果 / 所属批次 |
| --- | --- | --- |
| 操作编号与身份日期 | `ObservationCommitter` 共享可变 `run_token`；装配未传 validate；usage 参数不含观测日期，快照用 name 填 identity | 同 app 两次查询/快照交错，换身份与跨日，原结果是否进入错误操作或日期；R12/R14 |
| 延后持久化能力 | 普通线程回调错根已由 F09 确证；`_persist_deferred` 只合并 | 补完整 app 退出/coordinator 路径的实例归属与最终 flush；R12/R14 |
| 正常查询与部分快照 | 正常查询未 flush 已由 F08 确证；快照 health 等全站 gather 返回 | 修 F08；另验快照 A 成功、B 阻塞再取消时 usage/health 是否保存；R14 |
| 已登记恢复计划 | query 曾写入 handoff_context，app 退出又整体赋值并置空 restore_plans | 实际关闭后计划和 original 是否丢失；R13 |
| SMTP 排队与已开始 | monitor 先提交再登记；协程取消不等于 raw 排队任务取消 | 占满独立池后排队邮件再停止，与已开始发送分开验证；R14 |
| 服务隔离与反向回调 | 部分依赖仍以 lambda 回读入口；provider 仍有模块 context/configure | 创建 B 后 A 传输/配置不变；真实生产不能借兼容包装重新寻找服务；R11/R12 |
| 密钥加载后的失效 | 磁盘 load、known_owners、删除站点 scopes、session load、脱敏值判定存在不同路径 | 重启后配置保存/删除站点、复用实例 load、补取仍脱敏的结果；按原 R02 契约核对，必要修复归 R10/R11 |

## 2. 实施边界与顺序

只修原规格要求的配置、缓存、依赖、生命周期、持久化和验证缺口。继续使用当前 HTTP/JSON、ref、五种签到结果、当前并发限制、一个共享上游线程池及现有 Session 复用规则；不增加稳定账号 ID、Go、SQLite、Playwright、分页扩展、缓存提速协议或界面功能。需要改变内部接口时迁移调用者和测试，不能改外部业务语义来迎合实现。

现有 R01—R08 和原 PY 报告作为历史保留。当前状态已按独立反证更正为待修复；未来只在本轮真实门槛满足后恢复通过。前轮手册里的安全、凭据、数据兼容和验收要求继续有效，本方案不因某项未逐字重复而豁免它。

| 批次 | 目标 | 前置 / 完成条件 |
| --- | --- | --- |
| R09 | 冻结起点、验证工具、保存和转换反例 | 可复现真实失败；工具失败不能返回通过；有可恢复批前文件 |
| R10 | 关闭 F01，统一缓存代次贯穿 | R09；旧结果不输出、不写回、不在重启后复活 |
| R11 | 关闭 F07/F02，完成配置及 app 密钥依赖接线 | R10；显式 app 不读默认配置，真实四类账号 list/create/delete 隔离 |
| R12 | 关闭 F03/F09，接通操作、provider 和实例确认能力 | R11；生产 raw Future 属于正确 app/operation，关闭先阻断提交；跨线程仍指正确实例 |
| R13 | 连贯关闭 F04/F05/F06 与恢复计划缺口 | R12；超时仍保责任、恢复门禁有效、非最后租约不回收共享资源 |
| R14 | 关闭 F08，补齐 PY05/PY06 确认、持久化和 SMTP 边界 | R12/R13；F09 在完整收尾路径复验；身份日期/操作不串、正常与取消均落盘、停止后无排队新发送 |
| R15 | 同版数据往返与逐批回退 | R10—R14；真实 app 读取、完整比较、负例、每批演练及缓存回退说明 |
| R16 | 按原阶段和 PY08-A—F 最终裁定 | R09—R15；一个冻结版本的全部回归、交付与结论一致 |

同一文件只有一个执行者修改，尤其 `balance_server.py`、`keys.py`、`app.py`、`lease.py`。可并行做只读审查、设计反例和独立证据核对，不能在共享工作树并发改这些文件，再用变化中的快照拼接“通过”。每批结束只声明本批满足的条件；后续仍有已知缺陷时，总验收继续未通过。

## 3. R09：冻结与验证工具

1. 先核对当前 HEAD、分支、全部未提交/未跟踪源码和 `CLAUDE.md` 的 Git 防事故约束。不要把 `git archive HEAD` 当成当前源码，也不执行 reset/clean/自动提交或对象库维护。
2. 在工作树外新建本轮根，准备 `source-before`、各批 `source-fixed-Rxx`、`data/<case>`、`commands`、`guard`、`rollback/Rxx`。目标必须是未使用的明确绝对目录，路径经 resolve 后在本轮根内；不调用复制工具的覆盖删除分支去重建旧证据目录。
3. 使用审阅的源码清单排除真实 `.env`、业务 JSON、日志、缓存、`.git`。保存内容、大小、SHA-256 和新增/修改/删除标记；只有哈希不能回退。依赖复用既有版本，不安装升级，不改锁文件。
4. 先验证 R01 守卫的关键正负例：导入期文件/网络拒绝、Python 子进程继承、日志/结束标记缺失、被测脚本非零。守卫本身未满足前只修工具，不运行不受控产品。无 controller 虚构 Mihomo 配置不能被继承环境覆盖。
5. 修正回退工具的总判定：恢复内容不符、未撤回文件变化、smoke 非零、必填结果缺失/false、守卫失败，任何一项都必须导致总退出非零。smoke 经 R01 跑真实 app 读取，不是直接 `subprocess import`。在虚构包内分别造坏哈希、缺文件、smoke 失败、缺结果的负例，确认失败判定有效。
6. 将 F01—F09 的独立脚本冻结入本轮证据，记录源码哈希、完整参数和输出；以“产品正确行为”为断言转换成正式回归。原脚本有的退出 0 是断言缺陷成立，不能原样把退出 0 当关闭依据。结构迁移用真实调用与隔离证明，不捏造先红业务失败。
7. 既有 `660 passed` 作为修复前事实保留；源码未变无需为了数字再跑一遍。每批只跑相关测试，最终 R16 再同版全量。

## 4. R10：密钥代次贯穿（F01）

修改入口：`keys.py` 的 `_keys_list_impl`、`list_account_keys`、`_reveal_accounts`、`reveal_key_values`、`_keys_cache_store_if_complete`、create/delete 及失效方法。

1. 在首次列表读取前保存不可变的 owner、配置 revision 和 cache epoch。已有字段可复用；需要载体时只做内部小结构，不新增 HTTP 字段。
2. 将该快照传到补取队列、reveal_lock 等待、prepare、直接补取、代理重试、缓存写回和最终输出。**不得在 `_one` 或重试开始时重采 epoch 给旧 rows 重新授权。** 每个 await 后按已有纯定位检查复核，不能借复核触发登录/WAF或重发写操作。
3. create/delete 上游成功后推进发起 owner 的 epoch，并先完成对应缓存失效落盘；写后 refresh 是新读取，使用新 epoch。保留顶层 `success:true`，refresh/配置变化失败只影响嵌套 account，不把成功写操作改报失败诱导重试。
4. 旧读取被拒绝时只丢它自己的结果，不清除另一新请求刚写入的有效新代缓存；同 key ID 的其他 owner 不受影响。refresh 失败、写盘失败分别按原 R02 契约诊断，不能谎称重启安全。

必验矩阵：原 F01 时序；分别在 prepare、等锁、首轮补取、代理重试前完成删除；create/delete 与旧读取交错；失败写操作不失效；配置换身份；其他 owner 同 ID；新代先完成后旧代返回；失效后刷新失败再新进程读盘。补取接口仍脱敏不得标成可导出的明文。原 `test_keys.py`、`test_py04_keys_service.py`、`test_remediation_cache_identity.py`、`test_remediation_exit_contract.py` 业务断言保留。

## 5. R11：配置和显式 app 接线（F07/F02）

### R11-a 配置时序

修改 `backend/config.py`、`backend/services/auth.py`、`backend/app.py` 与入口默认配置组装。`import backend.app` 只定义，不读 `.env`、生成密码、建池或调度；显式 AppDeps 使用传入配置。默认入口经明确的 `load_default_config` 边界读取 `.env`，先完成环境优先级解析，再建立路径、代理、认证和 provider 依赖。

不能只删除顶层 load_dotenv 而保留已在导入期算好的旧常量用于生产；也不能先算 DefaultConfig 默认字段再补加载。兼容常量可保留明确默认语义，生产改取冻结配置或绑定实例。旧 `test_PY01C` 中“必须顶层调用”的结构断言迁为环境/.env 优先级和实际路径断言，保留其原行为目标。

用独立受控子进程覆盖：只 import；显式 AppDeps（源码根故意有虚构冲突 `.env`）；默认入口；环境与 `.env` 冲突；空/缺密码；相对数据根和不同 cwd。默认缺密码仅允许写虚构指定文件；显式配置不得因此触碰默认根。

### R11-b 每 app 的密钥与上游依赖

修改 `build_runtime`、`_wire_runtime_services`、`_build_key_deps`、session IO、账号配置保存/失效路径及相应 provider 组装。

1. 每个 KeysService 完整绑定本 app 的账号/站点仓储、数据/缓存路径、当前配置 revision、传输、会话读写及资源能力。**不能仅调用旧 `_build_key_deps(runtime.keys)`**：旧 builder 仍回读入口路径与兼容包装。
2. AgentRouter session 的加载、替换、保存和 binding 校验都指向所属 app。配置成功保存后的失效也作用于同一服务实例；失败保存不推进 revision。站点删除和重新加载按 R02 归属规则核对，不留下绕过实例的失效路径。
3. 生命周期每轮现取该轮 lease 和 session scope，不能在构造期获取默认 lease 或捕获上一轮的 scope。结束后的显式服务不能静默落回默认租约继续业务。
4. provider 的传输、WAF/协议上下文按 app 注入，后建 B 不能覆盖 A 的模块全局 hook。入口兼容名只向默认 app 转发；生产服务直接依赖窄接口或服务方法。迁移测试注入点，不为保留 `monkeypatch(bs, ...)` 而继续反向业务回调。

必验：默认与显式 A/B 三根使用同 site.id/name/key ID、不同凭据；真实登录后四类账号及通用 PAT/Cookie 经 `/api/keys/list/create/delete`；同时核对响应、上游捕获凭据、session/cache 磁盘。真实 startup 和连续两轮 lifespan，B 建立后 A 仍取自己替身，A 登出不影响 B。禁止用直接 `put_list` 替代 HTTP 证明。保留 PY01/PY02、per_app_state、app_isolation 和 R10 回归。

## 6. R12：真实操作所有权和确认能力（F03/F09）

涉及 `runtime.py`、`app.py`、`infra/operations.py`、`infra/lease.py`、providers、upstream、query/checkin/usage_schedule，以及 observations/ledger 的窄接口。

1. 每个业务操作建立唯一的 app/lifecycle/operation 归属和不可变运行编号。一次业务含多个 raw Future 时全部归入这次操作，不用固定字符串覆盖另一在途请求；任务表与请求内操作表分工明确。
2. 真实 New API/AnyRouter/AgentRouter、WAF、控制器、出口探测、密钥登录等提交使用所属操作的租约。默认入口也是一个明确 app；**生产不得无条件回退 default_lease()**。只剩必要兼容调用时列出调用者及用途，不能成为实际 HTTP 的旁路。
3. raw Future 提交、登记、关闭拒绝形成一致边界：关闭先使业务入口 accepting=False，再取消受管协程。与 begin_stop 并发的提交，要么被拒绝且没有启动 worker，要么已登记、由收尾持有，不能出现已提交未登记空隙。OperationRegistry 与 lease 索引指向同一操作责任，不能两份账都不完整。
4. 每轮 lifespan 建立新的可接收操作表或等价完整状态，不能只更新旧表的 lifecycle_id 而遗留 accepting=False；app.state/runtime/提交者全指本轮。旧 finally 只能清自己的操作，不能覆盖新轮。
5. 确认/持久化回调绑定明确服务实例与路径，不能在线程里依赖“当前 ContextVar”。`begin_run` 返回的编号由每个调用者携带，confirm/pending/flush 按该编号；不再由 app 的单一可变 run_token 推断过去操作。
6. 原身份、认证方式、日期和可选同步 decoder 随操作登记。decoder 只能解析已有响应，不登录、不重试、不发送新请求；不能确认的迟到原始响应记未确认，不能编造成功。身份/日期的实际合并规则在 R14 完成。

必验：F03 使用真实 provider，仅替换 Session.request；在 worker_started 后断言 app 与 operation 的归属，再取消等待者。关闭不得报告 drained；停止后现有服务再次提交被拒绝。覆盖三类 provider、fast 请求、后台派生任务、关闭与 submit 并发、两 app、连续两轮和原 loop 退出。测试不能只手工 `lease.submit` 绕过生产路由/provider。

## 7. R13：恢复、超时和共享回收（F04/F05/F06）

这些职责须按顺序连续完成，允许小步提交，但所有子项通过前不能关闭 R13。

### R13-a 整轮出口责任

keys/query 使用同一进程资源管理边界持有出口操作权，不以各 app 的 asyncio.Lock 代替共享控制器的所有权。在 prepare/读取原节点和可能切换前进入保护区，整轮唯一 operation 保留 original/touched、相关 raw 集合及恢复结果；不能把整轮责任寄托在某一次可被后续同名请求覆盖的记录上。

restore False、异常、取消或结果不可确认都保留最小恢复记录；检查返回值并移交，不能在 finally 丢弃局部 rotator。app 收尾只能接管已有计划，不重新赋 `restore_plans=()` 清空。没有实际 touched 不凭空恢复，`select_node=False` 不当成功、`_api` 返回 `{}` 的旧成功契约不误改。

### R13-b 调用方有界等待，收尾持续持有

调用方等待到期可返回 pending，Job 仍强持有未结束 raw Future、原归属、确认项和恢复责任。raw 结束通知或受控轮询推进后续阶段；**不得第二次 timeout 后继续 restore 并把 Job 标完成**。

顺序为：业务 raw 真正结束 → 解析/确认可确认结果 → 恢复出口 → 完成所属实例的提交与 flush → 释放操作/租约 → 满足全局条件才回收。任一步失败保留诊断和剩余责任；重复 cancel 不能取消唯一收尾者。restore 的 raw 本身仍在途时不得二次 PUT，也不得关闭其 Session/pool。

有在途或收尾正在执行的 Job 保持活跃；已无在途但恢复失败时可移交最小 recovery record、让空闲 coordinator 退出，门禁记录继续存在。下次明确操作/启动仅在旧 generation 无在途后按原手册受控核对并恢复，不做无限重试。

### R13-c 门禁与最后租约

恢复门禁同时覆盖新 acquire 和现有 lease 的、依赖该未知出口的业务 submit；内部 cleanup-only 能力可恢复，不能与 acquire 互等。不要阻断无需该代理的独立本地读取，也不要通过另建池或新 generation 绕过未完成工作。

正常关闭与延后 finalize 共用最后租约判定。在同一锁保护的状态转换中检查其他有效租约、业务 raw、恢复 raw 及清理使用者，然后标记可回收；新 acquire/submit 不得在检查与关闭之间抢入。实际等待、close/shutdown 在锁外执行，避免阻塞完成回调。B 即使暂时空闲，只要仍持 lease，A 就不能全局回收它的资源。

必验：F04 worker 保持阻塞超过两个原等待窗口，带 touched plan，先退出原 loop 再放行；F05 A 超时/B 仍有效；F06 真轮换器恢复 False 后再发依赖该出口的业务；恢复请求自身超时；重复取消；prepare 异常；恢复后新 C 重建；最后租约关闭与新 acquire/submit 竞争。对共享缓存 Session 的集中回收，事件必须满足 `worker_end < restore_start < restore_end < shared_sessions_close < pool_shutdown`（无 touched 则无 restore）；一次性 Session 允许在 worker 内、其最后一次请求真正结束后的 finally 关闭，不能套用上述集中回收顺序。所有 Job 只有责任实际完成或明确移交后才结束。

## 8. R14：PY05/PY06 的已确认结果与停止边界（F08）

在已有生产操作机制上修，不能另建一套专用取消框架。主要位置为 `checkin.py`、`query.py`、`usage_schedule.py`、`monitor.py`、`services/observations.py`、`infra/ledger.py`、usage/health/state 服务。

1. 单项解码成功即绑定原站点、账号身份、认证方式与操作日期并确认；await 后用当前仓储校验。跨日与换身份按 CONTEXT/ADR 0002 拒绝错误继承；不把 name 冒充 identity，不增加稳定账号 ID。迟到观测应按已确定业务规则保存到原日期或明确拒绝，不得静默改写成提交当天。
2. 正常批尾、异常、取消、延后 Job 的最后一步都有实际 flush。保留 used0 首次确认口径和批量写入，不能为了持久化安全退成每账号重写全部历史。快照中单项成功的 health 与 usage 一起考虑，不能等另一账号完成才承认它存在。
3. ledger 的认领、合并、持久化完成分别表达；合并抛错或 flush 失败不能丢掉唯一可重试/诊断的责任。严格区分身份校验拒绝和写盘失败，不能统称“已处理”。不清空无法读取的真实历史换取测试成功。
4. 同日同身份 signed/already 保留；跨日/换身份不保留。状态 running/task/current/next_at 只由所属运行清理；两个并发操作的确认和 finally 不相互覆盖。
5. SMTP 用独立同步资源和明确 operation 登记。停止前未开始的队列项尝试取消并以 raw.cancel 返回事实判定；取消失败就按已开始/在途继续追踪。停止后不调度新的发送，已开始发送明确结束/超时；app 关闭也接管剩余发送责任，不取消整个 ASGI server task。

必验组：同 app 两次同站查询与查询/快照交错；A 成功/B 阻塞后取消（fast、slow、query、snapshot 分开）；成功响应后立即独立进程读盘；换身份/跨午夜；普通线程延后提交核对 A/B/默认根；写盘失败后重试与诊断；100 条记录仍批量落盘；SMTP 池被屏障占满时排队→停止，以及已开始→停止。保留所有 PY05/PY06、usage_flush_boundaries、integration_lifecycle 和既有取消测试，不用软停止替代 task.cancel。

## 9. R15：数据兼容与可执行回退

沿用原 R07 六动作与严格比较器，补齐未完成部分。区分重构前 baseline、前轮 candidate、本轮 before、各批 fixed，保存实际源码及哈希，不能给当前源码改名冒充旧版。

1. 同一虚构 golden 数据派生独立副本，覆盖所有账号桶、跨站同名、同名换身份、disabled、自定义文件名、五种签到状态、今日/昨日/90 天、used0、email/monitor 和未修改字段。
2. 使用本轮最终 fixed 的真实 lifespan/HTTP 产生结果，预先保存完整 expected，再关闭冻结数据。独立新进程 fixed→fixed、fixed→baseline 实际读取；业务文件与内部缓存分开比较，不能用 read_json 冒充 app 启动加载。
3. fixed→baseline 按旧 R02 失效不兼容缓存，不恢复不可信明文换兼容；旧代码可重新产生历史缺陷，读得回不等于可安全部署回退。
4. 每个 R09—R14 包都从**该批完成后的真实冻结源码**创建隔离副本，应用该批回退包，只撤该批、保留前置批次，核对批前完整文件集/哈希并用对应 app 读取批前虚构数据。不能从最终 R14 树只撤早期 R11、却保留依赖 R11 的后续变更。补演练旧 R02—R05-cont 可恢复的包，同样需要对应批后的完整源码；来源缺失时如实列缺失并维持该门槛未闭合，不倒造历史包。源码回退不覆盖用户真实成功记录。
5. 比较器负例包含删成功项、改 identity/used0/日期/顺序、误过滤disabled、错数据根、缺文件/null。回退工具负例按 R09 已修的失败判定执行，所有故意破坏都必须非零、结果明确失败。

## 10. R16：最终验证、报告和状态

先修完代码再冻结一个完整 fixed，记录哈希。报告后若源码/测试变了，重跑受影响项并更新绑定版本，不能拼接不同快照的成功输出。

产品命令必须用 R09 已验证 runner；每例独立 data/guard/output。PowerShell 参考形式（**实施后使用；变量须赋已核实的绝对路径，不在计划阶段执行**）：

```powershell
$RepairArgs = @('-X', 'utf8', $RepairRunner, '--source', $RepairSource,
    '--data', $RepairCase, '--guard-log', $RepairGuard,
    '--env', "MIHOMO_CONFIG=$RepairMihomo", 'pytest', 'tests/', '-q', '-ra')
& $RepairPython @RepairArgs *> $RepairOutput
$RepairExit = $LASTEXITCODE
Set-Content -LiteralPath $RepairExitFile -Value $RepairExit
# 总判定还必须核对 runner-summary 的必填 true、守卫结束记录和具体断言。
```

| 验证 | 要求 |
| --- | --- |
| 后端 collect/full/hostile | 收集、通过、跳过、排除及原因完整；`test_waf.py` 仍为默认排除的手工网络脚本 |
| 独立反例与按阶段回归 | 所有 F 项转为正确行为断言通过；不能仅保留“缺陷存在”的退出 0 脚本 |
| Ruff | `check --no-fix backend/ balance_server.py` 与 `check --no-fix tests/`；不能自动修改源码 |
| Node | 在副本显式枚举所有 `tests/*.mjs` 再 `node --test` |
| 前端类型/构建/lint | 副本依赖布局正确后运行 tsc -b、vite build、eslint 与 JSON 诊断；不指回宿主源码写产物 |
| ESLint 基线 | 只接受前轮已记录的同文件/位置/规则/级别诊断；数量相同而诊断改变不是通过 |
| 文件完整性 | 实际工作树 `git diff --check`，另检查新增文件；保留代码/测试迁移表与每批回退材料 |
| 路由/所有权/生命周期 | 52 条显式路由（50 API+2 页面）及8框架方法单列，任何重复 method/path失败；真实app依赖、取消与磁盘读回联合验证 |

最终交付放入新的 `docs/reviews/remediation/<本轮run-id>/R09…R16/`，每批包含：范围、已确认事实、变更和旧测试迁移、完整命令/cwd/版本/退出码、守卫/断言结果、源码清单、回退包/演练、未验证边界。新目录实施时再建，不预写通过报告。

总报告同时给出 **PY00—PY08 原阶段矩阵、F问题关闭矩阵、PY08-A—F 矩阵**。每项通过应追到同版源码、真实入口、断言与完整结果。任何确认问题未关闭、强制证据缺失或静态邻接点未给明确核对结论，仍不通过；不能只说“修了 helper、660 变成更多测试”。

状态统一回写 CONTEXT、路线图、ADR 实现状态、REFACTOR_NOTES 和交接入口；保留历史报告与勘误。**真实站点、代理、邮件投递、8003 服务与上游限流仍未验证**，不为补验访问。PY-08 通过也只说明 Python 前置满足，不自动授权 Go/SQLite 或其他功能。

## 11. 给执行模型的提示词

用户另行启动修复后，可使用下面模板；**阅读本文不构成开工授权**。若用户已明确授权整个 R09—R16，应按依赖持续完成，不在每个文件或内部步骤重复询问。

> 先读 AGENTS.md、CONTEXT.md、docs/adr/README.md、ADR 0002/0006；再读原 Python 验收规格、前轮整改手册、独立复验和本方案。执行用户明确指定的 Rxx 范围。先冻结真实批前源码和回退包，所有产品运行走已验证 R01 隔离运行器，用虚构数据与传输。保留已有契约和业务断言；先复现，再修真实生产调用链，不能仅修测试 helper、补类定义或改报告。落实本批逐项门槛，并核对相关静态邻接点；不扩展产品功能。保存完整命令、退出码、守卫、正确行为断言、源码哈希和回退演练。门槛未过继续处理本批，仍有其他批次缺陷时不宣称 PY-08 通过。最后交付本批报告与剩余事项；未授权的后续阶段不开始。
