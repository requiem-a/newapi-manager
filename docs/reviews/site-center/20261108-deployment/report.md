# 综合站点中心本机部署

日期：2026-11-08。用户要求直接投入使用，已将综合站点中心部署到既有本机 Docker 服务。

- 页面入口：`http://127.0.0.1:8003/sites`；登录：`http://127.0.0.1:8003/login`。
- 管理 API 基址：`http://127.0.0.1:8003/api`；`POST /api/login` 取得本管理器令牌，随后用 `Authorization: Bearer <token>` 访问。
- 最终镜像：`newapi-manager:site-center-20261108-r2`，ID `sha256:645d026865c64cfad50252ae41fb1a556510dd74c2c922258b3e3624654c0a9c`。
- 容器：`newapi-manager-manager-1`；仅绑定 `127.0.0.1:8003`，继续使用 `unless-stopped`。
- 数据目录：`C:/Users/ytz/.local/share/newapi-manager/docker/data`；运行配置：同级 `runtime.env`，沿用旧管理账密和自动任务设置。凭据不写入报告。
- 原有 5 个站点保留；三个 Sub2API 示例在页面供用户选择添加，未自动创建账号或猜测上游凭据。

## 备份与切换

备份：`C:/Users/ytz/.local/share/newapi-manager/docker/backups/go-before-site-center-20261108-132220`；17 个文件、21,174 字节，清单 SHA-256：`a7cfd54ac66ad6ed163c02f06bb0eb995b84d8ed2a3e4cc957d70d65f2529036`。运行配置另外保存在同名 `.env` 文件。

第一次容器内备份在 Windows bind mount 返回 `invalid argument`，立即恢复旧服务。随后停止旧容器，使用 Windows 原生 `newapi-data` 完成 backup + verify，再启动新镜像；数据目录未迁移。最终补齐登录成功直接进入站点中心与登录文案，单独通过类型/lint/构建/Node 检查后更新为 r2。

## 验证

- [部署摘要](deployment-summary.json)：登录成功、管理配置一致、原站点数量相同、`newapi` / `manual` provider、9 个 HTTP 页面/管理入口 200。
- [实际浏览器检查](browser-smoke.json)：输入现有账密登录，站点中心、账号、签到、用量四页通过，0 页面异常。生产截图存部署目录 `site-center-deployed.png`，不进仓库。
- 部署构建包括 TypeScript、Vite、9 组前端回归及旧页面 30 项回归。服务端代码采用此前已通过 race/vet 的实现。
- 保留已有自动任务策略；未额外点击真实签到、发送邮件或创建/删除上游密钥。没有模型 `/v1` 聚合转发接口，当前 API 用于站点管理。

## 运维

现有 `C:/Users/ytz/.local/share/newapi-manager/docker/manage.ps1` 的 `status`、`restart`、`logs`、`up` 继续可用。`runtime.env` 固定最终镜像。

如需回退，可把 `NEWAPI_IMAGE` 改回 `newapi-manager:go-20261107` 并执行 `manage.ps1 up`；旧版本不能管理新增 Sub2API 配置，应先备份新数据并按备份清单对账。不得让新旧实例同时写同一数据目录。
