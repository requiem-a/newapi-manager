# R03 报告：修正出口切换布尔契约（修复 S04）

- 批次：R03（在 R02 之后执行，两批共同修改 `backend/services/keys.py`）
- 日期：2026-09-28
- 工作树 / 分支 / HEAD：同 R02 报告（`codex/python-refactor-deepseek` @ `29226ab`，未提交候选）
- Python：`.venv/Scripts/python.exe` 3.12.11
- 运行器：`docs/reviews/remediation-tools/run_python.py` 仍不存在，按替代路径执行（同 R02）

## 1. 范围与实施

按手册 §R03.1/§R03.2：

| 位置 | 约定 | 处理 |
| --- | --- | --- |
| `KeyDeps.select_node` → `keys._MihomoSwitcherBase._select` | `Awaitable[bool]` | 改为**显式布尔**：只有 `ok is True` 才算成功并置 `touched`；返回 bool。不做 `bool({})`，不做全局字符串替换 |
| `query._MihomoGroupSwitcher._api('PUT')` | `None` 失败、`{}` 可以成功 | **未改动**；`is not None` 只在 query 自己的 bool 转换处保留（有静态断言用例） |
| keys 原节点恢复 | 曾真实切换才有责任 | `restore()` 改为返回 bool；只有成功恢复才 bump 代数并清 `touched`；失败保留 `touched` 以便追踪 |

具体代码（`backend/services/keys.py`）：

```python
async def _select(self, node: str) -> bool:
    if self._deps.select_node is None:
        return False
    ok = await self._deps.select_node(node)
    if ok is True:
        self._touched = True
        return True
    return False

async def restore(self) -> bool:
    if not (self._touched and self._original):
        return False
    restored = await self._select(self._original)
    if restored:
        self._touched = False
        http.bump_exit_generation()
        return True
    return False
```

`_KeysExitRotator.next_exit()` 保留「失败后继续尝试其他候选节点」的既有行为，且只有成功选择才探测出口 IP。

## 2. 需求逐条对应（引用原文）

- 「用真实 `_KeysExitRotator`/`_select` + 假控制器响应复现；只 mock `next_exit=False` 绕过故障点，不合格」→ 所有用例都构造真实 `_KeysExitRotator`（或 `_MihomoSwitcherBase`），只替换 `_mihomo_call`/`_mihomo_controller`/`_query_egress_ip`/上游请求；**未**替换 `next_exit`。
- 「只有成功选择才设置 touched、探测出口、执行该轮代理重试」→ 「全部 False」用例断言 probes=0、proxied=0、restore PUT=0、generation delta=0。
- 「从未成功切换时不发恢复 PUT；restore 方法被 finally 调用但无操作可以」→ `_reveal_accounts` 的 `finally: await rotator.restore()` 保留；从未成功时 `restore()` 直接返回 False，无 PUT。
- 「曾成功后又失败仍须恢复最初 original；不因最后 False 清掉 touched」→ 「先成功后失败」「重复出口 IP」用例断言恢复原节点恰好一次。
- 「失败/异常按原错误形状处理；恢复失败不假报成功，最终资源责任交 R06；不增加写操作重试」→ `select` 抛错用例断言异常原样向上抛且已 touched 的恢复仍执行；`restore` 返回 False 用例断言不 bump、不报成功、`touched` 保留。
- 「keys 的代理补取用一次性 Session，成功选择本身当前不 bump」→ 专门用例断言 `_select` 成功后代数不变。
- 「保留分页/额度/限流等待/只读补取节奏」→ 用例断言 `TOKEN_PAGE_SIZE=100`、`KEYS_REVEAL_CONCURRENCY=4`、`KEYS_REVEAL_MAX_SWITCHES=6`、`KEYS_REVEAL_LIMIT_WINDOW=1200`、每轮一次只读补取、无额外 sleep。

## 3. 修复前后事件序列对照（`key_failed_rotation`，全部 PUT 失败）

批前（`pre-r03` 副本，缺陷复现；退出码 1）：
```
[["direct","GET"],["controller","GET"],["direct","POST"],
 ["controller","PUT","cand1"],["egress"],["proxied","POST"],
 ["controller","PUT","cand2"],["egress"],["controller","PUT","original"]]
proxied_retries_after_all_puts_failed=1, probes=2, restore_puts=1, generation_delta=1
```
批后（工作树；退出码 0）：
```
[["direct","GET"],["controller","GET"],["direct","POST"],
 ["controller","PUT","cand1"],["controller","PUT","cand2"]]
proxied_retries_after_all_puts_failed=0, probes=0, restore_puts=0, generation_delta=0
warning="站点限流（取密钥 20 次/20 分钟/IP）且可用出口已用尽，请 20 分钟后再试"
```
即：`False` 不再被当成功，不再多出 `egress` / 代理 POST / `PUT original`，与原基线一致。
文件：`commands/r03-sequence-prefix.txt`（批前）、`commands/r03-sequence-postfix.txt`（批后）。

