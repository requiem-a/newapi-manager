# R02 报告：统一缓存归属（修复 S01 跨账号明文 key 泄漏）

- 批次：R02（先于 R03，两批共同修改 `backend/services/keys.py`，顺序执行）
- 日期：2026-09-28
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交的 PY-00..PY-08 候选即被测对象）
- Python：`.venv/Scripts/python.exe` = 3.12.11（pytest 9.0.2，ruff 0.14.14）
- 运行器：`docs/reviews/remediation-tools/run_python.py` **当时仍不存在**（R01 未交付），故按手册允许的替代路径使用 venv 直接运行，并显式传虚构 `AUTH_USERNAME` / `AUTH_PASSWORD` / `NEWAPI_DATA_DIR` / `MIHOMO_CONFIG`；`tests/conftest.py` 的离线网络守卫（socket/DNS/curl_cffi/SMTP 出口拦截）在收集期即生效。

## 1. 范围

按手册 §R02.1—R02.7 逐项实施：

- 新增内部不可变归属快照 `CacheOwner`（不是新的 HTTP 字段）；
- 会话绑定 `login_binding` + 随机 `session_epoch`（R02.3）；
- 明文/列表缓存统一为一组方法（R02.4）；
- 写成功后先持久化失效再刷新（R02.5）；
- 磁盘 v2 envelope、旧格式整体失效（R02.6）；
- 在途复核（每个 await 后、写回前、最终输出前）；
- 新增 `tests/test_remediation_cache_identity.py`（K01—K12）并迁移既有测试的缓存键断言。

## 2. 改动文件

| 文件 | 改动 |
| --- | --- |
| `backend/services/keys.py` | 主体：`CacheOwner`、`owner_for_ref`、`_config_snapshot`、`_recheck_located`、`_flow_state`、`get/put_list`、`get/put_value`、`invalidate_owner/key/list`、`advance_cache_epoch`、`config_revision`/`bump_config_revision`/`invalidate_scope`、`KeyCacheStore` v2 envelope + `persist_failed`、`_agentrouter_session` binding 校验、`reveal_key_values` guard、`list_account_keys` 复核、`keys_create`/`keys_delete` 顺序、`_MihomoSwitcherBase._select`/`restore`（R03 同文件） |
| `balance_server.py` | 仅接线（最小改动）：`save_token_accounts`/`save_login_accounts`/`save_config`/`save_renewed_sessions`/`post_site_accounts`/`save_sites` 在**保存成功**后推进 revision 并定向失效；`save_agentrouter_sessions` 落 v2 envelope |
| `tests/test_keys.py` | 迁移旧 `ref|名字`/`ref:id` 键断言 → 归属断言；新增「按归属隔离」「旧格式整条忽略」用例 |
| `tests/test_py04_keys_service.py` | 同上迁移；fixture 增加 `reset_owner_registry()` |
| `tests/test_py03_upstream_resources.py` | session 缓存条目迁移到 v2（`session_entry` 帮助函数）；导入顺序 |
| `tests/test_usage.py` | 无需改动（走真实落盘/恢复路径） |
| `tests/test_remediation_cache_identity.py` | **新增**（K01—K12 + 归属快照规则） |

## 3. 需求逐条对应（引用原文 + 实施方式）

**R02.2 归属快照**
> 「拟新增 `CacheOwner`，只授权复用当前本地解析和请求上下文一致的缓存」

- 字段：`schema_version/family/site_key/endpoint/auth_kind/principal/user_header/credential_tag/quota_per_unit/session_epoch`，`dataclass(frozen=True)`；固定 JSON 键序 `_OWNER_FIELD_ORDER`，digest = SHA-256（固定数组序），**不用 Python `hash`、不做字符串拼接**。
- `auth_kind` 取账号**声明**（PAT/cookie/password），不凭 `Bearer`/`sk-` 前缀推断；`principal`：PAT=`user_id`、Cookie=`api_user`、账密=已匹配会话的 `user_id`。
- `credential_tag`：PAT/通用 token 用 `SHA-256(['keys-credential',1,'pat',token])`；Cookie 用排序后的 `[[k,v],...]`；WAF cookie 不参与（它不在账号 cookie 里）。
- 账密 owner 只引用已通过来源校验的 `session_epoch`，`credential_tag='session-epoch:<epoch>'`，密码匹配标记不复制进 owner。
- 「身份来源不足时拒绝复用」：`_owner_for_located` 在 endpoint 无法规范化、user_header 缺失、账密无 epoch 时返回 `None`，调用方按不复用处理。

