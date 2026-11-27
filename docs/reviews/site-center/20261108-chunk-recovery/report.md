# 更新后路由脚本失效修复

2026-11-08，用户从长期打开的标签页切换到账号/签到页时，遇到 `Failed to fetch dynamically imported module` 和 React Router 默认错误页。

确认原因：旧标签页引用的 `accounts-page-cyNAOyMy.js` 已被新构建替换，生产请求返回 404；入口 HTML 原先没有缓存策略，懒加载没有恢复机制，路由也未提供错误界面。实际旧标签 2 上复现了同类 `checkin-page-XQOXlEG8.js` 错误。当前脚本路径可用，排除管理登录、上游余额和站点凭据原因。

修复：所有路由及应用框架的懒加载在脚本/CSS 加载失败时尝试刷新当前 URL，每个标签页、每个构建最多一次；使用入口脚本的 `import.meta.url` 标识构建。成功载入其他模块不清除保护标记。浏览器存储不可用或再次失败时进入中文错误页，提供用户主动刷新按钮；普通业务异常不自动刷新。HTML 和缺失静态资源返回 `Cache-Control: no-store`，现有带哈希静态资源允许长期缓存。

验证：新增 Node 回归覆盖模块失效、同构建防循环、后续构建、普通错误及存储不可用。Go 静态资源测试先失败后通过，并完成 server 包回归。TypeScript、修改前端文件 ESLint、Vite、11 组前端 Node 回归及旧前端 30 项断言通过；Go 与 Docker 构建成功。既有 Vite 配置和大分包提示仍存在。

真实构建浏览器替身使用临时端口、虚构登录且不访问生产数据。一次缺失场景：账号脚本两次请求，第一次 404，自动刷新后账号页恢复。持续缺失场景：两次 404 后显示中文错误页，只新增一次账号文档请求，无刷新循环。`browser-recovery.json` 保存计数（favicon 请求不计页面刷新），`fixture.cjs` 是隔离测试服务器，`error-boundary.png` 为虚构数据截图。

生产部署镜像 `api-manager:20261108-chunk-recovery`，ID `sha256:d87d36543d3cf442c13805ce1976d8b53afd7d93dc6dfc7e92d175931c7a2757`。保留原容器、端口、数据、凭据、代理及自动任务。runtime.env 备份：`C:/Users/ytz/.local/share/newapi-manager/docker/backups/runtime-before-chunk-recovery-20261108-182707.env`。无数据迁移。

生产复核入口 200/no-store、新脚本 200/immutable、旧脚本 404/no-store。原报错标签刷新后恢复 S3AI 签到页，并验证签到→账号→站点中心→S3AI 签到的导航。没有执行签到或上游写操作。真实页面截图保留于部署目录 `verification/chunk-recovery-20261108/checkin-restored.png`。

限制：未加载此次修复的旧标签仍需先刷新一次；自动恢复仅针对页面模块加载失败，页面中未提交的临时表单内容不跨整页刷新保存。
