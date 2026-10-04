"""前端静态资源与 SPA 回退（PY-07 的「页面」两条路由的实现）。

入口 `balance_server.py` 只保留两个薄 handler（`index`、`frontend_catch_all`），它们把
**按入口模块名现读**到的构建产物根与旧模板路径显式传进来，因此既有
`monkeypatch.setattr(bs, 'FRONTEND_DIST' / 'LEGACY_INDEX', ...)` 仍然决定真实行为；路径
判断、静态文件访问边界与 404/503 语义都在本模块。

行为逐字保留（迁移前实现就在入口的同名函数里，本模块只换所有者，不改语义）：

- 每次调用**重新判断**入口文件，不缓存 —— `pnpm build` 完不必重启服务；
- 构建产物优先，其次 `templates/index.html`，都没有时 `/` 返回 503 的提示页；
- `GET /{full_path:path}`：未注册的 `/api/...` 路径按 **API 语义返回 JSON 404**（否则前端
  `fetch` 会拿到一坨 HTML 在 `JSON.parse` 处炸掉）；命中构建产物里的真实文件就返回它；
  其余路径回退 index.html（react-router 的 BrowserRouter 深链接刷新用）；两者都没有时
  按基线返回 **503**；
- **静态文件访问边界不放宽**：解析后的真实路径必须仍在 dist 内（`is_relative_to`），
  越界路径不返回文件、只走回退分支。含 `..` 的越界请求因此在有构建产物时返回
  index.html、在无构建产物时返回 503 —— 与迁移前一致，不会读到 dist 之外的文件。
"""

from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

# 前端资源缺失时的提示页与旧实现在入口里的文案逐字一致（含 503 状态码）。
MISSING_FRONTEND_HTML = (
	'<h1>前端资源缺失</h1><p>既没有 <code>frontend/dist/index.html</code>，'
	'也没有 <code>templates/index.html</code>。</p>'
	'<p>请在 <code>frontend/</code> 下执行 <code>pnpm install &amp;&amp; pnpm build</code>。</p>'
)


def frontend_index(dist: Path, legacy: Path) -> Path | None:
	"""当前该用哪个前端入口。构建产物优先，其次旧前端，都没有则 None。

	每次调用都重新判断（不缓存）—— 这样 `pnpm build` 完不必重启服务，
	与旧前端「改完刷新即可」的开发体验保持一致。
	"""
	dist_index = dist / 'index.html'
	if dist_index.is_file():
		return dist_index
	if legacy.is_file():
		return legacy
	return None


async def index_response(dist: Path, legacy: Path):
	"""`GET /` 的响应体：入口文件内容，或「前端资源缺失」提示页（503）。

	返回 `HTMLResponse`（缺失）或 `str`（真实文件内容）—— 路由以
	`response_class=HTMLResponse` 注册，两种形态与迁移前完全一致。
	"""
	entry = frontend_index(dist, legacy)
	if entry is None:
		return HTMLResponse(MISSING_FRONTEND_HTML, status_code=503)
	return entry.read_text(encoding='utf-8')


async def catch_all_response(full_path: str, dist: Path, legacy: Path):
	"""`GET /{full_path:path}` 的响应体：静态文件 → SPA 回退 → JSON 404 / 503。"""
	# 未匹配到任何已注册接口的 /api 路径，按 API 语义返回 JSON 而不是 HTML。
	if full_path == 'api' or full_path.startswith('api/'):
		return JSONResponse({'success': False, 'error': f'未知接口: /{full_path}'}, status_code=404)

	# 命中构建产物里的真实文件就直接返回（assets/*.js、favicon 等）
	if dist.is_dir():
		candidate = (dist / full_path).resolve()
		# 防目录穿越：解析后必须仍在 dist 内（边界不放宽）
		if candidate.is_file() and candidate.is_relative_to(dist.resolve()):
			return FileResponse(candidate)

	entry = frontend_index(dist, legacy)
	if entry is None:
		return JSONResponse({'success': False, 'error': '前端资源缺失'}, status_code=503)
	return HTMLResponse(entry.read_text(encoding='utf-8'))
