# R07 报告：新旧 app 实际读回，并演练阶段回退

- 批次：R07（前置 R02、R05、R06；R03/R04-b…f 保持）
- 日期：2026-09-29
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`
  （未提交的 PY00—08 + R01—R07 即被测对象；R07 是**验证/演练批次**）
- Python：`<worktree>/.venv/Scripts/python.exe` = **3.12.11**（pytest 9.0.2，ruff 0.14.14）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 工具，**未改动**）
- 已知 quirk（同前几批）：运行器默认虚构 mihomo 配置带 `external-controller`，会让密钥
  全量揭示路径真去读控制器并被守卫拦下；全部运行器命令都显式传
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`。

## 0. 结论先行

- **R07 门槛通过**：
  - 三个版本各自冻结、逐一核对真实 `__file__`/版本/哈希（§1）；
  - baseline 与 fixed 各在**真实 lifespan** 内、经 HTTP 登录与读回，与**fixture 推导的完整期望**
    逐字段一致（`a2-fixed-compare` / `a2-baseline-compare` 各 0 差异，exit 0）；
  - fixed 经 HTTP 产生确定结果，**关闭前**保存完整 expected，正常关闭后冻结磁盘
    （`lifespan_closed=true`，关闭失败即拒绝冻结）；
  - **fixed→fixed**：独立新进程真实加载 + HTTP 读回，业务字段 0 差异、磁盘 0 差异
    （`a4-compare` exit 0）；
  - **fixed→baseline**：清空不兼容内部缓存后启动 **baseline 本体**，HTTP 读回业务字段
    0 差异（`a5-compare` exit 0）；
  - **批前恢复→批前 app**：R07 自身包与 R06 包各演练一次，恢复后逐文件核对批前哈希、
    未撤回批次与工作树逐字节一致，并用对应 app 实际读取（`a6a`/`a6b` exit 0）；
  - 9 个负例**全部确实失败**（§6.3）；
  - 全量套件 **660 passed / 0 failed**（批前 654），运行器与直连 venv 各一次，exit 0，
    `guard_verdict=pass`；
  - Ruff 两条 `--no-fix` 命令退出码均 **0**。
- **产品代码改动：0 行**（R07 只新增 `tests/test_remediation_roundtrip.py`）。
  核对方式：`rollback/R07/source-fixed`（601 文件）与 R06 冻结的 `source-fixed-r06`
  逐文件 SHA-256 对比 —— 差异**只有** 3 项：新增的 `tests/test_remediation_roundtrip.py`、
  两个副本自带的标记文件（`.review-source-version` / `.review-source-snapshot.json`），
  以及 `docs/reviews/remediation/20260928/R06/report.md`（**R06 执行者自己在本轮开工前
  更新的文件计数行**，R07 未改：其 mtime 早于本批开工，且 R07 从未写该路径）。
  **127 个 `.py` 产品/测试文件 0 差异。**
- 未满足的要求：**无**。有两处按计划允许的等价处理（§8.3、§8.4），逐条说明。

---

## 1. 三个版本：真实 `__file__`、版本与哈希

证据：`commands/r07/a1-versions.json`（exit 0）。三个副本都在
`C:/Users/ytz/.codex/remediation/20260928/rollback/R07/` 下，**各自有 manifest + 只读快照**。

| 版本 | 含义 | 副本 / 清单 | 文件 / 字节 | 副本自校验 |
| --- | --- | --- | --- | --- |
| **baseline** | 重构前 HEAD 树（`git show HEAD:`，R01—R06 未提交改动全部排除） | `rollback/R07/source-baseline`（136） | 1,496,076 B | **verified** |
| **candidate** | 审计冻结的完整未提交 PY00—08 | `rollback/R07/source-candidate`（369） | 4,916,993 B | **verified** |
| **fixed** | 本轮修复源码 = R01—R07 后的工作树 | `rollback/R07/source-fixed`（601） | 7,224,135 B | **verified** |

### 1.1 版本来源核对（不是「把当前文件改名成 baseline」）

| 核对 | 结果 |
| --- | --- |
| baseline vs `git show HEAD:<path>`（136 个跟踪文件，EOL 归一后逐字节） | **136/136 相同，0 缺失，0 差异** |
| baseline vs 审查自己的冻结副本 `%TEMP%/deepseek-python-review-20260924-7e39/baseline` | **136/136 相同** |
| candidate vs 审查冻结的 `.../final`（`snapshot-manifest.json` 的 338 条哈希） | **338/338 相同**；该清单 `core_sha256=711b2b389531b3708a37dee6ab17fdaa621208f67b4419a50cfa4d0169218fa6` |
| fixed vs 活工作树（601 条逐文件 SHA-256） | **601/601 相同** |

