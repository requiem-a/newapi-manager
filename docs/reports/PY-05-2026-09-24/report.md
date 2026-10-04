# PY-05 阶段验收报告：签到编排、确认与续期

报告日期：2026-09-24。对应[验收规格 §10 PY-05](../acceptance/python-refactor.md)与 PY05-A—H。本报告只覆盖 PY-05（19 条签到路由、三类签到编排、三套状态机访问器、受管任务登记、确认/同步与续期），不含 PY-06 的查询/监控/用量调度与 PY-07 的路由与资源收尾。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-05 签到编排、确认与续期。核心目标：把入口里「签到」整块（19 条路由、AgentRouter fast/slow 两条编排、AnyRouter cookie 编排、通用站点编排、三套状态机的读写、续期与设置）收敛到 `backend/checkin.py` 单一所有者，并**逐条保留已验证行为**（成功保留、日期与身份口径、取消/退出落盘、一次性验证语义）。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-05。允许：19 条签到相关路由、三类编排、状态存储和受管任务登记。不做：Playwright、新状态枚举、扩大签到账号范围或改变快慢策略、前端改版、Go/SQLite、稳定 ID 迁移。
- 前置验收报告及结论：
  - [PY-00](../PY-00-2026-09-24/report.md)：`部分通过`（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞记部分通过）。
  - [PY-01](../PY-01-2026-09-24/report.md)：`通过`（提供 `backend/app.py::create_app` + `AppDeps` 注入模式、「按组合层模块名现读」范式、`TaskRegistry`）。
  - [PY-02](../PY-02-2026-09-24/report.md)：`通过`（提供站点/账号仓储与 `save_newapi_accounts`、`active_newapi_accounts` 的现状口径）。
  - [PY-03](../PY-03-2026-09-24/report.md)：`通过`（提供 `backend/upstream.py` 的 session/请求 hook 归属，签到链路上的 `newapi_request`、`_get_cffi_session`、WAF 缓存替换点已归位）。
  - [PY-04](../PY-04-2026-09-24/report.md)：`通过`（**与本批并发执行**；该报告明确记载本批未编辑 `backend/services/keys.py` 与 `tests/test_py04_keys_service.py`，本批同样未编辑那两个文件）。
- 开始与最终代码提交/未提交改动标识：HEAD `29226ab6d5c825f36fcccb580891850797a4fb3a`（PY-00 静态起点；**本重构全部改动仍未提交**）。本批新增/修改的未提交改动：`backend/checkin.py`（新增，未跟踪）、`balance_server.py`（改：签到实现换成兼容转发 + 注入 `checkin_domain.install`）、`tests/test_py05_checkin_orchestration.py`（新增，未跟踪）、`docs/reports/PY-05-2026-09-24/`（本报告与证据）。本批**未**碰 PY-04 的 `backend/services/keys.py`、`tests/test_py04_keys_service.py`，也未碰 `frontend/`、`.env`、`.git/config`。
- 当前源码副本的变更文件摘要或哈希：见本目录 `hashes.txt`（在全部验证命令之后重算）。关键值：
  - `balance_server.py` sha256 `706fa8d5eea25b25e3d8cac1366f648525839247c6310c99fb631f9807cf7542`，2839 行（PY-00 静态起点 4253 行；下降由 PY-01—PY-05 共同构成，中间快照未留存，故不把差值全部记在本批账上）。
  - `backend/checkin.py` sha256 `998dcc136b7228965819239c999aff0766b31bdbf8ce51f0b2054b83ba98c10b`，1876 行（本批新增的签到实现模块）。
  - `tests/test_py05_checkin_orchestration.py` sha256 `bba4fcf8ec79b1f8b8aec8538ba2a5c8f56a846f2b2e4e87316ad8ac213be749`，1219 行、23 个用例。
