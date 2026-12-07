# ADR 0010：综合站点中心与独立签到入口

日期：2026-11-08。状态：已采纳并实现。站点中心与账号页目前仍是两个页面，合并页面尚未实施。

## 背景与决策

用户要求在最新 Go 版统一管理 Sub2API 与 New API 的账号、余额、调用密钥、用量和签到，并明确 Sub2API 签到由每个站点单独提供，需要进入原站点击。术语以 [CONTEXT.md](../../CONTEXT.md) 为准。

1. 保留共享站点、账号、缓存、用量和调度服务；增加 `system` 来选择管理协议。上游认证、金额解释和密钥 HTTP 路径在适配层处理，页面不拼接上游 API。
2. 保留旧站点默认 New API 及原有路径、`ref`、JSON 文件契约。Sub2API 的面板会话独立字段，不复用 PAT 字段；登录结果验证用户归属，失败不伪造成功或 0 消耗。
3. 签到使用独立的逐站选择：已有 New API provider、原站人工签到、未配置。Sub2API 不自动套用 New API 的签到路径；原站地址只通过用户浏览器打开，不携带本管理器凭据。
4. 人工签到按账号、日期、身份确认；明确标识确认来源，打开页面、刷新余额和无异常结束均不能自动判为已签到。通用自动任务不向手工签到地址发送请求。
5. 站点中心提供跨系统列表、筛选和现有功能入口。按需使用既有管理页，保持一个数据来源，不另建一套账号/密钥缓存。
6. 本次沿用 JSON，不同时迁移 SQLite 或加入聚合转发。现有脚本版本库不作为通用脚本执行器。

## 备选与取舍

每类系统复制一套完整管理模块会让取消、缓存和统计修复分叉；把所有差异塞进请求模板会增加难以验证的凭据与副作用语义。当前两种实际协议分别适配，原站签到先对应用户提供的人工操作场景。

## 验证

使用虚构凭据与本地响应替身验证两类系统、错误信封、跨站缓存、金额换算、密钥写操作不重放、人工确认不跨日期/身份继承。前端验证混合列表、凭据表单、原站链接、账号选择确认以及旧 New API 流程。

当前实现见 [站点中心](../../frontend/src/features/sites/sites-page.tsx) 与 [后端站点模型](../../go-backend/internal/model/model.go)。旧实施记录可用 `git show archive/pre-simplification:docs/site-center-implementation.md` 查看。本决策扩展 [ADR 0007](0007-provider-protocol-boundaries.md) 与 [ADR 0008](0008-go-checkin-providers-and-script-registry.md) 的协议约定。

## 2026-11-10：Hubway 专用签到

当时按用户要求增加了 `hubway` provider，后续已撤回，见下一节。原记录可用 `git show archive/pre-simplification:docs/reviews/go-management/20261110-hubway/report.md` 查看。

## 2026-11-27：回退 Hubway 专用签到

用户要求撤回 Hubway 专用签到能力。当前 Go 工作树已移除对应 provider、注册、特殊请求头、站点预设、UI 入口及专用测试。通用 Sub2API 站点管理和认证流程继续保留。旧 `checkin_provider: hubway` 配置在保存时被拒绝并提示用户显式切换到原站手动签到或关闭签到。只读检查未发现当前工作树和已配置数据目录存在该配置；本次没有改动 `127.0.0.1:8003` 服务。
