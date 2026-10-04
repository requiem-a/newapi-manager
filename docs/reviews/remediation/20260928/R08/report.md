# R08 总报告：按 PY08-A—F 重新裁定（最终复验批次）

- 批次：R08（最终复验；前置 R01—R07 已完成）
- 日期：2026-09-29
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交的 PY00—08 + R01—R07 + 本批改动即被测对象）
- Python：`<worktree>/.venv/Scripts/python.exe` = **3.12.11**（pytest 9.0.2，ruff 0.14.14，Node v22.22.3）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 工具，**本批未修改**）
- 冻结源码副本：`C:/Users/ytz/.codex/remediation/20260928/source-fixed-r08`
  （`29226ab…+dirty`，清单 `source-fixed-r08-manifest.json`）。
  **被裁定的源码/测试/文档 = 602 文件 / 7,264,392 字节**（不含本轮自己的报告）；
  副本内另有本报告 1 份（603 文件合计），报告自身不参与裁定，也不在清单哈希里自证。
- 关键文件哈希：`balance_server.py` = `c4a851b37428b20010e4a4f793a17be81a533b4a71d00f02a85a13016a2a3373`（109,085 B）；
  `backend/config.py` = `6d2a77abb37bced31dcbff589d95d43c1625ce22c9496f73c4f94e347daad619`（10,715 B，本批空白修正后）
- **冻结与复跑顺序**（避免「报告写完后源码又变」的歧义）：本批**先**修正 `backend/config.py` 的末尾空行，
  **再**冻结并执行 §3 全部命令；报告与状态文档写完后重新冻结，**并在最终副本上把 §3 全部命令重跑一遍**，
  数字与首次完全一致（见下表 6b 行）。两次冻结之间**产品/测试 `.py` 文件 81/81 哈希完全相同、0 差异**：
  报告与状态文档的编辑只改了 `docs/**`，未触碰任何源码或测试。
