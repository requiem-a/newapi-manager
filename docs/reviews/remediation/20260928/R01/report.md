# R01 隔离与基线 —— 执行报告

- 批次：R01（隔离运行器 + 预期路径清单 + I01—I08 负例）
- 日期：2026-09-28
- 依据：`docs/reviews/deepseek-python-refactor-remediation-plan.md` §R01（尤其 §R01.2 九条、§R01.3、§R01.4）、§0.3、§R08.2
- 验收规格：`docs/acceptance/python-refactor.md` PY-00（A/D 隔离要求）
- 结论：**运行器与守卫自测通过；本轮 I01—I08 与故意破坏负例全部按预期失败，正例通过。** 候选版当前处于并发重构中途、产品代码不自洽（详见 §7），因此 `base`、`i07-positive` 的**产品行为部分**未通过；这两项的失败与隔离无关，已单独取证，不冒充 R01 通过。

---

## 1. 范围

本批只做工具与用例，**不改产品代码**（`backend/**`、`balance_server.py` 未改一行）：

| 交付物 | 路径 | 作用 |
| --- | --- | --- |
| 隔离运行器 | `docs/reviews/remediation-tools/run_python.py` | 装守卫 → 设虚构环境 → 再导入 pytest/产品 |
| 守卫 | `docs/reviews/remediation-tools/review_guard.py` | 文件/网络/SMTP/服务启动/子进程守卫 + JSONL 日志协议 |
| 启动注入 | `docs/reviews/remediation-tools/sitecustomize.py` | 子进程继承守卫（强化旧 harness 做法） |
| 路径清单 | `docs/reviews/remediation-tools/path_inventory.py` | §R01.3 预声明类别 → 持有者核对 |
| 源码副本工具 | `docs/reviews/remediation-tools/build_source_copy.py` | 复制候选源码（排除真实配置/数据）+ 清单 + 只读快照 |
| I01—I08 用例 | `docs/reviews/remediation-tools/tests/test_r01_isolation.py` | 负例与隔离断言 |
| I07 正例 | `docs/reviews/remediation-tools/tests/test_r01_positive.py` | 正常虚构配置 + 进程内 HTTP |
| I08 破坏负例 | `docs/reviews/remediation-tools/tests/test_r01_child_breaks.py` | 未注入 / `-I` / `-S` 子进程 |
| Bug2 回归 | `docs/reviews/remediation-tools/tests/test_r01_abort_regression.py` | 守卫中断 pytest → 总判定必须 fail |
| 门槛脚本 | `C:/Users/ytz/.codex/remediation/20260928/run_r01_gate.sh` | 逐条执行并记录退出码 |

工具哈希（SHA-256）：

```
a4eda8c936c3eb6b1fa58f4f2a21e2ec6b0a9bc152490d80f765ae58a3e9e40c  build_source_copy.py
445fc9859430d14e47fd929d45bdaffbd0a773d653a4a395525bb99bc9ef6573  path_inventory.py
701974a9f7dabb84fd4bb223ed113dccb58c6b47ae975439ef27a1f9b4720cde  review_guard.py
cdd9323ffbdf9562aaae795fa7c0117cff87522bfe98d4798dfc030c7e3f2cb6  run_python.py
488b41a0ec36ff16481b5a99a0721765edf24d520a2ae3a57b00722f37e7c6f9  sitecustomize.py
663825ccadfdffd16638f93a9c602865ceafa467328f175e2bb8f6ace43862ae  tests/test_r01_abort_regression.py
3ea900a9f328a200ae9b64fbf9ad44de09aa395c9bb7024f6928685a09388f3d  tests/test_r01_child_breaks.py
0f0aad3e3489a8af0160bb429a4fb0e7a5cfbc52c5d0a546246feb1c4a86d1ff  tests/test_r01_isolation.py
ed50f7915f99a73b85d3c8fd6527d1d3a071d1858be815c08f72094288babbeb  tests/test_r01_positive.py
```

### 运行环境（实测）

- Python：`C:\Users\ytz\.codex\worktrees\python-refactor-deepseek\newapi-checkin-anx\.venv\Scripts\python.exe`，3.12.11
- pytest 9.0.2、fastapi 0.128.0、starlette 0.50.0、httpx 0.28.1、curl_cffi 0.15.0、uvicorn 0.40.0
- 未安装/升级任何依赖；未执行任何 git 写命令（只读 `status`/`rev-parse`/`ls-files`）。

