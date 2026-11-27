# 模型价格、分组价格与停用栏目

日期：2026-11-08。已按用户“直接使用、使用中发现问题”的持续授权更新本机服务 `http://127.0.0.1:8003/sites`。镜像：`newapi-manager:site-pricing-20261108`，ID `sha256:c7d0b7d2733ca0c0c4104e4b7531ab2437bcde27f9a1ccc16db9dc2c74395890`。

## 交付

- 停用站点移到站点中心最下方“已停用站点（N）”栏目，默认折叠。展开后可恢复；恢复后进入对应公益/付费分区。停用对象不请求价格或上游状态。
- 启用站点新增“模型 / 分组价格”面板，按需读取，支持公开/账号报价、分组筛选、模型搜索、50 条分页和手机表格横向滚动。
- 同行展示模型基础价、分组倍率和分组价。按输入/输出/缓存读取/缓存写入及按次/图片分别列出，补充缓存 1h、音频等已提供指标。
- 本管理器 `GET /api/site/{id}/pricing?ref=site:{id}:{index}`；省略 ref 时不登录上游。ref 必须属于本站且账号启用，返回前复核站点及身份；响应 `Cache-Control: no-store`。面板关闭后不保留价格查询缓存。
- 原数据与 8 个站点保留，既有账号和自动签到开关不变。

术语与计价口径以 [CONTEXT.md](../../../../CONTEXT.md) 为准。

## 协议来源与计算

New API 固定源码：`QuantumNous/new-api@48a6c87f9e7757fdc58e5be9bcb4f8281ad0dfd0`，`controller/pricing.go`、`model/pricing.go`、`web/src/features/pricing/lib/price.ts`。读取 `/api/pricing` 的模型、可用分组和倍率。普通 token 输入基础价为 `model_ratio × 2` USD/百万 token，输出乘 `completion_ratio`，缓存指标分别乘对应倍率；按次模型使用 `model_price`，不套用 token 换算。应用已选分组倍率后得到分组价。无法解释的动态计费明确提示查看原站。

Sub2API 固定源码：`Wei-Shaw/sub2api@6b4b37db43443b5e88e424fe3c69602cc3810dfb`，`frontend/src/api/modelPlaza.ts`、`channels.ts`、`groups.ts`、`components/modelPlaza/PlazaModelPricingTable.vue`。优先 `/api/v1/model-plaza`；选择有效账号后，404/405 可回退 `/api/v1/channels/available` 与 `/api/v1/groups/rates`。按 token 的站点单价乘 1,000,000 转为百万 token 单位，再乘用户专属倍率或默认倍率。保留上游阶梯和分时窗口；图片/视频独立倍率按已声明配置覆盖通用倍率。高峰和推理强度额外倍率在备注中提示，标准价不冒充这些条件下的最终扣费。

只使用站点公布的收费价格，不用官方参考价替代缺失的站点价格。没有假设“缺失=0”，也没有把账号专属报价自动当成公开报价。

## 验证

- 上游与 server 包 `go test -race -p 1` 通过；`go vet -p 1 ./...` 通过。
- 新增价格测试：New API 分组/按次/缺失/零值、Sub2API 专属倍率/阶梯/图片独立倍率/分时、匿名不访问私有回退、同站账号限制、停用不请求、只读方法及响应是单一 JSON。
- TypeScript、Vite、10 组前端回归、旧页面 30 项回归通过；新增面板 lint 0。原站点页与账号页已有 lint 项与基线一致，无新增。
- [19 项离线浏览器检查](pricing-browser-smoke.json)通过：折叠、启用/停用位置移动、无提前价格请求、模型过滤、手机表格、登录报价以及此前管理/签到流程。
- 验收发现价格路由写完响应后继续进入 404，已增加 return 并添加完整 JSON 校验回归。首次离线测试出现一次连接重置，复跑后未再出现，不能算作通过证据。
- [生产浏览器](production-browser.json)：GoRouter 默认折叠；abin 可选择福利分组，`deepseek-v4-flash` 输入分组价 0.13 USD/百万 token，与原价 2 × 倍率 0.065 一致；0 页面异常。
- 截图：[桌面价格](model-pricing.png)、[手机价格](model-pricing-mobile.png)、[停用栏目](disabled-sites.png)。生产截图留在本地部署目录。

## 实站结果

| 站点 | 只读核验 |
| --- | --- |
| abin | 公开模型广场读取成功，11 个分组、97 条模型×分组记录（不是 97 个去重模型）；含长上下文阶梯与按次/图片模型 |
| kktoken | 所选账号价格接口成功，默认分组倍率 1；上游 `data` 为空，界面保留分组并提示无模型 |
| 慧慧云 | 公开接口 HTTP 401；需先添加有效账号 |
| ChatflowsAI | 公开接口 HTTP 404；账号尚未配置，私有渠道回退未实站验证 |
| TaBiAI / seekai | 当次请求分别 EOF / HTTP 526；界面显示读取错误 |

摘要见 `live-*.json`。没有新增真实上游调用密钥、执行签到或更改上游计价。

## 备份

切换前通过 Windows 原生工具停止服务后 backup + verify：`C:/Users/ytz/.local/share/newapi-manager/docker/backups/before-pricing-20261108-152936`，17 文件、22,715 字节。清单哈希 `77c27723dee8bc357e54040279c5d4126414351909f8ea7f9f34011b0b052ced`。详见 [部署摘要](deployment.json)。运行配置仍位于原 `runtime.env`，原版本镜像保留。
