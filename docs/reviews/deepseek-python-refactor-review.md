# DeepSeek Python 拆分重构独立审查

审查日期：2026-09-27  
审查对象：`codex/python-refactor-deepseek` 工作树，`HEAD=29226ab6d5c825f36fcccb580891850797a4fb3a`，包含全部未提交的 PY-00—PY-08 改动  
审查依据：[Python 拆分验收规格](../acceptance/python-refactor.md)、各阶段报告、当前工作树源码、独立验证输出，以及 [Claude Desktop 交接说明](claude-desktop-handoff.md)

本报告已完成。2026-09-27 续作核对了 Claude Desktop 会话 `034d641e-03be-4ff4-83d8-8730b9bf3a5a` 的原始附件，补齐规格审查、执行记录和逐阶段矩阵。**审查完成不表示重构验收通过，也不表示问题已修复。**

## 版本与证据来源

原始审查目录为 `C:/Users/ytz/AppData/Local/Temp/deepseek-python-review-20260924-7e39`。其中 168 份命令、探针、守卫日志、规格审查和冻结清单已逐字存档到 [evidence/claude-20260927](evidence/claude-20260927/index.json)，复制前后 SHA-256 全部相同。下文的 `E/` 指该存档目录。它不包含真实运行数据、依赖目录或完整冻结源码；脚本原有绝对路径未改写，重新运行时须按原运行器设置隔离副本和虚构数据。

- 续作于 2026-09-27 19:22（Asia/Shanghai）重新核对冻结清单内的 **338 个文件：0 处变化、0 处缺失**；HEAD 与分支仍如上。见 [resume-confirmation.json](evidence/claude-20260927/resume-confirmation.json)。本次没有重跑全量测试。
- 原规范 11 份中 9 份逐字相同；差异在 `CONTEXT.md` 和路线图的完成声明。未发现验收细则正文被降低；问题在于验收例外被错误解释。见 `E/evidence/spec-comparison.json`。
- PY-08 的 153 条完整路径/哈希声明均匹配；此前阶段哈希与最终不同属于阶段演进，不能据此声称伪造。`Temp/py08/final` 的 73 个入口/backend/tests 源文件后来也完成字节哈希核对，0 差异，见 `E/evidence/report-source-copy-hashes.json`。
- 27 份基线后端测试中 26 份原件不变，`tests/conftest.py` 为 +54/-0；pytest 配置与 73 个前端文件未变。未跟踪的既有规划文件不能一律算作 DeepSeek 新增成果。
- 结论综合[原始规格审查](evidence/claude-20260927/probes/evidence/spec-axis-review.json)、双版本行为/生命周期探针和 09-27 集成探针；本报告的 `S01—S06` 与原始规格轴的编号不同，后者在补充节统一写作 `SPEC-Sxx`。

## 结论

**不通过。不能按原始规格认定 PY-00—PY-08 全部完成，不能认定 PY-08 Go 前置满足。**

这不是因为测试数量不足，也不是因为所有重构都没有价值。当前交付确实完成了大规模文件拆分，保持了大量 HTTP、数据和测试契约；最终独立命令也记录了 `522 passed`、Ruff 通过、Node 测试 8/8、前端构建成功，52 条显式路由与基线顺序和 handler 对账一致。但验收规格把架构所有权、运行期反向依赖、跨账号明文泄漏和资源收尾列为硬约束，现有报告把其中几项降级成“历史问题”或用较弱的探针替代了规定场景。

本审查区分三类问题：

1. **历史缺陷且本批明确要求处理**：明文密钥跨账号泄漏，以及取消/资源收尾门槛未闭合。不能因基线也失败就自动豁免。
2. **结构验收未完成**：下层通过 `_owner` 反向读取入口业务函数和状态；工厂注入的配置/任务没有控制实际生产路径。这类问题按新架构门槛判断，不强行归类成行为回归。
3. **重构新引入的行为回归**：密钥出口切换把布尔 `False` 当作切换成功，导致切换失败后仍在原出口上重试。这是目前唯一有双版本执行对照确认的行为级新回归。

除非这些问题被修复并以对应验收场景重新验证，不能进入 Go/SQLite 阶段。按规格 §13，A—F 只要有一项证据不足或不通过，路线图就不能把 PY-08 标记完成。

## 按严重度排序的发现

### S01 [P1，验收阻塞] 跨账号明文密钥缓存泄漏被错误归为 M2 遗留

**位置：** `backend/services/keys.py:628,663,682,1049`。明文缓存键使用 `f'{ctx.ref}:{token_id}'`，不含账号名、站点身份或稳定账号标识；列表缓存键则使用 `f'{ctx.ref}|{ctx.name}'`。

**触发条件：** 删除或重排账号，使另一个身份占据相同 `ref`，并且该身份恰好存在相同的上游 token ID；随后读取密钥明文。

**实际影响：** 新账号可在零上游请求的情况下得到旧账号的完整明文 sk-key。该问题会把一个上游账号的调用凭据暴露给另一个账号上下文，属于跨账号数据泄漏。