### 1.2 关键文件的真实哈希（`__file__` 指向的模块）

| 文件 | baseline | candidate | fixed |
| --- | --- | --- | --- |
| `balance_server.py` | `fc5d94c532c9355518dc20a8d191685e21ca67e6bdf0d811fd3e5dd55f301a26` | `9ead2c7c3fc55b36c6f5069ffe6c6e3dd393963dcd7a9a68623c31ad7755acb4` | `c4a851b37428b20010e4a4f793a17be81a533b4a71d00f02a85a13016a2a3373` |
| `backend/services/keys.py` | **不存在**（重构前 keys 全在入口） | `914a749d34b28dde2e674deb85e6a5febc517452542da723e2ab306d660aee17` | `b57475343659d969ede6a6e3a66deb45c7ce2258c4b9b33010bdba142364a0f6` |
| `backend/app.py` | **不存在** | `2baa6deba0b05022c808948714f13706d7c3cff7df5c1e5beddfa6f7159ba7cf` | `d53f95c936d77065cf1f24c3a6ee86b70749dcc3a21ccf81ee968499bb2dee2f` |
| `backend/runtime.py` | **不存在** | **不存在**（R05 才建） | `de06b53ccf439c01dc942598370fddd4ff87b43d0cda41992021dcd4e3b6358b` |

**每个 action 的探针都记录实际被导入的模块路径**（`module_file`），逐条核对：

| action | `module_file` |
| --- | --- |
| `a2-baseline-initial` | `…\rollback\R07\source-baseline\balance_server.py` |
| `a1-candidate-read` | `…\rollback\R07\source-candidate\balance_server.py` |
| `a2-fixed-initial` / `a3-produce` / `a4-fixed-readback` | `…\rollback\R07\source-fixed\balance_server.py` |
| `a5-baseline-readback` | `…\rollback\R07\source-baseline\balance_server.py` |
| `a6b-prebatch-read` | `…\data\r07-a6b-prebatch\source\balance_server.py`（R06 批前源码树） |

### 1.3 缺失的版本（如实记录）

- **没有缺失的源码版本**：三份都在，且都能实际导入运行。
- **确实缺失的历史材料**（沿用审查结论，本轮**没有**、也不得伪造）：
  `docs/reports/PY-08-2026-09-24/snapshot-c-head.json`、`snapshot-c-final.json`、
  `py08e-report.json` 三份交付附件**仍然缺失**；旧临时目录 `%TEMP%/py08/` 里同名文件
  **仍然存在但未作为交付附件保留**，本轮只读取了 `data-py08c-golden/` 作为 fixture 参考，
  **未把它当成证据引用**。本轮新产出的
  `commands/r07/expected-*.json`、`a3-disk-freeze.json` 等**命名与旧文件不同**，
  不冒充 `snapshot-c-*` 或 `py08e-report.json`。
- **历史 PY 阶段源码快照不存在**（除 R02—R06 各自的 `rollback/*/files/` 批前副本外）：
  R07 的回退演练因此只用**确实存在**的批前副本，不造旧证据。

---

## 2. 虚构 golden 数据清单（§R07.2）

一次性构造：`rollback/R07/tools/r07_build_golden.py`（纯数据，不 import 产品），
产物 `data/r07-golden/`（17 个 JSON + `golden-manifest.json` 记长度/SHA-256），
再复制成各版本独立副本（`data/r07-a2-*`、`r07-a3-produce`、`r07-a4-*`、`r07-a5-*`、
`r07-a6b-data`、`r07-s01-*`）。**固定时钟 `2026-09-29T12:00:00`**（today=2026-09-29，
yesterday=2026-09-28）。

