# R04-b 报告：仓储显式路径，usage/health/keys/session 缓存迁到 app 实例

- 批次：R04-b（R04 的第二个子批次；前置 R02、R03 已完成且保持）
- 日期：2026-09-28
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交的 PY-00..PY-08 + R02/R03 候选即被测对象）
- Python：`.venv/Scripts/python.exe` = 3.12.11（pytest 9.0.2，ruff 0.14.14）
- 运行器：**`docs/reviews/remediation-tools/run_python.py` 本批已存在**，所有主证据用它执行
  （`--source <副本> --data <本例根> --guard-log <日志> pytest <参数>`）；另用 venv 直接跑作对照。
  运行器默认生成的虚构 mihomo 配置带 `external-controller`，会让 keys 的取全量路径真的去读
  控制器（被 conftest 的 curl_cffi 守卫拦成失败）；R02/R03 用的是无 controller 的虚构配置。
  本批因此显式用 `--env MIHOMO_CONFIG=<本例根>/mihomo-nocontroller.yaml` 覆盖，并在报告中说明。

## 1. 范围（执行手册 §R04.3 的 R04-b 行 + R04-a §5.1）

> 「仓储显式路径，usage/health/keys/session 缓存迁到 app 实例，保留纯函数」
> 门槛证据：「两实例交错 load/reset/flush 不串；R02 保持」

本批**不做** R04-c/d/e/f：`backend/checkin.py`、`query.py`、`monitor.py`、`usage_schedule.py` 的
`_owner`/`_name`/`_call` 回读链、`backend/upstream.py` 的 owner 机制、
`backend/infra/pool.py`/`http.py` 均未触碰。

## 2. 改动文件与旧符号 → 新所有者映射

| 旧符号（位置） | 新所有者（R04-b 后） | 迁移方式 |
| --- | --- | --- |
| `paths.site_accounts_path(site)` / `site_state_path(site)`（隐式 `cfg.DATA_DIR`） | `site_accounts_path(site, *, data_dir)` / `site_state_path(site, *, data_dir)`；新增 `DataPaths.from_root(data_dir)` | 参数**必填**；缺参 `TypeError`，无静默回退 |
| `NewapiSite.accounts_path()` / `state_path()`（每次读全局 `cfg.DATA_DIR`） | `NewapiSite.accounts_path(*, data_dir)` / `state_path(*, data_dir)` | 模型去全局根；`accounts_file`/`state_file` JSON 字段契约不变 |
| `repositories/sites.py` 模块级 `NEWAPI_SITES_FILE` 读路径 | 新增 `SitesRepository(*, data_dir, sites_file, seed)`；模块函数 `load_newapi_accounts(site, *, data_dir)` / `save_newapi_accounts(..., *, data_dir)` / `active_accounts(..., *, data_dir)` | 入口 `_sites_repo` 按 app 绑定（路径 provider 现读模块名，patch 仍生效） |
| `repositories/accounts.py` 模块常量 | 新增 `AccountsRepository(*, new_accounts_file, agentrouter_accounts_file, config_file)`；入口 `_accounts_repo` | 同上 |
| `repositories/settings.py` 函数内直读模块常量 `CHECKIN_SETTINGS_FILE` | `load_checkin_settings_into(..., *, path)` / `save_checkin_settings_data(..., *, path)` + `SettingsRepository`；入口 `_settings_repo` | **函数内直读改为显式 path**（手册点名项） |
| `usage.USAGE_FILE` / `_cache` / `_cache_path` / `_dirty`（模块级全局） | `UsageService` 实例字段（`_cache`/`_cache_path`/`_dirty` + 绑定 `path`）；模块级名字是**默认实例**的薄转发/现读 provider | 纯函数 `usage_key` / `merge_entry` / `_trim` 保持无状态 |
| `health.NEWAPI_HEALTH_FILE` / `_newapi_health`（模块级全局） | `HealthService` 实例字段（`cache` + 绑定 `path`）；模块级 `_newapi_health` 是默认实例 `cache` 的别名 | 字段结构与逐账号写盘节奏逐字保留 |
| `keys._key_value_cache` / `keys_cache` / `_agentrouter_key_sessions` / `_keys_reveal_until` / `_keys_reveal_lock` / `_agentrouter_login_lock` / `_owner_cache_epoch` / `_config_revisions` / `_known_owners`（模块级全局） | `KeysService` 实例字段（`key_value_cache`/`keys_cache`/`agentrouter_sessions`/`reveal_until`/`reveal_lock`/`login_lock`/`owner_cache_epoch`/`config_revisions`/`known_owners`）；模块级名字是默认实例字段的**别名**（同一对象，永不重绑） | 新增 `build_keys_service(data_dir, *, deps=None)` |
| `keys._owner` / `_owner_attr` / `keys_list_cache_items` / `configure(owner, deps)` | **删除**（R04-a U-1：生产恒为 `None`，回读分支从未执行）；`configure(deps)` | 删除前先做一次性运行期断言（§3 N-1） |
| `keys.KeyDeps.pool_executor` 值快照（入口 `_upstream_pool()` 立即求值） | 现读引用：可传值或可调用对象；新增 `_live_executor()` 在每次取用时解析 | **R04-c 待办**：完整租约 `run/submit` 接口由 R04-c 实现（代码注释已标明） |

