"""Build a review source copy outside the worktree, with a per-file manifest.

Usage:
    python build_source_copy.py --repo <worktree> --dest <copy-dir> --manifest <json>

The copy excludes real configuration and personal data (`.env`, business JSON,
logs, caches, `.git`, `.venv`, `frontend/node_modules`) per the remediation plan
§0.3.  Every copied file is recorded with relative path, size, SHA-256, source
version (HEAD + dirty flag) and uncommitted status.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Directories never copied (VCS, virtualenv, caches, heavy build deps).
EXCLUDED_DIR_NAMES = {
	'.git',
	'.venv',
	'node_modules',
	'__pycache__',
	'.pytest_cache',
	'.ruff_cache',
	'.mypy_cache',
	'.claude',
	'.wrangler',
	'new-api',
	'htmlcov',
	'.idea',
	'.vscode',
}

# File globs never copied: real configuration, business data, logs, backups.
EXCLUDED_FILE_GLOBS = (
	'.env',
	'*.log',
	'*.bak',
	'*.bak.*',
	'*.tmp',
	'*.pyc',
	'saved_config.json',
	'new_accounts_config.json',
	'agentrouter_accounts.json',
	'agentrouter_sessions.json',
	'daily_usage.json',
	'checkin_state.json',
	'anyrouter_checkin_state.json',
	'checkin_settings.json',
	'keys_cache.json',
	'newapi_health.json',
	'newapi_sites.json',
	'*_accounts.json',
	'*_checkin_state.json',
)

# Version of the source snapshot: HEAD commit plus whether the tree is dirty.
_SOURCE_VERSION_FALLBACK = 'unknown'


def _git(repo: Path, *args: str) -> str:
	try:
		out = subprocess.run(
			['git', '-C', str(repo), *args],
			capture_output=True,
			text=True,
			encoding='utf-8',
			timeout=120,
		)
	except (OSError, subprocess.SubprocessError):
		return ''
	return out.stdout if out.returncode == 0 else ''


def _git_status_map(repo: Path) -> dict[str, str]:
	"""Map relative path -> porcelain status code (e.g. ' M', '??', 'A ')."""
	raw = _git(repo, 'status', '--porcelain', '-z', '--untracked-files=all')
	if not raw:
		return {}
	entries = raw.split('\0')
	status: dict[str, str] = {}
	index = 0
	while index < len(entries):
		entry = entries[index]
		index += 1
		if not entry:
			continue
		code, _, path = entry[:2], entry[2:3], entry[3:]
		if code.startswith('R') or code.startswith('C'):
			# rename/copy: original path follows as its own NUL entry
			index += 1
		status[path.replace('\\', '/')] = code
	return status


def _is_excluded(rel: str, name: str) -> bool:
	if name in EXCLUDED_DIR_NAMES:
		return True
	import fnmatch

	for pattern in EXCLUDED_FILE_GLOBS:
		if fnmatch.fnmatch(name, pattern):
			return True
	# never copy a `.env` at any depth
	return name == '.env' or rel.endswith('/.env')


def _status_label(rel: str, status_map: dict[str, str], tracked: set[str]) -> str:
	code = status_map.get(rel)
	if code is None:
		return 'tracked-clean' if rel in tracked else 'unlisted'
	if code.strip() == '??':
		return 'untracked'
	if 'D' in code:
		return 'deleted'
	if 'A' in code:
		return 'added'
	return 'modified'


def build(repo: Path, dest: Path, manifest: Path) -> dict:
	repo = repo.resolve()
	dest = dest.resolve()
	if dest.exists():
		shutil.rmtree(dest)
	dest.mkdir(parents=True, exist_ok=True)

	head = _git(repo, 'rev-parse', 'HEAD').strip() or _SOURCE_VERSION_FALLBACK
	branch = _git(repo, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
	status_map = _git_status_map(repo)
	tracked = {line.strip() for line in _git(repo, 'ls-files').splitlines() if line.strip()}
	tracked = {p.replace('\\', '/') for p in tracked}
	dirty = bool(status_map)
	source_version = f'{head}+dirty' if dirty else head

	files: list[dict] = []
	skipped: list[dict] = []
	for dirpath, dirnames, filenames in os.walk(repo):
		current = Path(dirpath)
		rel_dir = current.relative_to(repo)
		dirnames[:] = sorted(
			d for d in dirnames if not _is_excluded((rel_dir / d).as_posix(), d)
		)
		for filename in sorted(filenames):
			src = current / filename
			rel = (rel_dir / filename).as_posix()
			if _is_excluded(rel, filename):
				skipped.append({'path': rel, 'reason': 'excluded-config-or-cache'})
				continue
			if src.is_symlink() and not src.exists():
				skipped.append({'path': rel, 'reason': 'broken-symlink'})
				continue
			data = src.read_bytes()
			out = dest / rel
			out.parent.mkdir(parents=True, exist_ok=True)
			out.write_bytes(data)
			files.append(
				{
					'path': rel,
					'size': len(data),
					'sha256': hashlib.sha256(data).hexdigest(),
					'source_version': source_version,
					'uncommitted_status': _status_label(rel, status_map, tracked),
				}
			)

	doc = {
		'schema': 1,
		'repo': str(repo),
		'dest': str(dest),
		'head': head,
		'branch': branch,
		'dirty': dirty,
		'source_version': source_version,
		'tracked_files': len(tracked),
		'copied_files': len(files),
		'copied_bytes': sum(f['size'] for f in files),
		'excluded_count': len(skipped),
		'excluded_sample': skipped[:40],
		'files': files,
	}
	manifest.parent.mkdir(parents=True, exist_ok=True)
	manifest.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')

	# 副本只读性快照：运行器用它在结束核对「源码副本没有被写入」。
	snapshot: dict[str, dict] = {}
	for dirpath, dirnames, filenames in os.walk(dest):
		current = Path(dirpath)
		for filename in filenames:
			item = current / filename
			rel = item.relative_to(dest).as_posix()
			try:
				stat = item.stat()
			except OSError:  # pragma: no cover
				continue
			snapshot[rel] = {
				'size': stat.st_size,
				'mtime': int(stat.st_mtime),
				'sha256': hashlib.sha256(item.read_bytes()).hexdigest(),
			}
	(dest / '.review-source-snapshot.json').write_text(
		json.dumps(snapshot, ensure_ascii=False, sort_keys=True), encoding='utf-8'
	)
	(dest / '.review-source-version').write_text(source_version + '\n', encoding='utf-8')
	return doc


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('--repo', required=True)
	parser.add_argument('--dest', required=True)
	parser.add_argument('--manifest', required=True)
	ns = parser.parse_args(argv)
	doc = build(Path(ns.repo), Path(ns.dest), Path(ns.manifest))
	print(
		f"copied {doc['copied_files']} files ({doc['copied_bytes']} bytes) "
		f"from {doc['repo']} @ {doc['source_version']} -> {doc['dest']}"
	)
	print(f"manifest: {Path(ns.manifest).resolve()}")
	# 真实配置绝不允许进入副本
	for entry in doc['files']:
		name = entry['path'].rsplit('/', 1)[-1]
		if name == '.env' or name in EXCLUDED_FILE_GLOBS:
			print(f'FATAL: excluded config leaked into copy: {entry["path"]}', file=sys.stderr)
			return 2
	return 0


if __name__ == '__main__':
	raise SystemExit(main())
