# 本地验证码 OCR 接入

日期：2026-11-09。分支 `codex/go-management-readiness`，基于 HEAD `cf5aa69` 及已有未提交改动继续实施。未提交、未部署生产。

## 结果

已接入 `ddddocr 1.5.6 + ONNX Runtime` 本地 CPU 服务，加入 RGB 最小通道增强。Go 获取挑战后调用 OCR，将识别候选返回给现有验证码弹窗；用户核对、修改后明确提交。未识别、低置信、服务故障和未启用都有明确提示及手动路径。

OCR 服务仅接收图片，独立服务密钥不等于 PAT 或管理器登录令牌；不接收站点或账号资料，不记录图片/答案。限制请求体、图片格式/尺寸、推理并发；Go 超时、禁止代理/重定向、响应校验、身份/日期/挑战绑定保留。识别耗时不延长验证码有效期。

Windows 启动脚本会创建独立虚拟环境、安装固定依赖、生成私有共享密钥并隐藏启动服务。Go 通过 `CAPTCHA_OCR_URL/CAPTCHA_OCR_TOKEN` 显式启用。另交付独立 Dockerfile 与 Compose，主 Go 镜像保持原样。详见 [启动说明](../../../../ocr-service/README.md) 和 [ADR 0012](../../../adr/0012-local-captcha-ocr.md)。

## 识别效果

12 张真实图片人工标注：10 张给出正确候选（9 张 recognized，1 张 needs_review），2 张拒绝提供候选。recognized 在这批样本中无错误。该样本参与预处理选择，仅作开发回归，不能外推生产准确率；模型分数也不是准确率。

[逐样本结果](evaluation.json)；原始图片、标签及来源位于 [fixtures](../../../../ocr-service/fixtures/README.md)。单图两次 CPU 推理约 31—109 ms（本机本次测量，不含上游取图和 HTTP）。

## 验证

- Go race：18 包、300 条测试/子例通过，2 条既有跳过。首次全量中 `auditprobe` 的 GCC 链接因内存不足失败；停止本轮 OCR 测试进程后单独补跑通过，其他包全量通过。最后日期绑定与配置校验修改又通过 checkin/captchaocr race。`go vet`、`go build` 通过。
- 19 组 Node 回归通过；新增候选合法性、大小写与故障提示覆盖。
- OCR 服务 3 组 unittest 通过，覆盖图片限制、CTC 重复字符、鉴权、只收图片及繁忙降级。
- OCR 浏览器专项通过：自动回填、手动修正、换图、换账号、服务不可用、低置信、失败后不可重放、成功回填。
- [真实模型端到端](integration.json)：OCR 服务→Go 管理器→浏览器回填 `3682`→明确点击后本地上游收到一次正确 POST，0 浏览器异常。上游为本地替身，没有真实站点写操作。
- 原签到页 16 场景通过。首次浏览器启动卡住，仅清理该测试进程及其子进程后重试通过。
- TypeScript、Vite、修改文件 ESLint、PowerShell 启动脚本解析通过；启动脚本实际创建 worker 并通过鉴权健康检查。测试 worker 已停止。
- Docker 构建未完成：Docker Hub 的 `auth.docker.io` 连接失败，未取得 Python 基础镜像。未更改用户 Docker 网络设置；Windows 原生运行方案已验证。容器文件是交付配置，不能视为容器运行已通过。

## 范围

本轮识别字母数字图形验证码，不处理 Turnstile、滑块、选图题，也未改成无人值守自动签到。没有重复提交已签到的 grokking，也没有变更生产 8003 服务。此前未提交内容保留。

![OCR 自动回填](ocr-autofill.png)