> 「会话缓存另存 login_binding：对 `["agentrouter-login-binding",1,effective_domain,login_path,username,password]` 以 UTF-8、JSON紧凑数组编码计算 SHA-256」

- `agentrouter_login_binding()` 逐字实现；端点来自实际登录配置 `AGENTROUTER_ORG_CONFIG`；`username/password` 不 trim、不折叠大小写（有专门用例）。
- 与 cookies 同文件保存，沿用现有凭据/会话文件保护；不进 HTTP/日志/报告；不新增秘密文件。报告**不声称**已消除该匹配值的离线猜测性质（无独立持久秘密）。

> 「明文键为 `(owner_digest, key_id)`，列表按 owner_digest」

- 明文键 `f'{digest}:{key_id}'`；列表 `items[digest]`。展示信息 `ref/name/provider` 与 owner 分开，命中后按当前上下文重建（K10 改名用例覆盖）。

**R02.3 先防止同名会话误绑定**
> 「先比较 endpoint/login_path/username/password 的持久 login_binding 和有效期，再接受 cookies/user_id」

- `_session_entry_usable()` 要求：版本=2、`login_binding` 是字符串且等于当前绑定、`session_epoch` 非空、cookies 是 dict、user_id 非空、未过期；不满足即 pop 并走既有登录流程。`force=True` 同样先过绑定。
- 登录 `await` 返回后 `_recheck_located` 重查配置再建 KeyCtx；另加 `ContextVar` 身份守卫，在**保存会话前**再查一次（覆盖注入的 `login_session` 与模块实现两条路径）。
- 不给 PAT 加登录；登录次数/重试边界未变（既有 PY03D 用例全过）。
- 会话缓存与 keys_cache **分别**校验版本与归属。

**R02.4 一组缓存方法**
> 「集中提供 `get/put_list(owner)`、`get/put_value(owner, key_id)`、`invalidate_owner(owner)`、`invalidate_key(owner, key_id)`…不能保留 `ref:id`/`ref|name` 旁路」

- 已集中；`_store_cache` 与 `keys_list_cache_items` 已删除，`list_account_keys`/`_reveal_accounts`/`_keys_cache_store_if_complete`/create/delete 全部走这组方法。
- 「列表成品的 keys[].key 同样按完整秘密保护」：列表缓存 v2 条目按 owner 键控；旧脱敏列表命中后仍**按当前 owner** 重新补取并回写，不直接补明文到旧条目。
- 「refresh=True 绕过列表，仍只复用同 owner 的已知明文」：K01 验证 refresh 只多一次 GET，明文复用；`get_value` 明确拒绝含 `*` 的脱敏值。
- 「开始时保存不可变账号配置快照、本地配置 revision 和该 owner 的内存 cache_epoch…复核只用 ref.locate、当前配置快照/revision 和已绑定 session_epoch」：`_flow_state` 只做这三件事，**不**调用 `resolve_key_ctx`/登录/WAF。
- 「账号删除/换身份/凭据变化时丢弃旧上下文结果…返回不含密钥的『账号配置已变化，请刷新后重试』」：`IDENTITY_CHANGED_MESSAGE`，不重放写操作。
- 「批量逐账号核对」：`keys_list` 在 `_reveal_accounts` 之后逐账号复核并替换结果，不把 Alice 的结果标成 Bob。
- 「配置保存成功才增加相关 revision、定向失效旧 owner」：`save_*` 成功后 `bump_config_revision` + `invalidate_scope`；失败不调用。
- 「load/reset 就地更新权威容器」：`KeyCacheStore.load/reset` 就地，`bs._keys_list_cache` 恒为同一对象（既有 PY04C 断言保留）。
- 「cache_epoch…create/delete 确认成功后先推进…旧 epoch 在途不得输出或写回」：`advance_cache_epoch` + `_flow_state` 的 `FLOW_STALE_EPOCH`（K11 迟到旧 GET 用例覆盖）。