## 4. 命令、退出码与结果

cwd 均为工作树根；环境为虚构值；输出目录 `C:/Users/ytz/.codex/remediation/20260928/commands/`。

| 命令 | 退出码 | 结果 | 输出 |
| --- | --- | --- | --- |
| `python -m pytest tests/test_remediation_exit_contract.py -q` | 0 | **15 passed** | `commands/test_remediation_exit_contract.txt` |
| 批前同文件（`pre-r03` 副本） | **1** | 6 failed / 9 passed（S04 复现） | `commands/r03-prefix.txt` |
| 批后同文件（`-s`，含事件序列） | 0 | 15 passed | `commands/r03-postfix.txt`、`commands/r03-sequence-postfix.txt` |
| `python -m pytest tests/test_py03_upstream_resources.py -q` | 0 | 23 passed | `commands/test_py03_upstream_resources.txt` |
| `python -m pytest tests/test_py04_keys_service.py -q` | 0 | 44 passed | `commands/test_py04_keys_service.txt` |
| `python -m pytest tests/test_keys.py -q` | 0 | 41 passed | `commands/test_keys.txt` |
| `python -m pytest tests/test_anyrouter_block.py -q` | 0 | 23 passed | `commands/test_anyrouter_block.txt` |
| `python -m pytest tests/ -q --ignore=tests/test_waf.py` | 0 | **567 passed** | `commands/final-full-pytest.txt` |
| `python -m ruff check --no-fix backend/ balance_server.py` | 0 | All checks passed | `commands/final-ruff-product.txt` |
| `python -m ruff check --no-fix tests/` | 0 | All checks passed | `commands/final-ruff-tests.txt` |

批前失败的 6 个用例（S04 证据）：
`全部False时零代理重试零探测零恢复且代数不变`、`先失败后成功_失败不计代理重试`、
`先成功后失败_仍恢复原节点`、`restore返回False不bump不假报已恢复`、
`两种返回约定不混淆`、`事件序列与基线一致_全部PUT失败`。

## 5. R03 用例结果表

| 用例 | 结果 | 关键断言 |
| --- | --- | --- |
| 全部 False | 通过 | `proxied_retries_after_all_puts_failed=0`；probes=0、proxied=0、restore PUT=0、generation delta=0 |
| 成功选择 / 补取 / 恢复 | 通过 | 先切成功再探测重试；`put_nodes=['cand1','original']`；恢复恰好一次；成功恢复 bump 一次 |
| 先失败后成功 | 通过 | 失败的 PUT 不计代理重试；成功与恢复按正常路径（`['cand1','cand2','original']`，proxied=1） |
| 先成功后失败 | 通过 | 第二轮失败不新增代理重试（proxied=1、probes=1），但确实 touched → 仍恢复一次 |
| 重复出口 IP | 通过 | 第二轮无新出口 → 不重试；仍恢复一次 |
| `select` 抛错 | 通过 | 不当成功；已 touched 的恢复仍执行；异常原样向上抛 |
| 从未成功 + 抛错 | 通过 | 不发任何恢复 PUT，代数不变 |
| 取消传播 | 通过 | `CancelledError` 继续传播；已 touched 仍恢复且 bump 一次 |
| `restore` 返回 False | 通过 | 不 bump、不报已恢复、`touched` 保留；随后成功恢复 bump 一次 |
| 选择成功本身不 bump | 通过 | 保持既有语义 |
| 两种返回约定不混淆 | 通过 | `select_node` 的 False/None 都不算成功；query 侧 `is not None` 保留 |
| 分页/节奏/熔断 | 通过 | 单页 100、常量不变、每轮一次只读补取、无额外等待、熔断窗口内零上游 |

## 6. 回退包

`C:/Users/ytz/.codex/remediation/20260928/rollback/R03/`：`backend/services/keys.py`、`balance_server.py`、`tests/test_py03_upstream_resources.py`（**含 R02**，即 R03 的批前状态）+ `MANIFEST.json`（路径/字节数/SHA-256）。
撤回 R03 时保留 R02；只把 `_select`/`restore` 恢复为 `is not None` 版本即回到已修复 R02、仍带 S04 的状态。

## 7. 未满足 / 边界

1. 同 R02：R01 运行器不存在，未使用；使用 venv + 显式虚构环境。
2. 恢复失败的**最终资源责任**（超时移交、draining/recovery_required）属 R06，本批只保证「不假报成功、责任可追踪（`touched` 保留）」。
3. 未访问真实 mihomo/上游；控制器与出口探测全部为假替身。
4. 未新增任何写操作重试。
