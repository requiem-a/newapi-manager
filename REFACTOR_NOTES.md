# 后端重构实施记录

分支：`codex/backend-refactor`（工作树 `../newapi-checkin-anx-refactor`），基于 `codex/backend-refactor-plan` 的 `2e33011`。
本文记录**已实施并验证**的部分，以及与 `backend-refactor-plan.md` 不一致的地方——方案写作期间有其它改动进入工作区，部分描述已过时，以代码为准。

## 2026-09-20：合并前复核（完成）

复核后补齐共享上游线程池、实际后台入口的退出纳管、网络守卫异常传播，以及站点签到取消后的状态收尾。新增 7 个失败后修复的回归场景，最终后端 **336 passed**；前端 8 个 Node 脚本、类型检查、构建和 Python Ruff 通过。前端与原 main 相同，52 条 API 路由集合相同；全量 ESLint 仍有原 main 的既存诊断。

离线对比（100 账号、89 天历史、模拟请求 20ms，5 轮中位数）：签到同步从 5.13 秒到 0.49 秒，用量写盘从 100 次到 1 次；普通余额查询 0.32 秒与 0.34 秒，没有显示提速。连接复用和 32 线程池是原 main 已有能力。详细方法、修复和限制见 `docs/refactor-integration-review-2026-09-20.md`，不可将局部记账提速解释为真实网络的整体加速。

## 2026-09-19：main 修复整合（完成）

`main@b39d913`（账号分类/Cookie 认证/禁用对象/健康记录、浏览器签到确认、密钥侧栏、审计修复）已合并进本分支并以语义方式迁入模块结构（merge commit `25cf4c7`，方案见 `docs/refactor-main-integration-plan.md`）：

- 双认证模型（`auth: token|cookie`、`identity`、`disabled`）与三个新请求模型定义在 `backend/models/`，入口只导入暴露。
- Token/Cookie 认证头分流、查询错误 `reason` 分类、带一次性 Turnstile token 的签到，实现在 `backend/providers/newapi.py`。
- **健康持久化在本轮整合进来了**：`backend/services/health.py` 承接 `load/save/record_site_health` 与唯一缓存，数据文件 `NEWAPI_HEALTH_FILE`（随 `NEWAPI_DATA_DIR` 覆盖）。下文「与方案不一致之处」里关于健康的描述就此作废——那是 main 引入健康落盘**之前**的现状。
- 测试隔离升级：`test_waf.py` 从默认收集排除（它在模块底部直接 `asyncio.run`，收集即出网）；网络守卫补拦模块级 `curl_cffi.requests.request`；`_DATA_FILE_NAMES` 覆盖入口实际使用的单数 `AGENTROUTER_SESSION_FILE` 与健康文件。
- 新增 T02–T09、T14 覆盖：凭据不混发、reason 分类、一次性 token 不重放、manual 状态恢复、健康共享缓存与清缓存读回、三个新路由（`GET /api/sites/health`、`POST .../checkin/confirm`、`POST .../checkin/cookie`）的 HTTP 契约、路由无重复对账（与 main 的 52 条 `(method, path)` 集合一致）。
- 两项既存正确性缺陷以独立提交修复（均先写失败用例）：
  - `b6e8eeb`：用量裁剪真正删除 90 天之外的旧日期（原 `_cache.update(_trim(...))` 只覆盖不删除）。
  - `23608ec`：记账调用链补齐最终提交点（sync/余额批次/fast 轮换/慢速检查点/异常取消收尾/退出 flush），以「模拟重启」读盘验收。

## 实施结果

| 指标 | 重构前 | 现在 |
| --- | --- | --- |
| `balance_server.py` | 4530 行 | 约 4100 行（含 main 新流程） |
| `backend/` 新模块 | — | 1500+ 行 / 10 个模块 |
| 测试数 | 148 | 336（全绿，不含手动 WAF 脚本） |
| 真实出网/写真实数据 | 存在（见下） | 已阻断 |
| 100 账号记账落盘次数 | 100 次 | 1 次 |

## 各阶段完成情况

### 阶段 1：固定基线（完成）

**发现的真问题**：原 148 项「离线单测」并不离线。断言只在最后一步发生，上游请求其实已经发出去了——`curl_cffi` 的 Session 走自由函数路径，测试 monkeypatch 的假 session 只覆盖部分调用点。补齐 `tests/conftest.py` 后，104 项测试立刻暴露出真实网络访问。

隔离守卫的三处关键设计（都有自测覆盖）：
- **回环必须真正放行**。Windows 上 asyncio 的 ProactorEventLoop 用 `socket.socketpair()` 建 self-pipe，其回退实现会真连回环地址。只检查不转发会让每个 `asyncio.run()` 永久挂死，且**没有任何报错**——排查耗时最久的就是这一条。
- **守卫异常继承 `BaseException`**。被测代码里大量 `except Exception` 会把普通异常吞掉重试，漏网请求会变成慢循环而不是清晰失败。
- **curl_cffi 拦截用 `*a/**kw`**。`request(method, url)` 与 `get(url)` 位置参数个数不同，写死签名会让 get/post 直接 TypeError，掩盖真正原因。

