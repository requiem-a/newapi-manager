"""账号、站点与设置的仓储层（PY-02）。

本包把「网络无关的账号定位与凭据描述」从入口的编排逻辑里分出来：读文件、解析模型、
定位 `ref`、规范化站点域名。它**不发任何上游请求**，也不做联网上下文准备
（例如 WAF / Turnstile 预热、上游登录换会话）——那些仍留在入口，属于后续阶段的
`resolve_key_ctx` 上下文准备部分。

数据路径的权威持有方仍是 `backend.config`（本轮不搬），因此本模块不出现任何
`Path(__file__)` 推导的数据根。模块级只保留**路径常量名**（与 `backend.config` 的
同名属性指向同一 `Path`），这样测试夹具的自动隔离（`tests/conftest.py` 遍历
`balance_server`、`backend` 及全部 `backend.*` 子模块，按名字重定向 `Path`）仍能生效。
"""

from backend.repositories import accounts, ref, settings, sites

__all__ = ['accounts', 'ref', 'settings', 'sites']
