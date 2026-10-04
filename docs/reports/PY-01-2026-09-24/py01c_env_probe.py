"""PY01-C 证据脚本：虚构配置的优先级与数据根/静态资源根。

只用虚构变量，不读任何真实凭据；`.env` 由调用方临时放置在 PROJECT_ROOT，
运行结束后删除。
"""
import os
import backend.config as cfg

print('probe: PY01C_MARKER =', os.environ.get('PY01C_MARKER'))
print('probe: NEWAPI_DATA_DIR(effective) =', cfg.DATA_DIR)
print('probe: PROXY =', cfg.PROXY)
print('probe: FRONTEND_DIST =', cfg.FRONTEND_DIST)
