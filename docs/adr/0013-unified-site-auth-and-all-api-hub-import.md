# ADR 0013：统一站点认证生命周期与 All API Hub 备份导入

日期：2026-11-27。状态：已采纳并在 Go 工作树实现。

## 背景

API Manager 现有站点账号包含不同认证协议。New API PAT/Cookie 为无状态认证，AgentRouter 账密换取 Cookie 会话，Sub2API 支持账密换取 JWT 与手工配置的 JWT 会话。此前认证状态、会话过期和验证入口分散在各协议操作中。All API Hub 导出还包含 New API 管理凭据、Cookie 会话与 Sub2API 可轮换 JWT 对，不能以字段名或 Bearer 形式推断认证用途。

术语与凭据边界见 [CONTEXT.md](../../CONTEXT.md)。

## 决策

1. 后端提供统一认证类型及会话生命周期接口，认证类型区分 New API 管理 PAT、New API Cookie、AgentRouter 账密、Sub2API 账密、Sub2API 静态会话和 Sub2API 可续期会话。账号 JSON 的既有 `auth` 字段保持兼容；协议请求、身份核验、过期处理及续期仍由各上游适配器实现。
2. 账号管理页提供统一认证核验与显式续期入口。状态响应只包含认证类型、可用状态、可核验身份和过期信息，不包含凭据或原始响应。PAT 不进行登录或通用续期。Cookie 不会自动转换为登录凭据；已有 AnyRouter Cookie 账号保留其专用续期协议。会话验证必须核对上游身份与账号配置。
3. Sub2API refresh token 与访问 JWT 使用独立持久字段。续期按 JWT `exp` 或保存的过期时间提前进行；无可用过期时间时先核对 `/auth/me`，收到明确 401 后再续期。刷新返回必须包含完整新令牌对及有效过期时间，新访问 JWT 还需经 `/auth/me` 核对账号身份。由于 Sub2API refresh token 会轮换，响应不确定时不得重放旧 refresh token。保存轮换结果前对比当前账号凭据，避免覆盖用户并发修改。
4. All API Hub 导入分为预览与应用。解析器按其备份契约支持 V1–V4，拒绝未知版本；V4 验证 `accounts.schemaVersion`。只映射明确定义的认证组合：`new-api` + `access_token` 映射 New API 管理 PAT，`new-api` + `cookie` 映射 Cookie，会话字段完整的 `sub2api` + `access_token` + refresh token 映射 Sub2API JWT 会话。其他站点、认证类型或不完整凭据以原因展示并跳过，不猜测转换或静默降级。
5. 导入默认采用只新增策略。重复身份按系统、站点、认证类型与上游身份匹配。名称冲突但身份不同的记录跳过并计数。仅当用户显式选择替换时，才更新精确匹配账号的认证凭据；保留其本地账号名称、停用状态和其他账号。站点清单与账号桶通过批量暂存和回滚写入，不全量替换账号桶。
6. 登录接口要求验证码或两步验证时，明确移交用户到原站完成验证。本项目不模拟或绕过上游交互挑战。

## 取舍

把不同认证方式强行压成 PAT 或同一种 JWT 会混淆凭据用途，并丢失会话身份和刷新语义。各站点适配器实现统一生命周期合同，保留协议差异。导入先预览并使用默认追加策略，避免账号桶整体覆盖；需要替换时由用户明确指定且仅作用于匹配身份。

## 实现与验证边界

- 认证生命周期位于 [`internal/upstream/auth_lifecycle.go`](../../go-backend/internal/upstream/auth_lifecycle.go)，Sub2API 续期与原子账号更新见 [`internal/upstream/sub2api.go`](../../go-backend/internal/upstream/sub2api.go) 与 [`internal/store/json.go`](../../go-backend/internal/store/json.go)。统一验证入口为 `POST /api/auth/sessions/validate` 与 `POST /api/auth/sessions/refresh`。
- 版本化解析与映射见 [`internal/allapihub/allapihub.go`](../../go-backend/internal/allapihub/allapihub.go)。预览和应用接口为 `POST /api/import/all-api-hub/preview` 与 `POST /api/import/all-api-hub/apply`。
- HTTP 替身测试覆盖令牌轮换、身份不匹配、未知刷新响应不重放、账号并发修改保护、批量写入回滚、预览脱敏、重复账号与显式替换策略。
- 真实上游登录、真实验证码或两步验证与真实账号文件导入未在本轮使用；本轮不修改本机 `127.0.0.1:8003` 服务。

## 依据

- [All API Hub 版本解析](https://github.com/qixing-jk/all-api-hub/blob/main/src/services/importExport/backupCodec.ts)
- [All API Hub 账号备份导出](https://github.com/qixing-jk/all-api-hub/blob/main/src/features/ImportExport/utils.ts)
- [All API Hub 认证类型](https://github.com/qixing-jk/all-api-hub/blob/main/src/types/auth.ts)
- [All API Hub Sub2API refresh token 轮换](https://github.com/qixing-jk/all-api-hub/blob/main/src/services/apiService/sub2api/auth/tokenRefresh.ts)
