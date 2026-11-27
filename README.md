# API Manager

在一个 Web 界面中管理多个 [New API](https://github.com/QuantumNous/new-api) 和 [Sub2API](https://github.com/Wei-Shaw/sub2api) 站点：查询余额、按站点签到、查看用量、管理调用密钥与模型/分组价格，并区分公益站与付费站。

原名 New API Manager，2026-11-08 更名为 **API Manager**。仓库地址与本地运行标识继续沿用，现有数据和配置可直接使用。

## 当前本机部署

当前由 Go Docker 容器提供服务，访问 [站点中心](http://127.0.0.1:8003/sites)。[Go 运行说明](go-backend/README.md)与[部署报告](docs/reviews/site-center/20261108-deployment/report.md)记录配置和运维方法。下面的 Python 运行说明保留用于历史版本回退，当前功能以 [CONTEXT.md](CONTEXT.md) 为准。

本项目基于 [AnxForever/newapi-checkin](https://github.com/AnxForever/newapi-checkin) 继续开发，现独立维护于 [requiem-a/newapi-manager](https://github.com/requiem-a/newapi-manager)。当前 `main` 已包含 React 前端和模块化后端，保留原项目提交历史与 MIT 许可证。

开发与协作先读 [领域上下文与统一术语](CONTEXT.md) 和 [架构决策记录](docs/adr/README.md)。管理访问令牌（PAT）用于管理上游账号，调用密钥（sk-key）用于调用模型；两者的来源、用途与现有字段映射见术语表。

[功能](#功能) · [快速开始](#快速开始) · [配置](#配置) · [本地数据与升级](#本地数据与升级) · [项目结构](#项目结构) · [开发与验证](#开发与验证) · [常见问题](#常见问题)

## 功能

- **账号管理**：支持 New API、Sub2API、AgentRouter 和 Handle 旧账号，使用对应的 PAT、Cookie、上游会话或账密认证；可视化编辑、JSON 导入导出和去重。
- **余额与健康**：并发查询额度及已用量，记录最近检查时间和结果；站点或账号可禁用，禁用对象跳过查询、签到和用量统计。
- **签到中心**：今日概览、站点列表、待处理筛选和搜索；账号详情、日志与自动签到设置按需展开，支持批量处理待签账号、浏览器验证与状态核对。
- **用量记录**：每日零点快照及签到后的余额记账，保留最近 90 天；批量合并写盘，保留当天首次观测的用量基线。
- **公益 / 付费分区**：总览分别展示余额、历史曲线，密钥页可按分区筛选。
- **调用密钥管理**：列出、新建、删除上游 sk-key，刷新缓存，批量复制可获取的完整密钥；脱敏或读取失败时显示提示。
- **模型与分组价格**：读取站点公开或所选账号可见报价，展示模型基础价、分组倍率、分组价及计价单位。
- **监控告警**：按配置间隔查询余额，低于阈值时发送 SMTP 邮件。
- **Web UI**：React 页面导航、深浅色主题、移动端布局；站点配置可在界面中维护。

### 支持的账号类型

| 类型 | 认证方式 | 说明 |
| --- | --- | --- |
| 通用 New API 站点 | 管理访问令牌（PAT）+ 用户 ID，或 Cookie + API 用户 ID | 接口兼容的站点可通过域名接入，并配置请求路径、额度单位和代理开关 |
| Sub2API 站点 | 上游登录会话 JWT + 用户 ID，或邮箱 + 密码 | 余额、用量和密钥使用 Sub2API 管理接口；签到可逐站配置原站页面与人工确认 |
| AgentRouter | 用户名 + 密码 | 使用专用适配；登录即签到，余额另从用户接口读取 |
| Handle 旧账号 / AnyRouter | 管理访问令牌（PAT）或 Session Cookie | 保留原有账号文件与专用接口；签到能力由账号类型和上游站点决定 |

开启 Turnstile 的站点需要用户完成浏览器验证。脚本回退仅支持站点 Token 账号；Cookie 账号可使用内嵌验证，或在站点手动签到后同步状态。不同站点的版本、网络和访问策略可能影响可用功能。

## 技术栈

- 当前后端：Go 1.24+；Python/FastAPI 版本保留为历史回退源码。
- 前端：React 19、TypeScript、Vite 8、Tailwind CSS 4、TanStack Query、Radix UI。
- 存储：本地 JSON 文件与进程内缓存，无需数据库。
- 依赖与测试：uv、pnpm、pytest、Node.js 内置测试运行器、Ruff、ESLint。

## 快速开始

准备 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/)、Node.js 22.22.3+ 或 24 LTS，以及 pnpm 11.x。前端声明的包管理器版本为 `pnpm@11.5.2`。

### 1. 获取代码并安装依赖

```bash
git clone https://github.com/requiem-a/newapi-manager.git
cd newapi-manager
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
```

### 2. 配置并构建前端

首次使用时，将 `.env.example` 复制为 `.env`，按需设置登录密码和代理。已有 `.env` 时保留原文件。

```bash
# Linux / macOS
cp .env.example .env
```

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
pnpm --dir frontend build
```

构建产物位于 `frontend/dist/`，由 FastAPI 一起提供，无需另起前端服务器。未构建时会回退到 `templates/index.html` 的旧界面；使用当前完整界面需要完成构建。

### 3. 启动

```bash
uv run --env-file .env python balance_server.py
```

打开 [http://127.0.0.1:8003](http://127.0.0.1:8003)。默认用户名为 `admin`；未设置 `AUTH_PASSWORD` 时，首次启动会生成随机密码并写入项目根目录的 `.env`，从文件中查看后登录。

也可以指定端口启动：

```bash
uv run --env-file .env uvicorn balance_server:app --host 127.0.0.1 --port 8003 --workers 1
```

保持单进程运行：当前调度器、缓存和 JSON 写入由一个进程管理，不支持多个实例同时使用同一数据目录。自动任务随后端运行，启动时可能补建当日快照和补签；在「设置」中调整自动签到开关。

## 配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTH_USERNAME` | `admin` | Web UI 登录用户名 |
| `AUTH_PASSWORD` | 自动生成 | 未设置时生成并写回项目根目录 `.env` |
| `NEWAPI_DATA_DIR` | 项目根目录 | 运行时 JSON 数据目录；相对路径以项目根目录解析，使用前先创建目录 |
| `HTTPS_PROXY` / `HTTP_PROXY` | `http://127.0.0.1:7890` | 常规上游请求的代理地址，`HTTPS_PROXY` 优先 |
| `MIHOMO_GROUP` | 空 | Mihomo 代理分组名；留空不启用出口轮换 |
| `MIHOMO_CONFIG` | `~/mihomo/config.yaml` | Mihomo 配置文件，用于读取控制端地址与 secret |
| `VITE_DEV_API_TARGET` | `http://127.0.0.1:8003` | Vite 开发服务器的后端目标，启动前在终端设置 |

推荐使用上面的 `uv run --env-file .env ...`：它在 Python 导入前加载配置，确保代理和数据目录设置生效。直接运行入口时也会读取 `.env`，但部分配置已在模块导入时确定；这些值应提前放入进程环境。已有进程环境变量优先。

通用站点可在界面中按站点选择直连或代理。AgentRouter 专用请求及出口轮换请求当前使用固定的本地代理 `http://127.0.0.1:7890`。修改 `.env` 后需重启服务；`NEWAPI_DATA_DIR` 不改变 `.env` 和前端资源的位置。

## 本地数据与升级

以下文件默认位于项目根目录，已通过 `.gitignore` 排除：

| 文件 | 内容 |
| --- | --- |
| `new_accounts_config.json` | 旧 Token 账号 |
| `saved_config.json` | 旧 Cookie 账号、邮箱与监控配置 |
| `agentrouter_accounts.json` | AgentRouter 账密账号 |
| `<站点>_accounts.json` | 各通用站点的 Token / Cookie 账号 |
| `agentrouter_sessions.json` | AgentRouter 登录会话缓存 |
| `newapi_sites.json` | 站点注册表、公益 / 付费分区和禁用配置 |
| `newapi_health.json` | 最近查询的健康事实与进度 |
| `daily_usage.json` | 最近 90 天用量记录 |
| `keys_cache.json` | 密钥列表缓存 |
| `checkin_settings.json` | 自动签到设置 |
| `checkin_state.json` / `*_checkin_state.json` | 各类账号的签到状态 |

升级前备份数据目录与 `.env`，停止旧进程，再更新代码、依赖和前端产物：

```bash
git pull --ff-only
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run --env-file .env python balance_server.py
```

模块拆分保留旧数据文件位置和站点自定义文件名，无需批量迁移数据。不要用另一份工作目录的数据覆盖正在使用的账号和历史；如果设置了 `NEWAPI_DATA_DIR`，备份与恢复应以该目录为准。

## 项目结构

```text
balance_server.py         # 应用入口、路由和仍待迁出的业务编排
backend/
  config.py              # 数据路径、站点默认值与并发配置
  models/                # 账号、站点和请求模型
  providers/             # AnyRouter、AgentRouter、通用 New API 上游适配
  services/              # 鉴权、签到状态、健康记录、用量记账
  infra/                 # HTTP Session 与共享上游线程池
  storage/               # JSON 原子写入及路径解析
  api/                   # 后续路由拆分的样板
frontend/src/            # React 页面、共享组件与 API 调用
templates/index.html     # 旧前端回退
tests/                   # 后端回归与前端 Node 测试
docs/                    # 契约、重构记录及离线性能对比
```

后端业务与路由已收敛到 `backend/` 各模块（应用工厂、仓储、适配器、服务、编排），`balance_server.py` 是薄组合入口，只保留组装、状态对象与兼容转发名；对外 HTTP 路径、JSON 契约与数据文件保持兼容。用量服务集中维护缓存和批量落盘，provider 共用一个上游线程池；逐阶段结论见 [路线图第 9.1.1 节](docs/development-roadmap-go-sqlite.md)，实施过程见 [重构记录](REFACTOR_NOTES.md)。

## 开发与验证

开发时分别启动后端和 Vite：

```bash
# 终端 1
uv run --env-file .env python balance_server.py

# 终端 2
pnpm --dir frontend dev
```

访问 [http://localhost:5173](http://localhost:5173)，开发服务器将 `/api` 代理到后端。调试备用后端时，先在该终端设置 `VITE_DEV_API_TARGET`。

在独立开发副本中运行测试，避免应用导入时读取正在使用的 `.env`。可预先设置测试用的 `AUTH_USERNAME` / `AUTH_PASSWORD`，避免首次导入生成登录密码。

```bash
uv run python -X utf8 -m pytest tests/ -q
uv run ruff check --no-fix backend/ balance_server.py
node --test tests/*.mjs
pnpm --dir frontend build
pnpm --dir frontend lint
```

默认后端测试使用临时数据目录及上游替身，网络守卫拦截真实请求。`tests/test_waf.py` 是会访问真实站点的手动脚本，已从默认 pytest 收集排除。

2026-09-20 复核：336 项后端测试、8 个前端 Node 脚本、Python Ruff、类型检查及构建通过。全量 ESLint 尚有 2 个既存错误和 3 个警告，详见 [复核报告](docs/refactor-integration-review-2026-09-20.md)。

### 性能变化

用量批量记账减少了重复写盘。离线对比使用 100 个账号、89 天历史、每次模拟上游请求等待 20ms，取 5 轮中位数：

| 场景 | 原单文件版本 | 当前模块化版本 |
| --- | ---: | ---: |
| 签到状态同步及余额记账 | 5.13 秒 | 0.49 秒 |
| 上述场景的用量文件写入 | 100 次 | 1 次 |
| 普通余额查询 | 0.32 秒 | 0.34 秒 |

改善主要来自批量记账，普通余额查询未显示提速；真实效果取决于账号规模、历史文件大小和上游网络。连接复用与 32 线程池在旧版本已存在。实验方法、原始结果和复现脚本见 [性能报告](docs/refactor-integration-review-2026-09-20.md#性能实测)。

## 常见问题

| 现象 | 检查方式 |
| --- | --- |
| 页面仍是旧界面，或提示资源缺失 | 执行 `pnpm --dir frontend build`，确认 `frontend/dist/index.html` 存在 |
| 更新代码后行为未变化 | 重启后端；前端有改动时重新构建并刷新页面 |
| 提示无法连接 `127.0.0.1:7890` | 检查本地代理及站点代理开关；在「设置」查看代理诊断 |
| 401 / 403 或账号被拒绝 | 检查认证方式、Token/Cookie 和用户 ID；核对站点访问策略 |
| 提示需要浏览器验证 | 在签到页完成 Turnstile 或到站点手动签到，然后同步状态 |
| 更换数据目录后账号为空 | 检查 `NEWAPI_DATA_DIR` 是否指向已有数据目录，以及是否在启动前生效 |

## 文档与来源

- [领域上下文与统一术语](CONTEXT.md)
- [架构决策记录](docs/adr/README.md)
- [开发执行方案：Python 拆分优先](docs/development-plan.md)
- [DeepSeek 交接与阶段验收](docs/deepseek-handoff.md)
- [路线图与统一工作状态](docs/development-roadmap-go-sqlite.md)
- [后端重构记录](REFACTOR_NOTES.md)
- [整合复核与性能对比](docs/refactor-integration-review-2026-09-20.md)
- [前端功能契约](docs/frontend-contract.md)（包含历史记录，现行行为以代码和测试为准）
- [上游 New API 接口参考](docs/API_REFERENCE.md)（描述上游站点接口，不是本管理器的完整 API 文档）
- 原项目：[AnxForever/newapi-checkin](https://github.com/AnxForever/newapi-checkin)
- 上游站点系统：[QuantumNous/new-api](https://github.com/QuantumNous/new-api)

## License

[MIT](LICENSE)。保留原项目版权与许可证声明。