**复现证据：** PY-04 报告的 `cmd-09-cache-identity-probe.txt` 已记录：删除 Alice 后 Bob 占据同一 ref，Bob 收到 Alice 的明文，且上游请求数为 0；该场景与重构前 HEAD 逐字对账，说明不是本批新引入，但确实存在于待验收交付中。交接说明还记录了同一行为探针的独立复现。

已直接核对 `E/probes/behavior/data-{baseline,final}-results.json` 的 `key_identity_leak`：同 ref、同名换身份后返回旧身份的完整调用密钥，读盘恢复后仍如此，`cross_identity_secret_leak=true`。因此修复还须覆盖列表缓存和磁盘恢复，不能只修改明文缓存的 `ref:id` 键。附件中的密钥均为明确构造的虚构值。

**对应条款：** `docs/acceptance/python-refactor.md:147` 明确允许一般 cache identity 历史不足留到 M2，但明确规定“确证跨账号泄漏则作为显式正确性修复处理，不掩盖”。因此 PY-04 不能只写“通过，M2 再改”，PY-08 也不能据此全通过。

**最小修复方向：** 在不扩大本批功能范围的前提下，使明文缓存键绑定不可混淆的账号身份。优先使用现有稳定身份或新增明确的迁移/失效策略；若当前协议无法提供稳定身份，应在读取时验证缓存所属账号的完整身份并拒绝不确定命中，同时补充删除、重排、同 token ID 的回归测试。不能只把报告措辞改成“安全风险”。

### S02 [P1，验收阻塞] 下层仍通过入口模块反向调用业务依赖和状态

**位置：** `backend/checkin.py:70-100`、`backend/query.py:73-105`、`backend/monitor.py:61-100`、`backend/usage_schedule.py` 的同类绑定；入口在 `balance_server.py:1696,1706,1730-1732` 以 `sys.modules[__name__]` 安装这些域。`backend/services/keys.py:336-350` 也通过 `_owner_attr()` 从入口按字符串取缓存。

**触发条件：** 运行任意签到、查询、监控、用量或密钥服务路径；这些模块会保存入口模块对象，再用 `getattr()` 读取入口函数、状态和常量。

**实际影响：** 依赖方向仍是“领域模块 → 组合入口”。入口仍然是业务状态和兼容函数的运行期所有者；下层并非由显式依赖注入独立运行。入口重载、多个 app 并存、依赖替换或后续迁移会继续受到隐式全局命名空间约束，违反“不得用下层反向导入/动态反向调用入口伪装拆分完成”的验收边界。

**复现证据：** 当前源码可直接复核 `_owner`、`_name()`、`_call()` 和 `sys.modules[__name__]` 安装链。PY-08 所有权探针输出“AST 反向引用 0”只排除了静态 `import balance_server`，同时明确把 `upstream._owner` 标成“模块引用，允许”；该判据没有检查运行期 `getattr(entry_module, name)`。入口仍定义三套签到状态（`balance_server.py:315-363`）、`monitor_state`，以及多组出口/锁状态。交接中的 AST 盘点记录了 205 处常量名读取或调用。

另有可直接复核的生产期覆盖：`balance_server.py:1349-1360` 将 `keys_service.resolve_key_ctx` 和 `keys_service._KeysExitRotator` 替换成现读入口名字的代理。它维持了旧 monkeypatch，却使服务的显式注入点被入口回调覆盖。`tests/test_py07_thin_entry_system.py:120-123` 还把各域 `_owner is bs` 固化为预期。此处确认的是依赖方向不符；“重载一定递归”等未独立复现的推断不作为确定缺陷。

**对应条款：** `docs/acceptance/python-refactor.md:15` 禁止动态反向调用入口伪装完成；§12 PY07-F（`192`）要求无“等价动态反向调用”，并要求检查 provider 保存的函数/lambda 是否捕获入口业务对象；§13 PY08-B（`204`）要求无隐式反向依赖。

**最小修复方向：** 把领域模块需要的函数、状态和资源改成明确的 `Deps`/服务对象字段，由工厂或组合层创建并传入；下层不得保存入口模块对象，不得用字符串名回读入口。兼容 monkeypatch 需要迁移到明确的注入点并用真实 HTTP/生命周期调用验证，而不是继续扩大 `_owner` 兼容层。

### S03 [P1，验收阻塞] 工厂 `data_dir` 与任务表没有成为实际生产路径的控制点

**位置：** `backend/app.py:69-83,216-218`；实际数据路径仍由 `backend/config.py:62-81` 的导入期全局常量决定，并在 `balance_server.py:182-184,829-838` 等处消费；入口的任务与启动流程仍在 `balance_server.py:1523-1555`、`_startup_event_impl` 以及模块级 `_spawn` 链上。

**触发条件：** 创建两个使用不同 `AppDeps.data_dir` 的 app，或创建/关闭 app 后观察实际配置文件、任务注册表和监控任务。

