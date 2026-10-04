# 执行编排（本轮 M0—M1 / PY-00—PY-08）

本文件是执行过程中的工作台记录，不替代阶段报告，也不是验收证据。
阶段报告在 `docs/reports/<阶段ID>-2026-09-24/report.md`；工作状态只回写路线图第 9 节。

## 授权范围

用户指定执行 M0—M1（PY-00 → PY-08），暂不做 M2 及以后。
禁止：Go、SQLite、Playwright、前端改版、占有 8003、重启主服务、读真实账号、
修改 Git 防事故配置、覆盖未提交文档/个人文件。

## 基线快照（PY-00 采集，工作树 29226ab 之上的未提交改动）

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q` | 0 | 336 passed（基线）→ 340（含 4 条新增隔离用例） |
| `uv run ruff check --no-fix backend/ balance_server.py` | 0 | All checks passed |
| `node --test tests/*.mjs` | 0 | 8/8 通过 |
| `pnpm --dir frontend build` | 0 | 构建成功（仅 chunk 大小提示） |
| `pnpm --dir frontend lint` | 1 | 2 error + 3 warning，全部为既有诊断，`frontend/` 本批未改 |
| `git diff --check` | 0 | 仅 CRLF 提示 |

静态起点：`balance_server.py` 4253 行；显式路由 52 条（API 50 + 页面 2）；
`backend/` 19 个 Python 文件 1526 行；无应用工厂；52 条路由全部注册在模块级 `app`。

## PY-00 关键发现

1. **隔离漏洞（已修，仅 fixture）**：`balance_server.py` 导入期调用
   `auth_service.load_credentials()`；未设 `AUTH_PASSWORD` 时会生成随机密码并**追加写入
   `PROJECT_ROOT/.env`**。pytest 收集阶段先 import 测试模块（进而 import 入口），此时 autouse
   fixture 尚未运行，于是在仓库根凭空造出真实 `.env`。`.env` 路径由 `PROJECT_ROOT` 推导，
   `NEWAPI_DATA_DIR` 覆盖不到，原有重定向无法拦截。
   修复：`tests/conftest.py` 导入期 `setdefault` 注入虚构认证 + 新增 autouse fixture 把
   `PROJECT_ROOT` 钉到 `tmp_path`。新增 `tests/test_py00_isolation.py` 4 条回归用例。
2. 该修复是**隔离 fixture 修复**，与代码迁移分开记录；未改动任何业务行为。
3. 路由对账：静态 52 = 实际注册 52，无重复、无遗漏、无多余、handler 无错配；
   框架路由 4 条（`/docs`、`/docs/oauth2-redirect`、`/openapi.json`、`/redoc`）单列。

## 已知风险（recon 产出，见 `docs/reports/recon-code-map.md`）

- **monkeypatch 兼容面很大**：60 个 `balance_server` 模块级属性被测试按名字 patch，
  另有 13 个 Path 常量由 conftest 按 `getattr` + `isinstance(Path)` 自动重定向。
  迁移后必须保留这些模块级名字（或同步改测试），否则隔离会静默失效。
- **反向依赖 7 处**：3 个 session getter lambda、`set_request_sender`、`set_status_cache`，
  以及 `waf_cache`、`_newapi_health` 两个对象别名。这些是 PY-03 的过渡依赖。
- **`_keys_list_cache` 有重绑定隐患**：`load_keys_list_cache()` 用 `global` 重新赋值，
  且发生在 `startup_event` 内；启动前捕获的引用会指向旧 dict。
- **PY-07 资源收尾不足**：`pool.shutdown_upstream_pool()` 与 `http.reset_session_pool()`
  在仓库内零调用点；`infra/http.py` 没有 close-all。
- **`_UPSTREAM_POOL` 是快照而非活代理**：`shutdown_upstream_pool` 置空后，入口变量变陈旧，
  这正是 PY07-D「可重新创建」的失败点。

## 阶段顺序与推进规则

PY-00 → PY-01 → PY-02 → PY-03 → PY-04/PY-05/PY-06 → PY-07 → PY-08。
前一门槛未通过不得宣称后阶段完成。每阶段交付报告后回写路线图单一状态。
结论用语：`通过` / `未通过` / `部分通过` / `未执行`。

## 当前状态（PY-08 交付后，2026-09-24）

| 阶段 | 结论 | 报告 |
| --- | --- | --- |
| PY-00 | 部分通过（PY00-A 缺口已由 PY-08 在最终修订上复验为通过） | `docs/reports/PY-00-2026-09-24/report.md` |
| PY-01 — PY-07 | 通过 | `docs/reports/PY-0{1..7}-2026-09-24/report.md` |
| PY-08 | **通过（A—F 全部通过，Go 前置门槛已满足）** | `docs/reports/PY-08-2026-09-24/report.md` |

PY-08 实测要点：522 passed、ruff clean（含 tests/）、node 8/8、前端构建通过、
ESLint 与 PY-00 基线逐条一致（2 error + 3 warning，无新增）；52 条路由与
**重构前 HEAD 的 63/63 响应逐字段一致**；18+4 组状态所有权同一性成立、下层反向引用 0；
同一虚构数据副本前后读取与回退演练通过（HEAD 与最终修订写出的数据文件完全一致）；
完整生命周期两圈 + 并发成功保留 + 独立进程磁盘读回通过。
PY-08 唯一代码改动：清理 3 个测试文件的 5 处未使用导入/空行（`ruff --select F401,I001`）。

台账：M0—M1（PY-00—PY-08）已交付完毕，**未开始 M2/Go/SQLite/Playwright**；
是否开始下一阶段由用户授权决定，路线图状态由编排方回写（建议条目见 PY-08 报告末尾）。

## 编排方回写（2026-09-24，文档层）

PY-08 通过后由编排方统一回写文档，未改任何产品代码：

- `docs/development-roadmap-go-sqlite.md`（单一状态入口）：
  - 文件头状态改为「PY-00—PY-08 已实施并通过验收」，执行边界区分「PY 已授权」与「M2 及以后仍只讨论」。
  - 第 2 节由「入口仍有 4253 行」改为历史记录，写明当前 1852 行与状态去向。
  - 第 9.1.1 节由「待实施」改为逐阶段结论表（含报告链接），并登记四条遗留项：
    PY-00 部分通过的成因与补齐方式、明文缓存键历史不足、`/api/waf/warmup` 归属口径、
    `mode` 保留上轮值、真实联网未验证。
  - M 级表、ARCH/MIG、Playwright、9.3 界面组、9.4 的「前置 PY-08」表述改为
    「前置已满足，但未获授权开工」。
- `CONTEXT.md`：现状描述改为后端已收敛到 `backend/`、入口为薄组合层；第 5 节事实来源表指向
  `backend/services/keys.py`、`backend/repositories/ref.py`、`backend/checkin.py`、`backend/app.py`、
  `backend/upstream.py` 等新归属，前端条目保留。
- `README.md`、`REFACTOR_NOTES.md`：仅更正「入口仍承载多数路由」一类过时的现状句，
  历史实施记录原文保留。

回写后复跑验证：pytest 522 passed（退出码 0）、ruff clean（0）、node 8/8（0）、
`git diff --check` 0、仓库根无 `.env`。

**未提交**：本批全部改动仍在工作树中，未 commit、未 push、未合并主线。
