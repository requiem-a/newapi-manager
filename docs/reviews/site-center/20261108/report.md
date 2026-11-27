# 综合站点中心交付记录

日期：2026-11-08。基线：`codex/go-management-readiness` / `cf5aa69`。本轮修改保留在 Go 工作树，未提交、未部署到生产；Python 工作树未修改。

后续状态：用户随后要求直接使用，已部署到本机 8003；以下“未部署”保留为离线交付时点说明，当前生产情况见 [部署记录](../20261108-deployment/report.md)。

## 已交付

- 站点中心作为首页与主导航入口：New API / Sub2API 分类、搜索、站点数量、最近观测余额与累计消耗、按站点进入账号/密钥/用量/签到。
- 旧站点省略 `system` 时继续按 New API 工作，保持原 JSON 文件和账号引用；Sub2API 不继承 New API 的额度单位与自动签到默认值。
- Sub2API 账号支持面板会话 + 用户 ID，或邮箱/密码换取短期会话。账号页可编辑更新凭据，JSON 往返保留所属站点，去重包含站点/认证/身份。验证码/2FA 提示在原站完成后使用会话，不自动绕过。
- Sub2API 余额读取 `/api/v1/auth/me`，累计实际消耗读取 `/api/v1/usage/dashboard/stats` 的 `total_actual_cost`，均按 USD；经过共用查询服务写入现有用量历史。缺字段或错误信封不会变成虚假的零余额/零消耗。
- 密钥列表、创建、删除使用对应协议：New API `/api/token/`，Sub2API `/api/v1/keys`。转换逻辑在上游层，复用同一缓存、代次失效与写操作保护。Sub2API 直接读取列表明文，不误调用 New API 明文补取接口。
- 每站独立配置原站签到地址与说明；提供用户给出的慧慧云、Chatflows、abin 三个可选示例。点击示例只填表，添加后才持久化。
- 原站签到页面由用户浏览器打开；完成后明确选择账号确认，默认不勾选。打开链接不改变签到状态。结果保存 `confirmation_source: user`，按日期和身份核对，刷新后保留；不会冒充上游核验。手工站点不参加服务器自动签到。
- Sub2API 未配置签到时仍参与其他管理页，不进入签到待办或失败统计。原有 New API 签到保留。

术语见 [CONTEXT.md](../../../../CONTEXT.md)，决策见 [ADR 0010](../../../adr/0010-multi-system-site-center.md)，固定上游源码依据见 [实施记录](../../../site-center-implementation.md)。

## 验证

| 检查 | 结果 |
| --- | --- |
| Go 全量 `go test -race -p 1 -count=1 ./...` | 17 个包通过，见 [日志](go-test-race.txt) |
| 最后新增大用户 ID 校验的 `go test -race -p 1 ./internal/upstream` | 通过 |
| `go vet -p 1 ./...` / Go 构建 | 通过 |
| 前端 `tsc -b` / Vite build | 通过 |
| 9 组 `tests/test_frontend_*.mjs` | 通过，含新增混合账号/JSON 往返/手工链接测试 |
| 修改文件 ESLint | 新增 0；账号页与站点页既有 2 个 `set-state-in-effect` 错误及 1 个 `exhaustive-deps` 警告与 HEAD 基线一致 |
| 离线浏览器 | 14 项通过，见 [结果](browser-smoke.json) 与 [脚本](browser_smoke.py) |

首次 Go race 与 Vite 并发构建遇到 Windows `VirtualAlloc errno=1455` / Node 内存不足。降低 Go 并发为 `GOMAXPROCS=2`、`-p 1` 并串行执行后完成；这次环境失败不计作通过证据。浏览器测试使用临时数据、随机 loopback 端口和虚构凭据，所有外部页面均被替身截获。测试服务已退出。

截图：[桌面站点中心](site-center-desktop.png)、[人工确认](manual-confirmation.png)、[移动端](site-center-mobile.png)。

## 边界

- 没有登录三个真实站点、调用真实账号管理接口或执行真实签到。公开页面的 HTTP 200 仅验证入口可达；私有改版站点是否完整兼容需要各站实际验证。
- Sub2API 导入的会话可能过期，使用编辑入口更新；本版没有保存/自动轮换外部 refresh token。账密模式缓存短期会话，验证码/两步验证需用户在原站处理。
- 密钥列表沿用 100 条首批及 `truncated` 提示；本轮未扩展无限分页和全部上游密钥属性编辑。
- 每个站点的人工确认是用户记录，不是签到金额或上游账单证据。Sub2API 用量来自其保留的日志聚合，日志裁剪可能影响累计量；本地历史继续采用观测快照。
- 新旧系统共用 derived key cache，归属摘要新增系统及会话字段，旧摘要在首次访问时重新读取上游；不会改变原始凭据与账号文件。
- Vite 保留既有大 vendor chunk 与配置加载提示。生产端口 8003、真实数据目录与运行容器未改动。

## 使用

1. 在站点中心选择系统并添加站点；可点击三个示例填入已给出的签到地址。
2. 打开该站“账号”，录入对应管理凭据；Sub2API 的上游会话不是调用密钥。
3. 在站点健康点刷新余额；“密钥”和“用量”入口自动按该站筛选。
4. 在“本站签到设置”选择原站手动签到、填写页面与说明；进入签到中心后打开原站完成操作，再逐账号确认。