**实际影响：** app A 和 app B 的 `data_dir` 只写入 `app.state`，实际 handler 仍读取共享的 `backend.config`/入口路径常量，导致两个 app 可以读到同一份文件。任务同样可能注册到默认入口的 registry，而不是当前 app 的 registry；关闭 app 时无法可靠收束实际运行任务。

**复现证据：** 已直接核对并存档的 2026-09-27 集成探针：[factory-config](evidence/claude-20260927/probes/integration/11-final-factory-config.json) 退出码 1，两个 app 各自的数据根均未生成文件，两个 app 都读到 `belongs-only-to-a`，`actual_config_path` 指向共享的隔离默认位置；[factory-tasks](evidence/claude-20260927/probes/integration/11-final-factory-tasks.json) 退出码 1，当前 app registry 为 0、默认入口 registry 为 1，且 `task_done_after_app_close=false`、`monitor_running_after_close=true`。这是原审查的执行证据，本次只复核附件，没有重新执行。

**对应条款：** `docs/acceptance/python-refactor.md:87` 要求依赖从组合层传入且同一个 app；PY01-C 要求数据根正确；PY01-E 要求 app 间状态隔离；PY07-D（`190`）要求顺序启动/关闭时任务不重复且资源可重新创建；PY08-B 要求所有对象的创建、共享和关闭责任明确。

**最小修复方向：** 让仓储、服务、启动任务和资源池从当前 app 的依赖对象读取路径/registry；不要只在 `app.state` 记录 `data_dir`。补充两个不同数据根的 HTTP 往返、两个 app 顺序 lifespan、关闭后实际任务为空的集成测试。

### S04 [P2，新引入行为回归] 密钥出口切换把 `False` 当作成功

**位置：** `backend/services/keys.py:789-795`。`_select()` 调用注入的 `select_node()`，却用 `ok is not None` 判断成功；`balance_server.py:1323` 和 `1365-1373` 的注入实现明确返回布尔值。

**触发条件：** 密钥批量明文读取遇到限流，出口轮换器调用 mihomo `select_node()`，而切换失败返回 `False`。

**实际影响：** `False` 被当成成功，`_touched` 被置为真，流程继续探测出口并重试取密钥；可能仍在原限流出口上发送重试请求，并在恢复路径中递增出口代数、重建 Session。失败切换不应增加一次代理重试。

**复现证据：** 交接中的双版本行为探针 `key_failed_rotation`：基线在 4 步后结束，`proxied_retries_after_all_puts_failed=0`；最终版多出 `egress`、代理 POST 和 `PUT original` 三步，计数为 1。该结果是重构后行为差异，不是旧缺陷。

原始对照现存于 `E/probes/behavior/data-{baseline,final}-results.json` 的同名场景。旧 `_MihomoGroupSwitcher._api()` 用 `None` 表示失败、`{}` 表示成功，因此旧 `is not None` 当时正确；拆分后换成布尔契约才出现差异。按已证实的“错误重试与多余恢复”影响定为 P2，仍须修复才能满足行为兼容门槛。

**对应条款：** PY04-C/PY03-B 要求出口轮换与 Session 代数保持既有语义，PY08-A 要求业务行为与 HEAD 一致。

**最小修复方向：** 统一 `select_node` 的返回契约。若契约是布尔值，直接使用 `if ok:` / `return bool(ok)`；若要保留 `None`/对象语义，则必须把注入接口和所有替身一起改成同一契约，并补成功、失败、恢复失败三种对照测试。

### S05 [P2，资源收尾证据不足，可能为新增问题] 超时后关闭仍在途请求使用的 Session

**位置：** `backend/upstream.py:212-277`。`_drain_pool_bounded()` 超时后在 `:252-256` 调用 `pool.shutdown(wait=False)`，随后 `release_resources()` 在 `:275-276` 无条件调用 `http.close_all_sessions()`。

**触发条件：** 上游线程池中仍有未完成请求，等待超过 `POOL_DRAIN_TIMEOUT`。

**实际影响：** 在线程仍运行时关闭其 Session，可能中断请求、造成异常或让线程后续使用已关闭的传输对象。交接探针记录 `timed_out=true`、`pool.drained=false`、`thread_future_running=true`，同时 `closed_while_running=[true]`。

**证据边界：** 资源探针只有最终版，没有基线执行级对照；因此不能把“新增”写成已完全证明的新回归。静态上旧退出逻辑没有主动关闭全部 Session，最终版明确引入了超时后关闭路径，所以应作为 P2 待修/待对照项处理。

已核对原始 [resources-timeout](evidence/claude-20260927/probes/lifecycle/probe-final-resources-timeout.json)：`thread_future_running=true` 与 `closed_while_running=[true]` 同时存在，事件顺序是 `request-start → session-close`。正常关闭场景成功不能替代此超时路径的验收。

**对应条款：** PY07-E（`191,195`）明确要求不能把协程取消当线程请求结束，并要求资源按顺序回收且可证明。

