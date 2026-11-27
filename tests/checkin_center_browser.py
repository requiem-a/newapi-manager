"""签到中心离线浏览器验收；所有 API 与上游请求由固定场景接管。"""

import argparse
import json
import os
import threading
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

TODAY = '2026-10-03'


def account(name, identity='1', **extra):
	return {'name': name, 'auth': 'token', 'user_id': identity, 'access_token': 'offline-pat', **extra}


def state(names, statuses, date=TODAY, **extra):
	return {
		'date': date, 'running': False, 'trigger': 'manual', 'started_at': f'{date} 09:00:00',
		'finished_at': f'{date} 09:05:00', 'total': len(names), 'done': len(names), 'signed': 0, 'failed': 0,
		'accounts': [{'name': name, 'status': status, 'message': {'manual': '等待浏览器验证', 'failed': '上游拒绝了本次请求', 'pending': '等待签到'}.get(status, '今日已签到'), 'time': f'{date} 09:05:00'} for name, status in zip(names, statuses)],
		'logs': [{'time': f'{date} 09:05:00', 'message': '本轮签到记录，详情可按需查看'}], **extra,
	}


class Fixture:
	def __init__(self, legacy=False, empty=False):
		self.sites = [{'id': sid, 'label': label, 'domain': f'https://{sid}.example.invalid', 'tier': 'public', 'auto_checkin': True, 'disabled': sid == 'off', 'api_user_key': 'new-api-user', 'sign_in_path': '/api/user/checkin'} for sid, label in [
			('alpha', '青岚 API'), ('beta', '星河模型站'), ('yesterday', '昨日记录'), ('running', '正在运行'), ('broken', '暂时离线'), ('long', '一个名称很长的模型服务站点，用来核对窄屏布局是否完整'), ('off', '已停用站点'), ('empty', '未配置账号的站点'),
		]] if not empty else []
		self.accounts = {site['id']: [account(site['id'])] for site in self.sites}
		self.accounts.update(alpha=[account('主账号', '1'), account('待验证账号', '2'), account('失败账号', '3'), account('待签账号', '4')], running=[account('执行账号', '1'), account('已完成账号', '2')], empty=[])
		self.states = {sid: state([a['name'] for a in accounts], ['pending'] * len(accounts)) for sid, accounts in self.accounts.items()}
		self.states.update(alpha=state(['主账号', '待验证账号', '失败账号', '待签账号'], ['signed', 'manual', 'failed', 'pending']), beta=state(['beta'], ['already']), yesterday=state(['yesterday'], ['signed'], date='2026-10-02'), running=state(['执行账号', '已完成账号'], ['pending', 'already'], running=True, current='执行账号', finished_at=None))
		self.broken = True
		self.manual_sites = {'alpha'}
		self.settings = {'agentrouter_auto': True, 'anyrouter_auto': True, 'agentrouter_gap_min': 30, 'agentrouter_gap_max': 60, **{f'{site["id"]}_auto': True for site in self.sites}}
		self.legacy = legacy
		self.calls = []
		self.patches = []
		self.unexpected = []
		self.login_state = state(['慢速甲', '慢速乙'], ['signed', 'pending'])
		self.cookie_state = state(['Cookie甲', 'Cookie乙'], ['signed', 'pending'])

	def handle(self, route):
		request = route.request
		path = urlparse(request.url).path
		self.calls.append((request.method, path))
		data = None
		code = 200
		if path == '/api/check-auth':
			data = {'authenticated': True}
		elif path == '/api/sites':
			data = {'sites': self.sites}
		elif path == '/api/config':
			data = {'data': {'accounts': [{'name': n, 'cookies': {'session': 'offline'}, 'api_user': str(i)} for i, n in enumerate(['Cookie甲', 'Cookie乙'])] if self.legacy else []}}
		elif path == '/api/token/accounts':
			data = {'accounts': [account('PAT甲'), account('PAT乙', '2')] if self.legacy else []}
		elif path == '/api/login-accounts/accounts':
			data = {'accounts': [{'name': name, 'username': name, 'password': 'offline'} for name in ['慢速甲', '慢速乙']] if self.legacy else []}
		elif path == '/api/checkin/settings':
			if request.method == 'POST':
				patch = request.post_data_json
				self.patches.append(patch)
				self.settings.update(patch)
			data = {'settings': self.settings}
		elif path == '/api/login-accounts/checkin/status':
			data = {'status': self.login_state}
		elif path == '/api/anyrouter/checkin/status':
			data = {'status': self.cookie_state}
		elif path == '/api/login-accounts/checkin/start':
			self.login_state.update(running=True, mode='slow', current='慢速乙')
			data = {'status': self.login_state, 'message': '已启动'}
		elif path == '/api/login-accounts/checkin/stop':
			self.login_state.update(running=False, current=None)
			data = {'message': '已停止'}
		elif path == '/api/login-accounts/checkin/fast':
			self.login_state = state(['慢速甲', '慢速乙'], ['signed', 'signed'])
			data = {'status': self.login_state, 'summary': {'total': 2, 'new_signed': 1, 'already': 1, 'failed': 0, 'aborted': False}}
		elif path == '/api/anyrouter/checkin/start':
			self.cookie_state = state(['Cookie甲', 'Cookie乙'], ['signed', 'signed'])
			data = {'status': self.cookie_state, 'message': '已启动'}
		elif path == '/api/token/checkin':
			selected = request.post_data_json['accounts']
			data = {'results': [{'name': a['name'], 'success': True, 'already_signed': False, 'message': '签到成功'} for a in selected], 'summary': {'total': len(selected), 'success': len(selected), 'new_signed': len(selected)}}
		elif path == '/api/anyrouter/renew':
			data = {'results': [], 'summary': {'renewed': 1, 'skipped': 1, 'failed': 0}, 'notice': 'Cookie 续期完成'}
		elif path.startswith('/api/site/'):
			sid, suffix = path.removeprefix('/api/site/').split('/', 1)
			if suffix == 'accounts':
				data = {'accounts': self.accounts[sid]}
			elif suffix == 'checkin/status':
				if sid == 'broken' and self.broken:
					code, data = 503, {'success': False, 'error': '模拟状态暂时不可用'}
				else:
					data = {'status': self.states[sid]}
			elif suffix == 'checkin/sync':
				st = self.states[sid]
				was_today = st['date'] == TODAY
				st['date'] = TODAY
				results = []
				for a in self.accounts[sid]:
					record = next(r for r in st['accounts'] if r['name'] == a['name'])
					done = was_today and record['status'] in ('signed', 'already')
					results.append({'name': a['name'], 'auth': a['auth'], 'user_id': a['user_id'], 'success': done, 'verified': sid != 'broken', 'message': '今日已签到' if done else '今日未签到'})
					if not done:
						record.update(status='pending', message='状态核对失败：模拟超时' if sid == 'broken' else '今日未签到')
				data = {'results': results, 'checked_in': sum(r['success'] for r in results), 'total': len(results), 'status': st}
			elif suffix == 'turnstile':
				data = {'turnstile': {'enabled': sid in self.manual_sites, 'site_key': 'offline-widget', 'probed': True}}
			elif suffix == 'checkin/script':
				selected = request.post_data_json['accounts']
				data = {'script': 'console.log(' + json.dumps(selected, ensure_ascii=False) + ');', 'pending': len(selected)}
			elif suffix == 'checkin/start':
				self.states[sid] = state([a['name'] for a in self.accounts[sid]], ['signed'] * len(self.accounts[sid]))
				data = {'status': self.states[sid], 'message': '签到已启动'}
		if data is None:
			self.unexpected.append(path)
			route.fulfill(status=500, json={'success': False, 'error': 'Unexpected offline request'})
		else:
			route.fulfill(status=code, json={'success': True, **data})


