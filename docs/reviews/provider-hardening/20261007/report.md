# Provider 接线、缓存隔离与签到判定交付审计

日期：2026-10-07。状态：开发完成，独立审计与全量隔离回归通过。

## 授权与范围

承接会话 `01a11211-2d19-7463-9c09-08016d750bae` 的“多开子智能体完成开发，并完成审计”。本轮落实该会话提出的 provider 接线加固、app 缓存隔离、凭据/状态术语与协议边界文档；同时修复核实成立的签到成功误报。由实现、文档、独立审计三个子智能体并行参与，主智能体复核并整合。

没有启动 Go、SQLite、新站点协议、OCR、Playwright 原站任务或账号导出改造；参考报告中的能力列表仍不是逐项需求。

## 实现结果

1. **装配时核对 provider 接线。** 比较上游装配器实际导入的 provider 模块与显式上下文清单，检测遗漏、额外项、错误上下文和实例复用；先验证整组依赖，再写入，避免半组接线。`build_runtime` 在业务服务装配之前执行校验。核对范围是已导入模块，不是目录扫描或插件发现。
2. **隔离 app 的 WAF/Turnstile 缓存。** 显式 app 持有独立缓存与 WAF singleflight 锁，同 app 内各 provider 共用缓存。运行时进入/退出绑定低层 `ContextVar`，嵌套调用、异步任务及真实 lease worker 都能继承并恢复正确缓存。默认入口保留兼容缓存对象；未引入模块克隆或每 app 自定义传输 hook API。Session 仍按原有租约 scope 隔离。缓存按 TTL 失效，可在同 app 的后续 lifespan 中复用。
3. **收紧签到成功证据。** POST 仅接受布尔 `success: true` 为新成功；已知旧协议的 `success: false` 加完整“今日已签到”文案兼容为 `already`。含“已签”的未知/失败文案不再冒充成功，Turnstile 错误优先于文案兼容判定。非对象响应与非字符串文案不再因解析路径异常触发再次提交。GET 签到核对同样只接受布尔真值，防止字符串 `"false"` 被同步流程写成已签到。未把 GET 的结构化字段猜测为 POST 协议，也未扩大无验证令牌时的原有传输重试策略。
4. **同步领域文档。** [CONTEXT.md](../../../../CONTEXT.md) 补齐尚未实现的签到专用凭据分类、账号 JSON 与调用密钥复制的差异，以及批次 `done` 和签到成功的不同口径；[ADR 0007](../../../adr/0007-provider-protocol-boundaries.md) 明确已支持的配置差异与 provider 协议流程边界。

## 验证与独立审计

新增 16 项 provider 装配/隔离测试与 20 项签到判定测试。POST 的 15 个新增场景修复前全部失败；GET 的 5 个场景修复前 4 失败、1 通过。修复后定向回归通过。

| 检查 | 结果 |
| --- | --- |
| 纯源码副本全量 pytest，R01 文件/网络/子进程守卫 | **791 passed**，110.45 秒；overall/guard pass |
| Ruff：`balance_server.py`、`backend`、`tests` | 通过 |
| `git diff --check` | 通过 |
| 9 个 `tests/*.mjs` 前端离线回归 | 全部 exit 0；旧模板测试另报 30 项通过 |
| 正式 Turnstile 路由与真实 lease worker 的跨 app 独立探针 | R01 script 模式 exit 0、overall/guard pass |
| 正式签到同步路由、状态持久化与成功保留独立探针 | R01 script 模式 exit 0、overall/guard pass |
| 两份独立探针合并执行 | R01 pytest 模式 2 passed、overall/guard pass |

主审发现初版缓存属性反向导入运行时组装层，已改为 provider 层的窄缓存绑定接口，并增加依赖方向门禁。独立审计发现 GET 核对仍接受 truthy `success`，已补齐严格布尔判定。上述问题均已修复；最终代码的独立定向审计未发现阻断问题，全量回归通过。

独立探针覆盖两个同 app ID、同站点 ID、同域名 app 各自一次上游观测；请求经过正式路由、标准组合、兼容访问器和实际线程池，只有底层 Session 使用替身。同步探针验证字符串 `"false"`、布尔 false、HTTP 503、非布尔 `checked_in_today` 均不产生假成功，响应与落盘一致，同日已确认成功不被后续核对失败降级。

独立证据：[缓存探针](evidence/provider_independent_probe.py)、[同步探针](evidence/checkin_sync_independent_probe.py)、[三次守卫结果摘要](evidence/audit-summary.json)。脚本要求导入产品前已经安装 R01 守卫，普通 Python 直接执行会拒绝；使用仓库现有 `docs/reviews/remediation-tools/run_python.py` 的 `script` 模式，在无 `.env` 的纯源码副本上运行。三次均在产品导入前安装守卫，install/finish 完整，拒绝尝试为 0，源码只读。

全量证据：[执行命令](evidence/full-suite-command.json)、[输出](evidence/full-suite.log)、[守卫与测试摘要](evidence/full-suite-summary.json)、[源码清单](evidence/source-manifest.json)、[工作树与审计版本核对](evidence/source-verification.json)。最终副本 `source-final-2` 包含 181 个白名单文件，全部与交付工作树 SHA-256 一致；14 个 Python 子进程均有守卫记录，15 次 install/finish 完整，拒绝尝试为 0，未放行真实网络或服务监听。事件循环自用的 socketpair 单独登记，不属于服务监听。独立探针所用 `source-final` 与最终版本仅有五个文件的注释/说明字符串差异；移除 docstring 后 AST 完全相同，最终全量使用包含这些说明修订的版本。

## 环境与未验证边界

工作树存在本机 `.env`，旧测试中的四个“仓库根不得存在 .env”断言不适合直接在此工作树验收。本轮不改这些断言，也不移动或删除该文件；使用不含 `.env`、业务 JSON、缓存或账号数据的源码白名单副本执行全量测试。bundled CPython 3.12.14 配合临时 venv，通过该临时环境的 `.pth` 只读使用现有项目依赖，无下载或依赖升级。

首轮隔离运行出现 31 个失败及对应 teardown 错误：R01 工具默认生成的虚构 Mihomo 配置使未配置替身的密钥测试探测控制器，随后被测试网络守卫拦截。通过 runner 现有 `--env MIHOMO_CONFIG=<case 内不存在的虚构文件>` 禁用该环境能力后，同一源码的两个相关文件 77 项全部通过。产品、测试断言与守卫均未因此修改；最终全量采用这一显式环境。

早期独立探针在工作树默认入口执行时未安装文件守卫，环境变量并不能证明默认配置边界未间接读取 `.env`；这些执行不作为隔离验收证据，最终以纯源码副本内有守卫的复跑记录为准。

未验证真实站点、真实代理、真实邮件投递或用户的 8003 服务；没有更换凭据、执行真实签到或启动常驻服务。本报告和证据与本轮源码一并提交。