### 阶段 2：配置、路径、模型、存储（完成）

- `backend/config.py`：根目录由本文件位置推导。数据目录可用 `NEWAPI_DATA_DIR` 覆盖，**默认仍是项目根**——搬文件或换工作目录都不改变数据位置，这是升级不丢数据的前提。
- `backend/models/`：字段名、默认值、校验逐条保留（`tier` 只允许 public/paid、`quota_per_unit=500000` 等）。
- `backend/storage/`：原子写与模型列表读；站点文件路径集中解析，不再有 `Path(__file__)` 数据路径（有源码级用例锁定）。

### 阶段 3：HTTP、代理、三类 provider（完成）

`backend/infra/http.py` 持有 Session 池与出口代数，`backend/infra/pool.py` 持有上游线程池，三个 provider 各自独立。

搬迁中修掉三处**共享状态分裂**问题——这类 bug 不报错，只让功能静默失效：
1. Session 获取：provider 直接调 infra 会绕过测试 monkeypatch 的替换点 → 改为注入式钩子。
2. `waf_cache`：两边各持一份 dict，挑战页解出的新 cookie 写不进调用方看的缓存 → 共用同一对象。
3. Turnstile 探测缓存：同上，导致调用方写入的 `enabled=False` 在 provider 侧读不到，签到会误判。

### 阶段 4：用量记账与签到状态（完成）

**修掉实测的写放大**：`record_account_usage` 原本每记一个账号就重写整个 90 天文件。改为内存合并 + 批次结束 flush，实测 100 账号落盘 100 次 → 1 次，条目与 `used0` 基线完全一致。

刻意守住的语义（均有用例）：
- `used0` 在记账当刻确定，合并只推迟持久化、不推迟基线确定——否则今日用量永远算成 0。
- key 必须带站点前缀（实测 15 个跨站同名账号，裸名字会互相覆盖）。
- 读文件失败先留档再从空开始，绝不拿空 dict 继续跑（会让下次保存抹掉 90 天历史）。
- 签到状态恢复必须复位 `running`/`current`/`next_at`，否则前端永远显示「签到中」。

### 阶段 5：HTTP 契约基线与鉴权路由（部分完成）

- 补齐 15 项 HTTP 契约用例，锁定 URL、状态码、JSON 形状与鉴权行为。**这是后续拆路由的安全网。**
- 抽出 `backend/services/auth.py` 与 `backend/api/auth.py` 作为按域拆分的样板。

## 与方案不一致之处（重要）

**（2026-09-19 更新：本节关于健康的描述已过时。）** 方案阶段 6 提到「`record_site_health` 每账号重建结果列表并写整个文件」，但在 main 引入健康落盘**之前**，现行代码中健康态完全在前端推导，后端没有任何对应字段、不落盘。main 的健康落盘已在 2026-09-19 整合进 `backend/services/health.py`；其「每批约写 N+2 次健康文件、反复构造结果列表」的写放大按整合方案保留为 main 的可观察行为，列为后续优化对象（不要把用量批量写一次的指标误套到健康记录）。同理，方案 §7 提到的 `startAnyrouterCheckin()` 无请求体调用 `/api/checkin` 的问题，在现行前端已不存在（改调 `/api/anyrouter/renew`）。

## 剩余工作

1. **阶段 5 余下**：把 50+ 个路由按 auth/accounts/sites/checkin/keys/usage/monitor/system/frontend 分组搬到 `backend/api/`，引入 `create_app` 与依赖注入，`balance_server.py` 收敛为薄兼容入口。分组与路由清单已就绪，HTTP 契约用例可保证不破契约。
2. **阶段 6**：在途请求合并（同站重复查询、Turnstile 缓存刷新、session 冷启动）；健康记录的写放大优化（每账号增量整文件写 → 按批次合并，保持进度可读）。
3. **阶段 7**：快照跨 provider/站点并行、`site_checkin_sync` 中独立 GET 并行。
4. **阶段 8**：离线性能基准（方案 §6 的数值目标均未实测）；同步 `docs/` 里已过时的 API 契约说明。

## 验证方式

```bash
cd ../newapi-checkin-anx-refactor
.venv/Scripts/python.exe -m pytest tests/ -q        # 336 passed（test_waf.py 为手动脚本，默认收集已排除）
.venv/Scripts/python.exe -m ruff check backend/ balance_server.py
node --test tests/*.mjs                             # 8 个前端 Node 回归
pnpm --dir frontend build                           # tsc + vite
```

回退以阶段提交为单位，每个提交独立可回滚。第一轮未做任何数据格式搬迁，旧 JSON 原地可读。