**最小修复方向：** 超时后区分“停止接收新任务”和“仍在使用的 Session”；只有确认线程退出后关闭对应 Session，或为超时请求建立隔离的可取消传输策略。至少补充最终版与 HEAD 的同一在途请求对照，并断言关闭发生在 worker 退出之后。

### S06 [P2，架构边界未完成] 入口仍持有三套签到状态和监控运行态

**位置：** `balance_server.py:315-363`；`backend/checkin.py:70-100`、`backend/monitor.py:61-100` 通过 `_owner` 读取这些对象。

**实际影响：** 虽然对象同一性探针证明别名没有复制成两份，但“只有一个 dict”不等于“领域所有权已迁移”。状态创建、更新和关闭仍跨越入口，导致 PY08-B 的所有权要求未满足。

**对应条款：** `docs/acceptance/python-refactor.md:53-60,204`，要求对象的持有/创建/共享/关闭责任明确，不能靠值相同或 `is` 相同替代边界。

**最小修复方向：** 将签到状态、监控运行态和任务句柄归入对应服务/registry，由组合层只组装并传入；保留兼容读取时必须给出明确期限和调用者清单，不能把入口作为永久状态仓库。

S06 是 S02 的状态归属子项，不应在修复估算中算成另一套独立根因。

## 规格与证据审查补充

以下补齐原始规格轴的 `SPEC-S03—S08`，其编号与上面的产品/架构发现分开。`SPEC-S01` 对应本报告 S01，`SPEC-S02` 对应 S02/S06。

### SPEC-S03：取消与同步在途场景未由原测试证明，独立探针确认历史缺口

**位置与要求：** `tests/test_py03_upstream_resources.py:562-632`；`tests/test_py05_checkin_orchestration.py:888-1083`；验收规格 PY03-E、PY05-F/H。

PY03 的“未完成同步请求”用例只 `await asyncio.sleep(0)`，没有仍运行的工作线程；其他取消用例也未覆盖代理准备已切节点的时点。PY05 的两项“取消”主要设置 `running=False`，fast HTTP 正常结束、slow 使用软停止；它们不能证明真正 `task.cancel()` 的请求内路径。

原审查后来已补双版本探针，`E/probes/lifecycle/probe-{baseline,final}-*.json` 的六种场景对关键收尾缺口给出相同结论，但原始日志并非全部逐字段一致。结果包括：fast 取消后成功账号仍保留，但内存/磁盘 `running=true`，再次启动被拒绝；准备取消/异常后原节点未恢复；取消等待者不能证明同步请求结束。它们是**历史缺陷或历史收尾缺口，不是已证实的新增回归**。通用站点预探测 `backend/checkin.py:632` 位于后续收尾范围之外，行为探针 `canceled_preflight` 也保留了取消后的运行态问题。

**续作专项复核：** 旧 fast-cancel 基线日志比最终版多一个 `select:review-original`，不能忽略或声称原始事件完全相同。本次仅针对这一新发现的差异，用原隔离运行器、虚构数据和离线守卫分别复核基线/最终各两次，并在原探针基础上增加线程池排空后的观察点。四次均退出 1：成功账号保留、内存/磁盘 `running=true`，观察时和线程池排空后均无恢复原节点事件。由此确认基线也存在相同收尾失败，**不能将旧单次日志差异定性成新的重构回归**。未重跑全量；新增原始命令、结果、守卫与观察脚本见 [focused-fast-cancel](evidence/claude-20260927/focused-fast-cancel/commands.json)。

此外，[real-lifespan](evidence/claude-20260927/probes/integration/11-final-real-lifespan.json) 未 mock startup/worker/scheduler，只替换 HTTP 传输；连续两次 lifespan 后任务 registry 已空，但磁盘仍 `running=true`、`finished_at=null`。说明“任务表为空”不足以证明业务运行态收尾。

**修复与验收：** 保留已确认成功和用量，同时确保 fast、slow、准备阶段取消与异常均结束运行态、按规则恢复代理；记录同步请求仍在途时的等待/隔离策略。复用已有失败探针建立回归，不能再以软停止代替取消。此类场景在原规格内，不能仅因基线同样失败就记为阶段通过。

### SPEC-S04：PY-00 最终补证有确定的假阴性

**位置：** `docs/reports/PY-08-2026-09-24/py08_py00a_probe.py:114-147,218-228`；`tests/conftest.py:28-36,134-155,201-226`。对应 PY00-A/D。

枚举先排除数据根和源码根以外的 Path；再用 `kind = 'data' if inside else 'static/other'` 分类，最后检查 `not inside and kind == 'data'`。该条件不可能成立，故 `outside=[]` 不能证明路径均安全。最终 `ok` 又没有纳入 `cfg_data_dir_is_temp` 与虚构认证布尔值。`setdefault` 也不会替换已存在的空 `AUTH_PASSWORD`；fixture 级守卫晚于测试收集。

原审查用抽取的谓词和虚构 Path 产生[见证文件](evidence/claude-20260927/probes/evidence/spec-axis-predicate-witnesses.json)，未导入产品、未生成 `.env`。这证明**验证脚本不足**，不能反推每条生产数据路径必然错误。