## 3. U-1 的一次性运行期断言（R04-a N-1）

批前源码副本（`r04b-pre-source`，由 HEAD + R02/R03 rollback 包叠加而成）：

```
$ cd <pre-batch copy>
$ AUTH_USERNAME=... AUTH_PASSWORD=... NEWAPI_DATA_DIR=... MIHOMO_CONFIG=... PYTHONPATH=. python r04b-n1-owner-probe.py
{'owner_after_import': None, 'owner_after_sync': None}
R04-a N-1 确认：keys_service._owner 恒为 None
EXIT=0
```

→ 证据 `commands/r04b-n1-owner-probe.txt`。据此删除 `_owner`/`_owner_attr`/
`keys_list_cache_items` 与 `configure` 的 `owner` 参数。**对象同一性保证保留**：
`keys_cache.items` 在 `KeyCacheStore.load/reset/save` 中一律就地改，绝不重绑。

## 4. 测试迁移表

| 测试文件 | 原注入点 | 迁移后 | 保留的断言 |
| --- | --- | --- | --- |
| `test_backend_storage.py` | `paths.site_accounts_path(s)` + `monkeypatch(cfg,'DATA_DIR')` | `data_dir=tmp_path` 显式传根；新增 `test_DataPaths按根绑定站点路径`；新增「缺 `data_dir` 必须 `TypeError`」 | 自定义文件名、按 id 生成、原子写无残留 |
| `test_backend_models.py` | `s.accounts_path()` 读 `live_cfg.DATA_DIR` | `s.accounts_path(data_dir=tmp_path)`；`test_站点路径跟随数据根` 断言两个根给不同路径 | 模型默认值/JSON 字段契约不变 |
| `test_backend_config.py` | 同上 | 同上 + 新增 `test_入口显式绑定数据根给仓储`（patch `bs.DATA_DIR` 后仓储 data_dir 跟随） | `balance_server` 无 `Path(__file__)` 数据路径 |
| `test_py02_repositories.py` | `s.accounts_path()` / `paths.site_accounts_path(s)` | 显式 `data_dir=tmp_path`；cwd 用例改为「绑定根不随 cwd 漂移」 | PY02-A—E 全部业务断言不变 |
| `test_newapi_sites.py` | `monkeypatch.setattr(bs.NewapiSite, 'accounts_path'/'state_path', lambda self: ...)` | `monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)`（生产解析链）；3 处直接调用改显式 `data_dir=` | 全部站点 HTTP/签到/健康/用量断言 |
| `test_py05_checkin_orchestration.py` | 同上的 `NewapiSite` 双补丁 | `monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)` | 全部签到编排断言 |
| `test_py06_query_monitor_usage.py` | 同上 | 同上 + `dup.accounts_path(data_dir=py06_env)` | 全部查询/监控/用量断言 |
| `test_py07_routes_static.py` | 同上 | `monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)` | 52 条路由分发、静态根断言不变 |
| `test_py07_lifecycle_resources.py` | 同上 | 同上 | 生命周期/资源断言不变 |
| `test_backend_http_contract.py` | `site.state_path()` | `_setup_site` 里绑定 `bs.DATA_DIR=tmp_path`，调用改 `state_path(data_dir=tmp_path)` | 健康/确认/幂等/落盘断言不变 |
| `test_integration_lifecycle.py` | `site.state_path()` | `state_path(data_dir=bs.DATA_DIR)` | 退出收束 + 最终记账断言不变 |
| `test_py04_keys_service.py` | `keys.keys_list_cache_items()`（被删的回读链） | `keys.keys_cache.items is live`（同一对象断言） | **对象同一性断言保留**（加载后/重置后两个时点） |
| `tests/conftest.py` | 只按模块名重定向 `Path` 属性 | 保留原机制 + 新增 `_production_path_holders` / `_assert_redirect_covers_production`：对仓储绑定根、默认实例路径、站点路径做**硬断言**；并修正 `usage`/`health` 的导入顺序（原来在重定向循环之后才导入，惰性导入会逃过重定向） | 隔离机制本身被证明有效（`test_remediation_per_app_state.py::test_P06`） |

