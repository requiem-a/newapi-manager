# API Manager

个人自托管的多站点管理面板：管理 New API、Sub2API 等站点的账号、余额、签到、调用密钥、用量和模型报价。支持 All API Hub 备份导入、Sub2API 会话续期与浏览器辅助登录。

后端使用 Go，前端使用 React，数据保存在本地 JSON 文件。浏览器和图形码 OCR 分别运行在独立容器中。可从签到页打开原站桌面并手动签到，也可定时跟踪站点报价。

## 国内服务器部署

### 1. 准备镜像

在已有代码的机器上安装 Go 1.24+、Node.js 24+、pnpm 11、PowerShell 7 和 Docker。先构建，再把镜像送到服务器；服务器运行时只需要 Docker Compose。

在仓库根目录执行：

```powershell
pnpm --dir frontend install --frozen-lockfile
./scripts/build-container.ps1 -ServerImages -ImageTag api-manager:server -PreviousContainer ''
docker save -o api-manager-server.tar api-manager:server api-manager-browser:local api-manager-ocr:local
```

默认构建 `linux/amd64`，ARM 服务器加 `-Architecture arm64`。基础镜像和依赖下载需要网络；国内构建机可为 Docker 配置可用的镜像源或代理。

将 `api-manager-server.tar`、`compose.yaml`、`compose.server.yaml` 和 `.env.example` 复制到服务器同一目录。服务器执行：

```sh
docker load -i api-manager-server.tar
sudo install -d -o 10001 -g 10001 /opt/api-manager/data
cp .env.example .env
chmod 600 .env
```

已有账号数据时，先停止旧实例，把原数据目录备份后用于 `NEWAPI_HOST_DATA_DIR`，并保证 UID 10001 可读写。不要用空目录替换已有数据。

### 2. 填写配置

编辑 `.env`：

| 配置 | 填什么 |
| --- | --- |
| `AUTH_USERNAME` / `AUTH_PASSWORD` | 面板用户名和自己的密码；密码必填 |
| `NEWAPI_HOST_DATA_DIR` | 服务器数据目录绝对路径，默认示例为 `/opt/api-manager/data` |
| `BROWSER_WORKER_TOKEN` | 独立随机字符串，至少 32 个字符 |
| `CAPTCHA_OCR_TOKEN` | 另一份独立随机字符串，至少 24 个字符 |
| `BROWSER_VNC_PASSWORD` | 网页桌面密码，8 位字母或数字 |
| `NEWAPI_BROWSER_DESKTOP_URL` | 可选，面板打开的网页桌面地址，默认指向本机转发端口的 `/vnc.html` |
| `NEWAPI_UPSTREAM_PROXY` | 可选，容器能连接的代理地址，如 `http://192.168.1.10:7890` |
| `MIHOMO_CONTROLLER` / `MIHOMO_GROUP` / `MIHOMO_SECRET` | 可选，Mihomo 控制器地址、分组和密钥 |
| `NEWAPI_AUTOMATIC` | 默认 `false`。设为 `true` 后运行已配置的自动签到、用量、价格巡检和低余额任务 |
| `CHECKIN_ALERT_*` | 升级时沿用旧签到 SMTP 环境变量。新部署直接在面板设置通知 |

可用 `openssl rand -hex 32` 分别生成两份服务密钥，用 `openssl rand -hex 4` 生成桌面密码。不要保留示例密码。

Compose 会把 `NEWAPI_UPSTREAM_PROXY` 同时传给主服务的 `HTTP_PROXY` / `HTTPS_PROXY` 和浏览器服务。站点开启“使用代理”后才走代理。容器里的 `127.0.0.1` 指容器自己；宿主代理应监听容器可访问的地址。Docker Desktop 可用 `host.docker.internal`，Linux 服务器应填可达的宿主或内网地址。

### 3. 一条命令启动三容器

```sh
docker compose --env-file .env -f compose.yaml -f compose.server.yaml up -d --no-build --wait
```

- `manager` 提供面板，默认绑定服务器 `127.0.0.1:8003`。
- `browser` 提供远程 Chromium 桌面，默认绑定服务器 `127.0.0.1:6080`。
- `captcha-ocr` 只在容器网络内提供图片识别。两个边车都不挂载账号数据。

从自己的电脑建立 SSH 隧道：

```sh
ssh -N -L 8003:127.0.0.1:8003 -L 6080:127.0.0.1:6080 user@server
```