**补证方向：** 以明确的路径所有权清单独立判断期望数据根，覆盖根外路径、源码根误用、空环境值和新增模块；守卫必须早于导入/收集。PY-00 仍为部分通过，不能把最终补证称为完整闭合。

### SPEC-S05：回退读取和读盘同一性的声明超过断言能力

**位置：** `docs/reports/PY-08-2026-09-24/py08_data_probe.py:489-515`、`py08_lifecycle_probe.py:342-346,382-395`；对应 PY08-C/E。

所谓“回退后真实 app 读取”实际是恢复虚构 golden 文件后直接 `read_json`，没有启动旧版 app 读取。`state_matches_memory` 比较目标是空 dict，命令日志记录值为 `null`；最终门槛允许账号全为 `pending`，只检查用量键存在，没有逐字段对账身份、日期、quota/used0 和已确认状态。

阶段报告目录还缺 `snapshot-c-head.json`、`snapshot-c-final.json`、`py08e-report.json`；旧临时目录存在同名文件的记录不等于它们已作为交付附件保留。主报告中不能将这些缺失路径当成可直接打开的证据。

**补证方向：** 用同一虚构数据经新旧 app 真实读回，比较身份、日期、状态、基线与配置；独立进程读盘须对照完整内存期望值，保存未截断 JSON。此项是证据不足，不自动等于产品已丢数据。

### SPEC-S06：已完成查询在整批取消后丢失，不能定义成“没有已确认项”

**位置与条款：** `docs/reports/PY-06-2026-09-24/report.md:79-83,142-145`；验收规格 PY06-D、开发方案关于取消后已确认结果保留的要求。

阶段报告以“整批 await 未返回”为由，把已完成账号查询也视作没有已确认条目，并将无用量文件作为通过条件。[最终探针](evidence/claude-20260927/probes/integration/11-final-query-cancel.json)明确记录账号 `a` 已成功，随后取消，`usage_file_exists=false`、`usage_after_cancellation={}`；[基线探针](evidence/claude-20260927/probes/integration/11-baseline-query-cancel.json)同样失败。退出码均为 1。

**裁定与修复：** 这是历史缺陷，但违反本批明确的取消保存门槛。应在单项成功时确定观测与 used0，取消/异常时刷新已完成项，保持原批量写入语义；不能用重释“已确认”来通过 PY06-D。

### SPEC-S07：执行安全声明必须保留已记录的事故限定

这是**交付过程记录问题**，不是新增产品漏洞：

- `docs/reports/PY-01-2026-09-24/report.md:26,155` 自述探针误调用真实 `uvicorn.run`、尝试绑定 8003，因端口已占用而失败。
- `docs/reports/PY-07-2026-09-24/report.md:148` 自述探针导入前未设置虚构认证，在工作树生成后又删除 `.env`。
- `docs/reports/PY-08-2026-09-24/py08_ownership_probe.py:180-198,242-257` 在真实 TestClient lifespan 前没有内置网络守卫或上游替身，日志有启动补快照；缺外部 runner 守卫日志时，不能宣称该阶段脚本全程离线。

这些记录不能证明真实外网请求成功、既有真实 `.env` 被覆盖或主服务受到影响；本审查也未检查这些真实资源。应区分 DeepSeek 的历史执行过程、Claude 独立隔离探针与本次只读续作，不能用一条“全程未触碰”概括三者。补验时统一使用导入前守卫，并保留拦截/失败记录。

### SPEC-S08：路由数字与阶段回退说明需要订正

`docs/reports/PY-02-2026-09-24/report.md:85` 的 60 条实际是 **52 条显式路由 + 8 条框架 GET/HEAD**，不是 PY03 新增业务；该错误不推翻最终 52 条对账成功。`PY-03/report.md:155` 承认曾覆盖 PY-00 的 `route-reconcile.json`，不能将它视为未改动的基线原件。`PY-05/report.md:120` 的整入口还原 HEAD 方案会同时丢失 PY01—04 成果，不能作为保留前置成果的阶段回退。

**最小处理：** 重新给出显式/框架路由分类；引用冻结基线证据；为阶段回退提供可恢复快照或可核对补丁。没有独立阶段提交/快照时，哈希清单本身不能还原文件。这里只记录订正要求，不修改原阶段报告或执行 Git 回退。

## 阶段核对

完整原始九阶段矩阵及准确行号保存在 `E/probes/evidence/spec-axis-review.json` 的 `stage_matrix`；下表结合后续行为/集成证据作最终裁定。原报告除 PY-00 初始为部分通过外，均声明通过，PY-08 进一步声明 Go 前置满足。