| 覆盖面（§R07.2 原文） | fixture 落点 |
| --- | --- |
| 旧 PAT 桶 | `new_accounts_config.json`：`pat-old-1`/`pat-old-2`（user_id 2001/2002） |
| 旧 Cookie 桶 | `saved_config.json.accounts`：`cookie-old-1`/`cookie-old-2`（api_user 1001/1002） |
| 旧账密桶 | `agentrouter_accounts.json`：`login-old-1`/`login-old-2` |
| 通用 PAT / Cookie | `site-a`：`pat-1`（3001）、`cookie-1`（api_user 3002，auth=cookie） |
| 跨站同名 | `site-a.shared`（3003）与 `site-b.shared`（4001） |
| 同名换身份 | `site-b` 状态文件里 `shared` 记的是 `user_id=9999`，与当前账号 4001 不符 |
| disabled | `site-a.disabled-1`（逐账号）、`site-disabled`（整站） |
| 五种签到状态 | `site-a`：`pat-1`=signed、`cookie-1`=already、`shared`=failed、`manual-1`=manual、`pending-1`=pending |
| 自定义文件名 | `custom-a-accounts.json`/`custom-a-state.json`、`custom-disabled-*`；`site-b` 用默认名 `site-b_accounts.json`/`site-b_checkin_state.json` |
| 今日 / 昨日 / 90 天 | 用量 92 天（today…today-91，出参保留 90 天）；AnyRouter 状态日期为昨日 |
| 用量基线 | 每天每条 `{used, quota, used0, tier}`，`used0 ≠ used`（基线必须保留） |
| 健康事实 | `newapi_health.json`：`site-a`（含一条 failed 结果 + `error:null`）、`site-b`（`use_proxy:false`、`error` 有值） |

### 2.1 期望值的来源（不是读回待验证的磁盘）

期望值由两个**纯推导**工具生成，两者都只读 fixture 与已知操作语义：

| 工具 | 产出 | 来源 |
| --- | --- | --- |
| `r07_expected_initial.py` | `commands/r07/expected-initial-{fixed,baseline}.json` | fixture 文件 + 模型默认值表 + `checkin_state.load` 的复位语义 |
| `r07_expected_after_writes.py` | `commands/r07/expected-after-writes.json` | 上一个期望 + 4 个写操作的已知语义（确认覆盖规则、计数重算、`used0` 保持、90 天裁剪、健康记录） |

**每个字段都在关闭前保存**：`a3-produce` 在 lifespan 内、写操作**之前**再读一次
（`reads_initial`）并落 `expected-before-close.json`，然后才写、再读、最后关闭；
`a3-disk-freeze.py` **要求** `lifespan_closed is True`，否则拒绝冻结（没有
`except BaseException: pass` 之后报通过）。

### 2.2 逐字段比较面

比较器 `rollback/R07/probe/r07_compare.py` 覆盖（`--expected`/`--actual` 展平成路径后逐条比）：

账号集合/顺序（config/token/login/每个站点，含数组顺序）· 站点归属（`sites[]` 全字段含默认值）·
identity（`user_id`/`api_user`）· 日期（`date`、用量日期键）· 状态（五种 + 计数）·
`quota`/`used`/`used0`（用量 today/history 全 90 天）· 过滤（disabled 账号与整站）·
`email`/`monitor`/`extra_unmodified` 等未修改配置字段 · 健康事实（time/use_proxy/running/total/
逐账号 results/error）· 监控状态 · 认证状态 · 数据根 · 业务文件名集合 · 15 个业务文件与
2 个内部缓存的哈希/长度。

---

## 3. 六个动作的实际结果（§R07.3）

全部命令逐条记录在 `commands/r07/<label>.{cmd.txt,txt,exit.txt}`，
守卫日志在 `guard/<label>.jsonl`。驱动脚本：`rollback/R07/tools/r07_run_actions.sh`
（本次总日志 `commands/r07/_driver.log`，driver exit 0）。

### 3.1 动作 1：冻结源码与运行环境

见 §1。运行环境：`.venv/Scripts/python.exe` 3.12.11，未安装/升级任何依赖；
运行器与守卫未改动；只替换外部传输（newapi HTTP）、时钟、SMTP。

### 3.2 动作 2：baseline 与 fixed 各进真实 lifespan、经 HTTP 登录与读回

只替换外部传输、时钟、SMTP；**没有 mock startup / 仓储 / 收尾**。

| 命令 | 源 | 退出码 | 结果 |
| --- | --- | --- | --- |
| `a2-baseline-initial` | source-baseline | **0** | 真实 lifespan 进入/退出，`lifespan_closed=true`，HTTP 登录成功 |
| `a2-fixed-initial` | source-fixed | **0** | 同上 |
| `a1-candidate-read` | source-candidate | **0** | 同上（candidate 也能读同一份数据） |
| `a2-expect-fixed` / `a2-expect-baseline` | — | **0** | 生成两份 fixture 期望 |
| `a2-fixed-compare` | expected-initial-fixed vs fixed 实际 | **0** | **0 差异** |
| `a2-baseline-compare` | expected-initial-baseline vs baseline 实际 | **0** | **0 差异** |
| `a1-candidate-compare` | expected-initial-fixed vs candidate 实际 | **0** | **0 差异** |

