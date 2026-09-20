"""Offline comparison using identical synthetic data and actual JSON writes."""

import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta


def worker(source, scenario):
	if (source / '.env').exists() or any(source.glob('*_accounts.json')):
		raise SystemExit('Use git-archive source copies without real runtime data')
	sys.path.insert(0, str(source))
	with tempfile.TemporaryDirectory(prefix='data-', dir=source.parent) as data:
		data = pathlib.Path(data)
		os.environ.update(AUTH_USERNAME='offline-bench', AUTH_PASSWORD='offline-placeholder', NEWAPI_DATA_DIR=str(data))
		from curl_cffi import requests

		import balance_server as bs

		def forbidden(*args, **kwargs):
			raise BaseException('Unexpected live upstream request')

		requests.Session.request = forbidden
		requests.request = forbidden
		refactored = hasattr(bs, 'usage_service')
		# Legacy main does not support NEWAPI_DATA_DIR.
		for name in ('USAGE_FILE', 'NEWAPI_SITES_FILE', 'NEWAPI_HEALTH_FILE'):
			setattr(bs, name, data / pathlib.Path(getattr(bs, name)).name)
		bs.NewapiSite.accounts_path = lambda self: data / f'{self.id}_accounts.json'
		bs.NewapiSite.state_path = lambda self: data / f'{self.id}_checkin_state.json'
		now = datetime.now()
		seed = {
			(now - timedelta(days=d)).strftime('%Y-%m-%d'): {
				f'bench:n{i}': {'used': float(i), 'quota': 100.0, 'used0': float(i), 'tier': 'public'}
				for i in range(100)
			}
			for d in range(1, 90)
		}
		bs.save_usage_data(seed)
		site = bs.NewapiSite(
			id='bench', label='Bench', domain='https://example.invalid', concurrency=10, use_proxy=False
		)
		accounts = [bs.NewapiAccountItem(name=f'n{i}', access_token='fake', user_id=str(i)) for i in range(100)]
		bs.save_newapi_sites([site])
		bs.save_newapi_accounts(site, accounts)
		requests_count = 0

		class Response:
			status_code = 200

			def __init__(self, payload):
				self.payload = payload

			def json(self):
				return self.payload

		class FakeSession:
			def request(self, method, url, **kwargs):
				nonlocal requests_count
				requests_count += 1
				time.sleep(0.020)
				if '/api/user/self' in url:
					return Response({'success': True, 'data': {'quota': 5000000, 'used_quota': 500000}})
				return Response({'success': True, 'data': {'stats': {'checked_in_today': True}}})

		bs._get_cffi_session = lambda *args, **kwargs: FakeSession()
		owner = bs.json_store if refactored else bs
		name = 'atomic_write_json' if refactored else '_atomic_write_json'
		real = getattr(owner, name)
		writes = {}
		written_bytes = {}

		def counting(path, value, *args, **kwargs):
			result = real(path, value, *args, **kwargs)
			key = pathlib.Path(path).name
			writes[key] = writes.get(key, 0) + 1
			written_bytes[key] = written_bytes.get(key, 0) + pathlib.Path(path).stat().st_size
			return result

		setattr(owner, name, counting)
		started = time.perf_counter()
		with contextlib.redirect_stdout(io.StringIO()):
			if scenario == 'usage_batch':
				for i in range(100):
					bs.record_account_usage('bench', f'n{i}', 1.0, 10.0)
				if refactored:
					bs.usage_service.flush()
				result = json.loads(bs.USAGE_FILE.read_text(encoding='utf-8'))
			elif scenario == 'checkin_sync':
				result = asyncio.run(bs.site_checkin_sync(site.id))
			elif scenario == 'balance_query':
				result = asyncio.run(bs.query_site(site.id))
			else:
				raise ValueError(scenario)
		elapsed = time.perf_counter() - started
		today = now.strftime('%Y-%m-%d')
		disk = json.loads(bs.USAGE_FILE.read_text(encoding='utf-8'))
		if scenario != 'balance_query':
			assert len(disk[today]) == 100
			assert all(x['used0'] == 1 and x['quota'] == 10 for x in disk[today].values())
		if scenario != 'usage_batch':
			assert result['success'] is True and len(result['results']) == 100
			# Stable externally visible fields, excluding timings/logs.
			result = result['results']
		result_hash = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
		print(
			json.dumps(
				{
					'scenario': scenario,
					'seconds': elapsed,
					'writes': writes,
					'bytes': written_bytes,
					'requests': requests_count,
					'result_hash': result_hash,
				}
			)
		)
		bs._UPSTREAM_POOL.shutdown(wait=True)
		if refactored:
			bs.newapi_provider.pool.shutdown_upstream_pool()


if __name__ == '__main__':
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('--worker', nargs=2, metavar=('SOURCE', 'SCENARIO'))
	parser.add_argument('--main', type=pathlib.Path)
	parser.add_argument('--refactor', type=pathlib.Path)
	parser.add_argument('--output', type=pathlib.Path, default=pathlib.Path('benchmark-results.json'))
	parser.add_argument('--rounds', type=int, default=5)
	args = parser.parse_args()
	if args.worker:
		worker(pathlib.Path(args.worker[0]).resolve(), args.worker[1])
	else:
		if not args.main or not args.refactor or args.rounds < 1:
			parser.error('Supply --main and --refactor archive directories, with --rounds >= 1')
		sources = {'main': args.main.resolve(), 'refactor': args.refactor.resolve()}
		rows = []
		for scenario in ('usage_batch', 'checkin_sync', 'balance_query'):
			for trial in range(args.rounds):
				for version in ('main', 'refactor') if trial % 2 == 0 else ('refactor', 'main'):
					proc = subprocess.run(
						[sys.executable, '-X', 'utf8', __file__, '--worker', str(sources[version]), scenario],
						capture_output=True,
						text=True,
						encoding='utf-8',
						check=True,
					)
					row = json.loads(proc.stdout.strip().splitlines()[-1])
					row.update(version=version, trial=trial + 1)
					rows.append(row)
			group = [x for x in rows if x['scenario'] == scenario]
			assert len({x['result_hash'] for x in group}) == 1, 'Functional outputs differ'
			summary = {
				version: {
					'median_ms': round(
						statistics.median(x['seconds'] for x in group if x['version'] == version) * 1000, 2
					),
					'writes': next(x['writes'] for x in group if x['version'] == version),
					'requests': next(x['requests'] for x in group if x['version'] == version),
				}
				for version in ('main', 'refactor')
			}
			print(json.dumps({'scenario': scenario, **summary}), flush=True)
		args.output.write_text(json.dumps(rows, indent=2), encoding='utf-8')
