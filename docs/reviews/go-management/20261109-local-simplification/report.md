# Go 局部精简与修复交付

日期：2026-11-09。工作树：`go-management-backend/newapi-checkin-anx`；分支：`codex/go-management-readiness`，HEAD：`cf5aa69`。

用户明确要求在 Go 工作树完成本轮修复。开始时工作树已有站点中心、Sub2API、前端可靠性等未提交内容，本次在这些内容之上局部修改，保留原有改动。没有提交、推送或部署，没有使用生产数据或访问真实上游。领域术语以 [CONTEXT.md](../../../../CONTEXT.md) 为准。

## 修复结果

| 问题 | 修改与验证 |
| --- | --- |
| 三条签到执行路径判定分叉 | `checkinOutcome` 统一单账号、同步批量和后台批量的状态与默认提示。`requires_browser`、`needs_turnstile`、`turnstile_blocked`、`status: manual` 都归入需浏览器验证；严格布尔成功优先于验证提示，调用错误优先于结果字段。30 个路径子例检查内存及落盘结果，修复前复现了单账号/同步批量 failed、后台 manual 的差异。只读同步仍保持自己的观测语义。 |
| 页面不消费脚本库 | 移除前端脚本生成器，页面请求后端脚本绑定接口；`CheckinScriptVersion` 成为实际消费字段。请求显式版本、站点指定版本、激活版本按顺序选择；都不存在时仅 New API 使用内置脚本。已配置版本缺失/损坏直接报错。测试覆盖激活/回滚、指定版本优先级、哈希篡改、鉴权及禁止缓存。 |
| 脚本携带的账号边界 | 客户端只提交所选账号名和用户 ID，后端核对当前启用 PAT 账号；不接受 Cookie、停用、重复、缺失或身份不匹配的账号。PAT 只存在于本次返回的绑定脚本，不保存到不可变资产。动态值经 JSON 编码，测试包含引号和 `</script>`。服务端不执行脚本。 |
| 无调用入口 | 删除 `confirmedRecord`、`StartSite`、调度器 `SaveSettings/Settings`，移除调度器不再需要的仓储依赖。业务设置继续由已有签到设置服务管理；迁移工具对历史 `scheduler_settings.json` 的备份兼容保留。 |
| 密钥服务自行注册 HTTP 路由 | `/api/keys/list/create/delete` 归属 `server/keys.go`，使用共享 JSON 编解码、方法门禁和鉴权。密钥服务只保留业务方法；HTTP 测试验证无鉴权/错误方法/空 JSON 无上游副作用，以及真实路由上的查询、新建和删除。 |
| 账号与签到页重复缓存 | `shared/api/account-data.ts` 统一读取，`account-queries.ts` 统一键、原始数据形状和 30 秒新鲜期。站点账号按站点缓存，账号/密钥页的集合和站点页数量均派生自同一份数据；签到页、设置页和分区解析复用。测试证明并发订阅和跨页切换复用请求，数量不会覆盖数组，一次失效刷新所有订阅者。 |

脚本上下文、默认资产与 manifest 含义详见 [ADR 0008 的本轮补充](../../../adr/0008-go-checkin-providers-and-script-registry.md)。默认浏览器脚本保留会话隔离和一次性验证序号机制，增加原站 origin 核对，并收紧成功及“今日已签到”文案判断；运行验证使用本地浏览器和 HTTP 替身。

## 验证

| 检查 | 结果 |
| --- | --- |
| `go test -race -p 1 -json ./...` | 17 包通过；201 个顶层测试、87 个子例，共 288 条通过，0 失败。2 条既有跳过：进程 helper 入口、Windows 符号链接权限场景。 |
| `go vet ./...`、`go build ./...` | 通过。 |
| `tests/test_*.mjs` | 18 个文件全部通过，含新增共享缓存回归及后端浏览器资产执行回归。 |
| TypeScript、Vite | 通过；保留既有 Vite 配置加载与大 chunk 提示。 |
| 本轮修改文件 ESLint | 新增文件和其余修改文件通过。账号页、站点页合计 2 个 `set-state-in-effect` 错误与 1 个 `exhaustive-deps` 警告，与修改前文件逐条比较一致，忽略行号移动后无新增。 |
| `tests/local_simplification_browser.py` | 跨账号/签到/站点页不重复读取配置；账号编辑后跨页刷新；弹窗展示后端脚本；脚本错误不回退。无浏览器异常、无外部请求。 |
| `tests/checkin_center_browser.py --build frontend/dist` | 16 场景通过，0 页面异常。旧测试的停用站点按钮定位适配当前底部折叠区，脚本回退替身改用后端接口。 |
| `git diff --check` | 通过。 |

完整 race 运行输出保存在本机临时文件 `go-local-simplification-race.jsonl`；仓库内 [verification.json](verification.json) 保存统计、跳过项与测试命令。源代码、测试和本报告一并记录本轮审阅范围。

真实站点、人机验证、真实邮件和代理轮换未运行；生产服务未更新。已有整体分层及 JSON 持久化方式保留。