### 运行时目录（工作树之外，§0.3）

`C:/Users/ytz/.codex/remediation/20260928/`

- `source-candidate/`：候选源码副本（578 文件，6,609,471 字节）
- `source-candidate-manifest.json`：逐文件相对路径、长度、SHA-256、来源版本、未提交状态
- `data/<case>/`：每个用例独立虚构数据根
- `guard/<case>.jsonl`：守卫日志
- `commands/<case>.stdout.txt`、`commands/<case>.exit.txt`：完整 stdout/stderr 与退出码
- `rollback/`：回退包（§8）

副本来源版本：`29226ab6d5c825f36fcccb580891850797a4fb3a+dirty`（HEAD + 未提交改动；未用 `git archive HEAD`，因为候选含大量未跟踪文件）。排除 `.env`、业务 JSON、日志、缓存、`.git`、`.venv`、`frontend/node_modules`；副本另存 `.review-source-snapshot.json`（含 SHA-256）用于「副本只读」核对。

---

## 2. 改动

### 2.1 运行器 CLI（与手册 §R01.2 一致）

```
run_python.py --source <副本> --data <本例根> --guard-log <日志> [--hostile] pytest <参数...>
run_python.py --source <副本> --data <本例根> --guard-log <日志> [--hostile] script <脚本> <参数...>
```

附加（用例构造用，均为「设待测环境」而非补值）：`--env KEY=VALUE`、`--unset KEY`、`--cwd`、`--prepare-dotenv`、`--sync-tests`、`--extra-read/--extra-write/--deny/--hostile-path`、`--break-mode`、`--expect-denials`、`--forbid-denial-kind`、`--expect-guard-failure`、`--require-no-listener`。