`tests/test_py07_thin_entry_system.py`（U-7 点名的入口形状快照）**未改动**：容器清单
（L166-171）与 47 条转发清单（L227-278）原样保留，6 个用例全部通过。

## 5. 门槛证据（新增 `tests/test_remediation_per_app_state.py`，10 用例）

| 用例 | 断言（实际文件位置与内容） |
| --- | --- |
| P01 两数据根用量服务交错记账/flush | flush 前两边都不落盘；A 的 flush 不创建 B 的文件；A 文件只含 `site-a:alice`（含 `used0=1.0` 基线），B 只含 `site-b:bob` |
| P02 在一个根上 reset | B 的 reset 不影响 A 的内存对象同一性与磁盘内容；A 的 reset 后只从 A 自己的文件重载 |
| P02b 未 flush 的脏数据 | 两实例 `_cache` 不是同一对象，B 看不到 A 的脏数据，B 的文件不存在 |
| P03 健康服务交错 record | 两文件各写各的站点；字段集合恰为 `{time,use_proxy,running,total,results}`；`use_proxy`/`error` 归属正确；reset 只清自己 |
| P04 密钥服务交错读写/flush | 两 `keys_cache.json` 的 `entries` 各只有自己的 owner digest；A 实例命中不到 B 的明文/列表；reset 后对象同一性不变、`invalidate_owner` 只清自己的明文 |
| P04b 会话与熔断按实例隔离 | 同名账号在两个实例里 cookies 不同；B 的 `reveal_until` 为空；A 的代次登记不串到 B 的 owner；旧格式会话整体失效（R02 口径） |
| P04c 默认实例 vs 新实例 | `keys_cache`/`key_value_cache`/`agentrouter_sessions`/`reveal_until`/两把锁全部不是同一对象 |
| P05 站点仓储两实例 | 同 `site.id` 的账号文件落在各自根下，A 的文件不含 B 的凭据（反之亦然）；自定义历史文件名同样各自解析 |
| P06 conftest 重定向守卫 | 持有者清单非空；当前根通过；**故意换一个非重定向根必须 AssertionError** |
| P07 仓库根与另一根不被写 | 前后快照仓库根 11 个业务文件内容一致；B 根无任何文件；A 的虚构标记不出现在 B 根或仓库根 |

R02 保持：`tests/test_keys.py`（41）、`tests/test_py04_keys_service.py`（44）、
`tests/test_remediation_cache_identity.py`（29）、`tests/test_remediation_exit_contract.py`（15）
全部通过，且未删除任何认证/缓存/额度/重试/签到/用量断言。

## 6. 命令、退出码与结果

cwd 均为工作树根（运行器为副本根）。运行器用例：
`--source C:/Users/ytz/.codex/remediation/20260928/source-fixed-r04b
--data C:/Users/ytz/.codex/remediation/20260928/data/<case>
--guard-log C:/Users/ytz/.codex/remediation/20260928/guard/<log>.jsonl
--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`
（`--source` 由 `docs/reviews/remediation-tools/build_source_copy.py` 生成：581 文件，
版本 `29226ab+dirty`，清单 `source-fixed-r04b-manifest.json`）

