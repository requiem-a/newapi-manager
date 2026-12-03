# 按账号分组创建调用密钥

2026-12-03 在 `codex/go-management-readiness` 工作树完成首版。基线为 `df47e2a5dd4f79132c52dd40eec7783681c43966`，包含未提交增量。验证使用虚构账号、临时数据目录和回环 HTTP 替身。术语见 [CONTEXT.md](../../../CONTEXT.md)。

## 接口与兼容

| 本地接口 | 行为 |
| --- | --- |
| `POST /api/keys/groups` | 需要管理器登录。按现有账号 ref 查询可绑定目录，返回协议、可选项、目录状态和本进程签发的账号绑定值。目录拒绝时保留本地登录，并在能核实当前配置时允许用户选择兼容的继承或不绑定操作。 |
| `POST /api/keys/create` | 可传 `account_binding`、`operation_id`，以及本协议的组字段。显式选组会在写前重读目录。旧客户端省略上述字段仍可创建。管理器按账号和参数认领操作，同 ID 在途重复等待原操作，完成后最多保留 15 分钟，最多登记 1024 个操作。 |
| `POST /api/keys/list` | 仍展示第一页，最多按每页 100 条向上游请求。新增组标识和 `total_known`，并保留 `total`、`truncated` 和既有明文补取限制。复制范围为已加载且明文可用的条目。 |
| `POST /api/keys/delete` | 沿用原有请求和响应合同。创建和删除共用归属校验所需的缓存失效标记。 |

New API 的目录为 `GET /api/user/self/groups`，创建使用原字符串组键。成功信封可以没有 ID 或明文，用户通过列表核对。Sub2API 的目录为 `GET /api/v1/groups/available`，创建使用安全范围内的正整数 ID。仅创建请求使用派生的 `Idempotency-Key`。上游明确返回的新密钥值按账号归属和资源 ID 保留，复用前核对分组与读取代次。

本地保留 `success` 和成功响应内的 `account`。写前未发送为 `not_sent`，明确拒绝为 `rejected`，发送后无法确认则为 `unknown`。已确认上游创建时，即使后续刷新失败，也返回 `confirmed` 和提示，页面保留原列表。新操作 ID 在用户发起新建时生成。操作记录只在进程内，跨重启或记录过期后，使用者应先只读核对。

## 工作树范围

- 前端涉及 `frontend/src/features/keys/{keys-page.tsx,key-groups.ts,key-mutation.ts}`、`frontend/src/shared/api/client.ts`、`frontend/src/types/index.ts` 及 `tests/test_frontend_keys.mjs`。
- 密钥服务涉及 `go-backend/internal/keys/{service.go,mutations.go,key_groups_test.go}`。路由和入口验证位于 `internal/server/{contracts.go,keys.go,keys_test.go}`，协议适配位于 `internal/upstream/{keys.go,upstream.go,sub2api.go,key_groups_test.go}`。后二者目录均相对 `go-backend/`。
- 本批补充领域上下文与本报告。开始前已有 OCR、浏览器登录、项目接入和历史报告等改动，部分与上游请求层共用文件，不能用整文件覆盖或整树回退来分离这些修改。AOCI 资产由仓库维护流程单独管理。

## 离线验收矩阵

