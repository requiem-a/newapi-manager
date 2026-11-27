"""Real OCR worker + real Go manager + isolated upstream + browser round trip."""
import argparse
import base64
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manager', required=True, type=Path)
    parser.add_argument('--ocr-url', default='http://127.0.0.1:8017')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    image = 'data:image/png;base64,' + base64.b64encode((ROOT / 'ocr-service/fixtures/01.png').read_bytes()).decode()
    submissions = []
    checked = False

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, value):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            if self.path == '/api/status':
                self.reply({'success': True, 'data': {'turnstile_check': False, 'checkin_captcha_enabled': True}})
            elif self.path == '/api/captcha?scene=checkin':
                self.reply({'success': True, 'data': {'captcha_id': 'fixture-proof', 'image': image, 'expires_in': 60}})
            elif self.path == '/api/user/checkin':
                self.reply({'success': True, 'data': {'stats': {'checked_in_today': checked}}})
            else:
                self.send_error(404)

        def do_POST(self):
            nonlocal checked
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            submissions.append({'path': self.path, 'body': body, 'account_id': self.headers.get('New-Api-User'), 'auth_ok': self.headers.get('Authorization') == 'Bearer fictional-pat'})
            checked = body == {'captcha_id': 'fixture-proof', 'captcha_code': '3682'}
            self.reply({'success': checked, 'message': '签到成功' if checked else '错误'})

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        manager_port = reserve.getsockname()[1]
    origin = f'http://127.0.0.1:{manager_port}'
    try:
        with tempfile.TemporaryDirectory(prefix='captcha-ocr-integration-') as temporary:
            data = Path(temporary)
            (data / 'newapi_sites.json').write_text(json.dumps([{'id': 'demo', 'label': 'OCR 验证站', 'domain': f'http://127.0.0.1:{upstream.server_port}', 'accounts_file': 'demo_accounts.json', 'auto_checkin': False, 'use_proxy': False}]), encoding='utf-8')
            (data / 'demo_accounts.json').write_text(json.dumps([{'name': 'OCR test', 'auth': 'token', 'user_id': '1', 'access_token': 'fictional-pat'}]), encoding='utf-8')
            env = {**os.environ, 'AUTH_USERNAME': 'ocr-test', 'AUTH_PASSWORD': secrets.token_urlsafe(24), 'CAPTCHA_OCR_URL': args.ocr_url}
            process = subprocess.Popen([str(args.manager), '-data-dir', str(data), '-addr', f'127.0.0.1:{manager_port}', '-static-dir', str(ROOT / 'frontend/dist'), '-proxy', ''], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        with urlopen(origin, timeout=.2):
                            break
                    except (URLError, TimeoutError):
                        if process.poll() is not None:
                            raise RuntimeError('manager failed to start')
                        time.sleep(.1)
                with sync_playwright() as p:
                    chrome = Path(os.environ['LOCALAPPDATA']) / 'ms-playwright/chromium-1243/chrome-win64/chrome.exe'
                    browser = p.chromium.launch(headless=True, executable_path=str(chrome) if chrome.exists() else None)
                    page = browser.new_page(viewport={'width': 1400, 'height': 1000})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(origin + '/checkin')
                    page.get_by_label('用户名', exact=True).fill(env['AUTH_USERNAME'])
                    page.get_by_label('密码', exact=True).fill(env['AUTH_PASSWORD'])
                    page.get_by_role('button', name='登录', exact=True).click()
                    page.wait_for_load_state('networkidle')
                    page.get_by_role('button', name='签到', exact=True).click()
                    dialog = page.get_by_role('dialog')
                    expect(dialog.get_by_label('图形验证码', exact=True)).to_have_value('3682')
                    expect(dialog.get_by_role('status')).to_contain_text('已自动识别')
                    assert not submissions, 'recognition alone submitted an upstream write'
                    page.screenshot(path=str(args.output / 'ocr-autofill.png'))
                    dialog.get_by_role('button', name='提交签到').click()
                    expect(dialog.get_by_text('OCR test 今日签到已完成')).to_be_visible()
                    assert len(submissions) == 1 and submissions[0]['auth_ok'] and submissions[0]['account_id'] == '1', submissions
                    assert not errors, errors
                    page.screenshot(path=str(args.output / 'ocr-roundtrip.png'))
                    browser.close()
                result = {'real_model_autofill': '3682', 'upstream': 'local fixture', 'submit_count': len(submissions), 'checked': checked, 'browser_errors': errors}
                (args.output / 'integration.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
                print(json.dumps(result))
            finally:
                process.terminate()
                process.wait(timeout=10)
    finally:
        upstream.shutdown()
        upstream.server_close()


if __name__ == '__main__':
    main()