| 阶段 | 核心要求 | 当前实现 | 测试与证据 | 最终结论 |
|---|---|---|---|---|
| PY-00 | A/D 导入前隔离及全部持有方清点；B/C 基线命令和52路由 | `conftest.py`、隔离测试、最终补证脚本 | 基线/最终命令与路由可查；谓词见证证明根外路径检查假阴性 | **部分通过**。A/D 未补齐，见 SPEC-S04/S07。 |
| PY-01 | 最终 app 鉴权、配置时序、数据根、两次生命周期/状态约定 | `backend/app.py`、auth API、config | HTTP 鉴权与环境优先级有证据；`factory-config/tasks` 执行失败 | **部分通过**。工厂配置/任务未控制实际路径，见 S03。 |
| PY-02 | 四类账号往返、整份配置读改写、自定义路径、错误及下标 ref | `repositories/*`、`services/accounts.py` | `test_py02_repositories.py`、阶段往返证据、行为 `data_and_auth` | **行为面通过，交付文档有缺口**。60路由说明错误；不代表跨阶段工厂边界完成。 |
| PY-03 | 凭据/代理隔离、会话复用及代数、唯一所有者、准备/在途取消 | `upstream.py`、HTTP/pool、query/keys | A-D 有替身测试；原 E 测试未覆盖指定场景；双版本准备/在途探针确认旧收尾缺口 | **部分通过**。S02/S05、SPEC-S03 未闭合。 |
| PY-04 | 三条密钥 HTTP、四类账号、分页/额度/明文回退、正确缓存失效 | `services/keys.py`、`repositories/locations.py` | 原 keys 测试与阶段证据；`key_identity_leak`、`key_failed_rotation` 双版本对照 | **不通过**。确证泄漏须修；新增出口失败重试回归，见 S01/S04。 |
| PY-05 | 三类签到、成功保留、身份/跨日、续期、取消落盘、真实 fast/slow 取消 | `checkin.py`、状态服务 | 并发确认、身份切换等通过；fast/slow、预探测取消及 `real-lifespan` 存在收尾反证 | **部分通过**。F/H 不能以软停替代，历史缺陷仍阻塞对应条款，见 SPEC-S03。 |
| PY-06 | 查询健康、used0、90天保留、100条批量写、取消保存、SMTP及真实调度 | query/monitor/usage_schedule、usage/health 服务 | A-C/E 和批量写有证据，SMTP集成通过；`query-cancel` 基线/最终均失败；工厂任务登记错误 | **部分通过**。D 已确认结果丢失；F 原登记替身不足以证明完整调度，见 S03、SPEC-S06。 |
| PY-07 | 52路由/静态边界/两种入口、真实生命周期和资源关闭、单向依赖 | app/static_site/system/upstream/HTTP/pool | HTTP与入口装载有证据；F 仍存在动态反向调用；D/E 被任务归属与超时场景否定 | **不通过**。S02/S03/S05/S06 未闭合。 |
| PY-08 | A契约、B所有权、C数据回退、D全量、E生命周期读盘、F变更和回退说明 | 最终探针与报告、测试 lint 清理、编排方文档回写 | A 的52路由一致；63响应仅在规定替身/动态字段豁免下相等；D命令/哈希有效；F旧测试未削弱；B直接不符，C/E断言不足 | **不通过，Go 前置不满足**。附件补存不等于修复产品或增强原断言。 |

## 独立执行与已有证据

以下为 **Claude 原审查独立执行**的原始记录，已与冻结版本对应；不是本次续作新跑的结果，也不以 DeepSeek 自报命令替代。每条命令的绝对可执行路径、cwd、开始时间、退出码均在 `E/evidence/commands/<编号>.json`，输出在同名 `.txt`。

| 命令/检查（省略运行器绝对路径） | 退出码与结果 | 原始附件编号 |
|---|---|---|
| 隔离运行器：final `pytest tests/ -q -ra` | 0；**522 passed**，72.69s | `01-pytest-final` |
| 隔离运行器：baseline `pytest tests/ -q -ra` | 0；336 passed，22.68s | `08-pytest-baseline` |
| 隔离运行器：final `--hostile pytest tests/ -q -ra` | 0；522 passed，71.39s | `09-pytest-final-hostile` |
| `ruff check --no-fix backend/ balance_server.py` | 0；通过 | `02-ruff-product` |
| `ruff check --no-fix tests/` | 0；通过 | `02b-ruff-tests` |
| `node --test`（显式展开8个 `.mjs` 文件） | 0；8/8 | `03-node` |
| `node .../typescript/bin/tsc -b` | **0；通过**，布局修复后 2026-09-24 21:49 执行 | `04-types` |
| `node .../vite/bin/vite.js build` | 0；构建成功，仅 chunk 体积提示 | `05-build` |
| `node .../eslint/bin/eslint.js .` | **1；2 error + 3 warning**，与基线逐条一致 | `06-eslint`、`06b-eslint-json` |
| `git diff --check` | 0；仅 CRLF 提示 | `07-diff-check` |
| baseline/final 路由和鉴权探针 | 两次均0；**52条显式路由顺序、路径、handler一致** | `10-routes-baseline/final`、`E/probes/routes/comparison.json` |