### 6.1 运行器（主证据）

| 命令 | 退出码 | 结果 | 输出 | 守卫判定 |
| --- | --- | --- | --- | --- |
| `run_python.py ... pytest tests/test_remediation_per_app_state.py -q` | **0** | 10 passed | `commands/r04b-runner-gate.txt` | pass（install/finish/child-records/env/source-readonly） |
| `run_python.py ... pytest <12 个必需文件> tests/test_remediation_per_app_state.py -q` | **0** | **326 passed** | `commands/r04b-runner-required.txt` | pass |
| `run_python.py ... pytest tests/ -q` | **0** | **579 passed** | `commands/r04b-runner-full.txt` | pass |

### 6.2 venv 直接运行（对照，显式虚构环境）

`AUTH_USERNAME=py00-test-user AUTH_PASSWORD=py00-test-pass NEWAPI_DATA_DIR=<case>
MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`

| 命令（逐文件） | 退出码 | 结果 | 输出 |
| --- | --- | --- | --- |
| `python -m pytest tests/test_py02_repositories.py -q` | 0 | 23 passed | `commands/r04b-perfile/test_py02_repositories.txt` |
| `... tests/test_backend_storage.py -q` | 0 | 11 passed | 同名文件 |
| `... tests/test_backend_service_usage.py -q` | 0 | 12 passed | 同名文件 |
| `... tests/test_backend_service_checkin_state.py -q` | 0 | 12 passed | 同名文件 |
| `... tests/test_usage.py -q` | 0 | 46 passed | 同名文件 |
| `... tests/test_usage_flush_boundaries.py -q` | 0 | 9 passed | 同名文件 |
| `... tests/test_keys.py -q` | 0 | 41 passed | 同名文件 |
| `... tests/test_py04_keys_service.py -q` | 0 | 44 passed | 同名文件 |
| `... tests/test_py07_routes_static.py -q` | 0 | 5 passed | 同名文件 |
| `... tests/test_newapi_sites.py -q` | 0 | 67 passed | 同名文件 |
| `... tests/test_py05_checkin_orchestration.py -q` | 0 | 23 passed | 同名文件 |
| `... tests/test_py06_query_monitor_usage.py -q` | 0 | 23 passed | 同名文件 |
| `python -m pytest tests/ -q` | **0** | **579 passed**（批前 567） | `commands/r04b-post-full-pytest.txt` |
| `python -m pytest tests/ -q --collect-only` | 0 | 579 tests collected | 同次输出 |
| `python -m ruff check --no-fix backend/ balance_server.py` | **0** | All checks passed | `commands/r04b-ruff-product.txt` |
| `python -m ruff check --no-fix tests/` | **0** | All checks passed | `commands/r04b-ruff-tests.txt` |
| 批前全量（同 venv 直接运行） | 0 | **567 passed** | `commands/r04b-pre-full-pytest.txt` |
| 批前 N-1 探针（`r04b-pre-source`） | 0 | `_owner is None` 确认 | `commands/r04b-n1-owner-probe.txt` |
| 批前 py04（带 controller 的虚构 mihomo，运行器默认配置） | 1 | 6 passed / 38 errors（**批前同样失败**） | `commands/r04b-prefix-py04-with-controller.txt` |

`tests/test_waf.py` 保持默认排除（`pyproject.toml` 的 `addopts` + 运行器默认 `--ignore`）。

### 6.3 批前 vs 批后全量对照

| | 批前 | 批后 |
| --- | --- | --- |
| 收集/通过数 | 567 passed | **579 passed**（+12：10 个新门槛用例 + 2 个新增路径契约用例） |
| 失败/错误 | 0 | 0 |

## 7. 未执行 / 偏离说明

