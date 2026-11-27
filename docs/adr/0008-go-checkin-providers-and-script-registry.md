# ADR 0008：Go 统一签到 provider 与脚本资产注册表

日期：2026-10-08。

状态：已采纳（Go 管理后端首轮实现）。

实现情况：`go-backend/` 已实现 provider registry、通用 New API provider，以及按站点/版本管理的浏览器脚本资产注册表。Python/FastAPI 仍是当前生产入口；Go 尚未切换生产签到任务。

## 背景

用户希望后续所有站点的签到都由本项目统一管理，同时要求新增站点不会把签到协议、脚本和运行状态继续堆进单一入口。现有站点之间可能只有路径、用户头和 Turnstile 差异，也可能存在认证交换、浏览器验证和结果确认的控制流差异。

## 决策

1. Go 签到编排只负责批次、并发、取消、状态持久化和结果合并；协议控制流落在 `checkin.Provider`。默认 `checkin_provider` 为空时使用 `newapi`，兼容现有站点文件。
2. 站点可声明 `checkin_provider` 和 `checkin_mode`：`auto` 根据探测结果选择服务端或人工浏览器路径，`server` 强制使用服务端 provider，`browser` 直接转入人工验证状态。未注册 provider 的站点拒绝运行并保留可读错误。
3. 浏览器脚本作为不可执行资产管理。脚本按 `site_id/version` 保存，版本不可覆盖；manifest 记录大小、入口元数据、创建时间和 SHA-256。读取与激活校验完整哈希；列表检查元数据与文件大小，不声明逐个重算哈希；支持有界历史和显式回滚。
4. Go 服务不执行上传脚本，不调用 shell、解释器或远程代码。脚本只通过受保护的 API 返回给浏览器，未来若需要 runner，必须另行定义 allow-list、权限、沙箱和资源收尾边界。
5. 站点脚本、provider 和签到状态分离：脚本版本回滚不覆盖账号凭据或签到历史；provider 变更不自动复用另一身份的成功结果。

## 取舍

为每个站点复制一套完整签到流程会让认证和成功判定分叉；用任意脚本执行器则会把凭据和运行时资源边界变得不可审查。注册表与 provider 接口增加了少量装配代码，但允许同一协议复用，并能对脚本版本做原子发布和回退。

## API 与验证

- `GET /api/checkin/providers`：列出当前进程已注册 provider。
- `POST /api/checkin/scripts`：注册不可变脚本版本。
- `GET /api/checkin/scripts?site_id=...`：列出已校验版本与激活版本。
- `GET /api/checkin/scripts/<site>/versions/<version>`：读取已校验脚本。
- `POST /api/checkin/scripts/<site>/activate`、`rollback`：激活和回滚。
- `GET /api/site/<site>/checkin/script`：读取站点当前激活脚本。

离线测试覆盖 provider 解析、PAT/Cookie 认证隔离、严格签到成功判定、脚本哈希篡改拒绝、版本冲突、激活回滚、HTTP 鉴权和完整服务编译。真实站点、真实 Turnstile、AgentRouter 登录会话和 mihomo 出口轮换仍需独立协议样例与授权验证。

2026-11-06 补充：AgentRouter 会话、AnyRouter 续期、显式 mihomo 有界轮换及调度/通知已完成本轮离线实现与回归；真实协议兼容和生产切换仍未验收，具体限制见 [Go 管理兼容交付报告](../reviews/go-management/20261106/report.md)。

## 2026-11-09：页面消费脚本资产

Go 已在后续阶段切换生产（见 [部署报告](../reviews/go-management/20261107-deployment/report.md)）；本次是 Go 工作树内的局部修复，尚未部署。

- 签到页面通过 `POST /api/site/<site>/checkin/script` 取得脚本文本。请求提交待签账号的 `name/user_id` 与本次探测得到的 `site_key`；服务端核对当前启用 PAT 账号身份，只把所选账号绑定到本次响应。绑定不落盘，不执行脚本。
- 版本选择顺序为请求显式 `version`、站点 `checkin_script_version`、注册表激活版本。均未指定时，New API 使用随二进制发布的 `builtin-newapi-v1`；其他 provider 不自动套用 New API。指定或激活版本缺失、损坏时直接报错，不回退到默认脚本。
- `GET` 返回所选原始资产；`POST` 返回外层异步作用域中的 `checkinContext` 和原始脚本。上下文为 `site: {id, domain, sign_in_path, api_user_key}`、`accounts: [{name, user_id, management_pat}]`、`turnstile: {site_key}`。动态字段经 JSON 编码，已有自包含脚本也可继续使用。`entrypoint` 仍仅为元数据，不隐式调用入口函数。
- 响应标记 `Cache-Control: no-store`。响应 `manifest` 的大小与哈希描述未绑定凭据的原始资产；注册表读取仍校验资产完整性。
- 默认脚本从前端移入后端资产，保留 PAT 请求不携带浏览器会话、逐账号获取一次性证明及回调序号隔离；要求原站 origin 匹配，并使用严格布尔与明确文案判断结果。

验证及边界见 [局部精简交付记录](../reviews/go-management/20261109-local-simplification/report.md)。