**类型检查更正：** 交接 §8 和本报告早版遗漏了布局修复后的成功记录。[04-types.json](evidence/claude-20260927/evidence/commands/04-types.json) 明确退出 0；`harness-layout-failure/04-types.json` 是更早的无效布局失败，保留作过程记录，不用于认定产品类型错误。当前可确认最终版类型检查通过；未另行声称执行过干净安装或独立基线类型检查。

**ESLint 基线：** 两个 error 分别为 `frontend/src/features/accounts/accounts-page.tsx:151:5` 和 `frontend/src/features/sites/sites-page.tsx:71:5` 的 `react-hooks/set-state-in-effect`；三个 warning 的文件/行/规则/严重度与 PY-00 对应清单一致，详见存档 JSON。因此不能说“所有检查全绿”，但没有证据表明本次新增了前端 lint 诊断。

**补充行为与集成检查：**

| 检查 | 原始结果与解释 | 证据位置（相对 E） |
|---|---|---|
| 双版本各13个行为场景 | 10个原始值完全一致；`canceled_preflight` 仅一条日志时刻不同；`data_and_auth` 仅cwd不同；`key_failed_rotation` 有实质回归。相同业务结果中的泄漏/取消缺陷不等于验收通过 | `probes/behavior/data-{baseline,final}-results.json` |
| fast-cancel/error、slow-cancel、prepare-cancel/error、inflight-restore | 六场景关键收尾结论一致；原始值含时间/路径及一次恢复事件差异，不能概括为原始输出完全一致 | `probes/lifecycle/probe-{baseline,final}-*.json`、`continuation-evidence-check.json` |
| 续作 fast-cancel 专项（基线/最终各2次） | **四次均1**；运行态未收尾且未恢复原节点，线程池排空后仍如此，确认基线亦失败 | `focused-fast-cancel/commands.json`、各次结果和 `*-after-drain.json` |
| resources-normal / resources-timeout | 只有最终版；前者正常收尾，后者在途 Session 提前关闭，不能称双版本回归已证实 | `probes/lifecycle/probe-final-resources-*.json` |
| factory-config、factory-tasks | **1、1**；数据根与任务归属不符 | `probes/integration/11-final-factory-*.json` |
| real-lifespan | **1**；两次关闭后磁盘运行标记未结束 | `probes/integration/11-final-real-lifespan.json` |
| smtp-lifespan | **0**；规定替身场景通过 | `probes/integration/11-final-smtp-lifespan.json` |
| query-cancel（final / baseline） | **1 / 1**；已完成账号结果在取消后未落盘，历史缺陷 | `probes/integration/11-{final,baseline}-query-cancel.json` |

六条集成命令的退出码见 `E/probes/integration/commands.json`；各自守卫日志对象中的 `attempts` 均为 `[]`。DeepSeek 原 PY08 的63条 HTTP响应对照和正常生命周期输出另可在 `docs/reports/PY-08-2026-09-24/cmd-11-py08-contract-diff.txt`、`cmd-14-py08-lifecycle.txt` 查到，必须保留其替身/动态字段豁免及 SPEC-S05 限制，不能升级成完整真实集成通过。

## 与阶段报告不一致之处

1. PY-04、PY-08 把已确认的跨账号明文泄漏写成“历史不足，M2 再改”，与验收规格对“确证跨账号泄漏必须显式修复”的例外冲突。
2. PY-08 的“反向引用 0”实际是静态 import 扫描结果；源码仍存在 `_owner`、`getattr()` 和 `sys.modules[__name__]` 安装链，因此不能等同于“无等价动态反向调用”。
3. PY-08 的状态同一性断言证明了别名没有分裂，不能证明入口不再持有领域状态，也不能证明 app 工厂依赖控制了实际路径和任务。
4. PY-08 的资源收尾证明使用专门构造的 3 线程/9 Session 场景；交接中的超时场景却记录了 worker 仍运行时 Session 已关闭。两者不是同一场景，不能用正常收尾的 `closed=9` 覆盖超时安全性。
5. 原独立审查的 JSON/脚本存放在临时审查目录，现已找到、直接核对并存档；本报告早版将其降为仅交接引用不准确。附件的存在增强可追溯性，但不会让其中的失败结果变成通过。
6. PY00 最终补证路径判定恒为空，PY03/PY05 的实际取消场景被软停止替代，PY08 回退/读盘断言不足；详见 SPEC-S03—S05。
7. PY06-D 对“已确认结果”的豁免与原规格冲突，独立双版本探针已确认历史缺陷；见 SPEC-S06。
8. 历史8003绑定尝试、意外生成 `.env` 及缺少守卫证明须保留限定；路由60条和阶段回退说明需订正。见 SPEC-S07/S08。
9. 前端类型检查实际在修复依赖布局后通过，交接说明漏记成功记录；不能沿用“类型验证未完成”的笼统表述。
10. 交接对行为/生命周期探针“逐字段完全一致”的描述过宽：行为场景有日志时间差，fast-cancel 有恢复事件差异。直接 JSON 对比和专项复核已保留这些差异，不据单次事件差异夸大为新回归。