1. **未执行**：`tests/test_waf.py`（手工网络脚本，项目默认排除，保持排除）。
2. **偏离（已说明）**：运行器默认的虚构 mihomo 配置带 `external-controller: 127.0.0.1:19090`，
   会让 keys 取全量路径真的去读控制器；被 conftest 的 curl_cffi 守卫拦成
   `NetworkAccessInTest`。该失败在**批前源码上同样存在**（`commands/r04b-prefix-py04-with-controller.txt`，
   38 errors），不是 R04-b 引入。本批用 `--env MIHOMO_CONFIG=<本例根>/mihomo-nocontroller.yaml`
   覆盖为与 R02/R03 相同的无 controller 虚构配置。**建议 R01 运行器把默认虚构配置改成不带
   `external-controller`**（否则所有使用运行器的批次都会撞这个假失败）。
3. **偏离（最小替代）**：手册建议 `site_accounts_path(site, *, data_dir)`「保留现有越界约束」。
   当前工作树与 HEAD 的 `paths.py`/`models` 里**本来就没有**越界（`..`/绝对路径）检查
   （grep `is_relative_to`/`resolve` 只命中 `static_site.py`；`accounts_file` 是站点注册表里的
   可信配置值，历史实现同样直接拼接）。本批因此逐字保留「自定义文件名 + 按 id 生成」的既有
   解析规则，未新增、也未删除任何路径包含性判断——新增检查会改变外部契约（合法自定义文件名
   可能被拒），不属于 R04-b 范围。
4. **未完成（明确留给 R04-c）**：`KeyDeps.pool_executor` 只改成**现读**（值或可调用对象都接受，
   取用时经 `_live_executor()` 解析），`_MihomoSwitcherBase` 仍保存 `deps` 实例；完整租约
   `acquire/submit/run/begin_stop/release` 接口（手册 §R06.3）由 R04-c 实现，届时
   `_MihomoSwitcherBase` 改持租约句柄、本字段移除。代码内已留 `R04-c 待办` 注释。
5. **未完成（明确留给 R04-d/e）**：`balance_server.py` 的 `_SERVICE_*` 槽位、
   `_install_entry_hooks` 的函数覆盖、`_sync_key_deps` 的每次调用重装、
   `backend/checkin.py::_newapi_state_path` 的「按入口名现读 DATA_DIR」（本批只把 `state_path()`
   调用改成显式 `data_dir=`，站点状态路径的实例归属留给 R04-e）。
   `backend/upstream.py::_owner_attr` 与 `backend/infra/pool.py`/`http.py` 未触碰（R04-c）。

## 8. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R04b/`
（28 个批前文件的实际内容 + `MANIFEST.json`：相对路径 / 字节数 / SHA-256 / 未提交状态）。

覆盖文件：

```
backend/storage/paths.py
backend/models/__init__.py
backend/repositories/sites.py
backend/repositories/accounts.py
backend/repositories/settings.py
backend/services/usage.py
backend/services/health.py
backend/services/keys.py
balance_server.py
tests/conftest.py
tests/test_backend_storage.py
tests/test_backend_service_usage.py
tests/test_backend_service_checkin_state.py
tests/test_usage.py
tests/test_usage_flush_boundaries.py
tests/test_keys.py
tests/test_py04_keys_service.py
tests/test_py07_routes_static.py
tests/test_newapi_sites.py
tests/test_py05_checkin_orchestration.py
tests/test_py06_query_monitor_usage.py
tests/test_py07_lifecycle_resources.py
tests/test_py07_thin_entry_system.py
tests/test_py02_repositories.py
tests/test_backend_models.py
tests/test_backend_config.py
tests/test_backend_http_contract.py
tests/test_integration_lifecycle.py
```

本批新增（回退时删除）：`tests/test_remediation_per_app_state.py`。

## 9. 结论

- R04-b 门槛**通过**：两实例交错 load/reset/flush 不串（P01—P05，断言落在实际文件位置与内容）；
  R02/R03 行为保持（`test_remediation_cache_identity.py`、`test_remediation_exit_contract.py`、
  `test_keys.py`、`test_py04_keys_service.py` 全通过）。
- 全量：批前 567 → 批后 **579 passed**（0 failed），ruff 两命令 `--no-fix` 退出码 0。
- 未完成项已在 §7 逐条标明并指向后续子批次（R04-c/d/e），未声称已通过。