class StaticHandler(SimpleHTTPRequestHandler):
	def do_GET(self):
		if not Path(self.translate_path(urlparse(self.path).path)).is_file():
			self.path = '/index.html'
		super().do_GET()

	def log_message(self, *_args):
		pass


INIT_SCRIPT = """
localStorage.setItem('auth_token', 'offline-session');
localStorage.setItem('theme', 'light');
window.turnstile = {
  render(el, options) {
    window.widgetRenderCount = (window.widgetRenderCount || 0) + 1;
    el.textContent = '离线模拟：等待人工验证';
    if (window.failWidget) setTimeout(() => options['error-callback']('110200'), 10);
    return 'offline';
  },
  remove() {}
};
"""


def open_fixture(browser, base, fixture):
	context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN', timezone_id='Asia/Shanghai')
	context.add_init_script(INIT_SCRIPT)
	context.route('**/api/**', fixture.handle)
	blocked = []

	def network_boundary(route):
		if urlparse(route.request.url).netloc != urlparse(base).netloc:
			blocked.append(route.request.url)
			route.abort()
		else:
			route.fallback()

	context.route('**/*', network_boundary)
	page = context.new_page()
	page.clock.install(time=datetime.fromisoformat('2026-10-03T10:00:00+08:00'))
	errors = []
	page.on('pageerror', lambda error: errors.append(str(error)))
	page.goto(base + '/checkin')
	page.wait_for_load_state('networkidle')
	expect(page.get_by_role('heading', name='签到中心', exact=True)).to_be_visible()
	return page, errors, blocked


