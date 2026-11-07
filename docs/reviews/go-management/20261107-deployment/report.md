# Go Docker 生产部署

日期：2026-11-07。状态：用户明确授权替换本机 Python 服务，Go 容器已部署并验证。

## 部署结果

访问地址保持 **http://127.0.0.1:8003**，沿用原管理器用户名和密码。容器为 `newapi-manager-manager-1`，镜像 `newapi-manager:go-20261107`，ID `sha256:9b43131f217eddd0ec3e24a70e7650a149e7ca84ece0064d79a8361daa594707`。

镜像为 Linux/amd64，大小20,051,729字节，运行用户10001:10001，只含静态Go程序、前端、CA与时区数据，没有Python。宿主仅绑定127.0.0.1:8003，容器监听8004；设置Asia/Shanghai，自动任务沿用已有站点开关，代理使用host.docker.internal:7890。Docker restart policy为unless-stopped。

切换前确认8003无监听、旧Python无运行进程、没有该项目旧容器；未停止或删除无关容器。旧Python源码与原数据保留作回退，不再是本项目运行入口。主工作区的用户文档改动未覆盖。

## 数据与部署目录

- 原数据：`C:/Users/ytz/.zcode/workspace/default/newapi-checkin-anx`
- Docker部署目录：`C:/Users/ytz/.local/share/newapi-manager/docker`
- 当前数据：部署目录下 `data/`
- 校验备份：`backups/python-before-go-20261107/`
- 独立环境备份：`backups/python-env-before-go-20261107.env`
- 运行配置：`runtime.env`；凭据不写入仓库或报告。
- 本地部署描述：`compose.yaml`，无构建依赖；管理脚本：`manage.ps1`。

迁移使用已交付newapi-data：backup → verify → restore，15个文件、21,376字节，清单SHA-256为`d70555dc175d38db1449bbf2de0234a0bd52b89c684ee00c5421c2749340a161`。迁入文件逐字节与备份一致；容器内非root用户再次verify成功。未注册的`dup_accounts.json`不属于站点数据清单，仍保留在原目录。

## 上线前修复

1. 通用账号缺省auth在仓储读取时归一为token，Cookie/Login桶保持各自协议。
2. 签到HTTP响应将内部accounts映射转换为前端要求的数组，覆盖状态、启动、确认、同步和快速签到，磁盘仍为映射。
3. 用量记录不写入空tier，已有空/非法tier在历史响应中移除，保留合法分区与前端默认归属，防止总览崩溃。

均先复现失败再修复；server/model/store/usage race回归及全量go vet通过。前端TypeScript与Vite构建成功，9组Node回归通过。镜像最终重新编译包含以上修复。

## 运行验证

- [HTTP检查](http-smoke.json)：登录、鉴权、5站点清单、历史/今日用量、健康、设置、签到状态及SPA入口通过。
- [浏览器检查](browser-smoke.json)：实际登录后打开总览、账号、签到、用量、站点、设置、密钥七页，0页面异常。
- 启用自动任务后容器重启成功，重新登录与签到页通过；恢复为原站点配置，停用GoRouter与关闭自动签到的S3AI保持原设置。
- [上游抽查](upstream-smoke.json)：kktoken余额查询成功；TaBiAI与seekai分别返回HTTP525/526，S3AI返回401。
- [旧传输对照](legacy-transport-comparison.json)：使用原curl_cffi Chrome请求方式只读查询，同样得到525、526和401；S3AI明确告知旧访问令牌已停用，需在上游安全设置生成新PAT。这些不是Go/Docker切换引入的差异。
- 三个开启自动签到的站点当前进入manual浏览器验证状态，不将其记为签到成功。未替用户执行人机验证、更新上游PAT、创建或删除调用密钥，也未发送邮件。

结构化部署摘要见 [deployment-summary.json](deployment-summary.json)。截图保存在部署目录 `checkin-deployed.png`，不进入源码仓库。

## 运维与回退

```powershell
& C:\Users\ytz\.local\share\newapi-manager\docker\manage.ps1 status
& C:\Users\ytz\.local\share\newapi-manager\docker\manage.ps1 restart
& C:\Users\ytz\.local\share\newapi-manager\docker\manage.ps1 logs
```

回退先用`manage.ps1 down`停止Go，再使用原Python程序与未改写的原数据目录启动8003。新Go期间的数据增量不会自动回写旧目录；需要保留增量时先停止Go，再用备份工具对当前data制作新备份和对账。不要让旧Python与Go同时执行同一批账号任务。

当前生产入口已切换，不代表所有上游协议和M2/M3/UX-02/SQLite已完成；这些仍按各自范围继续。