**R02.5 写成功后先持久化失效再刷新**
- create：`advance_cache_epoch` → `invalidate_list`（落盘）→ refresh；其他已知明文保留。
- delete：`advance_cache_epoch` → `invalidate_key` → `invalidate_list`（落盘）→ refresh。
- refresh 失败不复活旧列表（K08：重启后仍不复活）；上游明确拒绝时缓存不变（K09）；写响应不确定沿原错误契约，不自动重放（K12 断言写请求只 1 次）。
- 「失效落盘失败须留明确诊断、本进程拒绝命中」：`KeyCacheStore.persist_failed` + `INVALIDATION_PERSIST_FAILED_MESSAGE` 写进该账号 `warning`；K09 覆盖。
- 「保留现有顶层 `success:true`；…只使嵌套 `account.success:false`」：K12 覆盖（含「不新增写请求」）。
- 「单纯 keys_list 的过期结果按其原单账号错误形状返回」：K12 断言键集合恰为 `{ref,name,provider,success,error}`。

**R02.6 旧格式明确失效**
- `keys_cache.json` → `{"version":2,"entries":{digest:{'ts','owner','result'}}}`；加载检查版本/结构/TTL/归属（索引与 owner 摘要矛盾即未命中）；旧 `ref|name` 整条忽略（K07）。
- 会话条目 v2（`version/entries`，条目含 binding+epoch）；旧格式一次性整体失效（K07「重建一次不反复重登」）。
- 只改可重建内部缓存；账号/站点/设置/签到/用量格式未动。回退说明见 §7。

**R02.7 测试**：K01—K12 全部实现，见 §5。

## 4. 测试迁移表

| 原断言 | 迁移后 | 理由 |
| --- | --- | --- |
| `bs._keys_list_cache['site:x:0\|acc']` 直接读写 | `keys_service.get_list(owner)` / `put_list(owner, ...)` | 缓存键已改为归属摘要（R02.6 要求旧键整条忽略） |
| `bs._key_value_cache['site:x:0:5']` | `keys_service.get_value/put_value(owner, 5)` | 同上 |
| `set(bs._keys_list_cache) == {'site:x:0\|acc', 'site:x:0\|别的账号'}` | 「同名不同身份两条归属、同身份命中」 | 旧断言把不安全的键名当契约 |
| 预置旧 `ref\|name` 脱敏条目测「自动补全」 | 预置 **v2 条目**（owner+ts+result）测同一行为 | 旧条目按 R02.6 必须整条忽略；补全行为仍在，改在新格式上验证 |
| `disk == bs._keys_list_cache` | `disk['version']==2 and disk['entries']==items` | 落盘改为 envelope |
| PY03D session 条目 `{'cookies','user_id','expires'}` | `session_entry(...)`（含 binding+epoch） | R02.3 要求先校验绑定再复用 |
| `assert 'site:x:0:5' not in _key_value_cache` | 「B 的同 ID 明文/列表条目未被触碰」 | 删除后 refresh 会按当前上游重新取回（基线行为），原断言口径过强 |

未删除任何失败业务断言；仅上述键形状断言按新契约迁移。

## 5. 命令、退出码与结果

cwd 均为工作树根；环境：`AUTH_USERNAME=x AUTH_PASSWORD=y NEWAPI_DATA_DIR=<case> MIHOMO_CONFIG=<case>/mihomo.yaml`（全部虚构）。
完整 stdout/stderr 存于 `C:/Users/ytz/.codex/remediation/20260928/commands/`。

| 命令（python = `.venv/Scripts/python.exe`，3.12.11） | 退出码 | 结果 | 输出文件 |
| --- | --- | --- | --- |
| `python -m pytest tests/test_remediation_cache_identity.py -q` | 0 | 29 passed | `commands/test_remediation_cache_identity.txt` |
| `python -m pytest tests/test_keys.py -q` | 0 | 41 passed | `commands/test_keys.txt` |
| `python -m pytest tests/test_py04_keys_service.py -q` | 0 | 44 passed | `commands/test_py04_keys_service.txt` |
| `python -m pytest tests/test_py03_upstream_resources.py -q` | 0 | 23 passed | `commands/test_py03_upstream_resources.txt` |
| `python -m pytest tests/test_anyrouter_block.py -q` | 0 | 23 passed | `commands/test_anyrouter_block.txt` |
| `python -m pytest tests/ -q --ignore=tests/test_waf.py` | 0 | **567 passed**（含 R03 新增） | `commands/final-full-pytest.txt` |
| `python -m ruff check --no-fix backend/ balance_server.py` | 0 | All checks passed | `commands/final-ruff-product.txt` |
| `python -m ruff check --no-fix tests/` | 0 | All checks passed | `commands/final-ruff-tests.txt` |
| **批前复现**：`cd <pre-fix 副本>; python -m pytest tests/test_zz_probe_cache_identity_leak.py -q` | **1** | 泄漏复现：`cross_identity_secret_leak=true`，Bob 零上游拿到 Alice 明文 | `commands/r02-probe-prefix.txt` |
| **批后**：同探针（工作树） | 0 | 1 passed，Bob 明文 + 请求属 Bob | `commands/r02-probe-postfix.txt` |

