# Go 工作树功能与提交记录

日期：2026-11-27。分支：`codex/go-management-readiness`。基线：生产切换提交 `cf5aa69`。

## 工作树中已有的成果

- 2026-11-06 的 `2625038` 完成 Go 管理后端和数据隔离/迁移保护，保留既有 JSON 格式。
- 2026-11-07 的 `cf5aa69` 将 Go 容器切换到本机生产入口 `127.0.0.1:8003`。部署验证和备份见 [生产部署报告](../20261107-deployment/report.md)。
- 其后的工作树改动补齐签到结果判定与版本化脚本登记、Sub2API/Hubway 站点管理、New API 图形验证码逐账号确认、本地 OCR 候选回填、模型和分组价格读取，以及前端缓存和错误恢复。

## 本次提交范围

将上述 Go、React/TypeScript、OCR、回归测试、ADR 与实现报告作为一组后续工作提交。四份来自真实站点的临时价格响应 `live-abin.json`、`live-chatflows.json`、`live-huihuiyun.json`、`live-kktoken.json` 保留在本机，不纳入代码提交。生产部署目录中的用户数据和运行配置不属于此提交。

## 验证

- `go test -race -p 1 -count=1 ./...`：18 个包通过。此前全并发检查同时触发 ThreadSanitizer 内存分配失败和一条调度时序测试失败；降低并发后重跑全量通过。
- `go vet -p 1 ./...`：通过。
- `pnpm run build`：通过，保留现有 Vite 配置和大 chunk 警告。
- `pnpm run lint`：无错误，保留 badge/button 的两个 Fast Refresh 警告。
- `node --test tests/test_frontend_*.mjs`：26/26 通过。
- OCR 服务 unittest：3/3 通过。OCR 评估集 12 张图片中 10 张生成正确候选，9 张自动标记 recognized，1 张 needs_review，2 张未提供候选。

本次未重新运行 OCR 浏览器端 Playwright 验收，因为当前 OCR 虚拟环境未安装 Playwright；该流程已有 2026-11-09 的独立验证报告。本提交仅保存到 Go 开发分支，没有重新构建或部署 Docker 生产服务。