打开管理面板后，可从认证弹窗发起 Sub2API 浏览器登录。内嵌签到验证打不开时，从签到页启动远程浏览器，在原站完成签到后回面板点「同步状态」。[管理面板](http://127.0.0.1:8003) · [浏览器桌面](http://127.0.0.1:6080/vnc.html)

查看状态或日志：

```sh
docker compose --env-file .env -f compose.yaml -f compose.server.yaml ps
docker compose --env-file .env -f compose.yaml -f compose.server.yaml logs --tail 100 manager browser captcha-ocr
```

只运行主服务时可使用 `docker compose --env-file .env -f compose.yaml up -d --no-build`。此方式不提供容器内浏览器和 OCR。

### 4. 开启定时签到

打开 `NEWAPI_AUTOMATIC` 和站点自己的自动签到开关。网页按钮方式使用 New API 的 Cookie 账号，需要填写同源的签到页面和按钮文字，也可填 `css:#daily-checkin`。

普通失败会在 1、3、5 分钟后重试。三次重试后仍失败的账号会汇总发出通知。遇到人机验证或提交结果不明时，在签到页选择验证或远程桌面处理。

### 5. 设置通知和价格巡检

打开「设置」配置 SMTP、OneBot 或 Webhook，保存后点「发送测试消息」。OneBot 地址填机器人 HTTP 服务，例如 `http://onebot:3000`。Qmsg、企业微信和飞书填各自机器人给出的 Webhook 网址。部署在容器中时，地址要能从主服务容器访问。

打开「价格监控」，为要跟踪的站点打开开关。点「立即巡检」可马上保存报价，定时巡检默认每 6 小时跑一次。可按模型名关键词收推送，网页仍会显示全部变动。模型连续两次定时巡检没查到才推送下架。

## 本地开发

从仓库根目录安装前端依赖：

```powershell
pnpm --dir frontend install --frozen-lockfile
```

终端一启动 Go：

```powershell
$env:AUTH_USERNAME = 'admin'
$env:AUTH_PASSWORD = 'your-development-password'
# 需要代理时设置：$env:HTTPS_PROXY = 'http://127.0.0.1:7890'
cd go-backend
go run ./cmd/newapi-manager -data-dir ./data -addr 127.0.0.1:8004 -static-dir ../frontend/dist
```

终端二启动前端：

```powershell
$env:VITE_DEV_API_TARGET = 'http://127.0.0.1:8004'
pnpm --dir frontend dev
```

访问 [http://localhost:5173](http://localhost:5173)。Linux/macOS 用 `export NAME=value` 设置相同变量。Go 不会自动加载 `.env`，需要在启动终端设置环境变量。

本机装有 Chrome/Chromium 时可直接使用浏览器登录；远程服务使用 `BROWSER_WORKER_URL` 和 `BROWSER_WORKER_TOKEN`。本地 OCR 的启动方式见 [OCR 说明](ocr-service/README.md)。

## 测试与构建

```powershell
cd go-backend
go test -race -p 1 ./...
go vet ./...
cd ../frontend
pnpm lint
pnpm build
cd ..
node --test tests/test_*.mjs
./scripts/build-container.ps1 -SkipImage -ServerImages -PreviousContainer ''
```

Go 竞态检查需要 C 编译器，Windows 可用 MinGW。测试使用临时数据和本地 HTTP/SMTP 替身；浏览器用例需要安装 Chrome/Chromium。去掉 `-SkipImage` 会构建主镜像并运行临时容器冒烟，`-ServerImages` 另构建浏览器和 OCR 镜像。

## 数据与备份

`/data` 保存站点、账号、签到状态、90 天用量、价格快照、变动记录和通知设置。该目录由一个主服务写入。数据文件和备份都含凭据。

升级后，站点账号统一从 `accounts/<site_id>.json` 读写。旧 AgentRouter 账密自动归入 `agentrouter` 站点，原始账号文件备份为 `legacy-agentrouter.bak.json`。总览继续读取原有用量。

停止使用源目录的主服务后，在 `go-backend/` 执行：

```sh
go run ./cmd/newapi-data backup --source /path/to/data --target /path/to/backup
go run ./cmd/newapi-data verify --source /path/to/backup
go run ./cmd/newapi-data restore --source /path/to/backup --target /path/to/restored-data
```

备份、恢复的目标目录须不存在。备份不含 `.env`，环境配置另存。目录发布支持 Windows 和 Linux/amd64；其他平台仍可运行主服务，但当前备份工具不支持发布目录。

## 项目与文档

- `go-backend/`：管理后端、浏览器服务和数据工具。
- `frontend/`：React 页面；`tests/test_*.mjs`：前端 Node 回归。
- `ocr-service/`：独立图形验证码识别服务。
- [CONTEXT.md](CONTEXT.md)：当前系统说明与凭据、状态定义。
- [ADR](docs/adr/README.md)：技术决策；[前端约定](docs/frontend-contract.md)与[上游接口参考](docs/API_REFERENCE.md)。

退役 Python 后端、旧单页和历史报告保存在 `archive/pre-simplification` 标签。查看旧文件可运行 `git show archive/pre-simplification:balance_server.py`。

项目基于 [AnxForever/newapi-checkin](https://github.com/AnxForever/newapi-checkin) 继续开发，保留原提交历史与 [MIT 许可证](LICENSE)。