- 已知 quirk（同前几批）：运行器默认虚构 mihomo 配置带 `external-controller`，会让密钥全量揭示
  路径真去读控制器并被守卫拦下；全部运行器命令显式传
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`。

## 0. 结论

**PY08-A—F 六项全部门槛通过，PY-08 通过，Go/SQLite 硬前置（Python 拆分）满足。**

- 后端全量 **660 passed / 0 failed**（运行器 + `-ra`），`--hostile` 变体 **660 passed**，
  收集 **660 tests collected**；两次运行的守卫判定均为 `pass`。
- Ruff 两条 `--no-fix` 命令退出码 **0**；Node 测试 **8/8**；`tsc -b` **0**；`vite build` **0**；
  `git diff --check` **0**。
- ESLint 退出 **1**，诊断与归档已知基线**逐项完全一致**（2 error + 3 warning，文件/行/列/规则/级别全同），
  **不是**新引入，按原规格登记为已知基线例外；本批**未写“所有检查全绿”**，也**未顺手修前端**。
- C 门槛在**本批冻结源码**上重跑：真实 lifespan + 真实 HTTP 读回，
  业务字段 **0 差异**（写前/写后/独立进程/批前 app 四条路径），磁盘业务文件与内部缓存**分开对账 0 差异**；
  9 个负例全部**确实失败**。
- **本批发现并修复 1 处产品侧问题**：`backend/config.py` 文件末尾多余空行（`git diff --check`
  报 `new blank line at EOF`）。这是纯空白改动、无行为变化，已在冻结前修正并记录回退包。
- 交付：本报告 + 勘误 + 状态回写（§7/§8）。
- **诚实边界**：真实站点、真实代理、真实邮件投递、真实 8003 服务、真实上游限流**仍未验证**，
  本批**未访问**它们（§9）。

---

## 1. 本批范围与执行方式

| 计划条款 | 本批动作 |
| --- | --- |
| §R08.1 A—F 门槛矩阵 | 逐项对表裁定，明确拒绝矩阵列出的「不合格替代」（§2） |
| §R08.2 可执行命令 | 全部命令在冻结副本上单独执行、单独记退出码与完整输出（§3、§4） |
| §R08.3 交付/勘误/回写 | 本报告 + A—F 矩阵 + S01—S06/SPEC-S03—S08 关闭映射 + 测试迁移表 + 所有权/资源表 + 源码清单 + 命令索引 + 回退说明；勘误见 §7；回写见 §8 |

本批**不重新实施** R01—R07 的产品改动，只做：
1. 冻结源码副本（`build_source_copy.py`，未改工具）；
2. 在副本上重跑计划要求的全部命令；
3. 对每个门槛做**独立复核**（不只看批次报告的自述）：路由表独立探针、AST 独立扫描、
   真实 HTTP 探针、读回比较器、负例复现；
4. 修正复核中发现的 1 处空白缺陷，并重新冻结、重跑全部命令；
5. 写交付材料与状态回写。

---

## 2. §R08.1 A—F 门槛矩阵裁定

| 门槛 | 计划「必须交付」 | 计划「不合格替代」 | 本轮实测证据 | 裁定 |
| --- | --- | --- | --- | --- |
| **A 路由/HTTP** | 52 条显式路由（API 50 + 页面 2）方法/路径/顺序/handler 映射及业务响应 | 数量相同、只看 decorator、继续 mock 旧入口 | 独立探针：explicit=52（API 50 + 页面 2），`(method,path)` 对=52，**重复 0**，重复 handler 0；与 PY-00 冻结基线 `routes-baseline.json` 的 52 条 **顺序+路径+handler 逐条完全相同**；catch-all 最后；8 条框架 GET/HEAD 单列；真实 HTTP 52 步逐条分发到已迁移实现（`test_PY07A_五十二条路由的真实HTTP分发到已迁移实现`） | **通过** |
| **B 所有权** | R04 矩阵/生产注入、R05 隔离、R06 资源责任 | import 为零、`dict is` 相同、空壳新类 | AST 独立扫描 `backend/**`：owner 安装链命中 **0**（无 `_owner`/`_owner_attr` 赋值、无 `install`/`_name`/`_call` 定义）；入口无 8 个业务状态名；`Runtime.get(name)` 型万能口 0（仅 `PathBinder` 受控例外）；独立 S03 探针 `isolation_ok: true`；R05.4 的 7 项由 12 条用例覆盖；租约接口逐条有断言 | **通过** |
| **C 数据/回退** | R07 实际 app 读取/完整差异/阶段包 | `read_json` 成功、只有哈希、回到旧 HEAD | 本批在**冻结副本**上重跑：写前 fixture 期望 0 差异、写后期望 0 差异、fixed→fixed 独立进程 0 差异（业务+磁盘）、fixed→baseline 0 差异；9 负例全失败；S01 复现：baseline `cross_identity_secret_leak=true`、fixed `false`；R08 包回退演练 `restore_mismatch=[]`、`untouched_mismatch=[]`、smoke ok | **通过** |
| **D 命令** | 最终源码对应后端/前端回归、Ruff、类型、构建、lint | 历史 522/336 数字、只截最后一行 | 全部在本批冻结源码上执行：660/660/660 passed（含 hostile）、ruff 0/0、node 8/8、tsc 0、vite build 0、eslint 1（与基线逐项相同）、git diff --check 0；每条都有完整 stdout/stderr + 紧随的退出码 | **通过** |
| **E 生命周期** | 真 startup/scheduler/cancel、部分成功、线程超时、磁盘读回 | soft stop、mock startup、空 registry/expected | 取消探针：`usage_keys_after_cancel=['zcode_cancel_site:a1']`、`health_running=false`；S05 复验：`closed_while_running=[false]`、`worker_start→worker_end→restore_start→session-close`；读回探针真实 lifespan + 磁盘读回；R06 的 C01—C10 全部有断言 | **通过** |
| **F 变更/交付** | 代码/旧测试迁移、回退、独立勘误、未验证边界 | 改历史报告成全绿、新证据冒充旧证据 | 6 条被替换用例逐条有**等价或更严**的新用例（§6）；回退包 R08 + 演练；勘误见 §7；未验证边界见 §9；`docs/reports/**`、`docs/reviews/evidence/**` 逐文件哈希**未改动**（160 + 189 文件 0 差异） | **通过** |

**关于「不合格替代」的逐条排除**

- A：本批不采信「数量相同」——独立探针输出**完整 52 条 `(method, path, handler, module, qualname)`**，
  并与冻结基线**逐条比对**；同时用真实 HTTP 证明分发到 `backend.*` 实现（探针替换实现后响应体变为探针值）。
- B：不采信 `import 为零`——静态 AST（不 import、不 `getattr(入口名)`、无 owner 链、无函数覆盖、无万能 get）
  与**运行期**（子进程只导下层时入口不进 `sys.modules`；下层命名空间无对象 `is balance_server`；
  四域经真实 HTTP/lifespan 取用注入依赖）双证据。
- C：不采信 `read_json 成功`——探针的业务值**全部来自 HTTP 响应体**；`read_json` 只用于比较器读自产报告、
  磁盘哈希事实、测试内核对磁盘；**没有任何一处用 `read_json` 结果冒充 app 读回**（§5）。
- D：不采信历史数字——本轮数字全部来自本批冻结副本，且与 R07 的 660 是**同一份源码**
  （R07 冻结源码 vs 本批副本：仅 `backend/config.py` 的末尾空行不同，127 个 `.py` 中 0 差异）。
- E：不采信 soft stop——C02 用真实 `task.cancel()`；C06/C07 用 `threading.Event` 屏障证明 worker 真的在跑。
- F：不采信「改历史报告」——本批**未修改** `docs/reports/**` 与 `docs/reviews/evidence/**` 任何字节（哈希核对）；
  新产出文件命名与旧附件不同，不冒充 `snapshot-c-*`/`py08e-report.json`。

---

## 3. 命令索引（全部在冻结副本上执行，每条单独记退出码）

`cwd` = `C:/Users/ytz/.codex/remediation/20260928`（运行器命令的 `cwd` = 源码副本）；
解释器 `<py>` = `<worktree>/.venv/Scripts/python.exe`（3.12.11）；
`<runner>` = `<worktree>/docs/reviews/remediation-tools/run_python.py`；
`$SRC` = `C:/Users/ytz/.codex/remediation/20260928/source-fixed-r08`。
输出目录 `commands/r08/`：`<label>.txt`（完整 stdout/stderr）、`<label>.exit.txt`（紧随的退出码）、
`<label>.cmd.txt`（参数数组，仅探针/驱动命令）；守卫日志 `guard/<label>.jsonl`。

| # | 命令（要点） | 退出码 | 结果 | 输出 | 守卫 |
| --- | --- | --- | --- | --- | --- |
| 1 | `build_source_copy.py --repo <worktree> --dest $SRC --manifest …` | **0** | **602 文件 / 7,264,392 B**（+ 本轮报告 1 份），`29226ab+dirty` | — | — |
| 2 | `<py> -X utf8 <runner> --source $SRC --data data/r08-collect --guard-log guard/r08-collect.jsonl --env MIHOMO_CONFIG=… pytest tests/ --collect-only -q` | **0** | **660 tests collected** | `collect.txt` | `pass` |
| 3 | 同上，`--data data/r08-full`，`pytest tests/ -q -ra` | **0** | **660 passed** | `full.txt` | `pass` |
| 4 | 同上，`--data data/r08-hostile`，`--hostile pytest tests/ -q -ra` | **0** | **660 passed** | `hostile.txt` | `pass` |
| 5 | 同上，`--data data/r08-gate`，`pytest <11 个门槛文件> -v -ra` | **0** | **141 passed** | `gate.txt` | `pass` |
| 6 | 同上，`--data data/r08-routes`，`script commands/r08/_r08_routes_probe.py --out …` | **0** | 52 显式 / 8 框架 / 0 重复 | `routes.txt` | `pass` |
| 6b | 最终副本复跑（报告写完后）：`collect-only` / `-q -ra` / `--hostile` / 门槛集 / 路由探针 / 取消探针 / S05 / S03 探针 / R07 六动作 / 9 负例 / ruff×2 / node | 同首次 | 660 / 660 / 660 / 141 / 52 / 保留 / `[false]` / `true` / 0 差异 / 1×9 / 0 / 8-8 | 覆盖同名文件 | `pass` |
| 7 | 同上，`--data data/r08-cancel-probe`，`script zcode_cancel_probe.py …` | **0** | 用量保留、健康复位 | `cancel-probe.txt` | `pass` |
| 8 | 同上，`--data data/r08-s05`，`script s05_repro.py …` | **0** | 在途不关 Session | `s05.txt` | `pass` |
| 9 | 同上，`--data data/r08-factory-probe`，`script zcode_factory_probe.py …` | **0** | `isolation_ok: true` | `factory-probe.txt` | `pass` |
| 10 | `<py> -X utf8 -m ruff check --no-fix backend/ balance_server.py`（cwd=$SRC） | **0** | `All checks passed!` | `ruff-product.txt` | — |
| 11 | `<py> -X utf8 -m ruff check --no-fix tests/`（cwd=$SRC） | **0** | `All checks passed!` | `ruff-tests.txt` | — |
| 12 | `node --test <8 个 .mjs 显式展开>`（cwd=$SRC） | **0** | tests 8 / pass 8 / fail 0 | `node.txt` | — |
| 13 | `node node_modules/typescript/bin/tsc -b`（cwd=`frontend-r08`） | **0** | 无输出（通过） | `types.txt` | — |
| 14 | `node node_modules/vite/bin/vite.js build`（cwd=`frontend-r08`） | **0** | 构建成功（仅 chunk 体积提示） | `build.txt` | — |
| 15 | `node node_modules/eslint/bin/eslint.js .`（cwd=`frontend-r08`） | **1** | 2 error + 3 warning（= 已知基线） | `eslint.txt` | — |
| 16 | `node node_modules/eslint/bin/eslint.js . -f json` | **1** | 5 条诊断，逐项=基线 | `eslint-json.txt` | — |
| 17 | `git diff --check`（真实工作树，只读） | **0** | 仅 4 条 CRLF 提示 | `git-diff-check.txt` | — |
| 18 | R07 六动作驱动（本批副本）：`bash commands/r08/r08_c_driver.sh` | 见下 | `a3`/`a4`/`a5` 各 0 | `a3-*.txt`、`a4-*.txt`、`a5-*.txt` | `pass` |
| 19 | 9 个负例 `r07_compare.py --mutate <kind>` | **1 ×9** | 9/9 确实失败 | `neg-*.result.json` | — |
| 20 | S01 复现探针（baseline / fixed） | **0 / 0** | 泄漏 true / false | `s01-probe-*.txt` | `pass` |
| 21 | R08 回退包演练（`r07_rollback_drill.py --batch R08`） | **0** | `restore_mismatch=[]`、`untouched_mismatch=[]`、smoke ok | `a6c-package.txt` | — |
| 22 | 空白审计（等价 `git diff --check` 覆盖未跟踪文件） | **0** | 产品/测试命中 **0**（修复后） | `whitespace-audit2.json` | — |
| 23 | ESLint 基线逐项比较器 | **0** | `ITEM-BY-ITEM IDENTICAL` | `eslint-compare.txt` | — |

### 3.1 守卫判定与子进程覆盖

**执行次序**：先冻结（602 文件）→ 跑 §3 全部命令 → 写报告与状态文档 → 重新冻结（603 文件）
→ **在最终副本上重跑全部命令**。两次运行的数字完全一致（下表为最终副本的结果）；
两次冻结的产品/测试 `.py` 81/81 哈希相同。

`guard/r08-*.jsonl` 的 `finish` 记录（全部 `ok=true`、`exit_code=0`、`denials=0`、
`missing_guard_records=[]`、`unguarded_python_children=[]`）：

| 日志 | install | spawn/子进程 | finish | exit | ok |
| --- | --- | --- | --- | --- | --- |
| `r08-collect.jsonl` | 2 | 1 | 2 | 0 | true |
| `r08-full.jsonl` | 10 | 4 spawn / 8 子 PID | 10 | 0 | true |
| `r08-hostile.jsonl` | 10 | 4 spawn / 8 子 PID | 10 | 0 | true |
| `r08-gate.jsonl` | 6 | 4 子 PID | 6 | 0 | true（1 次 deny：`http.curl_cffi.get`，`side_effect: none`，属负例场景） |
| `r08-routes` / `r08-cancel-probe` / `r08-s05` / `r08-factory-probe` | 各 2 | 0 | 2 | 0 | true |
| `a3-produce` / `a4-readback` / `a5-readback` | 各 1 | 0 | 1 | 0 | true |
| `r08-s01-baseline` / `r08-s01-fixed` | 各 1 | 0 | 1 | 0 | true |

每个 Python 子进程都有导入前 install 与结束 finish 记录；父命令判定 = 守卫自检 **且** 子命令退出码。

### 3.2 前端依赖布局（§R08.2 的 pnpm 要求）

- 主机 `frontend/node_modules` 是 pnpm 布局：**951 个 junction**（Windows 重解析点），
  目标全部指向 `node_modules/.pnpm/...`（实测 951/951 在根内，0 个指向外部）。
- 复制到副本时直接复制会留下**指向宿主源码的绝对目标**——计划明确禁止（「不能链接回宿主源码并写构建产物」）。
  因此本批用 `commands/r08/_r08_frontend_copy.py`：先复制**真实文件**（跳过 junction），
  再在副本内以**相对目标重根**重建全部 951 个 junction；自检「解析到副本外的 junction = **0**」。
- 前端源码与配置逐文件哈希与冻结副本**完全一致**（64 个 `src` 文件 + 8 个配置文件 0 差异）。
- **未安装/升级任何依赖，未修改 `pnpm-lock.yaml`**（副本内 `package.json` / `pnpm-lock.yaml`
  与冻结副本哈希相同）。
- 说明：本次**没有**把 harness 布局失败当成产品结果——布局在本批被正确解决后才执行命令。

---

## 4. D 门槛细节

### 4.1 后端

| 命令 | 收集 | 通过 | 失败 | 跳过 | 排除 |
| --- | --- | --- | --- | --- | --- |
| `pytest tests/ --collect-only -q` | 660 | — | — | — | `tests/test_waf.py` |
| `pytest tests/ -q -ra` | 660 | **660** | 0 | 0 | 同上 |
| `--hostile pytest tests/ -q -ra` | 660 | **660** | 0 | 0 | 同上 |

- **排除项与原因**：`tests/test_waf.py` 是**手工网络脚本**——模块底部直接 `asyncio.run(test())`，
  收集期即出网（autouse 守卫来不及拦），`pyproject.toml` 的 `addopts = "--ignore=tests/test_waf.py"`
  与运行器默认 `--ignore` 双重排除。**这是项目既有约定，不是本批为凑绿而启用/停用**。
- **无跳过**（`-ra` 未报告任何 skip）；无 xfail。
- `--hostile` 不补虚构认证，仍 660 passed：说明测试不依赖运行器补值（真正的隔离在 `tests/conftest.py`
  与产品路径里）。

### 4.2 Ruff

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `ruff check --no-fix backend/ balance_server.py` | **0** | `All checks passed!` |
| `ruff check --no-fix tests/` | **0** | `All checks passed!` |

`pyproject.toml` 的 `[tool.ruff] fix = true`，两条命令都显式 `--no-fix`，**没有自动修改**；
命令执行后冻结副本与工作树的 `.py` 哈希未变（空白审计与哈希核对可证）。

### 4.3 Node

显式展开 8 个文件（**不把通配符交给 Node**）：

```
tests/test_frontend_accounts_api.mjs  tests/test_frontend_checkin_helpers.mjs
tests/test_frontend_checkin_results.mjs  tests/test_frontend_health.mjs
tests/test_frontend_keys.mjs  tests/test_frontend_sites_contract.mjs
tests/test_frontend_usage_contract.mjs  tests/test_site_frontend.mjs
```

`node --test <8 个绝对路径>` → 退出 **0**，TAP 汇总 `# tests 8 / # pass 8 / # fail 0 / # skipped 0`。

### 4.4 前端类型 / 构建 / lint

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `tsc -b` | **0** | 通过（无诊断） |
| `vite build` | **0** | 2656 modules transformed；仅 chunk >500 kB 提示 |
| `eslint .` | **1** | 2 error + 3 warning |
| `eslint . -f json` | **1** | 5 条诊断 |

**ESLint 已知基线例外（登记，不写「全绿」）**：与归档基线
`docs/reviews/evidence/claude-20260927/evidence/commands/06b-eslint-json.txt` **逐项比较**：

| 文件 | 行:列 | 级别 | 规则 | 基线 | 本轮 |
| --- | --- | --- | --- | --- | --- |
| `src/features/accounts/accounts-page.tsx` | 151:5 | error | `react-hooks/set-state-in-effect` | ✅ | ✅ |
| `src/features/sites/sites-page.tsx` | 71:5 | error | `react-hooks/set-state-in-effect` | ✅ | ✅ |
| `src/components/ui/badge.tsx` | 36:17 | warning | `react-refresh/only-export-components` | ✅ | ✅ |
| `src/components/ui/button.tsx` | 57:18 | warning | `react-refresh/only-export-components` | ✅ | ✅ |
| `src/features/sites/sites-page.tsx` | 29:9 | warning | `react-hooks/exhaustive-deps` | ✅ | ✅ |

- 汇总：`errorCount 2 / warningCount 3 / fatalErrorCount 0 / fixableErrorCount 0 / fixableWarningCount 0`
  与基线**相同**；**被 lint 的 65 个文件列表也相同**；比较器结论 `ITEM-BY-ITEM IDENTICAL`。
- **相同数量但换诊断仍算新增**：本轮不是换诊断——文件、行、列、级别、规则**逐项相同**。
- 按原规格登记为**已知基线例外**；本批**未顺手修前端**。

### 4.5 空白 / `git diff --check`

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `git diff --check`（真实工作树） | **0** | 仅 4 条 CRLF 提示，无空白错误 |

`git diff --check` **不覆盖未跟踪文件**。因此另用 `commands/r08/_r08_whitespace_audit.py`
对全部 460 个「已改/未跟踪」文件套用同一规则（行尾空白、EOF 空行、缩进内空格后制表符）：

- **修复前**：产品/测试命中 **1 处** —— `backend/config.py:230: blank line at EOF`（真实缺陷，本批修正，见 §7.6）。
- **修复后**：产品/测试命中 **0**；剩余 12 个命中文件全部属于**不得修改的归档区**
  （`docs/reports/**` 3 个、`docs/reviews/evidence/**` 7 个、`docs/reviews/deepseek-python-refactor-review.md` 1 个）
  与 R01 工具目录 2 个（本批不改 R01 工具）。

---

## 5. C 门槛细节：真实 app 读取与回退

### 5.1 三条读取路径（本批在冻结副本上重跑）

| 路径 | 是什么 | 退出码 | 结果 |
| --- | --- | --- | --- |
| A. baseline 真实 HTTP 读回 | `rollback/R07/source-baseline` 进真实 lifespan → HTTP 登录 → 14 个业务读端点 | **0** | `a5-compare` 业务字段 **0 差异** |
| B. fixed 真实 HTTP 读回（写前/写后） | `source-fixed-r08` 进真实 lifespan，读 → 写 → 读 | **0** | `a3-expect-initial` **0 差异**、`a3-after-compare` **0 差异** |
| C. fixed 独立进程读回 | 新进程在冻结磁盘上真实加载 + HTTP 读回 | **0** | `a4-compare` 业务 **0** + 磁盘 **0** 差异 |

**三条路径都是 HTTP**：探针只经 `httpx.ASGITransport`（进程内，**不 bind 8003、不监听**）访问业务读接口。
`read_json`/`json.loads` 只用于 (a) 比较器读自己刚生成的报告，(b) 报告里的磁盘哈希事实，
(c) 测试内核对磁盘与期望是否一致。**没有任何一处用 `read_json` 的结果冒充 app 读回。**

### 5.2 磁盘对账（业务文件与缓存分开）

`a3-disk-freeze.json`：`lifespan_closed: true`（关闭失败即拒绝冻结，无 `except BaseException: pass`），
`missing_business_files: []`；**15 个业务文件**与 **2 个内部缓存**分两组冻结哈希/长度，另比文件名集合。
`a4`（fixed→fixed）两组都 0 差异；`a5`（fixed→baseline）业务文件 0 差异，缓存文件按预期不存在
（清空后本轮读回路径不触发缓存写入）。**两个缓存文件从不参与业务期望**，只作为磁盘事实单列。

### 5.3 允许的转换（逐条记录）

| # | 转换 | 方向 | 原因 |
| --- | --- | --- | --- |
| 1 | `keys_cache.json` 旧格式整体失效 | fixed 读旧数据 | R02.6：旧条目无法校验归属，不按同名猜 |
| 2 | `agentrouter_sessions.json` 旧格式整体失效 | 同上 | R02.3：缺 `login_binding` 即失效，走既有登录重建 |
| 3 | 三个签到状态的运行标记复位（`running=false`、`current`/`next_at` 置空） | 双向（两版一致） | `checkin_state.load` 既有语义：重启后不可能仍在运行 |
| 4 | 旧站点开关键 `<site_id>_auto` 迁进 `newapi_sites.json` | 双向 | 既有一次性迁移（两版都有） |
| 5 | 清空不兼容内部缓存后再启动 baseline | fixed→baseline | R02.6 + §R07.3.5：不恢复不可信明文换兼容 |

**清缓存不等于旧代码已修好**（S01 复现在本批副本上重跑）：

| 版本 | `cross_identity_secret_leak` | `restart_leak` | 换身份后上游调用 | 第二次明文 |
| --- | --- | --- | --- | --- |
| baseline | **true** | **true** | 0 | `FICTIONAL-SECRET-OF-101`（旧身份明文） |
| fixed | **false** | **false** | 1 | `FICTIONAL-SECRET-OF-202`（当前身份） |

→ 「旧 app 能读」**不代表**可安全生产回退；撤回 R02 明确是回到已知缺陷基线。

### 5.4 九个负例（全部确实失败）

| 负例 | 破坏 | 退出码 | 差异数 | 首个差异 |
| --- | --- | --- | --- | --- |
| `drop-success` | 删掉已确认成功项 | **1** | 11 | `checkin.site.site-a.accounts[2].message` |
| `identity` | 改 `user_id` | **1** | 1 | `accounts.site.site-a[0].user_id` |
| `used0` | 改用量基线 | **1** | 1 | `usage.baseline.site-a:pat-1` |
| `date` | 改状态日期 | **1** | 1 | `checkin.site.site-a.date` |
| `order` | 反转账号顺序 | **1** | 12 | `checkin.login.accounts[0].message` |
| `disabled` | 改回 `disabled` | **1** | 1 | `accounts.site.site-a[5].disabled` |
| `wrong-root` | 数据根指向别处 | **1** | 1 | `source.data_dir` |
| `missing-file` | 读端点返回 `null` | **1** | 17 | 缺少 `accounts.config[0].api_user` |
| `null` | 用量基线返回 `null` | **1** | 8 | 缺少 `usage.baseline.agentrouter:login-old-1` |

比较器规则：缺文件/缺键/`null` → **差异**（`MISSING` 哨兵，无 `or {}`/`or []` 兜底）；
期望为空/实际为空 → 直接失败；`DYNAMIC_EXEMPT` **为空**（身份/日期/额度/错误/排序无豁免）。

---

## 6. 测试迁移表（被删除/改写的旧用例 → 新覆盖）

对 PY-00 候选版与本轮冻结源码做 AST 级对比：29 个候选测试文件 **无一被删除**；
新增 9 个 `test_remediation_*.py`；测试函数从 **518 → 648**。被**替换**的旧用例共 6 条：

| 旧用例（候选版） | 新用例（本轮） | 旧断言 | 新断言 | 是否等价/更严 |
| --- | --- | --- | --- | --- |
| `test_backend_config.py::test_站点文件路径跟着数据目录走` | `test_入口显式绑定数据根给仓储` | 2 asserts：`s.accounts_path().parent == live_cfg.DATA_DIR` | 4 asserts：入口仓储 `data_dir` 现读入口 `DATA_DIR`（patch 名字即改根）+ 站点路径落在该根下 | **更严**（从「模块常量」改为「入口绑定 + patch 生效」） |
| `test_backend_models.py::test_站点路径跟随数据目录` | `test_站点路径跟随数据根` | 1 assert：`s.accounts_path().parent == live_cfg.DATA_DIR` | 2 asserts：不同 `data_dir` 必须给出不同路径 | **更严**（新增「两根不同路径」） |
| `test_keys.py::test_缓存按ref加账号名隔离` | `test_缓存按归属隔离_同名不同身份互不命中` | 1 assert：`set(_keys_list_cache) == {'site:x:0\|acc', 'site:x:0\|别的账号'}`（把不安全键名当契约） | 6 asserts：两身份两条归属摘要、各自明文、同身份命中零上游 | **更严**（旧断言编码的正是 S01 的不安全键名） |
| `test_py03_upstream_resources.py::test_PY03C_解绑owner后provider回退到infra默认实现` | `test_PY03C_provider上下文退回infra默认实现且无owner回读` | 1 assert：`anyrouter.get_session('k') is http.get_session('k')` | 4 asserts：`_owner`/`_owner_attr` 必须已删除 + 未注入时上下文退回 infra | **更严**（旧用例依赖的 `_owner` 正是要删除的反向依赖） |
| `test_py04_keys_service.py::test_PY04_入口resolve_key_ctx仍按模块名字现读四类桶` | `test_PY04_四类账号经真实HTTP解析且依赖按模块名字现读` | 1 assert：`ctx.name == 't9'`（直调服务） | 4 asserts：**真实 HTTP** `POST /api/keys/list` + 重绑入口名字后同一 ref 解析到新账号（反空转） | **更严**（从直调改为真实 HTTP，并保留反空转） |
| `test_py06_query_monitor_usage.py::test_PY06_状态归属与按名现读探针` | `test_PY06_状态归属与依赖现读探针` | 11 asserts：`query_domain._mod() is bs`、入口 `monitor_state` 等 | 17 asserts：入口**不得再有**这些名字（`hasattr` 为假）+ 服务实例字段唯一 + 依赖现读 + 持久化边界 | **更严**（新增「入口不得持有」的否定断言） |

**未删除任何认证 / 缓存 / 额度 / 重试 / 签到 / 用量 / 路由 / 取消断言；未放宽忽略字段；
未用软停止替代取消。** 另有一条断言按新契约重写（R06 已登记）：
`test_py07_lifecycle_resources.py` 的两条 PY07-E 断言原编码的「超时后关 Session」正是 S05 缺陷形态，
按 §R06.4/§R06.5 改写为「在途时不得关 Session / 不得宣布已排空」，业务判据逐条保留。

---

## 7. 勘误（独立登记，不改写历史报告）

> 本节只写**记录支持的事实**；不反推真实泄漏或生产损坏。历史材料
> （`docs/reports/**`、`docs/reviews/evidence/**`、DeepSeek 原报告、Claude 独立审查）
> 全部**原样保留**，本批未修改其任何字节。

### 7.1 路由 60 的组成（对应 SPEC-S08）

`docs/reports/PY-02-2026-09-24/report.md:85` 写的「explicit 路由总数 60（基线 52 + PY-03 并行新增）」
**口径错误**。正确组成是：**52 条显式路由（API 50 + 页面 2）+ 8 条框架 GET/HEAD**
（`/openapi.json`、`/docs`、`/docs/oauth2-redirect`、`/redoc`，各 GET+HEAD）。
本批独立探针实测：`explicit_count=52`（API 50 + 页面 2）、`framework_method_pairs=8`；
**60 不能写成新增业务**。该错误不推翻最终 52 条对账成功——本批与冻结基线
`routes-baseline.json` 的 52 条（顺序+路径+handler）**逐条完全相同**。

### 7.2 旧附件覆盖与缺失（对应 SPEC-S05）

- `docs/reports/PY-08-2026-09-24/` 交付目录中 **`snapshot-c-head.json`、`snapshot-c-final.json`、
  `py08e-report.json` 三份附件缺失**。旧临时目录里存在同名文件的记录**不等于**它们已作为交付附件保留。
- 即使这些文件存在，其断言能力也不足：所谓「回退后真实 app 读取」实际是恢复 golden 文件后
  **直接 `read_json`**，没有启动旧版 app 读取；`state_matches_memory` 比较目标为 `null`。
- 本批**没有**补造这些文件名：新产出的 `commands/r08/expected-after-writes.json`、
  `a3-disk-freeze.json`、`a4-compare.result.json` 等**命名不同**，不冒充旧附件。

### 7.3 回退声明不足（对应 SPEC-S08）

`docs/reports/PY-05-2026-09-24/report.md:120` 的「把 `balance_server.py` 还原到 HEAD」方案会**同时丢失
PY-01—PY-04 的全部成果**，不能作为保留前置成果的阶段回退。本批的回退演练按「只撤回该批、
保留前置批次」执行：

- **R08 包**（`rollback/R08/`）：`backend/config.py` 1 条，恢复后逐条哈希核对
  `restore_mismatch=[]`、未撤回的 127 个 `.py` 与工作树一致 `untouched_mismatch=[]`，
  且用**批前 app** smoke（import 入口 + 读路由表）通过。
- R06/R07 的演练已在各自批次完成（R07 报告 §3.6）；R02—R05-cont 的包**存在且哈希可核**，
  但**未逐一演练**（R07 报告 §8.1 已如实登记）。
- **没有**把入口还原到旧 HEAD。

### 7.4 8003 绑定尝试（对应 SPEC-S07）

`docs/reports/PY-01-2026-09-24/report.md:26,155` 自述：一次 runpy 探针**意外走到真实 `uvicorn.run`**，
尝试绑定 8003；因该端口当时由用户既有主服务进程（PID 37364，启动时间 2026-09-20）持有而**立即绑定失败退出**，
未影响该进程；其后探针改为不执行 `__main__` 分支。
**记录不证明**真实外网请求成功或主服务受到影响；本审查也未检查该真实进程。
本批**全程未绑定 8003**：所有 HTTP 走进程内 ASGITransport，`python balance_server.py` 的
`uvicorn.run(app, host='127.0.0.1', port=8003)` 分支在测试里用**拦截 runner** 验证，未真正监听。

### 7.5 意外 `.env`（对应 SPEC-S07）

`docs/reports/PY-07-2026-09-24/report.md:148` 自述：`py07_entry_paths.py` 第一次运行时父进程
**在设置虚构认证之前** import 了 `balance_server`，触发 PY-00 已记录的隔离漏洞分支——
`load_credentials()` 生成随机密码并**追加写入仓库根 `.env`**；发现后立即 `rm -f .env`
并确认文件不存在（被 `.gitignore` 忽略，`git status` 从未显示）。
**记录不证明**既有真实 `.env` 被覆盖。本批工作树根**不存在** `.env` 与任何业务 JSON
（`ls *.json .env` 为空）；运行器副本明确排除 `.env`（`build_source_copy.py` 的
`EXCLUDED_FILE_GLOBS`，manifest `excluded_count=1` 仅 `.git`）。

### 7.6 守卫缺口与本批发现的空白缺陷

**守卫缺口（历史）**：

1. PY-00 最终补证的路径谓词**恒为空**——枚举先排除根外文件，再按「是否根内」推导类别，
   最后检查 `not inside and kind == 'data'`，该条件不可能成立，故 `outside=[]` 不构成证据（SPEC-S04）。
   本批用 `path_inventory.py` 的**预声明类别表**替代（R01 报告 §6），未知持有者判 fail。
2. PY-08 的 ownership 探针在真实 TestClient lifespan 前**没有内置网络守卫或上游替身**，
   日志有启动补快照；缺外部 runner 守卫日志时不能宣称全程离线（SPEC-S07）。
   本批所有产品导入/探针**都走 R01 运行器**（守卫早于导入安装，日志有 install/finish）。
3. PY-03/PY-05 的取消用例只设 `running=False`（软停止）或 `asyncio.sleep(0)`，
   不能证明真正 `task.cancel()`（SPEC-S03）。本批 C02 用真实 `task.cancel()`，
   C06/C07 用 `threading.Event` 屏障。
4. 原审查指出的 fast-cancel 旧日志差异（基线比最终版多一个 `select:review-original`）
   已被专项复核（四次均退出 1，基线同样收尾失败），**不能定性为新回归**，
   也不能改写成「两个版本事件完全一致」。

**本批发现的空白缺陷（已修）**：`backend/config.py` 文件末尾存在多余空行，
`git diff --check` 报 `backend/config.py:230: new blank line at EOF`（该文件是 PY-01 新增
`load_default_config()` 时写入的）。这是**本批复核发现的真实缺陷**，属 R08「精确修复」范围：
删除末尾空行（10717 → 10715 字节，sha256 `25f2f346…` → `6d2a77ab…`），**无行为变化**；
修复后 `git diff --check` 退出 0，产品/测试空白审计命中 0。回退包见 `rollback/R08/`。
**该缺陷此前各批未发现**：R02—R07 报告的 `git diff --check` 只在 R07 的表格里作为一行记录
（未贴输出），本批补齐了输出并发现它。

### 7.7 本批未修改的文件（哈希核对）

| 目录 | 候选版 vs 工作树 | 结论 |
| --- | --- | --- |
| `docs/reports/**` | 160 文件，**0 差异** | 历史阶段报告未改 |
| `docs/reviews/evidence/**` | 189 文件，**0 差异** | 归档审查证据未改 |
| `docs/reviews/deepseek-python-refactor-review.md` | 未出现在 `git status` 修改列表 | DeepSeek 原报告与 Claude 独立审计保留 |

---

## 8. 状态回写（A—F 全通过后执行）

按 §R08.3，只有 A—F 全部通过才统一更新当前状态。本轮六项全通过，因此更新了：

| 文档 | 更新内容 |
| --- | --- |
| `CONTEXT.md` | 第 1 节「Python 拆分重构…已于 2026-09-24 实施并通过验收」改为**按本轮复验结论**表述：PY-08 经 R08 重新裁定通过（引用本轮证据），并说明历史完成声明曾被独立审查否定、其勘误见 R08 报告；保留「Go 阶段尚未获授权」 |
| `docs/development-roadmap-go-sqlite.md` | 头部状态行、第 9.1 节里程碑表（M1/M6）、**9.1.1 节**整体改写：登记本轮验证命令与数字（660 passed / ruff 0 / node 8/8 / tsc 0 / build 0 / eslint 已知基线 / git diff --check 0）、指向 `docs/reviews/remediation/20260928/R08/report.md`、保留历史完成声明的勘误记录与遗留项 |
| `docs/adr/0006-python-refactor-before-go.md` | 「实现情况」行更新：Python 拆分的完成声明以 R08 复验为准；Go 前置满足但仍未获授权 |
| `REFACTOR_NOTES.md` | 2026-09-24 更新段的完成声明按 R08 结论订正，并保留勘误指针 |

**真实站点/代理/邮件投递/8003 服务/真实上游限流仍标未验证**（§9），**不为补验访问**。

---

## 9. 未验证边界（明确列出）

1. **真实上游站点**：所有上游调用都是替身；真实 New API / AgentRouter / AnyRouter 站点的
   鉴权、字段、限流阈值、错误形状未验证。
2. **真实代理 / mihomo 换出口**：控制器与出口探测全部为假替身；真实 mihomo 的
   `select_node` 行为、真实出口 IP 变化未验证。
3. **真实邮件投递**：SMTP 全部为替身；未向任何真实地址发送。
4. **真实 8003 服务**：`python balance_server.py` 的 `uvicorn.run` 路径**未真正监听**；
   两条入口路径（`__main__` 与 `uvicorn balance_server:app`）用拦截 runner 与
   `import_from_string` 验证装载同一组装。
5. **真实上游限流**：限流/熔断窗口的节奏由假时钟与替身响应驱动，真实 429 行为未验证。
6. **`tests/test_waf.py` 手工网络脚本未执行**（收集期出网，项目默认排除）。
7. **`rollback/R02`—`R05-cont` 的逐一回退演练未执行**（R07 已如实登记；本批只演练 R08 与 R07/R06 的既有结论）。
8. **前端 ESLint 的 2 error + 3 warning 未修**：按原规格登记为已知基线例外，属既有诊断。
9. **Windows CRLF**：`git diff --check` 的 4 条 `LF will be replaced by CRLF` 是 Git 的换行提示，
   不是空白错误；仓库既有状态。

---

## 10. 回退说明

| 包 | 位置 | 内容 | 演练 |
| --- | --- | --- | --- |
| **R08（本批）** | `rollback/R08/MANIFEST.json` + `files/backend__config.py` | 1 条：`backend/config.py` 批前实际内容（10717 B，`25f2f346…`）→ 批后 10715 B（`6d2a77ab…`） | **已演练**（`a6c-package`）：恢复 1 条、哈希 0 不符、未撤回 127 个 `.py` 0 不符、批前 app smoke ok |
| R07 | `rollback/R07/` | 1 条测试文件（R07 产品零改动） | 已演练（R07 报告 §3.6） |
| R06 | `rollback/R06/` | 20 条（5 条批前不存在 = 删除） | 已演练（R07 报告 §3.6） |
| R02—R05-cont | `rollback/R02`…`R05-cont` | 各自 `MANIFEST.json` + `files/`（批前实际内容 + 长度/SHA-256/批前 git 状态） | **未逐一演练**（只读引用） |

- **R08 新增（回退时删除）**：`docs/reviews/remediation/20260928/R08/` 下的报告文件
  （产品代码只有 `backend/config.py` 的空白修正，已在包内）。
- 回退产品源码**不需要**触碰真实数据：R08 未改任何 JSON 文件名/字段、未做数据迁移。
- 回退 fixed→baseline 时须按 R02.6 在**隔离副本**清空不兼容内部缓存；
  清缓存不等于旧代码已修好（§5.3 的 S01 复现）。

---

## 11. 交付物索引

| 交付物 | 位置 |
| --- | --- |
| 本轮总报告 + A—F 矩阵 | 本文件（`docs/reviews/remediation/20260928/R08/report.md`） |
| S01—S06 / SPEC-S03—S08 关闭映射 | 本文件 §12 |
| 测试迁移表 | 本文件 §6 |
| 所有权/资源表 | 本文件 §13 |
| 源码清单 | `C:/Users/ytz/.codex/remediation/20260928/source-fixed-r08-manifest.json`（602 条逐文件 SHA-256） |
| 命令索引 | 本文件 §3；原始输出 `commands/r08/`；守卫日志 `guard/r08-*.jsonl` |
| 回退说明 | 本文件 §10；包 `rollback/R08/` |
| 独立路由探针 | `commands/r08/_r08_routes_probe.py` + `data/r08-routes/out/routes.json` |
| 前端副本构建器 | `commands/r08/_r08_frontend_copy.py` |
| 空白审计器 | `commands/r08/_r08_whitespace_audit.py` + `commands/r08/whitespace-audit2.json` |
| ESLint 基线比较器 | `commands/r08/_r08_eslint_compare.py` + `commands/r08/eslint-compare.txt` |
| R07 六动作驱动（本批副本） | `commands/r08/r08_c_driver.sh` |

---

## 12. S01—S06 / SPEC-S03—S08 关闭映射

| 编号 | 审查结论 | 本轮关闭证据 | 状态 |
| --- | --- | --- | --- |
| **S01** [P1] 跨账号明文 key 泄漏 | 不通过 | R02 的 `CacheOwner` + v2 envelope + login_binding/session_epoch；本批 S01 复现探针：baseline `cross_identity_secret_leak=true`、fixed **`false`**；K01—K12（含 K02 删除/重排、K07 读盘、K08 重启不复活、K11 迟到 GET）29 条通过 | **已关闭** |
| **S02** [P1] 下层经入口反向调用 | 不通过 | R04-a 盘点 205 处 → R04-c/e/f 全部删除；本批 AST 独立扫描 `backend/**` owner 安装链命中 **0**；`test_R04_静态_*` + `test_R04_运行期_*`（子进程只导下层时入口不进 `sys.modules`、下层命名空间无 `is balance_server` 对象） | **已关闭** |
| **S03** [P1] 工厂 `data_dir`/任务表未控制生产路径 | 不通过 | R05 修复 4 个真实缺陷（lifespan 收束本轮表、空闲默认租约不阻塞回收、`wire_domain_services`、close 抛错不跳过 flush）；本批 S03 探针 **`isolation_ok: true`**（before `false`）；`test_remediation_app_isolation.py` 12 条 + `test_remediation_per_app_state.py` 10 条 | **已关闭** |
| **S04** [P2] `select_node` 把 `False` 当成功 | 新引入回归 | R03 改为显式布尔；`test_remediation_exit_contract.py` 15 条（全部 False 时 0 代理重试/0 探测/0 恢复/代数不变；事件序列与基线一致） | **已关闭** |
| **S05** [P2] 超时后关闭在途 Session | 证据不足、可能新增 | R06 修复（在途计数是唯一排空判据、超时绝不关 Session/池）；本批 S05 复验：`closed_while_running=[false]`、`skipped_reason='raw-in-flight'`、`restore_after_worker_end=true`。**新旧分类不改**（审查要求补 baseline 执行级对照才能改；本批提供的是旧证据 vs 修复后） | **缺陷已闭合；分类保留** |
| **S06** [P2] 入口仍持三套签到状态/监控运行态 | 架构边界未完成 | R04-e 状态迁服务实例；本批入口 `hasattr` 8 个业务状态名全为假、AST 模块级赋值为 0；`test_PY06_状态归属与依赖现读探针` 17 asserts | **已关闭** |
| **SPEC-S03** 取消/同步在途场景未由原测试证明 | 历史缺口 | R06 的 C01—C10（24 条）+ 本批取消探针（`usage_keys_after_cancel=['zcode_cancel_site:a1']`、`health_running=false`）+ S05 复验 | **已关闭** |
| **SPEC-S04** PY-00 补证假阴性 | 验证脚本不足 | R01 的 `path_inventory.py` 预声明类别表替代旧谓词；I01—I08 负例（含未登记持有者判 fail） | **已关闭** |
| **SPEC-S05** 回退/读盘声明超出断言能力 | 证据不足 | R07 真实 app 读回 + 完整逐字段差异 + 阶段包；本批在冻结副本上重跑 0 差异 + 9 负例全失败；三份缺失附件**仍记缺失**，不冒充 | **已关闭（附件缺失如实登记）** |
| **SPEC-S06** 已完成查询在整批取消后丢失 | 历史缺陷 | R06 单项成功点确认 + `commit_pending`；本批探针 `usage_keys_after_cancel` 非空、`health_running=false` | **已关闭** |
| **SPEC-S07** 执行安全声明须保留事故限定 | 交付过程记录 | 勘误 §7.4/§7.5/§7.6 逐条登记 8003 尝试、意外 `.env`、守卫缺口；本批全程未访问真实资源 | **已登记** |
| **SPEC-S08** 路由数字与阶段回退说明订正 | 交付文档 | 勘误 §7.1（52+8=60 组成）、§7.3（阶段回退不得还原 HEAD）；本批独立探针实测 52/8 | **已订正** |

**PY08-A—F 裁定：A 通过、B 通过、C 通过、D 通过、E 通过、F 通过 → PY-08 通过。**
按 §13 与计划 §R08.3 的最终门槛：**Python 前置满足**；
**这不自动授权 Go/SQLite 实施**（Go 阶段仍未获用户授权）。

---

## 13. 所有权与资源表（R08 收尾状态）

| 对象 | 创建/持有方 | 取用点 | 生命周期 | 状态 |
| --- | --- | --- | --- | --- |
| AppConfig / DataPaths | `backend.config`（值）；`AppDeps.data_dir` = 该 app 数据根 | `AppRuntime.data_dir` / `PathBinder` | 构造时冻结 | 完成（R05.2） |
| 业务文件路径（11 个） | `PathBinder.from_root`（显式 app，冻结）/ `from_providers`（默认入口，现读模块级名字） | `runtime.paths.<file>`、仓储/服务路径 provider | 随 runtime | 完成 |
| settings / accounts / sites 仓储 | `build_runtime` 按该 app 的 binder 构造 | 服务/入口显式调用 | 随 runtime | 完成（R04-b/e） |
| AuthState | `app.state.active_tokens`（入口 `active_tokens` 是同一 dict） | `backend/api/auth.py` 路由与中间件 | 随 app | 完成（PY-01/R04-f） |
| UsageService / HealthService | 显式 app：`build_runtime` 建；默认 app：模块默认实例 | `balance_server._usage_service()` / `_health_service()` | 随 app | 完成（R04-b + R05） |
| KeysService（列表/明文/会话/熔断/代次） | 显式 app：`build_runtime` 建；默认 app：`app.state.keys_service` | `balance_server._keys_service()` | 随 app | 完成（R04-b/d） |
| 三套签到状态 + 签到设置 | `CheckinService` 实例字段 | `checkin_domain.service_of()` | 随 app | 完成（R04-e，S06） |
| monitor 运行态 | `MonitorService.monitor_state`（纯内存，不落盘） | `monitor_domain.service_of()` | 随 app | 完成（R04-e） |
| 出口探测缓存 / 轮换独占锁 | `QueryService.waf_pass_cache` / `.balances_query_lock` | `query_domain.service_of()` | 随 app | 完成（R04-e） |
| 用量调度依赖集合 | `UsageScheduleService` | `usage_schedule.service_of()` | 随 app | 完成（R04-e） |
| **TaskRegistry** | 基座表：`AppDeps.tasks` 或工厂新建；**每轮 lifespan 新建一份** | `app.state.task_registry`、`runtime.tasks`、`_spawn` | 每轮独立，退出后复位回基座表 | 完成（R05.1/R05.3） |
| **ResourceLease** | 每轮 lifespan `lease.acquire(app_id, lifecycle_id)` | `runtime.lease`、`keys.lease`、`operations.lifecycle_id` | 每轮独立；退出 `release`，非最后租约不全局回收 | 完成（R04-c/R05/R06） |
| SharedUpstreamResources（池/Session） | 进程唯一持有方 `backend.infra.pool` / `http` | 经租约 `submit/run` 借用 | 最后租约且无在途才全局回收 | 完成（R04-c + R06 异常路径） |
| 静态资源根 / 代理诊断参数 | `AppDeps.static_sources` / `proxy_info_sources` → `app.state.*` | `balance_server._static_sources()` / `_proxy_info_sources()` | 随 app | 完成（R04-f） |
| 完成确认（completion ledger / ObservationCommitter） | `AppRuntime.observations` | 各域单项成功点 `committer.confirm` | 随 app；轮次前缀限定 | 完成（R06.1） |
| 超时收尾（CleanupCoordinator / RestorePlan / EgressGate） | `backend.infra.cleanup` 进程级惰性非 daemon 线程 | `runtime` 经 `cleanup.await_protected` / `lease.release` 移交 | Job 结束即退出；恢复记录保留到 `ensure_recovered` | 完成（R06.5） |

**关键不变式（本批复核后成立）**：
- 显式 app 的取用点解析到**它自己**的服务实例；默认入口 app 的 runtime 显式指向模块默认实例。
- 每轮 lifespan 的任务表与基座表分开；退出收束本轮、复位回基座表；基座表**永不**被关闭。
- 在途 raw Future 未真正结束前，不关 Session、不关池、不宣布已排空；恢复晚于 worker 结束。

---

## 14. 门槛自评

| 门槛（计划 §R08.1） | 结果 |
| --- | --- |
| A 路由/HTTP | ✅ 52 显式（50+2）/ 0 重复 / 与冻结基线逐条相同 / 8 框架单列 / 真实 HTTP 逐条分发 |
| B 所有权 | ✅ R04 矩阵 + 生产注入 + R05 隔离（`isolation_ok: true`）+ R06 资源责任；AST 独立扫描 0 命中 |
| C 数据/回退 | ✅ 本批冻结副本上真实 app 读回 0 差异 + 磁盘分开对账 + 9 负例全失败 + R08 包演练 |
| D 命令 | ✅ 后端 660/660/660、Ruff 0/0、Node 8/8、tsc 0、build 0、eslint 1（= 基线）、diff-check 0 |
| E 生命周期 | ✅ 真 startup/scheduler/cancel、部分成功、线程超时、磁盘读回；无 soft stop / 无 mock startup |
| F 变更/交付 | ✅ 6 条旧用例替换映射 + 回退包/演练 + 独立勘误 + 未验证边界；历史报告与证据 0 改动 |
| **最终门槛** | **无阻塞项未闭合、证据充分 → PY-08 通过；Python 前置满足，不自动授权 Go/SQLite** |
