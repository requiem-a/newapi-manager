# 图形验证码 OCR

这是独立的本地 CPU 识别服务，使用 `ddddocr 1.5.6` 和 ONNX Runtime，识别 4–8 位字母数字图形验证码。它只接收 PNG 图片，不接收上游账号、PAT 或登录会话。

管理器的签到弹窗会回填候选，用户可修改后提交。Sub2API 浏览器登录可提交一次高置信度候选，低置信度只填写待核对。识别失败时仍可手动输入。OCR 不处理 Turnstile、滑块或选图题。

## Docker Compose

统一使用仓库根目录的 `compose.yaml` 和 `compose.server.yaml`，构建和环境配置见[部署说明](../README.md)。

```sh
docker compose --env-file .env -f compose.yaml -f compose.server.yaml up -d --no-build --wait
docker compose --env-file .env -f compose.yaml -f compose.server.yaml logs --tail 100 captcha-ocr
```

主服务通过容器网络访问 `http://captcha-ocr:8017`，双方使用同一个 `CAPTCHA_OCR_TOKEN`。此端口不发布到宿主。OCR 容器以 UID 10001 运行，内存限制为 512 MiB，模型依赖不会进入 Go 主镜像。

只构建 OCR 镜像：

```sh
docker build -t api-manager-ocr:local ocr-service
```

## Windows 本地运行

需要 Python 3.11+，在仓库根目录执行：

```powershell
./scripts/start-captcha-ocr.ps1
```

脚本创建独立虚拟环境、安装依赖并启动后台服务。生成的配置保存在 `%LOCALAPPDATA%/api-manager/captcha-ocr/ocr.env`。将其中两项设置到启动 Go 的终端：

- `CAPTCHA_OCR_URL=http://127.0.0.1:8017`
- `CAPTCHA_OCR_TOKEN` 为文件中的服务密钥。

Go 也接受 `-captcha-ocr-url`。未配置时使用手动输入；识别等待最长三秒。停止本地服务时使用同目录 `process-id.txt` 中的进程号，先核对它仍是该 OCR 服务。

如果 Go 在 Docker Desktop 中运行、OCR 在 Windows 上运行，Go 应使用 `http://host.docker.internal:8017`。把 URL 和密钥写进容器的 `environment`；仅写入 Compose 的变量文件不会自动传入容器。

## 请求与结果

`POST /recognize`，请求头 `Authorization: Bearer <服务密钥>`：

```json
{"image":"data:image/png;base64,..."}
```

```json
{"status":"recognized","text":"3682","confidence":0.9953,"engine":"ddddocr-1.5.6-cpu"}
```

`recognized` 表示候选满足模型评分要求，`needs_review` 表示需要核对，`unrecognized` 表示无可用候选。模型分数不是总体正确率。

图片解码后最多 1 MiB，尺寸不超过 1024×256。一次只运行一个识别请求，忙碌时返回 503；`/health` 同样需要服务密钥。服务不保存图片、答案或请求日志。

## 本地测试

在安装了 `requirements.txt` 的 Python 环境中，从仓库根目录执行：

```sh
python -B -m unittest discover -s ocr-service -p test_service.py -v
python -B ocr-service/evaluate.py
```

评估使用 `ocr-service/fixtures/` 中已过期的固定开发样本，结果直接输出到终端。它用于发现该样本集上的回归，不代表所有站点的识别准确率。

模型与库：[ddddocr（MIT）](https://github.com/sml2h3/ddddocr)、[ONNX Runtime（MIT）](https://github.com/microsoft/onnxruntime)。模型随固定依赖安装，识别请求时不下载模型。