| 方案项 | 证据和结果 |
| --- | --- |
| G01–G05、G11 | 两种协议的目录替身和浏览器验证通过。保留原组键、数值或 `auto` 倍率、数字 ID。空目录不合成默认组，两种协议均可从空 Key 列表开始创建。 |
| G06–G08 | 协议测试覆盖错误信封、错误结构、目录 404 与身份核验 404 的区别。目录 403 的页面兼容路径已验证。真实上游的限流和防护页未实测。 |
| G09–G10、G12 | 服务测试覆盖跨站同名组、读取中换身份、刷新遭拒后清除旧权限。路由测试覆盖鉴权、方法，入口拒绝无效 JSON。失效表单被拒时，真实 Go 路径到上游替身的创建计数为 0。 |
| C01–C06、C17 | 两协议写请求只携带对应组字段。覆盖非法类型、歧义、失权、空选择、金额与时间边界。HTTP 级用例确认精度上限附近的小数 ID 在读取目录前就被拒绝。 |
| C07–C10 | 无 ID 的 New API 成功信封、Sub2API 创建时唯一一次完整值、列表失败以及写后断连均有替身证据。浏览器验证原列表保留、只读刷新、人工核对后才能开启新操作。 |
| C11–C13 | 创建前核验、实际写入不重放及 Sub2API 专用幂等头由 Go 测试覆盖。实际 Go 端到端验收核对了头的存在和调用次数。真实部署的观察与强制模式未逐一实测。 |
| C14–C16 | 同操作并发只写一次。异参或异账号拒绝复用。POST 已发出后换账号，仍报告原操作确认结果，并阻止旧账号的密钥进入新上下文。 |
| C18 | 服务测试覆盖取消发起者与取消重复等待者。进程重启不会恢复操作表，未作跨重启恰好一次承诺。 |
| K01–K02、K06–K08 | 检查已知总数、无总数的满页、旧磁盘缓存、masked/空值跳过复制、账号换身份。Sub2API 列表脱敏后，浏览器仍可按资源 ID 复制创建时取得的完整值。 |
| K03–K05 | 现有 Go 回归覆盖批量补取不支持时最多 5 项的单条回退、鉴权/限流的重试边界，以及删除与旧读取并发。 |
| K09 | 延后。首版只读第一页，跨页总数变化、重复页和翻页取消属于按需分页阶段。 |
| K10 | 验收只用虚构凭据。浏览器摘要记录请求计数、是否使用预期凭据和断言，不记录调用密钥。本轮没有做全系统日志审计。 |

## 复验

环境为 Windows amd64、Go 1.27.1、Node 22.22.3。工作树前端的 `pnpm run build` 通过，Vite 提示原生配置兼容性与现有大包。全量 `pnpm run lint` 退出 0，`badge.tsx` 和 `button.tsx` 各有一项 Fast Refresh 警告。仓库根执行 `node --test --experimental-strip-types "tests/*.mjs"`，通过 28 项。

在 `go-backend/` 执行 `go vet ./...` 通过。串行全量 `go test -count=1 -p 1 ./...` 有一项失败，`TestSub2APIBrowserLoginDoesNotSubmitUncertainOCRCandidate` 在约 21 秒时仍停留在打开登录页，登录请求为 0。将上游公共请求、Sub2API 和密钥适配替换为本批前的实现，保留既有 OCR 接线，该测试仍单独复现同一超时。跳过这一项后，全包回归与三个受影响包的 race 回归通过。

```powershell
go test -skip '^TestSub2APIBrowserLoginDoesNotSubmitUncertainOCRCandidate$' ./...
go test -race -skip '^TestSub2APIBrowserLoginDoesNotSubmitUncertainOCRCandidate$' ./internal/upstream ./internal/keys ./internal/server
```

浏览器覆盖 9 个页面场景。另以本次编译的 Go 程序、临时仓储及两套本机上游替身验证真实路由、账号绑定、创建和复制。扩展场景注入列表 503 和创建 502，核对列表保留及未知结果后的操作顺序。临时脚本和脱敏 JSON 摘要位于验收机的 `%TEMP%/key-group-browser-20261202.{py,json}` 和 `%TEMP%/key-group-e2e-20261202.{py,json}`。文件名沿用原会话。

## 运行与回退

本次没有生产发布、镜像替换、生产备份或真实上游写入，没有真实测试 Key 需要清理。本机替身中的资源随临时实例退出。账号 JSON、ref 和缓存文件格式继续兼容。将来如需回退已部署的版本，应切回对应的前后端构建，保留最新账号会话和用户数据。回退应用不会撤销已发生的上游创建，结果未知的操作要按站点、账号和资源 ID 核对。

AOCI 本轮完整交付 704 条原索引，通过严格 Challenge。该回执的治理状态为待对齐，本报告与源码作为最终维护输入，维护结果见同次交付消息。