**baseline 与 fixed 在「读同一份虚构数据」这件事上逐字段一致**——这是
SPEC-S05 要求的「用同一虚构数据经新旧 app 真实读回」的直接证据。

### 3.3 动作 3：fixed 经 HTTP 产生确定结果，关闭前保存完整期望，正常关闭后冻结磁盘

`a3-produce`（exit **0**）。写操作（都走真实 HTTP handler）：

1. `POST /api/site/site-a/checkin/confirm`：`shared=signed`、`manual-1=already`；
2. `POST /api/site/site-b/checkin/confirm`：`shared=signed`（旧记录身份不符先被丢弃）；
3. `POST /api/checkin/settings`：`agentrouter_gap_min=45`、`gap_max=75`；
4. `POST /api/usage/snapshot`：对全部启用账号做一次余额查询并落盘（**0 次上游调用**，
   因为余额由替身提供）。

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `a3-produce` | **0** | `lifespan_closed=true`；`expected-before-close.json` 已保存 |
| `a3-expect-initial`（reads_initial vs fixture 期望） | **0** | **0 差异**（证明写操作前的读回也与 fixture 一致） |
| `a3-expect-after` | **0** | 生成写后期望 |
| `a3-after-compare`（写后 HTTP 读回 vs 写后期望） | **0** | **0 差异** |
| `a3-disk-freeze` | **0** | 15 个业务文件 + 2 个内部缓存全部存在并冻结哈希 |

### 3.4 动作 4：fixed→fixed（独立新进程、真实加载、HTTP 读回）

`a4-readback`（**独立进程**，源=source-fixed，数据=动作 3 磁盘的独立副本）
→ `a4-compare`（exit **0**）：业务字段 **0 差异**，磁盘 **0 差异**。

磁盘核对是**分开的**：`business`（15 个业务文件）与 `cache`（`keys_cache.json`、
`agentrouter_sessions.json`）分别比哈希与长度，另比文件名集合（无改名/新桶）。

### 3.5 动作 5：fixed→baseline（按 R02 清不兼容缓存后启动 baseline 实际读取）

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `a5-cache-clear` | **0** | 删掉 `keys_cache.json`（298 B, `4a852394…`）与 `agentrouter_sessions.json`（154 B, `2df69b8d…`）；**业务文件未动** |
| `a5-readback` | **0** | **baseline 本体**进真实 lifespan、HTTP 读回；`module_file` 指向 `source-baseline` |
| `a5-compare` | **0** | 业务字段 **0 差异** |

- **不恢复不可信明文换「兼容」**：本轮只**删除**不兼容缓存文件，没有把任何缓存内容
  写成明文或旧格式去「讨好」旧代码。
- 允许转换（逐条记录，见 §5）：① 旧版缓存格式整体失效；② 运行标记复位。
- **清缓存不等于旧代码已修好**：见 §6.4 的 S01 复现——baseline **会重新产生**跨账号
  明文泄漏，因此「旧 app 能读」**不等于**可安全生产回退。

### 3.6 动作 6：批前恢复→批前 app（隔离演练）

| 命令 | 包 | 退出码 | 结果 |
| --- | --- | --- | --- |
| `a6a-package` | `rollback/R07` | **0** | 删除本批新增的 `tests/test_remediation_roundtrip.py`；未撤回的 127 个 `.py` 与工作树逐字节一致；smoke 通过 |
| `a6b-package` | `rollback/R06` | **0** | 恢复 15 个批前文件（逐条哈希核对通过），删除 5 个 R06 新增文件；未撤回的 107 个 `.py` 与工作树一致 |
| `a6b-readback` | R06 批前源码树 | **0** | 用**批前 app** 进真实 lifespan、HTTP 读回 |
| `a6b-compare` | — | **0** | 业务字段 **0 差异** |

- 只撤回**该批**，前置批次全部保留（R06 演练保留 R02/R04/R05；恢复后 smoke 里
  `_ROUTE_TABLE` 仍是 49 条、`has_startup=true`、`app_type=FastAPI`——R07 未动路由表，
  R06 撤回后仍保留 R04 的工厂化路由注册。49 + 工厂直接 include 的鉴权 3 条 = 52 条显式路由）。
- 恢复后核对**批前完整哈希** + 必要 smoke（子进程 import 入口、读路由表/startup/app 类型）。
- **没有**把入口还原到旧 HEAD（那会同时丢掉 R01—R06 全部成果，正是审查 SPEC-S08 禁止的做法）。

---

## 4. 三条读取路径