## PY-08 与 Go 前置判断

**PY-08 不满足，Go 前置不满足。**

理由是：

- PY08-B 的“无隐式反向依赖”直接被 S02 否定；
- PY08-C/E 的原交付断言能力不足，且真实 lifespan/取消探针提供失败反证；
- PY04 的跨账号明文泄漏是规格明确的显式修复例外；
- 工厂配置和任务 registry 未控制实际运行路径；
- 存在 S04 重构新回归。

因此不能只因 522 个测试通过、路由对账通过或阶段报告写“全部通过”就启动 Go/SQLite。此结论不授权修复产品代码，也不启动 M2、Go、SQLite、Playwright 或前端改造。

## 给 DeepSeek 的修复清单

已另行形成[分批修复方案](deepseek-python-refactor-remediation-plan.md)，按依赖拆成 R01—R08，包含每批范围、验收场景与完成门槛。它是待启动的方案，不表示产品问题已经修复。

### 必须修复后重新验收

1. 修复跨账号明文 key 缓存归属；覆盖删除/重排、同 ref、同 token ID、重启和零上游请求场景。
2. 消除 `backend/**` 对入口模块的运行期反向依赖；用显式依赖对象替代 `_owner`、`getattr()` 和字符串名字回读，并重新验证真实 HTTP 调用链和 monkeypatch 接缝。
3. 使 `AppDeps.data_dir`、任务 registry、配置和资源真正控制当前 app 的生产路径；补两个 app、不同数据根、顺序 lifespan 和关闭后任务为空的集成测试。
4. 修正 `select_node` 返回值契约，确保 `False` 不会触发代理重试或恢复节点流程；补基线/最终双版本行为对照。
5. 明确资源超时策略：不得在线程仍使用 Session 时关闭它；补最终版与 HEAD 的在途请求对照及 worker 退出顺序断言。
6. 修复已确认的历史取消缺口：fast/slow、准备阶段与预探测取消均正确结束运行态和处理代理；批量查询取消仍保存已成功项及 used0。分别对应 PY03-E、PY05-F/H、PY06-D，不能仅标“基线也失败”。
7. 修正 PY00 路径/环境谓词；补真正通过新旧 app 的数据回退、独立进程逐字段读回；修正路由分类与阶段回退说明。附件补存不能代替这些工作。
8. 修复后重新验收 PY08-A—F，尤其是 PY07-F、PY08-B/C/E；保存原始脚本、完整 JSON、命令退出码和导入前守卫日志。按修改范围运行回归，本次报告续作不重复已完成的全量命令。

### 可后置，但必须登记为未完成

1. 单独的全新依赖安装/基线类型检查可按后续需要补做；最终版修复布局后的 `tsc -b` 已通过，不再列为未通过项。
2. 真实站点、真实代理、真实 8003 服务和真实上游限流行为；当前审查没有联网验证，不应宣称已通过。
3. 更大范围的稳定 ID 迁移、缓存协议改造、Go/SQLite/Playwright 和前端功能变更；这些不属于本批审查修复范围。

## 审查边界与未执行项

- 本次续作核对源码/规范/原审查附件，修改本独立报告并归档证据；为复核新发现的日志差异，只追加 fast-cancel 的四次隔离专项执行，未重跑全量。未读取或修改真实 `.env`、账号、Session、密钥缓存或运行数据。
- 本次未访问真实站点、发邮件、切真实代理、绑定8003或重启主服务。Claude 独立行为/集成探针使用隔离运行器、虚构数据与网络守卫，真实网络表现未验证。
- 上述范围声明不覆盖 DeepSeek 历史阶段的整个执行过程；其自报端口尝试、`.env` 生成/删除和守卫证据缺口已在 SPEC-S07 单独列出，不推断未证实的真实影响。
- `resources-normal`/`resources-timeout` 没有 HEAD 基线执行级对照；因此超时关闭项保留为条件性 P2，而非无条件定性为新回归。
- 没有修改产品代码、DeepSeek 阶段报告或路线图，也未提交、合并或开始 M2/Go/SQLite/Playwright。

## 复核入口

- [验收规格](../acceptance/python-refactor.md)
- [PY-08 阶段报告](../reports/PY-08-2026-09-24/report.md)
- [PY-04 阶段报告](../reports/PY-04-2026-09-24/report.md)
- [执行编排记录](../reports/ORCHESTRATION.md)
- [Claude Desktop 交接说明](claude-desktop-handoff.md)
- [原始独立审查证据索引（168份、SHA-256）](evidence/claude-20260927/index.json)
- [规格轴原始8项发现与9阶段矩阵](evidence/claude-20260927/probes/evidence/spec-axis-review.json)
- [本次续作的338文件版本核对](evidence/claude-20260927/resume-confirmation.json)
- [原始JSON的字段差异核对](evidence/claude-20260927/continuation-evidence-check.json)
- [fast-cancel四次专项复核命令](evidence/claude-20260927/focused-fast-cancel/commands.json)