- 执行日期、系统、Python/Node/包管理器与依赖版本：2026-09-24（+08:00）；win32 10.0.26200 x64，Git Bash；Python 3.12.11，uv 0.11.30，pytest 9.0.2，ruff 0.14.14，Node v22.22.3；fastapi 0.128.0、starlette 0.50.0、httpx 0.28.1、pydantic 2.12.5。
- 实际工作目录、验证副本、临时数据目录、测试端口：工作目录 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`（即唯一验证副本，未另做源码拷贝）；`NEWAPI_DATA_DIR=/tmp/tmp.ElALoSE1HP/py05-final-data`（Git Bash 路径，Windows 实际为 `C:\Users\ytz\AppData\Local\Temp\tmp.ElALoSE1HP\py05-final-data`，见 `env.txt`）；另设虚构 `AUTH_USERNAME`/`AUTH_PASSWORD`。**未占用任何端口**：本批所有 HTTP 用例走进程内 ASGI 传输（`httpx.ASGITransport` / `TestClient`），不监听 socket，未启动主服务。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| AgentRouter「一键全签」fast（请求内 await、出口轮换、今日已签跳过、可停止） | `backend/checkin.py::login_checkin_fast` | `POST /api/login-accounts/checkin/fast` | 否 | `test_PY05A_三类账号经真实HTTP入口执行成功已签失败`、`test_PY05H_fast请求内await路径取消后收尾保存与恢复代理` |
| AgentRouter 慢速编排（随机顺序、账号间隔、失败重试队列 ≤3 次、停止/取消收尾、逐账号 flush） | `backend/checkin.py::run_login_checkin` / `start_login_checkin` | `POST /api/login-accounts/checkin/start`、`POST .../stop`、`GET .../status` | 否 | `test_PY05F_慢速签到运行标记与重启复位`、`test_PY05H_slow等待路径取消后收尾保存与恢复代理` |
| AnyRouter cookie 批量签到（并发、WAF 前置、无账号/WAF 失败分支） | `backend/checkin.py::run_anyrouter_checkin` / `start_anyrouter_checkin` | `POST /api/anyrouter/checkin/start`、`GET /api/anyrouter/checkin/status` | 否 | `test_PY05A`（HTTP start+status） |
| 通用站点签到编排（Turnstile 分支、身份在每个 await 前后重查、确认保留、成功后记账） | `backend/checkin.py::run_newapi_checkin` / `start_newapi_checkin` | `POST /api/site/{site_id}/checkin/start` | 否 | `test_PY05B_Turnstile站点后台触发标manual且不打无验证请求`、`test_PY05E_*`、`test_PY05F_*` |
| 浏览器确认落盘与同步（幂等、跨午夜拒绝、迟到 GET/失败不降级） | `backend/checkin.py::_persist_checkin_confirmations` / `site_checkin_confirm` / `site_checkin_sync` | `POST /api/site/{site_id}/checkin/confirm`、`POST .../checkin/sync` | 否 | `test_PY05D_明确成功不被迟到服务器失败降级_含并发确认`、`test_PY05D_迟到GET返回false不改写已确认成功`、`test_PY05E_跨午夜旧成功不附新日期` |
| Cookie 一次性 Turnstile 结果提交（无重试循环、不复用同一 token） | `backend/checkin.py::site_cookie_checkin` | `POST /api/site/{site_id}/checkin/cookie` | 否 | `test_PY05C_一次性验证结果只提交一次`、`test_PY05C_上游拒绝或超时后不复用同一验证结果`（两者都走真实 HTTP 端点） |
| AnyRouter cookie 续期与 session 过期判断 | `backend/checkin.py::run_anyrouter_renew` / `renew_one_cookie` / `_session_expiry_info` | `POST /api/anyrouter/renew`、`GET /api/anyrouter/cookie-status` | 否 | `test_PY05G_续期更新saved_config桶且其它配置不丢` |
| 签到设置（扁平读口径、站点开关写 `newapi_sites.json`、旧键 `gorouter_auto` 迁移） | `backend/checkin.py::_all_checkin_settings` / `get_checkin_settings` / `update_checkin_settings` | `GET`/`POST /api/checkin/settings` | 否 | `test_PY05G_设置保存更新正确桶且站点开关进站点文件`、`test_PY05G_旧自动签到配置迁移到站点且原定时与人工入口都有效` |
| 三套状态机的读写（日期、计数、日志、确认保留口径） | `backend/checkin.py` 的按名现读访问器 + `backend/services/checkin_state.py`（PY-05 之前已存在） | 各 status 路由 | 否 | `cmd-06-py05-ownership.txt`、`test_PY05E_停用与删除账号不参与也不继承成功` |
| 旧桶批量签到（cookie / PAT 两条，无状态机） | 纯编排 `run_batch_checkin` / `checkin_summary` 在 `backend/checkin.py`；**handler 仍写在入口** | `POST /api/checkin`、`POST /api/token/checkin` | 否 | `test_PY05_十九条签到路由的真实HTTP分发到已迁移实现` |
| 受管任务登记 | 未变：入口 `_spawn` → `backend/app.py::TaskRegistry`；`backend/checkin.py` 按名现读 `_spawn` | — | 否 | `cmd-06-py05-ownership.txt`、`test_PY05A_通过已注册任务更新状态且按名现读` |

仍保留的兼容转发和原因（状态/资源所有者已标注）：

1. **入口 47 个同名兼容名**（`checkin_domain` 被按名调用的名字去重计数）：`bs.run_login_checkin` / `bs.start_login_checkin` / `bs.run_anyrouter_checkin` / `bs.run_newapi_checkin` / `bs.start_newapi_checkin` / `bs.load_checkin_state` / `bs.save_*_checkin_state` / `bs.add_*_checkin_log` / `bs.newapi_state` / `bs._checkin_status_payload` / `bs._anyrouter_checkin_status_payload` / `bs._newapi_checkin_status_payload` / `bs._confirmed_checkin` / `bs._current_checkin_records` / `bs._recount_checkin` / `bs._persist_checkin_confirmations` / `bs._session_expiry_info` / `bs.renew_one_cookie` / `bs._blank_checkin_state` / `bs.checkin_gap_seconds` 等，全部是 `return checkin_domain.<name>(...)` 的薄转发（`cmd-05-py05-routes.txt` 与 `balance_server.py` 的 19 条注册点）。原因：既有测试与旧调用方按 `bs.<name>` 引用并 monkeypatch；**行为归 `backend/checkin.py`，状态对象归组合层（入口）**。
2. **状态字典本身仍建在入口**（`checkin_state` / `anyrouter_checkin_state` / `newapi_checkin_states` / `checkin_settings`），`backend/checkin.py` 只提供访问器。原因：conftest 与既有用例按入口名重定向数据目录与状态对象；搬走会让「测试改了名字、实现还写旧对象」变成空转绿。所有权见 `cmd-06-py05-ownership.txt`。
3. **17 条签到路由的 handler 是入口薄转发**（`checkin_domain.install(sys.modules[__name__])` 后按名现读），**2 条旧桶路由的编排仍写在入口**（依赖按调用方显式传入，保住 `bs.sign_in` / `bs.sign_in_with_token` / `bs._get_waf_cookies_if_needed` / `bs.load_token_accounts` 这些既有替换点）。这两条明确登记为**未完成的搬迁**：`POST /api/checkin`、`POST /api/token/checkin` 的 handler 归属仍是入口；如需彻底收敛，可在 PY-07 连同其余残留路由一起处理。
4. **fast 全签的出口轮换调度仍归入口**：`_run_with_rotation` / `_sign_in_one`（`balance_server.py`）与「登录账号余额查询」共用同一套轮换与锁，属查询/余额域（PY-06）；`login_checkin_fast` 通过按名现读 `_call('_run_with_rotation', ...)` 复用它，而不是复制一份。fast 路径「恢复出口」的语义因此仍由入口那块轮换实现保证（`test_PY05H_fast请求内await路径取消后收尾保存与恢复代理` 用记录 `restore` 的替身验证）。

本批修改/新增的每个文件都能对应到任务要求或证据：`backend/checkin.py`（实现与按名现读样板）、`balance_server.py`（兼容转发 + 安装点）、`tests/test_py05_checkin_orchestration.py`（PY05-A—H 与路由对账）、`docs/reports/PY-05-2026-09-24/*`（证据与探针）。

### 状态与资源归属（规格 §3 交付项）

规格 §3 要求每个对象**只有一个权威持有方**，创建、共享、更新和关闭责任可追踪。本批负责的行是「签到状态与任务句柄」，相邻行（设置、用量）一并列出：

| 对象 | 权威持有方（唯一） | 创建 | 共享方式 | 更新 / 失效 | 本批是否改动 |
| --- | --- | --- | --- | --- | --- |
| AgentRouter 签到状态 `checkin_state`（内存 dict，落盘 `checkin_state.json`，额外含 `mode`/`done`/`order`/`current`/`next_at`） | 组合层（入口 `balance_server` 模块级 dict） | 入口模块导入时一次构造 | `backend/checkin.py::checkin_state()` **按入口名现读**；编排内全部读写都经它 | 就地 `update`/逐键赋值；落盘 `save_checkin_state()`（**剔除 `task`**）；恢复 `load_checkin_state()` 强制复位 `running`/`task`/`current`/`next_at` | 是（实现搬迁，对象与位置不变） |
| AnyRouter 签到状态 `anyrouter_checkin_state`（落盘 `anyrouter_checkin_state.json`） | 同上 | 同上 | `anyrouter_checkin_state()` 现读 | 同上（该状态没有 `current`/`next_at` 键，`load` 只复位 `running`/`task`） | 是（同上） |
| 通用站点状态容器 `newapi_checkin_states`（`site_id` → 独立状态 dict，落盘 `<id>_checkin_state.json`） | 同上 | 入口模块导入 | `newapi_checkin_states()` 现读；`newapi_state(site)` 惰性建站点键后**写回当前容器**（不缓存容器引用） | 就地更新；文件路径取 `NewapiSite.state_path()`，类型不匹配时退回 `backend.storage.paths.site_state_path` | 是（同上） |
| 受管任务表 `_background_tasks`（= `TaskRegistry.tasks`，进程内 `set`） | `backend/app.py::TaskRegistry` | `TaskRegistry.__init__` 一次绑定；`bind(owner)` 把入口模块级名字指向**同一集合** | 入口 `_spawn` → `TaskRegistry.spawn`；登记时按 owner 模块名**现读**集合，不做快照 | 加入 `tasks.add`；结束由 `task.add_done_callback(tasks.discard)` 自动清理；生命周期退出 `TaskRegistry.close()` 取消并等待 | 否（PY-01 建立；本批只使用） |
| 任务句柄字段 `state['task']`（三套状态各一份） | 状态字典所在方（组合层）；只由 `start_*` 写、由 `load` 清 | `start_login_checkin` / `start_anyrouter_checkin` / `start_newapi_checkin` 里 `st['task'] = _spawn(...)` | 挂在状态 dict 上；**状态返回体不暴露 `task`**，磁盘也不落 | 落盘剔除；重启 `load` 复位为 `None` | 是（实现搬迁） |
| 签到设置 `checkin_settings`（`checkin_settings.json`）与站点开关 `NewapiSite.auto_checkin`（`newapi_sites.json`） | 设置 dict 归组合层；站点开关归站点仓储（PY-02） | 导入时构造 / 站点加载 | `checkin_settings()` 现读；对外扁平口径 `_all_checkin_settings()` 合并两者 | 写：`update_checkin_settings`（布尔键写设置文件、`<site_id>_auto` 写站点文件）；旧键 `gorouter_auto` 在 `load_checkin_settings` 迁移到站点 | 是（迁移入口） |
| 用量记账（今日快照） | `backend/services/usage.py`（PY-06 域） | — | `backend/checkin.py::_record_usage` / `_flush_usage` 按名现读入口 | Login 慢速编排在**每个账号后** `save_checkin_state()` + `_flush_usage()`（进入 30~60 分钟等待前必须落盘）；fast 与站点编排在批次/收尾处 `_flush_usage()`；取消时 `finally` 仍 flush | 否（调用点保留） |

**「历史结果与运行句柄分离」「任务登记与结束统一」的证明**：

1. 访问器与对象同一性（`cmd-06-py05-ownership.txt` §1）：`bs.checkin_state is checkin_domain.checkin_state()` 等四组全部 `True`；`bs._background_tasks is bs._task_registry.tasks` 为 `True`；`backend/checkin.py` 的这四个模块属性都是**函数访问器**而非自建 dict（没有第二份状态）。
2. 反空转（`cmd-06-py05-ownership.txt` §2）：重绑 `bs.checkin_state` 后 `backend.checkin.checkin_state()` 指向新对象（`True`）；重绑 `bs._background_tasks` 后 `_spawn` 真的写进新集合（`True`），任务结束后又被 done_callback 自动移除（`True`）——证明「按名现读」不是导入期快照，替换入口名字确实改变真实依赖。
3. 历史与句柄分离（`cmd-06-py05-ownership.txt` §3）：`load_checkin_state()` 后 `running=False`、`task=None`、`current=None`、`next_at=None`，而 `total=2`、`date`、`accounts` 三项历史原样保留；落盘内容**不含 `task`**（不可序列化句柄不进文件）。用例侧同样断言：`test_PY05F_慢速签到运行标记与重启复位`、`test_PY05A`（磁盘 `'task' not in disk`）、`test_PY05H_*`（收尾后磁盘 `running=false` 且无 `task`）。
4. 登记与结束统一：唯一登记入口是 `TaskRegistry.spawn`（入口 `_spawn` 转发），`start_login_checkin` / `start_anyrouter_checkin` / `start_newapi_checkin` 三处都经它并且把句柄写进各自状态的 `task` 字段；结束有两条明确的收束路径——任务自身 `finally` 复位 `running`/`finished_at` 并落盘，`add_done_callback(tasks.discard)` 负责把句柄从集合移除；进程退出的收束由 `TaskRegistry.close()` 负责（PY-01 已测）。`test_PY05A_通过已注册任务更新状态且按名现读` 用探针证明登记的是**当前**的 `run_*` 函数而不是旧快照。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY05-A | 三类账号分别经**真实 HTTP** start/status 执行成功/已签/失败：AgentRouter `POST /api/login-accounts/checkin/fast`（A/B/C 三个替身账号）、AnyRouter `POST /api/anyrouter/checkin/start` + `GET .../status`（c1/c2）、站点 `POST /api/site/ga/checkin/start` + `GET .../status`（ok/dup/bad） | fast：`mode=fast`、`running=false`、`date=今天`、A=`signed`/B=`already`/C=`failed`、`signed=2 failed=1`、账号顺序 `[A,B,C]`、日志含逐账号消息、`summary.new_signed=1 already=1`；AnyRouter：c1=`signed`/c2=`failed`、`signed=1 failed=1 done=2`、顺序 `[c1,c2]`、磁盘文件无 `task`；站点：ok=`signed`/dup=`already`/bad=`failed`、`signed=2 failed=1 done=3`、顺序 `[ok,dup,bad]`、磁盘 `running=false` 且无 `task` | 通过 | `test_PY05A_三类账号经真实HTTP入口执行成功已签失败`（`cmd-07-py05-scenarios.txt`） |
| PY05-A（任务登记） | `start_login_checkin` / `start_anyrouter_checkin` / `start_newapi_checkin` 三个入口，先把三个 `run_*` 换成探针再启动 | 三套状态机的 `task` 均非空；`asyncio.gather` 后探针调用序列恰为 `[('login','manual'),('any','manual'),('site','probe','manual')]`（按入口名**现读**，不是导入期快照） | 通过 | `test_PY05A_通过已注册任务更新状态且按名现读` |
| PY05-B | 开启 Turnstile 的站点由后台触发（`run_newapi_checkin(site, trigger='auto')`），两个账号；签到替身一被调用就断言失败 | `manual=2`、`failed=0`、`signed=0`、`already=0`、`trigger='auto'`、替身调用列表为空（**没有提交任何无验证请求**）；status 体 `manual=2 failed=0 done=2`；磁盘 `manual=2 failed=0 trigger=auto` 且逐账号 `status=manual`；另测「今天已确认成功」的账号不被降级为 manual（`signed+manual=2`） | 通过 | `test_PY05B_Turnstile站点后台触发标manual且不打无验证请求`、`test_PY05B_已成功账号不被Turnstile标记降级` |
| PY05-C | 站点 Cookie 账号经**真实 HTTP** `POST /api/site/cs/checkin/cookie` 提交一次性结果；上游返回成功 / 业务拒绝 / 连接超时 | 成功：请求路径恰为 `<sign_in_path>?turnstile=ONE-TIME%2BTOKEN`、调用次数 `1`、状态记录写回 `user_id='9' auth='cookie' status='signed'`；拒绝与超时：各只提交 `1` 次（不复用同一 token）、响应 `result.success=false`、状态体该账号不是 `signed` | 通过 | `test_PY05C_一次性验证结果只提交一次`、`test_PY05C_上游拒绝或超时后不复用同一验证结果` |
| PY05-D | 站点账号：签到在途（替身阻塞在受控事件上）时**插入并发确认** `signed`，随后放行让迟到的服务器失败返回；另用迟到的 `checked_in_today=false` GET 覆盖 | 并发确认后 `signed=1 failed=0`（迟到失败未降级）；重复确认 `already` 后 `signed=1 already=0`（幂等）；磁盘 `signed=1 failed=0`；迟到 GET 用例：`results[0].status='signed'`、`checked_in=1` | 通过 | `test_PY05D_明确成功不被迟到服务器失败降级_含并发确认`、`test_PY05D_迟到GET返回false不改写已确认成功` |
| PY05-E | 同名账号换身份（`old-id`→`new-id`）；账号停用/删除；跨午夜确认（假时钟 `2026-09-19 23:59` → `2026-09-20 00:00:05`）；旧专用账号模型字段检查 | 换身份后旧成功不展示（`accounts=[]`、`signed=0`），重签后记录写回 `user_id='new-id' status=signed`；停用/删除后对外只剩 `['keep']`、`total=1 signed=1`，而底层历史 3 条仍保留（不做破坏性清理）；跨午夜确认被明确拒绝（`success=false`、错误信息含「日期」）且新日期 `2026-09-20 signed=1` 保留；`AccountItem`/`TokenAccountItem`/`LoginAccountItem` 均**无** `disabled` 字段，`NewapiAccountItem` 本来就有 | 通过 | `test_PY05E_同名换身份不继承旧成功`、`test_PY05E_停用与删除账号不参与也不继承成功`、`test_PY05E_跨午夜旧成功不附新日期`、`test_PY05E_旧专用账号不因本批新增统一停用字段` |
| PY05-F | 站点签到第 1 个账号成功后取消任务；签到替身抛 `NetworkAccessInTest`（网络守卫哨兵）；慢速签到结束后模拟重启（写入 `running=true/task/current/next_at` 的旧状态文件再 `load_checkin_state()`） | 取消：`CancelledError` 继续传播（`cancelled=True`），用量磁盘可见 `f1:n0.used=2.0`，状态磁盘 `running=false`、无 `task`，内存 `running=false`；守卫异常继续传播且运行态复位；慢速：结束后 `current/next_at=None`、`finished_at` 非空、两账号 `signed`；重启 load 后 `running=false task=None current=None next_at=None`，而 `total=2` 与 `accounts.s1.status=signed` 保留 | 通过 | `test_PY05F_成功后被取消_已成功记录与用量读盘可见`、`test_PY05F_网络守卫异常继续传播且运行态收尾`、`test_PY05F_慢速签到运行标记与重启复位` |
| PY05-G | 续期 `anyrouter_renew({})`（两个 cookie 账号）；设置保存 `update_checkin_settings`（含站点开关）；旧键 `gorouter_auto` 迁移后跑一轮 0 点调度器 + 人工启动 | 续期：`summary={'total':2,'renewed':2,'failed':0,'skipped':0}`，`saved_config.json` 的 `accounts[0..1].cookies.session` 更新为 `new-a/new-b`，`email.smtp_server='s'`、`monitor.threshold=9` 未丢，响应不回传 `new_session`；设置：`checkin_settings.json` 得 `agentrouter_auto=false`/`anyrouter_auto=false` 且**没有** `sw_auto`，`newapi_sites.json[0].auto_checkin=false` 且 `domain` 未丢；迁移：旧键写入站点文件并从设置文件移除、`_all_checkin_settings()['gorouter_auto'] is False`、0 点调度器**未**触发该站点、人工启动入口仍 `success=true` | 通过 | `test_PY05G_续期更新saved_config桶且其它配置不丢`、`test_PY05G_设置保存更新正确桶且站点开关进站点文件`、`test_PY05G_旧自动签到配置迁移到站点且原定时与人工入口都有效` |
| PY05-H（fast 请求内 await） | 直接驱动请求内 await 的同一协程 `login_checkin_fast()`（真实 handler），4 个账号、批量 1、轮换替身记录 `restore`，在 `fa0` 确认后置 `running=False` 模拟停止按钮 | 返回 `success=true`；`running=false`；轮换替身 `restore` 被调用（代理已恢复）；磁盘 `accounts.fa0.status='signed'`；用量磁盘 `agentrouter:fa0.quota=4.0` | 通过 | `test_PY05H_fast请求内await路径取消后收尾保存与恢复代理` |
| PY05-H（slow 后台等待） | 经 `_spawn` 启动慢速任务（间隔 3600 秒，第一个账号落盘后进入长等待），再置 `running=False` 停止 | 等待中 `next_at` 非空；停止后任务收尾：`running=false`、`current/next_at=None`、`finished_at` 非空；磁盘 `sl0.status='signed'`、`running=false`、无 `task`；用量磁盘 `agentrouter:sl0.quota=6.0` | 通过 | `test_PY05H_slow等待路径取消后收尾保存与恢复代理` |
| PY05-H（真实 HTTP 入口，规格强制项） | **不依赖四类 `_spawn`**：`POST /api/login-accounts/checkin/fast`（请求内 await）与 `POST .../checkin/start` → `POST .../checkin/stop` → `GET .../checkin/status`（后台路径），全部经真实 app 的 ASGI 传输；slow 的在途账号用受控事件阻塞 | fast：`200`、`success=true`、`running=false`；slow：start 后 `running=true`，stop 返回 `success=true` / `message='已发送停止指令'`，status 的 `mode` 保留上一轮值 `fast`（与迁移前 HEAD 行为一致，见「已发现但本批不处理」）、`trigger='manual'`；放行后在途任务在同一事件循环内收尾，磁盘 `running=false`、无 `task`、`accounts.h0.status='signed'` | 通过 | `test_PY05H_四条spawn入口之外的真实HTTP入口也被覆盖`（修复前的死锁复现见 `cmd-08-py05-hang-repro.txt`） |
| 19 条路由对账（注册集合与顺序） | 遍历最终 app 的 `APIRoute`，与规格 §2 的 19 条 `(method, path)` 逐条比对；前缀下的注册集合必须恰等于清单；相对注册顺序必须与 `_ROUTE_TABLE` 次序一致 | 最终 app 共 52 条 `APIRoute`（含鉴权 3 条），框架路由 4 条单列；19 条**全部命中**、无缺失、无非清单内签到路由、相对顺序一致 | 通过 | `test_PY05_十九条签到路由的实际注册与顺序`、`cmd-05-py05-routes.txt` |
| 19 条路由对账（handler 归属） | 把 `backend.checkin` 里 17 条实现替换为探针，逐条经真实 HTTP 打一次；两条旧桶路由改打 `backend.checkin.run_batch_checkin` 原语探针 | 19 条全部 `200`，且响应体恰为对应探针的返回值（`{'probe': <name>}`）；两条旧桶路由的响应由 `run_batch_checkin` 探针产出，原语调用次数恰为 2 | 通过 | `test_PY05_十九条签到路由的真实HTTP分发到已迁移实现`、`cmd-05-py05-routes.txt` |

## 验证命令

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `timeout 400 uv run python -u -X utf8 -m pytest tests/ -q`（仓库根） | 0 | `483 passed in 30.13s`；零失败、零跳过、无挂起 | `cmd-01-pytest.txt`、`env.txt` |
| `timeout 200 uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | 0 | `All checks passed!` | `cmd-02-ruff.txt` |
| `timeout 200 node --test tests/*.mjs`（仓库根） | 0 | `# tests 8 / # pass 8 / # fail 0` | `cmd-03-node.txt` |
| `timeout 200 git diff --check`（仓库根） | 0 | 仅 5 条既有 `LF will be replaced by CRLF` 信息（README/REFACTOR_NOTES/balance_server/docs），无空白错误 | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_probe.py routes` | 0 | 19/19 命中、无缺失、无越界、顺序一致 | `cmd-05-py05-routes.txt` |
| `uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_probe.py ownership` | 0 | 三套状态机与任务表归属同一性全部 `True`；重绑入口名后实现跟随；`load` 复位运行标记并保留历史；落盘剔除 `task` | `cmd-06-py05-ownership.txt` |
| `uv run python -u -X utf8 -m pytest tests/test_py05_checkin_orchestration.py -v` | 0 | `23 passed in 5.90s`（PY05-A—H 与路由对账逐条列出） | `cmd-07-py05-scenarios.txt` |
| `uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_hang_repro.py` | 0 | 用**旧夹具形态**复现死锁：`结果: DEADLOCK（30s 内未返回）`，卡住线程停在 `starlette/testclient.py:418 _portal_factory → anyio/from_thread.py:556 start_blocking_portal → thread.join()` | `cmd-08-py05-hang-repro.txt` |

用例计数说明（避免与 PY-04 的 416 直接相减）：本批开始时捕获的基线是 **416 passed**（`baseline-01-pytest.txt`，14:37）。其后 `tests/test_py04_keys_service.py`（PY-04 并发批次）新增 44 例、本批 `tests/test_py05_checkin_orchestration.py` 新增 23 例，故最终 483 = 416 + 44 + 23。本批自身的稳定口径是：PY-05 文件 23 例全绿，其余文件零回归。

## 正确性与实际限制

- **是否修改路由、数据格式、凭据用途或运行副作用**：路由的 `(method, path, handler 名)` 与注册顺序**未变**（`cmd-05-py05-routes.txt` 逐条对账，52 条 `APIRoute` 与 PY-00/PY-01 基线一致）；JSON 文件名与内容契约未变（状态文件仍剔除 `task`，用量/站点/设置文件路径与字段未动）；凭据用途未变（签到只用配置里的 PAT/Cookie/账密，未新增请求头或凭据类型）；运行副作用未新增（未新增后台任务、未新增定时器）。**唯一的一处行为一致性风险**是下一条列出的显示口径问题，本批刻意不改。
- **是否有真实联网验证**：**没有**。全部上游调用都是替身，且 conftest 的 curl_cffi/socket/DNS 守卫全程生效（`test_PY05F_网络守卫异常继续传播且运行态收尾` 用真实哨兵异常证明守卫能穿透被测代码的 `except Exception`）。因此本报告的结论限定为「离线行为一致」，不构成对真实 agentrouter/anyrouter/new-api 站点签到结果的验证。
- **未通过、部分通过和未执行项及原因**：无「未通过」；无「部分通过」；无「未执行」（PY05-A—H 全部执行）。但有两个**边界说明**：
  1. PY05-D 的「插入并发确认」用例在**同一事件循环内直调真实 handler**（`site_checkin_confirm` / `site_checkin_sync`）以精确控制 await 之间的交错；这两条路由的 HTTP 可达性由 19 条路由对账用例覆盖。PY05-C 与 PY05-H 则按要求走了真实 HTTP。
  2. 旧桶两条路由（`POST /api/checkin`、`POST /api/token/checkin`）的编排仍写在入口，只用 `backend.checkin` 的原语；本批未把它们搬完（见「完成内容与边界」第 3 条）。
- **已发现但本批不处理的问题**（都不改变本批结论，登记以备后续）：
  1. **`mode` 是「上一轮模式」而不是「本轮模式」**：`run_login_checkin`（slow）不像 fast 那样重写 `checkin_state['mode']`，因此先跑 fast 再启动 slow 时，status 里的 `mode` 仍显示 `fast`。这与迁移前 `balance_server.py`（HEAD）**完全一致**，属既有显示口径问题而非本批引入；前端当前也不消费该字段（`frontend/src/types/index.ts` 只声明类型，无读取点），故不在重构阶段改行为。已改为断言真实契约（`test_PY05H_四条spawn入口之外的真实HTTP入口也被覆盖` 有注释说明）。
  2. **测试夹具的死锁缺陷（本批已修复，并留下复现脚本）**：旧写法用**无 `with`** 的 `TestClient`，每次请求新建事件循环，slow 路径登记的后台任务随请求循环关闭而无法收尾；在途请求卡在 `run_in_executor` 时 portal 关闭会等线程池，直接死锁（`cmd-08-py05-hang-repro.txt`）。修法是 `run_http()`：在**同一个** `asyncio.run` 循环里用 `httpx.ASGITransport(app=bs.app)` 驱动 app —— 只发 `http` scope、不进入 lifespan（因此不会启动每日调度器），但后台任务能活过响应并被同一循环内的 stop 收尾。这是测试夹具的修复，产品代码未改。
  3. **慢速用例的随机顺序**：`run_login_checkin` 会 `random.shuffle`，旧断言 `sl0` 先签等于 50% 运气（本批实测到一次失败）。已在用例内固定 `random.shuffle`，不改产品行为。
- **需要用户决定的具体差异及建议**：
  1. `mode` 显示口径是否要在后续阶段修正为「本轮模式」（slow 启动时写 `mode='slow'`）。这会改变接口返回体的取值，属独立正确性修复，**建议单独授权**。
  2. 旧桶两条路由的 handler 是否要在 PY-07 继续收敛进 `backend/checkin.py`（连同其余残留路由），或长期保留入口薄适配。**建议连同 PY-07 的范围一并决定**。
  3. 本批后续需要 PY-06 接手：`backend/checkin.py` 通过 `_record_usage` / `_flush_usage` 按名现读入口的用量服务，签到批次只负责「每个账号后 + 收尾」两个检查点；用量侧的保留/裁剪与调度策略仍属 PY-06。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批**没有任何 Git 提交**，回退即「丢弃工作树改动」：删掉未跟踪的 `backend/checkin.py` 与 `tests/test_py05_checkin_orchestration.py`、把 `balance_server.py` 还原到 HEAD，并把 `sys.modules[__name__]` 的 `checkin_domain.install(...)` 调用与其后的兼容转发一并撤销（入口本来就在 HEAD 里完整实现签到）。前置版本为 HEAD `29226ab6d5c825f36fcccb580891850797a4fb3a`。数据可读性：本批未改任何 JSON 文件名或字段、未做迁移、未写真实数据目录（全部用例与探针都指向 `NEWAPI_DATA_DIR` 临时目录），因此回退不需要数据修复；已存在的 `checkin_state.json` / `anyrouter_checkin_state.json` / `<site>_checkin_state.json` / `daily_usage.json` 在改造前后都能被读写。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**通过**。PY05-A—H 八个场景全部执行并通过；19 条签到路由注册集合、顺序与 handler 归属逐条对账通过；三套状态机与任务句柄的归属同一性、历史结果与运行句柄分离、任务登记与结束统一均有探针证据；全量 483 例（含本批 23 例）零失败、零挂起，ruff 干净，node 8/8，`git diff --check` 干净。
- 该结论是否满足下一阶段前置：PY-06 的硬前置是「PY-02、PY-03、PY-05 完成」，其中 PY-05 需交付「三类签到编排与状态归属清楚、任务登记统一、取消/退出能落盘」。当前已满足该描述（本报告与 `cmd-06-py05-ownership.txt` 为证）。**是否开启 PY-06 由编排方按门槛判断，本报告不自动宣称已获授权。**
- 路线图已更新的条目与报告链接：本报告**不更新**路线图（由编排方统一回写）。报告位置：`docs/reports/PY-05-2026-09-24/report.md`；证据：同目录 `env.txt`、`hashes.txt`、`cmd-01..08-*.txt`、`py05_probe.py`、`py05_hang_repro.py`，以及改造前的 `baseline-01..04-*.txt`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-05，**已完成**（含测试夹具死锁修复；PY05-C 加强为走真实 HTTP 端点；新增 19 条路由对账两例）。不据此启动 PY-06/PY-07，不据此改动前端、Go/SQLite、Playwright，也不据此修正上面列出的 `mode` 显示口径。
