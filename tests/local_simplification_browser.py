"""Offline browser checks for shared account reads and backend script delivery."""
import json
import os
import threading
from collections import Counter
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


class StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "frontend/dist"), **kwargs)

    def do_GET(self):
        if not self.path.startswith('/assets/'):
            self.path = '/index.html'
        super().do_GET()

    def log_message(self, *args):
        pass


def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'
    counts, bindings, errors = Counter(), [], []
    script_failure = False
    sites = [{'id': 'demo', 'label': 'Fixture Site', 'domain': 'https://demo.invalid', 'system': 'newapi', 'tier': 'public', 'use_proxy': False, 'checkin_provider': 'newapi', 'checkin_mode': 'auto', 'checkin_script_version': 'fixture-v2', 'auto_checkin': False, 'concurrency': 1, 'quota_per_unit': 500000}]
    accounts = [{'name': 'Fixture Account', 'auth': 'token', 'user_id': '1', 'access_token': 'fictional-pat'}]

    def intercept(route):
        nonlocal script_failure
        req = route.request
        path = urlparse(req.url).path
        if not req.url.startswith(origin):
            errors.append('Unexpected external request: ' + req.url)
            route.abort()
            return
        if not path.startswith('/api/'):
            route.continue_()
            return
        counts[(req.method, path)] += 1
        status = {'running': False, 'date': datetime.now().strftime('%Y-%m-%d'), 'accounts': [], 'logs': [], 'total': len(accounts), 'done': 0, 'signed': 0, 'failed': 0}
        data = {'success': True}
        code = 200
        if path == '/api/check-auth':
            data['authenticated'] = True
        elif path == '/api/sites':
            data['sites'] = sites
        elif path == '/api/config':
            data['data'] = {'accounts': []}
        elif path == '/api/sites/health':
            data['health'] = {}
        elif path == '/api/usage/today':
            data['baseline'] = {}
        elif path in ['/api/token/accounts', '/api/login-accounts/accounts']:
            data['accounts'] = []
        elif path == '/api/site/demo/accounts':
            if req.method == 'POST':
                accounts[:] = req.post_data_json['accounts']
            data['accounts'] = accounts
        elif path == '/api/checkin/settings':
            data['settings'] = {'demo_auto': False}
        elif path.endswith('/checkin/status'):
            data['status'] = status
        elif path.endswith('/checkin/sync'):
            data.update(status=status, total=len(accounts), checked_in=0, results=[{**{k: a[k] for k in ['name', 'auth', 'user_id']}, 'success': False, 'verified': True, 'checked_in_today': False, 'status': 'pending'} for a in accounts])
        elif path.endswith('/turnstile'):
            data['turnstile'] = {'enabled': True, 'site_key': '', 'probed': True}
        elif path.endswith('/checkin/script'):
            bindings.append(req.post_data_json)
            if script_failure:
                code, data = 409, {'success': False, 'error': 'fixture script integrity failed'}
            else:
                data.update(script="console.log('FROM_BACKEND_V2')", pending=len(accounts))
        elif path == '/api/keys/list':
            data['accounts'] = []
        else:
            errors.append('Unexpected API: ' + path)
        route.fulfill(status=code, content_type='application/json', body=json.dumps(data))

    try:
        with sync_playwright() as p:
            chrome = Path(os.environ['LOCALAPPDATA']) / 'ms-playwright/chromium-1243/chrome-win64/chrome.exe'
            browser = p.chromium.launch(headless=True, executable_path=str(chrome) if chrome.exists() else None)
            page = browser.new_page(viewport={'width': 1400, 'height': 1000})
            page.add_init_script("localStorage.setItem('auth_token', 'fixture-manager-session')")
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', intercept)
            page.goto(origin + '/accounts')
            page.wait_for_load_state('networkidle')
            expect(page.get_by_text('Fixture Account', exact=True).first).to_be_visible()
            nav = page.get_by_role('navigation', name='主导航')
            nav.get_by_role('link', name='签到', exact=True).click()
            page.wait_for_load_state('networkidle')
            expect(page.get_by_role('heading', name='签到中心')).to_be_visible()
            nav.get_by_role('link', name='站点中心', exact=True).click()
            page.wait_for_load_state('networkidle')
            expect(page.get_by_text('Fixture Site', exact=True).first).to_be_visible()
            for path in ['/api/sites', '/api/config', '/api/token/accounts', '/api/login-accounts/accounts', '/api/site/demo/accounts']:
                assert counts[('GET', path)] == 1, (path, counts)
            nav.get_by_role('link', name='账号', exact=True).click()
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='编辑 Fixture Account', exact=True).click()
            # Discover the edit controls from the rendered dialog before operating.
            dialog = page.get_by_role('dialog')
            dialog.get_by_label('账号名称', exact=True).fill('Renamed Account')
            dialog.get_by_role('button', name='保存', exact=True).click()
            expect(dialog).not_to_be_visible()
            page.wait_for_load_state('networkidle')
            nav.get_by_role('link', name='签到', exact=True).click()
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='签到', exact=True).click()
            script = page.get_by_role('textbox', name='原站签到脚本')
            expect(script).to_have_value("console.log('FROM_BACKEND_V2')")
            assert bindings[-1] == {'accounts': [{'name': 'Renamed Account', 'user_id': '1'}], 'site_key': ''}, bindings
            page.get_by_role('button', name='关闭脚本弹窗', exact=True).click()
            script_failure = True
            page.get_by_role('button', name='完成验证', exact=True).click()
            expect(page.get_by_text('fixture script integrity failed', exact=True).first).to_be_visible()
            expect(script).not_to_be_visible()
            assert not errors, errors
            print('PASS: cross-page cache reuse, account edit invalidation, backend script content and error handling')
            print('Account reads:', counts[('GET', '/api/site/demo/accounts')], 'Script requests:', len(bindings))
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
