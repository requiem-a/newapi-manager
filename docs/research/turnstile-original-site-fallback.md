# Turnstile 110200：原站浏览器签到回退调研

日期：2026-09-20。范围：公开源码调研与方案讨论；没有操作真实账号、完成真实验证或实现浏览器自动化。

参考项目：[qixing-jk/all-api-hub](https://github.com/qixing-jk/all-api-hub)，核对提交 `4971d1ea1ea93617846d10d3ae2bde464faedaaf`。调研由用户指定的 sol / xhigh 子智能体执行，主任务核对本项目现有链路并整合方案。

调研状态：关键源码链路已核对，尚未进行本项目原型或真实站点实验。全仓搜索受 GitHub 限流影响、完整归档下载未完成，因此对“未发现某实现”的判断仅限已核对文件。

调研后的方案选择：用户已确认优先使用 **Playwright 本机有界面浏览器**，先完善规划；实现尚未开始。职责、异常处理和首版范围见 [ADR 0005](../adr/0005-playwright-original-site-checkin.md)，任务状态见 [路线图第 9.11 节](../development-roadmap-go-sqlite.md)。下文保留其他方案的比较，不能再据此解读为承载方向尚未选择。

## 1. 结论

在上游允许的原站域名完成验证，再按目标账号提交签到并同步结果，是可行的方向。all-api-hub 提供了可参考的浏览器扩展实现；它的跨页面编排依赖扩展权限，不能仅复制一段普通 Web 页的 `window.open` 获得同样能力。

[Cloudflare 官方说明](https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/)中，`110200` 是 `Domain not authorized`。若管理器运行域名不在站点 sitekey 的允许列表里，应转到获允许的原站上下文，或由站点所有者修改允许域名；在原管理页重复渲染不会修正域名配置。

若原站域名本身也不在其 sitekey 的允许列表内，开浏览器或安装扩展也不能修复上游配置。

“打开原站”“获得验证结果”“签到提交”“确认当日已签到”是四个不同步骤。浏览器流程可以编排，但不能保证验证无须用户交互，也不能以开页或验证框通过代替业务成功。

## 2. all-api-hub 的机制

它是 WXT 浏览器扩展。New API provider 首先使用账号配置直接调用签到接口；遇到识别到的 Turnstile 要求时，才进入原站浏览器回退。源码链路如下：

1. provider 按站点、账号 ID、上游 userId 与 accessToken 构造请求。它会区分认证方式，不能把管理 PAT 当成 sk-key 或浏览器登录态。
2. 扩展后台的临时窗口池创建/获取原站标签页或窗口，将页面导航到原站签到上下文。
3. 后台通过消息向该页面的 content script 请求等待 Turnstile 结果。辅助代码可以唤起原站验证控件并观察 DOM，但明确不负责解决验证挑战；需要用户交互时由用户参与。
4. 得到验证结果后，后台将其加入签到请求，并向同一标签页发送消息执行同源 fetch。
5. provider 检查业务响应；原生 UI 点击等分支还会只读轮询签到状态，避免把点击成功当成签到成功。
6. 临时上下文和临时 Cookie 规则在收尾路径清理；失败、超时和人工操作都需要有对应结果。

PAT 路径使用 Bearer PAT 和用户 ID 头，页面 fetch 设置 `credentials: omit`；Chromium 的临时请求层会按需补回 WAF Cookie，但排除登录 Session Cookie。Cookie 账号则合并防护 Cookie 与该目标账号保存的 Session，并通过每标签页的临时规则处理。这种区分避免当前网页登录账号覆盖目标 PAT 身份，不能简化为“所有 Cookie 一律带上”或“一律丢弃”。

实现还会优先考虑无痕上下文，避免某个已登录用户“今日已签”的页面状态影响验证控件出现；无痕权限不可用时有普通上下文或人工验证回退。这不意味着 PAT 会创建网页登录会话。

Cookie 或原生 UI 点击分支则依赖原站登录态。原生点击前会核对页面用户 ID 与目标用户 ID；身份缺失或不匹配时拒绝继续，避免给错误账号签到。

原始“外部签到链接”功能与 New API provider 的验证回退是不同路径。前者可能只打开页面供用户完成，不能据此概括所有 provider 都全自动，或概括整个项目都只做开页。

### 2.1 扩展权限和任务收尾

核对的配置包含 `tabs`、站点访问权限和 content script；Cookie 辅助在 Chromium 使用可选 `cookies` 与 `declarativeNetRequestWithHostAccess`，Firefox 使用可选 `cookies`、`webRequest` 和 `webRequestBlocking`。这些是扩展执行能力，不是普通网页或 Go 后端自带的权限。

后台与 content script 通过消息传递任务 ID、等待指令、同源请求和结果。执行 fetch 时校验页面及请求的 origin。页面加载、验证等待、人工操作和状态回查都存在超时边界；未取得有效验证结果时可以返回 `MANUAL_VERIFICATION_REQUIRED`。

收尾使用 finally 移除本次临时 Cookie/DNR 规则并释放上下文。释放可能触发关闭，也可能按窗口池策略短暂复用；另处理用户关页和后台暂停。不能把“释放上下文”笼统实现为关闭用户所有相关标签页。

### 2.2 与 110200 的关系

已核对的 New API provider 根据 Turnstile 相关业务错误文案进入辅助流程，没有看到针对 `110200` 的专用判断；相关 guard、临时窗口和消息链路也未见该专用分支。本项目可以借鉴其“原站上下文执行”机制，再为自己的内嵌 widget 域名错误设计触发条件。

普通 Cloudflare 防护页通过、取得 `cf_clearance`、拿到业务 Turnstile 令牌和上游账号鉴权成功仍是不同条件。此处各凭据定义统一见 [CONTEXT.md](../../CONTEXT.md)。

## 3. 与当前项目的差距

当前项目已有：

- [内嵌验证弹窗](../../frontend/src/features/checkin/turnstile-checkin.tsx)中的打开原站、脚本回退和同步按钮。
- [浏览器脚本](../../frontend/src/features/checkin/build-site-script.ts)：在原站域名渲染验证组件，按保存的 PAT 逐账号提交，使用 `credentials: omit`；不支持 Cookie 账号。
- [签到页面编排](../../frontend/src/features/checkin/checkin-page.tsx)：回退前同步并剔除已签账号，避免重复执行。
- 浏览器签到成功确认、按身份同步与成功结果保留。

缺少的是从管理器到原站浏览器上下文的受控执行和结果回传。当前普通网页没有 content script、扩展后台消息和临时请求规则等能力。

普通 Web 可以导航到原站，也可能对自己打开的窗口进行受限导航或关闭；关键限制是无法任意跨域读取 DOM/验证结果、操作另一个来源的页面或取得未协作原站的业务响应。本项目目前使用 `noopener,noreferrer` 开页，也没有建立结果桥接。

## 4. 候选实现方式

| 方式 | 可交付范围 | 适用条件 |
| --- | --- | --- |
| 普通 Web 引导 | 识别域名错误 → 用户点击前往原站 → 用户完成签到 → 返回后自动或手动核对 | 改动较小；保留必要用户操作；不承诺跨域自动操作 |
| 配套浏览器扩展 | 原站标签页管理、验证结果传递、PAT 同源提交、状态回传 | 需要安装扩展及站点权限；适合在用户浏览器中执行，可参考 all-api-hub 的职责划分 |
| Playwright 本机有界面浏览器（已选定的优先方向） | 管理器创建任务，本机浏览器在原站执行并回传结果 | 首版 PAT 账号；独立上下文和明确目标身份；需要交互时用户在窗口操作；尚未实现 |
| 服务端受控浏览器 | 由部署机器运行浏览器任务 | 云端浏览器与用户浏览器不是同一个环境；不能假定已有登录态，交互展示与资源管理另需设计 |

当前优先方案已确定为本机 Playwright，浏览器扩展保留为其他部署形态的参考。远程后端创建的窗口出现在部署机器，无法自动成为用户电脑上的窗口；首版聚焦有桌面会话的本机部署。Go 本身只改变后端实现语言，不会赋予网页浏览器扩展权限。

## 5. 建议流程与验证重点

```text
管理器识别 110200，保留目标站点和账号
  → 打开允许域名内的浏览器上下文
  → 必要时由用户参与原站验证
  → PAT 分支按目标凭据提交 / 会话分支先核对登录身份
  → 检查签到业务结果，结果不明先只读核对
  → 按站点、账号身份和日期同步回管理器
  → 清理本次临时资源，保留成功记录
```

应验证的场景包括：浏览器已登录另一个账号、没有登录态但持有有效 PAT、Cookie 账号、验证超时、用户关闭窗口、原站已经签到、上游已执行但响应丢失、同步失败，以及多个账号任务相互隔离。

PAT 不放入地址栏和跳转 URL。账号身份不能只按显示名或站点域名判断。验证结果按一次性证明使用；请求结果未知时先核对，不自动重放。浏览器任务的交互阶段与签到状态枚举分开，领域语义按 [CONTEXT.md](../../CONTEXT.md)。

本调研支持“在原站完成验证和签到”的技术方向，用户随后选择了 Playwright 作为优先承载方式。当前仍没有本项目原型、实际站点成功率或耗时数据；方案已采纳不代表已验证实现。实施需要单独进入开发阶段。

## 6. 源码依据

- [New API provider：直接请求、回退与状态核对](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/services/checkin/autoCheckin/providers/newApi.ts)
- [临时窗口池：原站上下文、消息调度与请求](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/entrypoints/background/tempWindowPool.ts)
- [Turnstile guard：控件唤起与结果等待](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/entrypoints/content/messageHandlers/utils/turnstileGuard.ts)
- [自动签到使用说明](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/docs/docs/auto-checkin.md)
- [浏览器扩展权限配置](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/wxt.config.ts#L24)
- [PAT 与 Cookie 的请求选项](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/services/checkin/autoCheckin/providers/newApi.ts#L444)
- [临时请求层的 Cookie 隔离](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/entrypoints/background/tempWindowPool.ts#L273)
- [原站验证结果与同源请求消息链](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/entrypoints/background/tempWindowPool.ts#L1941)
- [同源 fetch 与 origin 核对](https://github.com/qixing-jk/all-api-hub/blob/4971d1ea1ea93617846d10d3ae2bde464faedaaf/src/entrypoints/content/messageHandlers/handlers/tempWindowFetch.ts#L56)