| 路径 | 是什么 | 证据 |
| --- | --- | --- |
| **A. baseline 真实 HTTP 读回** | `source-baseline` 进真实 lifespan → `POST /api/login` → `GET` 14 个业务读端点（`/api/config`、`/api/token/accounts`、`/api/login-accounts/accounts`、`/api/sites`、`/api/site/{id}/accounts`、`/api/login-accounts/checkin/status`、`/api/anyrouter/checkin/status`、`/api/site/{id}/checkin/status`、`/api/checkin/settings`、`/api/usage/today`、`/api/usage/history`、`/api/sites/health`、`/api/monitor/status`、`/api/check-auth`；站点类各 3 次，共 18 次请求） | `data/r07-a2-baseline/out/read.json`、`data/r07-a5-baseline-readback/out/readback.json` |
| **B. candidate 真实 HTTP 读回** | `source-candidate` 同上 | `data/r07-a1-candidate/out/read.json` |
| **C. fixed 真实 HTTP 读回（写前/写后/独立进程/批前 app）** | `source-fixed` 与 R06 批前源码树，各进真实 lifespan + HTTP | `data/r07-a2-fixed/out/read.json`、`data/r07-a3-produce/out/{read,expected-before-close}.json`、`data/r07-a4-fixed-readback/out/readback.json`、`data/r07-a6b-data/out/readback.json` |

**三条路径都是 HTTP**：探针只通过 `httpx.ASGITransport`（进程内，不 bind 8003、不监听）
访问业务读接口，所有业务值都取自响应体；`read_json`/`json.loads` **只用于**：
(a) 比较器读自己刚生成的报告，(b) 报告里的**磁盘哈希**事实，(c) 测试里核对磁盘内容
与期望是否一致。**没有任何一处用 `read_json` 的结果冒充 app 读回。**

---

## 5. 允许的转换与缓存失效说明

| # | 转换 | 方向 | 原因 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | `keys_cache.json` 旧格式（`ref\|name` 平表）整体失效 | fixed 读 baseline 数据时 | R02.6：旧条目无法校验归属，不按同名猜 | `[KEYS] keys_cache.json 为旧格式或未知版本，已整体失效` |
| 2 | `agentrouter_sessions.json` 旧格式（无 `login_binding`）整体失效 | 同上 | R02.3：缺绑定即失效，走既有登录流程重建 | `[AGENTROUTER] 旧格式 session 缓存缺少 login_binding，已整体失效` |
| 3 | 三个签到状态的运行标记复位（`running=false`、`current`/`next_at` 置空） | 双向（两版一致） | `checkin_state.load` 的既有语义：重启后不可能仍在运行 | baseline/fixed 期望里都写死为 `false`/`null` |
| 4 | 旧站点开关键 `<site_id>_auto` 迁移进 `newapi_sites.json` | 双向 | 既有一次性迁移（两版都有） | 期望里 `settings` 含 `site-*_auto` |
| 5 | 清空不兼容内部缓存后再启动 baseline | fixed→baseline | R02.6 + §R07.3.5：不恢复不可信明文换兼容 | `commands/r07/a5-cache-clear.json` |

**缓存失效说明（业务文件与缓存分开对账）**：

- `a3-disk-freeze.json` 把 15 个**业务文件**与 2 个**内部缓存**分两组冻结；
- `a4`（fixed→fixed）两组都 0 差异；
- `a5`（fixed→baseline）业务文件 0 差异，缓存文件**按预期不存在**（清空后 baseline
  未重建它们——本轮读回路径不触发密钥/会话缓存写入）；
- 两个缓存文件**从不参与业务期望**，只作为磁盘事实单列。

---

## 6. 负例证据（§R07.4）

### 6.1 比较器规则

- 缺文件 / 缺键 / `null` → **差异**（探针侧 `_at()` 返回 `MISSING` 哨兵，`_flatten` 把它
  展开成「缺失」；**没有** `or {}` / `or []` 兜底）；
- 期望为空 / 实际为空 → 直接判失败（不接受「读不到就当成空期望」）；
- 豁免表 `DYNAMIC_EXEMPT` **为空**：注入固定时钟到入口 + usage + health + checkin_state
  四个读时钟的模块后，连 `newapi_health.json` 的 `time` 也确定（期望写
  `2026-09-29 12:00:00`，比较通过）。身份/日期/额度/错误/排序**没有**任何豁免。

### 6.2 测试内自含的同规则比较器