def verify(browser, base, page, fixture, out):
	checks = []
	overview = page.get_by_role('region', name='今日签到概览')
	expect(overview).to_contain_text('3/ 10')
	assert {row.locator('dt').inner_text(): int(row.locator('dd').inner_text()) for row in overview.locator('dl > div').all()} == {'待签': 3, '执行中': 1, '需验证': 1, '失败': 1, '待核对': 1}
	assert not any(method == 'POST' for method, _ in fixture.calls), 'Opening the page must not trigger sign-in'
	assert not any('/anyrouter/checkin/status' in path or '/login-accounts/checkin/status' in path for _, path in fixture.calls), 'Empty platforms must not poll status'
	checks.append('summary, exclusive counts, yesterday, disabled accounts and no empty platform requests')
	filter_group = page.get_by_role('group', name='筛选签到站点')
	filter_group.get_by_role('button', name='需处理', exact=True).click()
	expect(page.get_by_role('heading', name='星河模型站', exact=True)).to_have_count(0)
	expect(overview).to_contain_text('3/ 10')
	alpha = page.locator('[data-site-id="site:alpha"]')
	alpha.get_by_role('button', name='青岚 API 详情', exact=True).focus()
	page.keyboard.press('Enter')
	expect(alpha.get_by_role('list', name='青岚 API 账号状态')).to_be_visible()
	expect(alpha.get_by_role('link', name='打开原站签到')).to_have_attribute('href', 'https://alpha.example.invalid/console')
	expect(alpha).to_contain_text('等待浏览器验证')
	alpha.get_by_role('button', name='运行日志', exact=True).click()
	expect(alpha.get_by_role('list', name='青岚 API 运行日志')).to_contain_text('本轮签到记录')
	checks.append('attention filter, fixed summary, keyboard details and logs')
	fixture.states['alpha'] = state(['主账号', '待验证账号', '失败账号', '待签账号'], ['signed'] * 4)
	page.clock.run_for(30_001)
	expect(alpha.get_by_role('button', name='今日完成', exact=True)).to_be_visible()
	expect(alpha.get_by_role('list', name='青岚 API 运行日志')).to_be_visible()
	alpha.get_by_role('button', name='青岚 API 详情', exact=True).click()
	expect(alpha).to_have_count(0)
	checks.append('expanded row stays visible while polling changes its filter status')
	filter_group.get_by_role('button', name='全部', exact=True).click()
	fixture.broken = False
	broken = page.locator('[data-site-id="site:broken"]')
	broken.get_by_role('button', name='重试读取', exact=True).click()
	expect(broken.get_by_role('alert')).to_have_count(0)
	expect(broken.get_by_role('button', name='签到', exact=True)).to_be_enabled()
	checks.append('partial failure recovery without blocking other sites')
	alpha.get_by_role('button', name='青岚 API 签到设置', exact=True).click()
	alpha.get_by_role('switch').click()
	expect(alpha.get_by_role('switch')).not_to_be_checked()
	assert fixture.patches[-1] == {'alpha_auto': False}
	page.reload()
	page.wait_for_load_state('networkidle')
	alpha.get_by_role('button', name='青岚 API 签到设置', exact=True).click()
	expect(alpha.get_by_role('switch')).not_to_be_checked()
	checks.append('site automatic setting persists through reload')
	page.get_by_role('textbox', name='搜索站点').fill('星河')
	expect(page.locator('[data-site-id]')).to_have_count(1)
	page.get_by_role('textbox', name='搜索站点').fill('')
	page.get_by_role('button', name='已停用站点（1）').click()
	off = page.locator('[data-site-id="site:off"]')
	expect(off.get_by_role('link', name='管理站点')).to_be_visible()
	expect(off.get_by_role('button', name='签到', exact=True)).to_have_count(0)
	checks.append('search and recoverable disabled-site display')
	page.set_viewport_size({'width': 320, 'height': 844})
	assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
	page.evaluate("localStorage.setItem('theme', 'dark')")
	page.reload()
	page.wait_for_load_state('networkidle')
	page.screenshot(path=str(out / 'mobile-dark.png'), full_page=True, animations='disabled')
	assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
	checks.append('320px narrow layout and dark theme')
	page.clock.set_system_time(datetime.fromisoformat('2026-10-04T00:00:01+08:00'))
	page.clock.run_for(15_001)
	expect(overview).to_contain_text('2026-10-04')
	expect(overview).to_contain_text('0/ 10')
	checks.append('open page rolls over at midnight without inheriting old success')

	batch = Fixture()
	batch_page, batch_errors, blocked = open_fixture(browser, base, batch)
	before_order = batch_page.locator('[data-site-id]').evaluate_all('(els) => els.map(el => el.dataset.siteId)')
	batch_page.get_by_role('button', name='签到待签账号', exact=True).click()
	batch_alpha = batch_page.locator('[data-site-id="site:alpha"]')
	expect(batch_alpha.get_by_role('status')).to_contain_text('需要浏览器验证')
	expect(batch_page.locator('[data-site-id="site:yesterday"]').get_by_role('button', name='今日完成', exact=True)).to_be_visible()
	expect(batch_page.locator('[data-site-id="site:long"]').get_by_role('button', name='今日完成', exact=True)).to_be_visible()
	assert batch_page.locator('[data-site-id]').evaluate_all('(els) => els.map(el => el.dataset.siteId)') == before_order
	starts = [path for method, path in batch.calls if method == 'POST' and path.endswith('/checkin/start')]
	assert sorted(starts) == ['/api/site/long/checkin/start', '/api/site/yesterday/checkin/start'], starts
	expect(batch_page.get_by_role('dialog')).to_have_count(0)
	checks.append('batch skips completed/running/disabled sites and queues human verification')
	batch_alpha.get_by_role('button', name='完成验证', exact=True).click()
	dialog = batch_page.get_by_role('dialog', name='青岚 API · 验证签到')
	expect(dialog).to_be_visible()
	expect(dialog).to_contain_text('3 个待签 / 4 个账号')
	expect(batch_page.get_by_role('button', name='签到待签账号', exact=True, include_hidden=True)).to_be_disabled()
	expect(batch_alpha.get_by_role('button', name='完成验证', exact=True, include_hidden=True)).to_be_disabled()
	batch_page.screenshot(path=str(out / 'verification.png'), full_page=True, animations='disabled')
	batch_page.keyboard.press('Tab')
	assert batch_page.evaluate('document.querySelector("[role=dialog]").contains(document.activeElement)')
	batch_page.keyboard.press('Escape')
	expect(dialog).to_have_count(0)
	checks.append('verification opens only pending accounts; keyboard focus and cancellation')
	batch_page.evaluate('window.failWidget = true')
	batch_alpha.get_by_role('button', name='完成验证', exact=True).click()
	expect(dialog).to_be_visible()
	batch_page.clock.run_for(20)
	expect(dialog.get_by_role('button', name='改用浏览器脚本')).to_be_visible()
	dialog.get_by_role('button', name='改用浏览器脚本').click()
	script = batch_page.get_by_role('dialog', name='青岚 API · 原站签到脚本')
	expect(script).to_be_visible()
	expect(script.get_by_role('textbox', name='原站签到脚本')).to_contain_text('待验证账号')
	batch_page.keyboard.press('Escape')
	expect(script).to_have_count(0)
	checks.append('existing original-site script fallback remains reachable')
	batch.broken = False
	batch_bad = batch_page.locator('[data-site-id="site:broken"]')
	batch_bad.get_by_role('button', name='重试读取').click()
	expect(batch_bad.get_by_role('button', name='签到', exact=True)).to_be_enabled()
	batch_bad.get_by_role('button', name='签到', exact=True).click()
	expect(batch_bad.get_by_role('alert')).to_contain_text('结果尚未确定')
	assert ('POST', '/api/site/broken/checkin/start') not in batch.calls
	checks.append('unknown upstream result is checked without replaying a sign-in')
	assert not batch_errors and not batch.unexpected and not blocked, (batch_errors, batch.unexpected, blocked)
	batch_page.context.close()

	race = Fixture()
	race.manual_sites.add('long')
	race_page, race_errors, blocked = open_fixture(browser, base, race)
	race_page.evaluate("""() => {
        for (const id of ['site:alpha', 'site:long']) {
            const row = [...document.querySelectorAll('[data-site-id]')].find(el => el.dataset.siteId === id);
            [...row.querySelectorAll('button')].find(button => ['签到', '完成验证'].includes(button.textContent.trim())).click();
        }
    }""")
	expect(race_page.get_by_role('dialog')).to_have_count(1)
	expect(race_page.get_by_text('已有验证窗口正在处理，请完成或关闭后再继续此站点。', exact=True)).to_have_count(1)
	assert race_page.evaluate('window.widgetRenderCount') == 1, 'Concurrent preparations must not replace the active verification account'
	race_page.keyboard.press('Escape')
	assert not race_errors and not race.unexpected and not blocked
	race_page.context.close()
	checks.append('simultaneous site preparations cannot replace the active browser verification')

	mixed = Fixture(legacy=True)
	mixed_page, mixed_errors, blocked = open_fixture(browser, base, mixed)
	login = mixed_page.locator('[data-site-id="legacy:login"]')
	login.get_by_role('button', name='AgentRouter 签到设置', exact=True).click()
	login.get_by_label('下限（分钟）').fill('20')
	login.get_by_label('上限（分钟）').fill('10')
	login.get_by_role('button', name='保存间隔', exact=True).click()
	expect(login.get_by_role('alert')).to_contain_text('下限不能大于上限')
	assert mixed.patches == []
	login.get_by_label('下限（分钟）').fill('5')
	login.get_by_role('button', name='保存间隔', exact=True).click()
	expect(login.get_by_role('alert')).to_have_count(0)
	assert mixed.patches[-1] == {'agentrouter_gap_min': 5, 'agentrouter_gap_max': 10}
	login.get_by_role('switch').click()
	expect(login.get_by_role('switch')).not_to_be_checked()
	assert mixed.patches[-1] == {'agentrouter_auto': False}
	mixed_page.reload()
	mixed_page.wait_for_load_state('networkidle')
	login.get_by_role('button', name='AgentRouter 签到设置', exact=True).click()
	expect(login.get_by_label('下限（分钟）')).to_have_value('5')
	expect(login.get_by_label('上限（分钟）')).to_have_value('10')
	expect(login.get_by_role('switch')).not_to_be_checked()
	login.get_by_role('button', name='启动缓慢签到', exact=True).click()
	expect(login.get_by_role('button', name='停止', exact=True)).to_be_visible()
	login.get_by_role('button', name='停止', exact=True).click()
	expect(login.get_by_role('button', name='停止', exact=True)).to_have_count(0)
	login.get_by_role('button', name='签到', exact=True).click()
	expect(login.get_by_role('button', name='今日完成', exact=True)).to_be_visible()
	checks.append('AgentRouter automatic setting, interval validation, reload, slow start/stop and fast sign-in')
	handle = mixed_page.locator('[data-site-id="legacy:handle"]')
	expect(mixed_page.get_by_role('heading', name='Handle', exact=True)).to_have_count(1)
	expect(mixed_page.get_by_role('heading', name='Handle · Cookie', exact=True)).to_have_count(0)
	expect(handle).to_contain_text('2 个 Cookie · 2 个 PAT 账号')
	handle.get_by_role('button', name='Handle 签到设置', exact=True).click()
	handle.get_by_role('switch').click()
	expect(handle.get_by_role('switch')).not_to_be_checked()
	assert mixed.patches[-1] == {'anyrouter_auto': False}
	handle.get_by_role('button', name='签到', exact=True).click()
	expect(handle.get_by_role('button', name='今日完成', exact=True)).to_be_visible()
	assert ('POST', '/api/anyrouter/checkin/start') in mixed.calls
	assert ('POST', '/api/checkin') not in mixed.calls
	handle.get_by_role('button', name='账号详情', exact=True).click()
	handle.get_by_role('button', name='Cookie 续期', exact=True).click()
	expect(handle.get_by_role('status')).to_contain_text('Cookie 续期完成')
	checks.append('Handle merges authentication types, uses correct background route, and preserves renewal')
	assert not mixed_errors and not mixed.unexpected and not blocked, (mixed_errors, mixed.unexpected, blocked)
	mixed_page.context.close()

	empty = Fixture(empty=True)
	empty_page, empty_errors, blocked = open_fixture(browser, base, empty)
	expect(empty_page.get_by_text('还没有可签到的账号', exact=True)).to_be_visible()
	expect(empty_page.get_by_role('link', name='添加账号')).to_be_visible()
	expect(empty_page.get_by_role('button', name='签到待签账号')).to_be_disabled()
	assert not empty_errors and not empty.unexpected and not blocked
	empty_page.context.close()
	checks.append('empty state exposes account setup and disables batch action')
	(out / 'browser-checks.json').write_text(json.dumps({'passed': len(checks), 'checks': checks, 'real_upstream_requests': 0}, ensure_ascii=False, indent=2), encoding='utf-8')
	return checks


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument('--build', default='frontend/.cache/checkin-preview')
	parser.add_argument('--output', default='docs/reviews/checkin-ui/20261003')
	parser.add_argument('--inspect', action='store_true')
	parser.add_argument('--baseline', action='store_true')
	args = parser.parse_args()
	out = Path(args.output).resolve()
	out.mkdir(parents=True, exist_ok=True)
	server = ThreadingHTTPServer(('127.0.0.1', 0), partial(StaticHandler, directory=str(Path(args.build).resolve())))
	threading.Thread(target=server.serve_forever, daemon=True).start()
	base = f'http://127.0.0.1:{server.server_port}'
	chrome = Path(os.environ['LOCALAPPDATA']) / 'ms-playwright/chromium-1243/chrome-win64/chrome.exe'
	try:
		with sync_playwright() as playwright:
			browser = playwright.chromium.launch(headless=True, executable_path=str(chrome) if chrome.exists() else None)
			fixture = Fixture()
			if args.baseline:
				fixture.broken = False
			page, errors, blocked = open_fixture(browser, base, fixture)
			page.screenshot(path=str(out / ('before.png' if args.baseline else 'desktop.png')), full_page=True, animations='disabled')
			if args.inspect or args.baseline:
				print(json.dumps({'headings': page.get_by_role('heading').all_text_contents(), 'buttons': page.get_by_role('button').all_text_contents(), 'page_errors': errors}, ensure_ascii=False))
			if not args.baseline:
				page.set_viewport_size({'width': 390, 'height': 844})
				page.screenshot(path=str(out / 'mobile.png'), full_page=True, animations='disabled')
				assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Horizontal overflow'
				if not args.inspect:
					page.set_viewport_size({'width': 1440, 'height': 1000})
					try:
						checks = verify(browser, base, page, fixture, out)
						print(json.dumps({'browser_checks_passed': len(checks), 'page_errors': errors}, ensure_ascii=False))
					except BaseException:
						for context in browser.contexts:
							for index, active_page in enumerate(context.pages):
								active_page.screenshot(path=str(out / f'failure-{len(browser.contexts)}-{index}.png'), full_page=True, animations='disabled')
							raise
			assert not errors, errors
			assert not fixture.unexpected, fixture.unexpected
			assert not blocked, blocked
			browser.close()
	finally:
		server.shutdown()
		server.server_close()


if __name__ == '__main__':
	main()
