# API Manager 更名交付

日期：2026-11-08。用户将项目对外名称确定为 **API Manager**，已更新并部署到本机 `http://127.0.0.1:8003/sites`。

## 改动

- 浏览器标题、登录页、桌面侧栏、手机顶栏与导航抽屉、页脚统一为 API Manager。
- 前端包名改为 `api-manager-frontend`，Go 未构建前端时的提示改为 API Manager。
- README、Go README 和 CONTEXT 更新项目名称与两类站点定位，记录原名。
- 新镜像为 `api-manager:20261108`。Git 仓库地址、Go module/import、可执行文件、Compose 项目名、数据目录、锁文件及备份 schema 保留兼容标识；历史报告不追溯改名。原有 8 个站点和管理登录继续可用。

## 验证

TypeScript、修改文件 ESLint、Go server 测试、构建脚本中的前端回归通过。实际浏览器确认标题、登录页、桌面品牌、手机顶栏、手机导航和页脚均显示新名称，0 页面异常；见 [浏览器结果](production-browser.json)。

镜像 ID `sha256:a5c9b93e5585487519e140361bfaf9f9996d0676ebeb075dc3b550702dc04854`，前版本和运行配置备份见 [部署摘要](deployment.json)。本次仅更名，不进行数据迁移。生产截图位于本机部署目录 `api-manager-deployed.png`。
