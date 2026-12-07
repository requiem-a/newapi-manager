# Go 管理后端

API Manager 的管理服务位于本目录，使用 Go 1.24+ 和本地 JSON。部署、开发和测试命令见[根 README](../README.md)，凭据与业务规则见 [CONTEXT.md](../CONTEXT.md)。

## 程序入口

| 程序 | 用途 |
| --- | --- |
| `cmd/newapi-manager` | 管理 API、前端静态文件、签到、用量、监控和会话续期 |
| `cmd/newapi-browser` | 浏览器边车的 Chromium/CDP 控制服务 |
| `cmd/newapi-data` | 数据目录备份、校验和恢复 |

`AUTH_PASSWORD` 必填。主服务默认监听 `127.0.0.1:8004`，数据目录默认 `./data`，通过 `-data-dir` 和 `-static-dir` 指定数据与前端目录。

每日签到和用量任务由 `-automatic` 开启，再按保存的站点开关执行。Sub2API 自动续期随服务启动，不受该参数影响。服务退出时等待任务结束并保存数据，再释放目录锁。

## 上游与浏览器

New API 支持 PAT/Cookie，Sub2API 支持邮箱密码、TOTP 和 JWT 续期。当前还保留 AnyRouter 和 AgentRouter 的旧账号入口；后续账号合并单独实施。

上游代理用 `-proxy` 或 `HTTPS_PROXY` 配置，站点 `use_proxy` 决定是否使用。Mihomo 配置为 `MIHOMO_CONTROLLER`、`MIHOMO_GROUP`、`MIHOMO_SECRET`，程序不读取本机 Mihomo 配置文件。

配置 `BROWSER_WORKER_URL` 与 `BROWSER_WORKER_TOKEN` 后，Sub2API 登录使用服务器浏览器；未配置时寻找本机 Chrome/Chromium。每个挑战使用临时浏览器配置，最多两个并发，五分钟超时后清理。网页桌面由服务器 Compose 提供。

`CAPTCHA_OCR_URL` 与 `CAPTCHA_OCR_TOKEN` 接入独立 OCR 服务。它只收到图片。签到弹窗回填候选后由用户提交；Sub2API 浏览器登录会提交一次高置信度候选，低置信度只预填。

## 持久化与现有功能

主服务全程持有数据目录锁。JSON 使用临时文件加重命名写入；备份工具也需要取得同一把锁，因此备份前先停服务。备份包含账号凭据，不含环境配置。

调用密钥使用 `go_keys_cache.json` 和 `go_keys_cache.invalid`。当前 F12 签到脚本注册表仍位于 `internal/scripts/`，服务端只保存和下发脚本，不执行脚本；此模块的删除在下一阶段。

余额监控目前使用 SMTP：465 端口用 TLS，其他端口要求 STARTTLS。当前监控配置不会保存邮箱密码，重启后需重新填写；通知模块的持久化修正留在后续阶段。

## 验证

```sh
go test -race -p 1 ./...
go vet ./...
go build ./...
```

测试使用临时目录和本地上游替身。浏览器用例需要本机 Chromium；Windows 竞态检查需要 C 编译器。退役 Python 代码与旧报告可从 `archive/pre-simplification` 标签查看。