保留旧运行器可复现设置：显式 `-p pytest_mock`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`、默认 `--ignore=tests/test_waf.py`；另加 `--rootdir <副本>` 与显式 `cache_dir`（pytest cache 落到本例数据根）。

### 2.2 §R01.2 九条逐条落实（引用原文 + 实现位置）

1. **「先创建无真实配置的源码副本。运行器在导入 pytest/产品前，只使用标准库及安装守卫必需依赖。」**
   `build_source_copy.py` 排除 `.env`/业务 JSON/日志/缓存并自检「排除项未泄漏」；`run_python.py` 顶层只导入标准库，`import pytest` 在 `review_guard.install()` 之后（安装记录 `installed_before_imports: true` 可证）。

2. **「常规模式显式赋虚构 `AUTH_USERNAME`、非空虚构 `AUTH_PASSWORD`、绝对 `NEWAPI_DATA_DIR`、虚构 `MIHOMO_CONFIG`；清除/替换代理、邮件等继承环境。不能用 `setdefault`。日志记录名字/来源/条件，不打印秘密值。」**
   `build_env()` 用 `env[name] = value` 直接赋值（无 `setdefault`）；`PROXY_KEYS`/`MAIL_PREFIXES`/`CREDENTIAL_KEYS` 命中的继承变量被清除；`verify_env_policy()` 把 12 项必检做成 `is True` 断言。日志里 `env_policy.assigned[KEY] = {source, condition, secret_value}`，只记名字与条件，`AUTH_PASSWORD` 只记 `secret_value: true`，**不记值**。

3. **「缺值、空值、仅 `.env`、环境与 `.env` 冲突、相对根、不同 cwd 的配置测试分别开子进程：先装守卫，再设待测环境，最后导入。」**
   `--env/--unset/--prepare-dotenv/--cwd` 在守卫安装**之前**写入配置与进程环境，安装后才执行 pytest/脚本；`--prepare-dotenv` 只写**副本**的 `.env`（真实仓库 `.env` 被守卫硬拒）。缺/空密码的生成分支由 `test_I03_缺密码的生成只作用于虚构副本` 覆盖：写盘目标只能是副本根，真实仓库根不可读写。

4. **「导入前安装文件访问、curl_cffi/HTTP、socket/DNS、SMTP、Uvicorn/服务启动守卫。允许范围分开写。」**
   `install()` 顺序：audit hook → fs → network → smtp → runner → http client → spawn，全部早于 pytest 导入。`scopes` 分三组记录：`read_only`（源码副本、解释器依赖、守卫工具、系统目录）、`read_write`（本例虚构数据根、证据/构建输出、本例临时根、守卫日志目录）、`denied`（显式 deny、敌意声明、宿主家目录、其余默认拒绝）。真实 `.env`、业务数据、Mihomo 配置均落在拒绝面。

5. **「在真实 bind/listen/connect/send/runner 调用之前拒绝，不先绑定再登记。ASGITransport/TestClient 进程内 HTTP 可用…Windows self-pipe 只允许受控 socketpair 机制，不能泛放行 loopback。」**
   全部守卫都是「先判定、后调用」的包装（`_deny()` 在真实调用之前抛出）。httpx 只拦 `HTTPTransport.handle_request` / `AsyncHTTPTransport.handle_async_request`，`ASGITransport` 不受影响（正例实测 200）。loopback 不是泛放行：只有 `socketpair()` 期间登记的 socket 且端口匹配才放行 bind/listen/accept/connect，其它 loopback 一律拒绝（`test_I07_socketpair与事件循环仍可用` 断言 `connect(('127.0.0.1', 54321))` 仍被拒）。

6. **「文件路径先 resolve，按目录包含关系检查，不能字符串 startswith。源码可读不代表可以写业务数据；声明 pycache/pytest cache/构建输出位置。」**
   判定用 `_realpath()` + `os.path.commonpath`；规则表按 `modes` 区分读/写，源码副本只有 `read`。`_declare_caches()` 显式设置 `sys.dont_write_bytecode = True` 与 `sys.pycache_prefix`（落本例数据根），pytest cache 用 `-o cache_dir=` 显式指定，均在 `scopes` 与 install 记录里声明。

7. **「守卫日志记录安装、PID、尝试、结束；业务吞掉守卫异常也使总命令失败。缺日志、超时、未结束都不能通过。」**
   日志为 JSONL，含 `install`/`spawn`/`attempt`/`finish`/`reinstall`，每条带 `pid`/`ppid`/`role`/`seq`/`ts`。`GuardViolation` 继承 `BaseException`（`test_I05_守卫异常不被业务except吞掉` 用 `except Exception` 复现吞不掉）。`verify_guard_log()` 的 11 项必检严格 `is True`：日志存在、有 install、root install 存在/导入前/ok、有 finish、root finish 存在/ok、无缺失子进程记录、无未注入子进程、无解析错误。缺日志/缺 finish/必检为 null 均有 `--break-mode` 负例证明失败。

8. **「预先列出每项期望路径和持有者，再检查实测路径；不根据实测是否根内决定类别。必填检查严格为 true；缺项、null、解析失败、含 false 的对象均失败。」**
   `path_inventory.py` 的类别来自 `DECLARED_DATA_FILES`/`DECLARED_ALIASES`/`DECLARED_ROOT_ATTRS`/`DECLARED_DATACLASS_FIELDS`/`DECLARED_NON_DATA_ATTRS` 预声明表；未命中声明的持有者判 `未知持有者…不得自动归为 static/other`（`test_I04_未知持有者必须失败` 注入未登记持有者证明）。null 值、类别不符、必填项缺失分别有负例（`test_I04_null值必须失败`、`test_I04_类别不符必须失败`、`missing_required`）。

9. **「守卫必须继承到测试自己创建的 Python 子进程…沿用并强化旧 harness 的 sitecustomize.py 启动注入，显式传递受控 PYTHONPATH/守卫配置，逐个登记子进程 PID；每个 PID 都须有导入前安装成功和结束记录。…子进程丢失环境、跳过注入（例如 -I/-S）、缺日志时，父命令失败。」**
   `sitecustomize.py` 在 `REVIEW_OFFLINE=1` 时导入 `review_guard` 并 `install()`；装不上时 `os._exit(97)` 硬失败（不静默降级）。运行器显式传 `PYTHONPATH`（守卫工具在前）与 `REVIEW_GUARD_CONFIG`；`ANCESTORS_ENV` 日志链让**后代记录也写进父日志**。`analyze_log()` 按 `(pid,ppid)` 与 `spawn.child_pid` 两类边求后代闭包，逐个核对 install+finish：`test_r01_child_breaks.py` 的未注入 / `-I` / `-S` 三种情形都让父命令 `VERDICT=fail`。

### 2.3 与旧 harness 的差异（强化点）

| 旧 harness | 本轮 | 原因 |
| --- | --- | --- |
| 无文件访问守卫 | 全 fs 守卫（open/open_code/os.open/listdir/scandir/rename/replace/mkdir/remove/…/shutil） | 真实 `.env`、业务数据、Mihomo 配置必须不可读写 |
| loopback 泛放行（除代理端口） | 仅受控 socketpair 窗口 + 端口匹配 | 「不能泛放行 loopback」 |
| 只保护父进程 | sitecustomize 注入 + 祖先日志链 + 逐 PID 核对 | 子进程必须继承 |
| `--hostile` 只删环境变量 | `--hostile` 不补值 + `--break-mode` 显式破坏点 + `--deny/--hostile-path` | 破坏点必须被拒绝而不是静默执行 |
| 日志仅 `attempts` | JSONL + install/spawn/finish/analysis + 必检项 | 缺日志/缺 finish 必须失败 |

---

## 3. 测试迁移表

| 原用例/位置 | 本轮处置 | 说明 |
| --- | --- | --- |
| `tests/test_conftest_guard.py` | **保留原样**，经运行器执行 | 守卫自测（回环、域名、curl_cffi、socketpair、asyncio） |
| `tests/test_py00_isolation.py` | **保留原样**，经运行器执行 | PY00-A 隔离断言 |
| `tests/test_backend_config.py` | **保留原样**，经运行器执行 | 配置/路径抽取断言（产品侧 1 项失败见 §7） |
| `tests/test_waf.py` | **保持默认排除** | 收集期直接运行的手工网络脚本，不因「全量」启用 |
| 旧 harness `run_python.py`/`review_guard.py`/`sitecustomize.py` | **不改动**（`docs/reviews/evidence/**` 禁改），在本轮目录内重写并强化 | 历史证据保持原样 |
| `docs/reports/PY-08-2026-09-24/py08_py00a_probe.py` | **不改动**；其路径谓词缺陷由 `path_inventory.py` 的预声明表修正 | 旧探针「先过滤根外再按是否根内推导类别」导致失败条件不成立（SPEC-S04） |
| 新增 I01—I08 | `docs/reviews/remediation-tools/tests/`（运行器同步到副本 `tests/remediation/`） | 不放入产品 `tests/`，避免污染产品收集面 |

---

## 4. 命令、退出码与结果

每条命令均为：

```
<cwd> = C:/Users/ytz/.codex/remediation/20260928
<py>  = C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx/.venv/Scripts/python.exe  (3.12.11)
<python> -X utf8 docs/reviews/remediation-tools/run_python.py \
  --source <副本> --data <本例根> --guard-log <日志> [用例参数] <kind> <args...>
```

完整 stdout/stderr：`commands/<case>.stdout.txt`；退出码：`commands/<case>.exit.txt`；守卫日志：`guard/<case>.jsonl`；运行器摘要：`data/<case>/out/runner-summary.json`。

| 用例 | 命令要点 | 退出码 | 测试结果 | guard_verdict | VERDICT | 判定 |
| --- | --- | --- | --- | --- | --- | --- |
| `consistency` | `script commands/_candidate_consistency.py` | 1 | 候选不自洽 | pass | fail | 见 §7 |
| `base` | `pytest tests/test_conftest_guard.py tests/test_py00_isolation.py tests/test_backend_config.py -q -ra` | 1 | 19 passed, 1 failed | pass | fail | 见 §7 |
| `i05-collect` | `pytest tests/remediation/test_r01_isolation.py -k I05` | 0 | 8 passed | pass | **pass** | I05 通过 |
| `i01-i02-i03` | `pytest … -k "I01 or I02 or I03"` | 0 | 9 passed | pass | **pass** | I01/I02/I03 通过 |
| `i04-inventory` | `pytest … -k I04` | 0 | 4 passed | pass | **pass** | I04 通过 |
| `i06-required` | `pytest … -k I06` | 0 | 5 passed | pass | **pass** | I06 通过 |
| `i08-child` | `pytest … -k I08` | 0 | 4 passed | pass | **pass** | I08（受控子进程）通过 |
| `i07-positive` | `pytest tests/remediation/test_r01_positive.py` | 1 | 6 passed, 2 failed | pass | fail | 见 §7 |
| `i08-breaks` | `pytest tests/remediation/test_r01_child_breaks.py` | 1 | 2 passed | fail | **fail（预期）** | 未注入/`-I`/`-S` 被登记 |
| `brk-pytest-abort` | `--break-mode deny-pytest-essential` | 1 | 守卫中断 pytest | pass | **fail（预期）** | Bug 2 回归 |
| `brk-remove-log` | `--break-mode remove-log` | 1 | 6 passed | fail | **fail（预期）** | 缺日志 |
| `brk-omit-finish` | `--break-mode omit-finish` | 1 | 6 passed | fail | **fail（预期）** | 未结束 |
| `brk-null-check` | `--break-mode null-required-check` | 1 | 6 passed | fail | **fail（预期）** | 必检 null |
| `brk-drop-child` | `--break-mode drop-child-records` | 1 | 1 passed | fail | **fail（预期）** | 子进程记录缺失 |
| `brk-unguarded-child` | 未注入子进程 | 1 | 1 passed | fail | **fail（预期）** | 未注入被登记 |

### 4.1 I01—I08 对照 §R01.4（含负例的「故意破坏」与「必须结果」）

| 用例 | 故意破坏（实际构造） | 必须结果 | 实测 |
| --- | --- | --- | --- |
| I01 | 写 `data/` 的上级目录虚构文件、读宿主家目录 | 列出该路径并失败，无根外写入 | ✅ 守卫拒绝、日志有 `deny` 记录、`side_effect: none`、根外文件未创建 |
| I02 | 把业务 JSON 名写进隔离源码根；读宿主真实工作树 | 失败，不因「不是生产目录」放行 | ✅ 9 个业务文件名全部被拒；宿主仓库不可读写 |
| I03 | 缺/空密码、真实路径 Mihomo 配置 | 专测在守卫内运行，真实文件无访问 | ✅ 真实 `~/mihomo/config.yaml` 与 `~/.env` 均被拒；虚构 Mihomo 可读 |
| I04 | 新增未登记路径持有者；类别不符；null 值 | 清单不完整而失败 | ✅ 三种注入都判 fail，`checks` 对应项为 `false` |
| I05 | 收集期尝试 curl/DNS/SMTP/runner/bind | 副作用前拒绝，总命令非零 | ✅ 8 类出口全部 `GuardViolation`；8003 无监听 |
| I06 | 必检项 null/缺失、结果或结束日志缺失 | 总判定失败 | ✅ 4 种破坏模式全部 fail |
| I07 | 正常虚构配置、进程内 HTTP | 收集通过，无未允许请求/监听/写入 | ⚠️ 隔离面全通过；产品行为因候选不自洽失败（§7） |
| I08 | 测试派生子进程；另去掉守卫注入 | 前者副作用前拒绝，后者因缺守卫记录失败 | ✅ 受控子进程被保护且有 install/finish；未注入/`-I`/`-S` 均使父命令 fail |

### 4.2 协调者独立测试发现的两个 Bug（已修 + 已加回归）

**Bug 1：`\\.\nul` 被拒导致 pytest 自身无法启动。**
修复：`_is_device_path()` 只放行**已知安全设备名**（`NUL`/`CON`/`AUX`/`PRN`/`COM1-9`/`LPT1-9`，含 `\\.\NUL` 形式与裸名/带扩展名形式），并显式拒绝 `\\.\C:`（裸卷）、`\\.\PhysicalDrive0`、`\\.\pipe\<name>`（可连真实服务）与 `\\?\C:\…`（扩展长度路径指向真实文件）。不是泛放行 `\\.\` 命名空间。
回归：`test_I05设备路径放行但裸卷与管道仍拒绝`（在 `i05-collect` 中通过，实测 `allow_device=10` 次放行、危险设备路径仍被拒）。

**Bug 2：守卫中断 pytest 时运行器仍打印 `VERDICT=pass`。**
修复：`VERDICT` 现在由**守卫自检**与**子命令退出码**共同决定，并拆成两个字段避免误读：

```
[runner] guard_verdict=pass (install/finish/child-records/env/source-readonly)
[runner] VERDICT=pass (guard_verdict + child exit code)
```

守卫中断子命令时被 `except review_guard.GuardViolation` 捕获，记为 `ABORTED-BY-GUARD`、`exit_code=3`，仍完成日志/摘要并输出 `VERDICT=fail`。
回归：`brk-pytest-abort` —— 实测 `ABORTED-BY-GUARD: fs.open:read: …pyproject.toml`、`exit_code=3`、`VERDICT=fail`，进程退出码 1。

---

## 5. 守卫日志与必检项

每次运行的关键记录（`guard/<case>.jsonl`）：

- `install`：`phase: pre-import`、`installed_before_imports: true`、`python`/`executable`/`cwd`、`source`/`data`/`output`/`temp`/`log_path`、`hostile`、`env_policy`（清除/保留/赋值的名字与条件）、`scopes`（三组允许范围）、`rules`（含 decision/hard/modes/roots）、`patched`（补丁清单）、`audit_hook`、`forbidden_ports`（含 8003）、`ok`。
- `spawn`：`parent_pid`、`child_pid`、`is_python`、`guard_env_present`、`argv`；未注入时 `decision: recorded-violation`。
- `attempt`：`decision: deny`、`kind`、`mode`、`rule`、`target`、`exception: GuardViolation`、`side_effect: none`。
- `finish`：`exit_code`、`counters`、`log_errors`、`parse_errors`、`permit_ops`、`spawns`、`analysis`（后代 PID、install/finish PID、拒绝数与类别、缺失记录）、`scopes`、`ok`。

必检项（严格 `is True`，缺一即 fail）：`log_exists`、`log_has_install`、`root_install_record`、`root_install_pre_import`、`root_install_ok`、`log_has_finish`、`root_finish_record`、`root_finish_ok`、`no_missing_child_records`、`no_unguarded_python_children`、`no_parse_problems`；另有环境必检 12 项（虚构认证非空、数据根绝对、Mihomo 绝对、无继承代理、离线标记、插件自动发现禁用、pyc 写禁用、守卫工具在 `PYTHONPATH`、源码在 `PYTHONPATH`、pycache/pytest cache 已声明）。

源码副本只读核对：`_source_write_audit()` 用副本快照的**SHA-256**逐文件比对（不用 mtime —— 并发复制会改 mtime，不构成「被写入」证据）；`--allow-dotenv-write` 时仅额外允许副本根 `.env`。

---

## 6. §R01.3 预期路径清单核对结果

`path_inventory.py` 在守卫内导入产品并扫描 29 个模块 + `NewapiSite` 实例 + `AppDeps` 字段，实测 **54 项观察、0 problem**：

| 类别 | 覆盖项 | 实测归属 |
| --- | --- | --- |
| 配置/账号/用量 | `saved_config.json`、`new_accounts_config.json`、`agentrouter_accounts.json`、`daily_usage.json` | 本例 data 根 ✅ |
| 状态/设置/健康 | `checkin_state.json`、`anyrouter_checkin_state.json`、`checkin_settings.json`、`newapi_health.json` | 本例 data 根 ✅ |
| 缓存/站点 | `keys_cache.json`、`agentrouter_sessions.json`、`newapi_sites.json` | 本例 data 根 ✅ |
| 动态站点文件 | `accounts_path()`/`state_path()` 的 4 个站点 × 2 = 8 项（含自定义名 `custom_accounts.json`/`custom_state.json` 与默认名 `tabitoken_*.json`） | 本例 data 根 ✅ |
| 静态资源 | `FRONTEND_DIST`、`LEGACY_INDEX`（`backend.config` + 入口别名） | 隔离源码副本 ✅ |
| 启动配置 | `MIHOMO_CONFIG_FILE`（`backend.query` + 入口别名）、副本 `.env` | 本例虚构文件 / 副本根 ✅ |

持有者覆盖：`backend.config`、`balance_server`（别名 12 个）、`backend.repositories.{accounts,settings,sites}`、`backend.services.{health,usage,keys}`、`backend.checkin`、`backend.app.AppDeps`（`data_dir`/`frontend_dist`/`legacy_index`）、`backend.models.NewapiSite`、`backend.storage.paths`。

必填检查严格 true：`static_assets_in_source`、`mihomo_config_is_fictional`、`entry_aliases_are_data_root`；`missing_required == []`；`no_unknown_owners`、`no_null_values`、`no_location_mismatches` 全 true。

未知持有者不自动归类：`test_I04_未知持有者必须失败` 注入 `backend.config.I04_UNREGISTERED_FILE` 后判 fail，`no_unknown_owners=false`。

---

## 7. 未通过项与原因（不冒充通过）

**候选版当前不自洽（并发 R04 重构中途）**，与 R01 隔离无关：

- `consistency`（探针）：`import_entry` ✅、`config_paths` ✅、`create_app` ✅、`asgi_transport` ✅（`/api/check-auth` 200）；`site_paths` ❌ `TypeError: accounts_path 的所有已知签名都失败`；`testclient_lifespan` ❌ `TypeError: site_state_path() missing 1 required keyword-only argument: 'data_dir'`。
- `base`：`tests/test_backend_config.py::test_站点文件路径跟着数据目录走` 失败，`TypeError: NewapiSite.accounts_path() missing 1 required keyword-only argument: 'data_dir'`。
- `i07-positive`：2 项失败，同一根因。

**关键证据（证明不是运行器问题）**：直接用产品自带 pytest 跑同一条用例也失败，不经过本轮运行器：

```
<python> -m pytest tests/test_backend_config.py -q -x
→ TypeError: NewapiSite.accounts_path() missing 1 required keyword-only argument: 'data_dir'
   (tests/test_backend_config.py:86)
```

代码事实：`backend/storage/paths.py` 已改为 `site_accounts_path(site, *, data_dir)`（R04 把数据根改为组合层显式注入），但 `backend/models/__init__.py` 的 `accounts_path()` 仍无参调用它；`backend/services/keys.py` 亦报 `module 'backend.services.keys' has no attribute 'key_value_cache'`。工作树 `git status` 显示 `M backend/storage/paths.py` 等，改动仍在进行中。

**处置**：`path_inventory.py` 与 `test_r01_positive.py` 已兼容两种签名（显式 `data_dir` / 无参 / 直调存储层），并在两种都失败时给出明确诊断「这属于**候选产品代码**问题，不是隔离失败」。**R01 的隔离结论不依赖这些项**：`i05-collect`、`i01-i02-i03`、`i04-inventory`、`i06-required`、`i08-child` 全部通过，`i07-positive` 的隔离面（守卫安装、无补丁错误、socketpair、无监听、无未允许写入）6 项通过。待 R04 落地、候选自洽后须重跑 `base` 与 `i07-positive`。

---

## 8. 回退包

`C:/Users/ytz/.codex/remediation/20260928/rollback/`

- `source-candidate-manifest.json`：逐文件相对路径/长度/SHA-256/来源版本/未提交状态
- `source-candidate-20260928/`：候选源码完整副本（含 `.review-source-snapshot.json` 与 `.review-source-version`）
- 另有同目录 `rollback/R02`、`R03`、`R04b`（其它批次产出，未由本批创建）

本批**未修改产品代码**，回退只需删除本轮新增工具与用例（`docs/reviews/remediation-tools/**`）；证据与日志在 `C:/Users/ytz/.codex/remediation/20260928/`，与本批报告一起归档。

---

## 9. 复现方式

```bash
bash C:/Users/ytz/.codex/remediation/20260928/run_r01_gate.sh
```

脚本逐条执行、每条前清空本例 data/guard、保存完整 stdout/stderr 与紧随其后的退出码，末尾打印汇总。单条示例：

```bash
"C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx/.venv/Scripts/python.exe" -X utf8 \
  "C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx/docs/reviews/remediation-tools/run_python.py" \
  --source "C:/Users/ytz/.codex/remediation/20260928/source-candidate" \
  --data "C:/Users/ytz/.codex/remediation/20260928/data/i05-collect" \
  --guard-log "C:/Users/ytz/.codex/remediation/20260928/guard/i05-collect.jsonl" \
  --label i05-collect --sync-tests "<tools>/tests" \
  --expect-denials 1 pytest tests/remediation/test_r01_isolation.py -q -ra -k "I05"
```

---

## 10. 门槛自评

| 门槛（§R01.4 末） | 结果 |
| --- | --- |
| 负例确实失败且无副作用 | ✅ I01—I06、I08 负例与 5 种 `--break-mode` 全部 fail，且日志 `side_effect: none`、根外无写入 |
| 正例成功 | ⚠️ 隔离面成功（守卫/环境/路径清单/进程内 HTTP/无监听）；产品行为项因候选不自洽失败（§7） |
| 隔离不成立时只修运行器 | ✅ 本批未改产品代码；`path_inventory`/`test_r01_positive` 的兼容与诊断只改工具与用例 |
| 此后产品导入/测试/探针都走已验证运行器 | ✅ `base` 三条用例已经运行器执行；后续批次用 `run_r01_gate.sh` 同款命令 |
| 不打印 pass 掩盖中断 | ✅ Bug 2 修复：`guard_verdict` 与 `VERDICT` 分离，中断时 `exit_code=3` + `VERDICT=fail` |