`tests/test_remediation_roundtrip.py` 内含同一套严格比较器与哨兵语义，
用例 `test_R07_缺文件与null不被当成空期望` 直接断言
`compare({'usage': {'baseline': {'site-a:pat-1': 90.0}}}, {'usage': {}})` 等 5 组必须非空，
并断言 `_flatten({'a': MISSING}) == {}`（缺）与 `_flatten({'a': None}) == {'a': None}`（不符）。

### 6.3 九个负例（全部确实失败）

对**同一份实际结果**（`data/r07-a3-produce/out/read.json`）做一处故意破坏后比较：

| 负例 | 破坏 | 退出码 | 差异数 | 首个差异 |
| --- | --- | --- | --- | --- |
| `drop-success` | 删掉已确认成功的 `shared` | **1** | 11 | `checkin.site.site-a.accounts[2].status` 期望 `signed` 实际 `already` |
| `identity` | 改 `site-a.pat-1.user_id` 3001→9999 | **1** | 1 | `accounts.site.site-a[0].user_id` |
| `used0` | 改 `usage.baseline.site-a:pat-1` 90.0→12345.0 | **1** | 1 | `usage.baseline.site-a:pat-1` |
| `date` | 改 `site-a` 状态日期为昨日 | **1** | 1 | `checkin.site.site-a.date` |
| `order` | 反转 login 状态账号顺序 | **1** | 12 | `checkin.login.accounts[0].name` |
| `disabled` | 把 `disabled-1.disabled` 改回 false | **1** | 1 | `accounts.site.site-a[5].disabled` |
| `wrong-root` | 数据根指向别的目录 | **1** | 1 | `source.data_dir` |
| `missing-file` | `GET /api/config` 返回 `data: null`（模拟缺文件） | **1** | 17 | 缺少 `accounts.config[0].*` |
| `null` | 用量基线返回 `null` | **1** | 8 | 缺少 `usage.baseline.*` |

另有测试内负例 `test_R07_逐字段比较器负例必须失败`（6 种破坏，全部断言必须产生差异）。

### 6.4 §R07.3.5 的附加对照：旧代码**会重新产生** S01 泄漏

探针 `rollback/R07/probe/r07_s01_regeneration_probe.py`（**不预置任何缓存文件**，
观察的是运行中 app 自己产生的行为）：

| 版本 | `cross_identity_secret_leak` | `restart_leak` | 换身份后上游调用数 | 第二次拿到的明文 |
| --- | --- | --- | --- | --- |
| **baseline** | **true** | **true** | **0** | `FICTIONAL-SECRET-OF-101`（旧身份的完整明文） |
| **fixed** | **false** | **false** | 1 | `FICTIONAL-SECRET-OF-202`（当前身份） |

结论：**清缓存只能清现有材料，旧代码仍会重新产生泄漏**——「旧 app 能读」不代表
可安全生产回退。R03 以后回退应保留 R02；撤回 R02 明确是回到已知缺陷基线，不自动部署。

---

## 7. 回退包位置与内容（§R07.4）

| 批次 | 位置 | 内容 | 演练 |
| --- | --- | --- | --- |
| R02—R05-cont | `rollback/R02`…`rollback/R05-cont` | 各自 `MANIFEST.json` + `files/`（批前实际内容，逐条长度/SHA-256/批前 git 状态） | **未演练**（本轮只演练 R07 与 R06；这些包只读引用） |
| R06 | `rollback/R06` | `MANIFEST.json` + `files/`（20 条；5 条批前不存在 = 回退时删除） | **已演练**（`a6b`）：恢复 15、删除 5、哈希核对 0 不符、未撤回批次 0 不符 |
| **R07（本批）** | `rollback/R07/MANIFEST.json` | 1 条：`tests/test_remediation_roundtrip.py`（批前不存在 → 回退即删除），`final_sha256=cfd3504578171592…` | **已演练**（`a6a`）：删除该文件，未撤回的 127 个 `.py` 与工作树一致 |

- **R07 产品代码零改动**，所以回退包不含产品文件；R07 新增的验证工具/探针/fixture 都在
  `rollback/R07/{tools,probe,golden}/`（**不在产品源码树内**），回退产品源码时无需处理。
- 每个包都含「新增/修改/删除文件 + 批前实际内容 + 可核对补丁/快照 + 说明」；
  R02—R05-cont 的 `MANIFEST.json` 逐条含 `pre_batch_sha256` / `pre_batch_git_state` /
  `final_sha256` / `changed`，`files/` 下是**实际内容**（不是只有哈希）。
- **没有历史 PY 阶段快照就记录缺失**（§1.3），不倒造。

---

## 8. 未执行 / 偏离 / 诚实边界

