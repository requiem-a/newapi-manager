# R10：密钥代次贯穿（F01）

- 日期：2026-10-01；前置：R09
- 依据：修复执行方案 §4（R10）、独立复验 §2 F01

## 范围

`backend/services/keys.py` 与新增 `tests/test_r10_epoch_threading.py`；未改其它产品文件。

## 已确认事实（修复前）

`_reveal_accounts_impl` 的每个 `_one` 在开始时重新采样 `_cache_epoch`，因此等待轮换/补取锁期间发生的 delete 所推进的新代次被旧列表拿到：旧列表补取后写回内存与磁盘，下一次列表请求 `cached=true` 返回已删除的 key7。独立复验给出完整时序（`ids=[8]`、`deleted_key_resurrected=true`）。

## 变更

1. `_keys_cache_store_if_complete` 的 `start_epoch` 改为**必传**，删除重采样后门。
2. `_reveal_accounts` / `_reveal_accounts_impl` 的 pairs 改为三元组，把 `_keys_list_impl` 在**首次列表读取前**捕获的快照贯穿补取、等锁、换出口重试、写回与最终输出。
3. 新增 `_drop_stale_pending`：await 之后按各账号自己的快照做纯定位复核（只调 `_flow_state`），只丢旧代次自己的结果并就地替换成既有单账号失败形状；不失效、不清除其它代次的缓存。
4. create/delete 未改：仍在确认成功后先推进代次+失效落盘，再以新代次 refresh。

## 验证

- 修复前：新测试 (a) 失败（`keys_cache.items` 含 key7；`deleted_key_resurrected=true`）。
- 修复后：新文件 12 passed（连跑 3 次稳定）；`test_keys / test_py04_keys_service / test_remediation_cache_identity / test_remediation_exit_contract / test_py03_upstream_resources` 共 156 passed；Ruff 干净。
- 反证：把三个函数还原为修复前逐字实现后重跑同一测试文件 → 5 failed / 7 passed，证明用例确实以旧缺陷行为为靶。
- 独立复验：原 `keys-epoch-probe.py` 在修复后源码上，正确行为断言通过（`deleted_key_on_disk=false`、`deleted_key_resurrected=false`）。

## 未验证

真实上游与真实 mihomo 轮换未跑；(h) 只断言「已删明文不复活 + 诊断存在」，**不声称重启安全**。