批前探针输出（节选）：
`{"first_secret": "FICT-ALICE-PROBE-...", "second_secret": "FICT-ALICE-PROBE-...", "second_name": "bob", "cross_identity_secret_leak": true}`

未执行项：`tests/test_waf.py`（手工网络脚本，按项目配置默认排除，保持排除）。

## 6. K 用例对照（全部通过）

| 用例 | 关键断言（实际内容/归属/计数/重启） |
| --- | --- |
| K01 正常复用 | 首次 GET+batch；第二次增量 0；refresh 只多一次 GET，batch 不增加 |
| K02 位置变化 | 删除 Alice 后 Bob 占同 ref：响应不含 Alice 明文、请求 uid=202、无缓存命中；重排同理 |
| K03 同名换身份 | `user_id`/`access_token`/`auth` 三种变化：列表/明文/refresh 都取 Bob，旧条目未命中 |
| K04 站点变化 | 改 domain/用户头 → 不命中；额度单位 1000000→500000 时换算为 1.0（不回传旧单位）；不同站点 id 不共享 |
| K05 会话来源 | 真实 `_agentrouter_session`：改密码必须重登并换 epoch；未改时同进程与重启都命中、登录数不增、epoch 不变；login_path 变化也触发重登 |
| K06 在途 | 屏障暂停 GET → 换身份 → 放行：响应为 `账号配置已变化…`、内存/磁盘都无 Alice 数据 |
| K07 读盘 | 旧完整/旧脱敏列表都不命中；新格式重启命中；旧 session 重建一次后不反复重登 |
| K08 变更 | delete 成功 + refresh 500 → 重启不复活；create 成功 + refresh 失败 → 旧列表不命中 |
| K09 失败隔离 | 写失败 A/B 缓存不变；删 A 同 ID 不删 B；写盘失败有明确诊断且本进程拒绝命中 |
| K10 边界 | 改名返回当前展示名且仍命中；disabled 过滤口径不变；load/reset 单 owner 同一对象 |
| K11 迟到重列 | 暂停旧 GET → delete 成功 + refresh 500 → 放行：响应/内存/磁盘都不复活已删 key |
| K12 写成功后变化 | 顶层 `success:true`、`account.success:false` 且无旧 keys、写请求仍只有 1 次；keys_list 过期结果按原单账号形状 |

## 7. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R02/`（含批前实际内容）
- `backend/services/keys.py`、`balance_server.py`、`tests/test_keys.py`、`tests/test_py04_keys_service.py`、`tests/test_py03_upstream_resources.py`、`tests/test_usage.py`
- 清单（相对路径 / 字节数 / SHA-256）见 `rollback/R02/MANIFEST.json`。
- 回退前须在**隔离副本**清空不兼容的 `keys_cache.json` 与 `agentrouter_sessions.json`；清空不等于旧代码已修好（S01 仍在，限制见 R07）。

## 8. 未满足 / 边界

1. R01 运行器 `docs/reviews/remediation-tools/run_python.py` 在本次执行时仍不存在，因此**未**使用它；已按手册允许的替代路径（venv + 显式虚构环境）执行，并在本报告与命令文件中记录。守卫为 `tests/conftest.py` 的进程内网络拦截（非 R01 的独立子进程守卫）。
2. 未访问真实站点/代理/邮件/8003；全部数据为虚构临时目录。
3. `login_binding` 的离线猜测性质**未消除**（无独立持久秘密），报告不声称已消除。
4. 无法观测的外部「同值修改」不做假设；revision 只覆盖本进程可观测的保存成功路径，读取时仍比较磁盘解析身份。