### 8.1 未执行

- `tests/test_waf.py`：手工网络脚本，项目默认排除（同前几批），未执行。
- `rollback/R02`—`R05-cont` 的**逐一回退演练**未执行：本轮只演练 R07 与 R06（计划
  §R07.4 要求「演练只撤回该批，保留前置批次」，R06 是 R07 的直接前置）。其余包的
  批前副本已核对存在且与清单哈希一致，但**未做恢复 + app 读取演练**。

### 8.2 与计划措辞的偏差

- §R07.3.2 要求 baseline/fixed 各自「进入真实 lifespan、登录、读取初始账号/站点/状态/
  用量/健康」。本轮 baseline 与 fixed 的初始读取是**两次独立进程运行**（同一 fixture 的
  两份独立副本），不是同一进程内先后两次；这是「各版本独立副本」的要求所致，
  两条读取路径都逐字段对账通过。
- §R07.3.6「应用当前批回退包及配套批前虚构数据」：R07 的回退包只有测试文件，
  所以 `a6a` 演练的是「删除本批新增测试 + 用批前源码树读取」；配套批前数据用的是
  同一份 fixture（R07 未改数据格式），已在 `a6a` 结果里记录。

### 8.3 允许的等价处理（两处，逐条说明）

1. **写操作选择「浏览器确认 + 设置 + 用量快照」而不是「改 `*_auto` 开关」**：
   计划未规定具体写操作。若把某站点 `auto_checkin` 置真且其状态未完成，**下一次启动**
   会自动补签一轮，从而在动作 4/5 的读回期间改变冻结数据（那是 fixture 选择问题，
   不是产品缺陷）。因此写操作选为：浏览器确认（改变签到状态与计数）、改缓慢签到间隔
   （持久化到 `checkin_settings.json`）、手动用量快照（改变用量与健康）。三者都走真实
   HTTP handler，且都在期望值里逐字段体现。
2. **`a1-candidate-read` 复用 `baseline-initial` 这个 action 名**：candidate 与 fixed 的
   读取契约相同，探针的 action 名只影响是否执行写操作；候选版读取用只读 action，
   避免在审计冻结的候选版上引入写路径差异。

### 8.4 未能满足的要求

**无。**

### 8.5 未发现新的产品缺陷

本轮是验证/演练批次。演练过程中**没有发现需要修复的产品缺陷**；唯一被观察到的
「差异」是设计使然（旧缓存格式失效、运行标记复位），已在 §5 记录为允许转换。

---

## 9. 命令、退出码与产物

cwd 除注明外均为 `C:/Users/ytz/.codex/remediation/20260928`；解释器
`<worktree>/.venv/Scripts/python.exe`（3.12.11）。每条命令的参数数组在
`commands/r07/<label>.cmd.txt`，完整 stdout/stderr 在同名 `.txt`，退出码在同名
`.exit.txt`。总驱动：`bash rollback/R07/tools/r07_run_actions.sh`（`commands/r07/_driver.log`，exit **0**）。

