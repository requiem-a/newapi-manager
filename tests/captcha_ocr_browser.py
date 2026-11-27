"""Offline browser regression for OCR autofill, editing and challenge changes."""
import base64
import json
import os
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from local_simplification_browser import StaticHandler

ROOT = Path(__file__).resolve().parents[1]


def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'
    image = 'data:image/png;base64,' + base64.b64encode((ROOT / 'ocr-service/fixtures/01.png').read_bytes()).decode()
    sites = [{'id': 'demo', 'label': 'OCR Test', 'domain': 'https://demo.invalid', 'checkin_provider': 'newapi', 'tier': 'public'}]
    accounts = [{'name': 'Alpha', 'auth': 'token', 'user_id': '1'}, {'name': 'Beta', 'auth': 'token', 'user_id': '2'}]
    requests, submits, errors = [], [], []
    sequence = 0
    failed = False
    recognition = 'recognized'

    def intercept(route):
        nonlocal sequence
        path = urlparse(route.request.url).path
        if not route.request.url.startswith(origin):
            errors.append('external request: ' + route.request.url)
            route.abort()
            return
        if not path.startswith('/api/'):
            route.continue_()
            return
        status = {'date': datetime.now().strftime('%Y-%m-%d'), 'running': False, 'accounts': [], 'logs': [], 'total': 2, 'signed': 0, 'failed': 0, 'done': 0}
        data = {'success': True}
        if path == '/api/check-auth':
            data['authenticated'] = True
        elif path == '/api/sites':
            data['sites'] = sites
        elif path == '/api/config':
            data['data'] = {'accounts': []}
        elif path in ['/api/token/accounts', '/api/login-accounts/accounts']:
            data['accounts'] = []
        elif path == '/api/site/demo/accounts':
            data['accounts'] = accounts
        elif path == '/api/checkin/settings':
            data['settings'] = {'demo_auto': False}
        elif path.endswith('/checkin/status'):
            data['status'] = status
        elif path.endswith('/checkin/sync'):
            data.update(status=status, total=2, checked_in=0, results=[{**a, 'success': False, 'verified': True, 'message': '今日未签到'} for a in accounts])
        elif path.endswith('/turnstile'):
            data['turnstile'] = {'enabled': False, 'site_key': '', 'probed': True, 'checkin_captcha_enabled': True}
        elif path.endswith('/checkin/captcha'):
            body = route.request.post_data_json
            if 'challenge_id' in body:
                submits.append(body)
                data.update(status=status, result={'success': not failed, 'message': '验证码错误' if failed else '签到成功'})
            else:
                sequence += 1
                requests.append(body)
                data.update(challenge_id=f'challenge-{sequence}', image=image, expires_in=60,
                            ocr={'status': recognition, 'text': '3682' if sequence == 1 else '4567', 'confidence': .95 if recognition == 'recognized' else .2})
        else:
            errors.append('unexpected API: ' + path)
        route.fulfill(content_type='application/json', body=json.dumps(data))

    try:
        with sync_playwright() as p:
            chrome = Path(os.environ['LOCALAPPDATA']) / 'ms-playwright/chromium-1243/chrome-win64/chrome.exe'
            browser = p.chromium.launch(headless=True, executable_path=str(chrome) if chrome.exists() else None)
            page = browser.new_page(viewport={'width': 1400, 'height': 1000})
            page.add_init_script("localStorage.setItem('auth_token','fixture')")
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', intercept)
            page.goto(origin + '/checkin')
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='签到', exact=True).click()
            dialog = page.get_by_role('dialog')
            code = dialog.get_by_label('图形验证码', exact=True)
            expect(code).to_have_value('3682')
            expect(dialog.get_by_role('status')).to_contain_text('已自动识别')
            assert not submits, 'OCR must not submit a check-in automatically'
            code.fill('9999')
            page.wait_for_load_state('networkidle')
            expect(code).to_have_value('9999')
            dialog.get_by_role('button', name='换一张').click()
            expect(code).to_have_value('4567')
            recognition = 'unavailable'
            dialog.get_by_label('签到账号', exact=True).select_option('Beta')
            expect(code).to_have_value('')
            expect(dialog.get_by_role('status')).to_contain_text('暂不可用')
            code.fill('1244')
            failed = True
            dialog.get_by_role('button', name='提交签到').click()
            expect(dialog.get_by_role('alert')).to_have_text('验证码错误')
            expect(code).to_have_value('')
            expect(code).to_be_disabled()
            assert submits[-1]['captcha_code'] == '1244' and submits[-1]['name'] == 'Beta'
            recognition = 'needs_review'
            dialog.get_by_role('button', name='换一张').click()
            expect(code).to_have_value('4567')
            expect(dialog.get_by_role('status')).to_contain_text('不确定')
            code.fill('6789')
            failed = False
            dialog.get_by_role('button', name='提交签到').click()
            expect(dialog.get_by_text('Beta 今日签到已完成')).to_be_visible()
            assert submits[-1]['captcha_code'] == '6789'
            assert len(submits) == 2 and len(requests) == 4, (requests, submits)
            assert not errors, errors
            print('PASS: OCR autofill, manual edits, refresh, account switch, unavailable/low-confidence fallback, single-use submission')
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
