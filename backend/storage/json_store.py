"""JSON 文件读写：原子写 + 模型列表读。

这两个函数是原先 balance_server 里的 `_atomic_write_json` / `_read_json_models`，
行为逐条保留，只是不再是模块私有。
"""

import json
import os
from pathlib import Path


def atomic_write_json(path: Path, data, indent: int | None = None) -> None:
	"""原子写 JSON：先写临时文件再 os.replace。

	直接 write_text 覆盖原文件，进程在写入中途崩溃/断电会留下半个 JSON；
	os.replace 在同一文件系统上是原子的，最坏情况也只是旧文件完好无损。
	"""
	tmp = path.with_name(path.name + '.tmp')
	tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding='utf-8')
	os.replace(tmp, path)


def read_json_models(path: Path, model, tag: str) -> list:
	"""读取「JSON 数组 + pydantic 模型」配置文件的公共样板；文件不存在或损坏都返回空列表"""
	if not path.exists():
		return []
	try:
		data = json.loads(path.read_text(encoding='utf-8'))
		return [model(**item) for item in data]
	except Exception as e:
		print(f'[{tag}] 加载 {path.name} 失败: {e}')
		return []