| # | 命令（label） | 退出码 | 结果 |
| --- | --- | --- | --- |
| 1 | `a1-versions`（`r07_freeze_versions.py`） | **0** | 三份副本自校验 + 来源核对全通过 |
| 2 | `a1-candidate-read`（runner + 探针，source-candidate） | **0** | candidate 真实 lifespan + HTTP 读回 |
| 3 | `a2-baseline-initial`（runner + 探针，source-baseline） | **0** | baseline 真实 lifespan + HTTP 读回 |
| 4 | `a2-fixed-initial`（runner + 探针，source-fixed） | **0** | fixed 真实 lifespan + HTTP 读回 |
| 5 | `a2-expect-fixed` / `a2-expect-baseline` | **0** | fixture 期望生成 |
| 6 | `a2-fixed-compare` / `a2-baseline-compare` / `a1-candidate-compare` | **0** | 各 **0 差异** |
| 7 | `a3-produce`（runner + 探针，fixed-produce） | **0** | 关闭前保存期望；正常关闭 |
| 8 | `a3-expect-initial`（reads_initial vs fixture） | **0** | **0 差异** |
| 9 | `a3-expect-after` / `a3-after-compare` | **0** | 写后期望生成 / **0 差异** |
| 10 | `a3-disk-freeze` | **0** | 15 业务 + 2 缓存冻结 |
| 11 | `a4-readback`（独立进程，fixed） | **0** | 真实加载 + HTTP 读回 |
| 12 | `a4-compare`（`--with-disk`） | **0** | 业务 **0** + 磁盘 **0** 差异 |
| 13 | `a5-cache-clear` | **0** | 删除 2 个不兼容缓存 |
| 14 | `a5-readback`（baseline 本体） | **0** | 真实 lifespan + HTTP 读回 |
| 15 | `a5-compare` | **0** | **0 差异** |
| 16 | `a6a-package`（R07 包） | **0** | 删除 1 文件；未撤回 127 个 `.py` 一致；smoke 通过 |
| 17 | `a6b-package`（R06 包） | **0** | 恢复 15 / 删除 5；0 哈希不符 |
| 18 | `a6b-readback`（R06 批前源码树） | **0** | 批前 app 真实 lifespan + HTTP 读回 |
| 19 | `a6b-compare` | **0** | **0 差异** |
| 20 | `neg-{drop-success,identity,used0,date,order,disabled,wrong-root,missing-file,null}` | **1 ×9** | 9/9 确实失败（§6.3） |
| 21 | `s01-baseline` / `s01-fixed`（S01 复现探针） | **0** / **0** | baseline 泄漏 true / fixed 泄漏 false |
| 22 | `pytest tests/test_remediation_roundtrip.py -q`（runner） | **0** | **6 passed** |
| 23 | `pytest tests/ -q -ra`（runner，`r07-full`） | **0** | **660 passed**；`guard_verdict=pass`；`VERDICT=pass` |
| 24 | `<venv>python -X utf8 -m pytest tests/ -q`（直连 venv，worktree） | **0** | **660 passed** |
| 25 | `<venv>python -X utf8 -m ruff check --no-fix backend/ balance_server.py` | **0** | `All checks passed!` |
| 26 | `<venv>python -X utf8 -m ruff check --no-fix tests/` | **0** | `All checks passed!` |

**守卫日志**（9 份 action 日志 + 全量 + 单测）：`guard/a1-candidate-read.jsonl`、
`a2-baseline-initial`、`a2-fixed-initial`、`a3-produce`、`a4-fixed-readback`、
`a5-baseline-readback`、`a6b-prebatch-read`、`r07-s01-baseline`、`r07-s01-fixed`、
`r07-tests`、`r07-full` —— 全部 `guard_verdict=pass`，每条 root finish `exit_code=0`、
`attempts=0`（无任何守卫拒绝）。

**失败**：仅 9 个负例（按设计必须失败）。
**未执行**：`tests/test_waf.py`（手工脚本）；`rollback/R02`—`R05-cont` 的回退演练。

---

## 10. 交付物索引

| 交付物 | 位置 |
| --- | --- |
| 三个版本副本 + 清单 | `rollback/R07/source-{baseline,candidate,fixed}` + `source-*-manifest.json` |
| golden fixture + 清单 | `data/r07-golden/` + `golden-manifest.json`；构造器 `rollback/R07/tools/r07_build_golden.py` |
| 三条读取路径的完整响应 | `data/r07-a1-candidate/out/read.json`、`data/r07-a2-{baseline,fixed}/out/read.json`、`data/r07-a3-produce/out/{read,expected-before-close}.json`、`data/r07-a4-fixed-readback/out/readback.json`、`data/r07-a6b-data/out/readback.json` |
| 完整期望值 | `commands/r07/expected-initial-{fixed,baseline}.json`、`commands/r07/expected-after-writes.json` |
| 磁盘快照与冻结 | `commands/r07/a3-disk-freeze.json`、各探针报告里的 `disk.{business,cache,names}` |
| 字段差异表 | `commands/r07/{a1-candidate,a2-fixed,a2-baseline,a3-initial,a3-after,a4,a5,a6b}.result.json` |
| 允许转换 / 缓存失效 | `commands/r07/a5-cache-clear.json`、本报告 §5 |
| 回退包 | `rollback/R07/MANIFEST.json`；演练结果 `commands/r07/a6{a,b}-package.json` |
| 负例证据 | `commands/r07/neg-*.result.json` + `.exit.txt` |
| 独立 app 读回探针 | `rollback/R07/probe/r07_app_readback_probe.py` |
| 严格比较器 | `rollback/R07/probe/r07_compare.py` |
| S01 复现探针 | `rollback/R07/probe/r07_s01_regeneration_probe.py` |
| 回归用例 | `tests/test_remediation_roundtrip.py`（6 条，批前不存在） |
| 驱动脚本与工具 | `rollback/R07/tools/r07_{driver,run_actions,freeze_versions,build_golden,expected_initial,expected_after_writes,disk_freeze,cache_clear,rollback_drill}.{sh,py}` |
