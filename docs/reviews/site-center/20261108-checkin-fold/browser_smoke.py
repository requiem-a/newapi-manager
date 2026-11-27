"""Offline UI acceptance using the built Go service and a local upstream fixture."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).resolve().parent
requests = []
keys = [{"id": 3, "name": "fixture-key", "key": "fixture-inference-key", "quota": 10, "quota_used": 2.25, "status": "active"}]


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, value, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_GET(self):
        requests.append((self.command, self.path))
        path = self.path.split("?")[0]
        if path == "/api/v1/model-plaza":
            return self.respond({"code":0,"data":{"groups":[{"id":1,"name":"Public","rate_multiplier":0.5,"long_context_pricing_enabled":True,"models":[{"name":"demo-model","pricing":{"billing_mode":"token","input_price":0.000002,"output_price":0.000006,"cache_read_price":0,"intervals":[]}}]},{"id":2,"name":"VIP","rate_multiplier":0.25,"models":[{"name":"image-model","pricing":{"billing_mode":"image","per_request_price":0.1}}]}]}})
        if path == "/api/pricing":
            if not self.headers.get("Authorization"):
                return self.respond({"success":False},401)
            return self.respond({"success":True,"group_ratio":{"default":1,"vip":0.5},"data":[{"model_name":"new-model","quota_type":0,"model_ratio":1.5,"completion_ratio":4,"enable_groups":["default","vip"]}]})
        if path == "/api/v1/auth/me":
            return self.respond({"code": 0, "data": {"id": 7, "email": "fixture@example.test", "balance": 12.34}})
        if path == "/api/v1/usage/dashboard/stats":
            return self.respond({"code": 0, "data": {"total_actual_cost": 2.125, "total_cost": 99}})
        if path == "/api/v1/keys":
            return self.respond({"code": 0, "data": {"items": keys, "total": len(keys)}})
        if path == "/api/v1/settings/public":
            return self.respond({"code": 0, "data": {"site_name": "Fixture Sub", "registration_enabled": True}})
        if path == "/api/status":
            return self.respond({"success": True, "data": {"version": "fixture", "system_name": "Fixture New", "turnstile_check": False, "checkin_enabled": True}})
        if path == "/api/user/self":
            return self.respond({"success": True, "data": {"quota": 5000000, "used_quota": 1000000, "username": "fixture-new"}})
        if path == "/api/user/checkin":
            return self.respond({"success": True, "data": {"enabled": True, "stats": {"checked_in_today": False}}})
        if path == "/api/token/":
            return self.respond({"success": True, "data": {"items": [], "total": 0}})
        self.respond({"error": "unexpected fixture endpoint"}, 404)

    def do_POST(self):
        requests.append((self.command, self.path))
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/api/v1/keys":
            keys.append({"id": 4, "name": body["name"], "key": "fixture-created-key", "status": "active", "quota": body.get("quota", 0), "quota_used": 0})
            return self.respond({"code": 0, "data": keys[-1]})
        if self.path == "/api/user/checkin":
            return self.respond({"success": True, "message": "signed"})
        self.respond({"error": "unexpected fixture endpoint"}, 404)

    def do_DELETE(self):
        requests.append((self.command, self.path))
        if self.path.startswith("/api/v1/keys/"):
            key_id = int(self.path.rsplit("/", 1)[-1])
            keys[:] = [key for key in keys if key["id"] != key_id]
            return self.respond({"code": 0, "data": {"message": "deleted"}})
        self.respond({}, 404)


def main():
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    upstream_url = f"http://127.0.0.1:{upstream.server_port}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    token = ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(path, body=None):
        req = urllib.request.Request(base + "/api" + path, data=None if body is None else json.dumps(body).encode(), headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with opener.open(req, timeout=15) as response:
            result = json.load(response)
        assert result.get("success") is not False, result
        return result

    with tempfile.TemporaryDirectory(prefix="newapi-site-center-") as data:
        env = os.environ.copy()
        env.update(AUTH_USERNAME="admin", AUTH_PASSWORD="fixture-local-password", GOMAXPROCS="2")
        binary = Path(tempfile.gettempdir()) / "newapi-site-center-validation/newapi-manager.exe"
        log = open(OUT / "browser-service.log", "w", encoding="utf-8")
        process = subprocess.Popen([str(binary), f"-addr=127.0.0.1:{port}", f"-data-dir={data}", f"-static-dir={ROOT / 'frontend/dist'}", "-proxy=", "-automatic=false"], env=env, stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            for _ in range(100):
                try:
                    token = api("/login", {"username": "admin", "password": "fixture-local-password"})["token"]
                    break
                except urllib.error.URLError:
                    time.sleep(0.1)
            assert token, "test service did not start"
            sites = [
                {"id": "sub-demo", "label": "Sub Demo", "domain": upstream_url, "system": "sub2api", "tier": "public", "use_proxy": False, "checkin_provider": "manual", "checkin_url": "https://api.huihuiyun.top/affiliate", "checkin_notes": "在原站点击签到后，返回确认对应账号"},
                {"id": "new-demo", "label": "New Demo", "domain": upstream_url, "system": "newapi", "tier": "paid", "use_proxy": False, "auto_checkin": False},
                {"id": "sub-no-checkin", "label": "Sub Unconfigured", "disabled": True, "domain": upstream_url, "system": "sub2api", "tier": "public", "use_proxy": False},
            ]
            api("/sites", {"sites": sites})
            api("/site/sub-demo/accounts", {"accounts": [{"name": "Sub User", "auth": "session", "user_id": "7", "upstream_session_token": "fixture-session"}]})
            api("/site/new-demo/accounts", {"accounts": [{"name": "New User", "auth": "token", "user_id": "1", "access_token": "fixture-pat"}]})
            api("/site/sub-demo/query", {})
            api("/site/new-demo/query", {})
            api("/site/sub-no-checkin/accounts", {"accounts": []})
            with sync_playwright() as p:
                chrome = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright/chromium-1243/chrome-win64/chrome.exe"
                browser = p.chromium.launch(headless=True, executable_path=str(chrome))
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                external = []

                def route(request):
                    if request.request.url.startswith(base):
                        request.continue_()
                    else:
                        external.append(request.request.url)
                        request.fulfill(status=200, content_type="text/html", body="<title>Fixture original site</title><p>Offline fixture</p>")

                context.route("**/*", route)
                context.add_init_script("localStorage.setItem('auth_token', " + json.dumps(token) + "); localStorage.setItem('theme','light');")
                page = context.new_page()
                requests_from_page = []
                page.on("request", lambda request: requests_from_page.append(request.url))
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "/sites")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("heading", name="站点中心", exact=True)).to_be_visible()
                expect(page.get_by_role("heading", name="Sub Demo", exact=True)).to_be_visible()
                expect(page.get_by_role("heading", name="New Demo", exact=True)).to_be_visible()
                expect(page.get_by_role("heading", name="Sub Unconfigured", exact=True)).to_have_count(0)
                page.get_by_role("button", name="已停用站点（1）").click()
                expect(page.get_by_role("heading", name="Sub Unconfigured", exact=True)).to_be_visible()
                off=page.get_by_role("region",name="已停用站点")
                expect(off.get_by_role("button",name="模型 / 分组价格",exact=True)).to_be_disabled()
                page.get_by_role("switch",name="Sub Unconfigured 启用状态",exact=True).click()
                expect(page.get_by_role("region",name="已停用站点")).to_have_count(0)
                page.get_by_role("switch",name="Sub Unconfigured 启用状态",exact=True).click()
                expect(page.get_by_role("region",name="已停用站点")).to_be_visible()
                page.get_by_role("button", name="已停用站点（1）").click()
                page.screenshot(path=str(OUT / "disabled-sites.png"),full_page=True,animations="disabled")
                sub_card=page.locator("section").filter(has=page.get_by_role("heading",name="Sub Demo",exact=True)).last
                assert not any("model-plaza" in path or path=="/api/pricing" for method,path in requests), "prices requested before opening panel"
                sub_card.get_by_role("button",name="模型 / 分组价格",exact=True).click()
                expect(page.get_by_role("table",name="模型分组价格表")).to_be_visible()
                expect(page.get_by_text("demo-model",exact=True)).to_be_visible()
                expect(page.get_by_text("image-model",exact=True)).to_be_visible()
                page.get_by_label("搜索模型或分组",exact=True).fill("demo-model")
                expect(page.get_by_text("image-model",exact=True)).to_have_count(0)
                expect(page.get_by_role("table").get_by_text("1",exact=True)).to_be_visible()
                page.locator("[data-sonner-toaster]").evaluate_all("nodes => nodes.forEach(node => node.remove())")
                page.screenshot(path=str(OUT / "model-pricing.png"),full_page=False,animations="disabled")
                page.set_viewport_size({"width":390,"height":844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(OUT / "model-pricing-mobile.png"),full_page=False,animations="disabled")
                page.set_viewport_size({"width":1440,"height":1000})
                page.get_by_role("button",name="关闭价格面板",exact=True).click()
                new_card=page.locator("section").filter(has=page.get_by_role("heading",name="New Demo",exact=True)).last
                new_card.get_by_role("button",name="模型 / 分组价格",exact=True).click()
                expect(page.get_by_role("alert")).to_contain_text("需登录")
                page.get_by_role("combobox",name="报价身份").click()
                page.get_by_role("option",name="New User · 账号价格",exact=True).click()
                expect(page.get_by_text("new-model",exact=True).first).to_be_visible()
                expect(page.get_by_role("table").get_by_text("1.5",exact=True)).to_be_visible()
                page.get_by_role("button",name="关闭价格面板",exact=True).click()
                page.get_by_role("combobox", name="筛选站点系统").click()
                page.get_by_role("option", name="Sub2API", exact=True).click()
                expect(page.get_by_role("heading", name="New Demo", exact=True)).to_have_count(0)
                page.get_by_role("button", name="Chatflows", exact=True).click()
                expect(page.get_by_label("原站签到页面（可选）")).to_have_value("https://ai.chatflowsai.com/custom/daily-checkin")
                assert len(api("/sites")["sites"]) == 3, "preset mutated configuration before add"
                page.get_by_role("button", name="添加", exact=True).click()
                expect(page.get_by_role("heading", name="Chatflows", exact=True)).to_be_visible()
                page.goto(base + "/checkin")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("heading",name="Sub Unconfigured",exact=True)).to_have_count(0)
                fold=page.get_by_role("button",name="已停用站点（1）")
                expect(fold).to_have_attribute("aria-expanded","false")
                totals=page.get_by_role("region",name="今日签到概览").inner_text()
                fold.click()
                off=page.get_by_role("region",name="已停用站点")
                expect(off.get_by_role("heading",name="Sub Unconfigured",exact=True)).to_be_visible()
                expect(off.get_by_role("link",name="管理站点",exact=True)).to_be_visible()
                expect(off.get_by_role("button",name="签到",exact=True)).to_have_count(0)
                assert page.get_by_role("region",name="今日签到概览").inner_text()==totals
                page.get_by_role("button",name="已完成",exact=True).click()
                expect(off.get_by_role("heading",name="Sub Unconfigured",exact=True)).to_be_visible()
                page.get_by_label("搜索站点",exact=True).fill("Sub Unconfigured")
                expect(off.get_by_role("heading",name="Sub Unconfigured",exact=True)).to_be_visible()
                page.get_by_label("搜索站点",exact=True).fill("")
                page.get_by_role("button",name="全部",exact=True).click()
                page.locator("[data-sonner-toaster]").evaluate_all("nodes => nodes.forEach(node => node.remove())")
                page.screenshot(path=str(OUT / "checkin-expanded.png"),full_page=True,animations="disabled")
                fold.click()
                page.screenshot(path=str(OUT / "checkin-collapsed.png"),full_page=True,animations="disabled")
                page.set_viewport_size({"width":390,"height":844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(OUT / "checkin-mobile.png"),full_page=True,animations="disabled")
                page.set_viewport_size({"width":1440,"height":1000})
                assert not any("/api/site/sub-no-checkin/checkin/" in url for url in requests_from_page), "disabled state polling was enabled"
                page.goto(base + "/checkin?site=sub-no-checkin")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("button",name="已停用站点（1）")).to_have_attribute("aria-expanded","false")
                page.get_by_role("button",name="已停用站点（1）").click()
                expect(page.get_by_role("region",name="已停用站点").get_by_role("heading",name="Sub Unconfigured",exact=True)).to_be_visible()
                page.goto(base + "/accounts?site=sub-demo")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_text("Sub User", exact=True)).to_be_visible()
                page.get_by_role("button", name="编辑 Sub User", exact=True).click()
                expect(page.get_by_label("上游登录会话", exact=True)).to_have_value("fixture-session")
                page.get_by_label("上游登录会话", exact=True).fill("fixture-updated-session")
                page.get_by_role("button", name="保存", exact=True).click()
                expect(page.get_by_role("dialog")).to_have_count(0)
                assert api("/site/sub-demo/accounts")["accounts"][0]["upstream_session_token"] == "fixture-updated-session"
                page.goto(base + "/keys?site=sub-demo")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("heading", name="Sub Demo · 密钥", exact=True)).to_be_visible()
                expect(page.get_by_text("fixture-key", exact=True)).to_be_visible()
                page.goto(base + "/checkin?site=sub-demo")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("button", name="确认今日完成", exact=True)).to_be_visible()
                state = api("/site/sub-demo/checkin/status")["status"]
                assert state["signed"] == 0
                with page.expect_popup() as popup_info:
                    page.get_by_role("link", name="打开原站签到", exact=True).click()
                popup_info.value.wait_for_load_state()
                popup_info.value.close()
                assert api("/site/sub-demo/checkin/status")["status"]["signed"] == 0
                page.get_by_role("button", name="确认今日完成", exact=True).click()
                expect(page.get_by_role("button", name="确认 0 个账号今日完成", exact=True)).to_be_disabled()
                page.get_by_role("checkbox", name="已完成 Sub User", exact=True).check()
                page.screenshot(path=str(OUT / "manual-confirmation.png"), full_page=True, animations="disabled")
                page.get_by_role("button", name="确认 1 个账号今日完成", exact=True).click()
                expect(page.get_by_role("dialog")).to_have_count(0)
                expect(page.get_by_role("button", name="今日完成 · 用户确认", exact=True)).to_be_disabled()
                page.reload()
                page.wait_for_load_state("networkidle")
                expect(page.get_by_role("button", name="今日完成 · 用户确认", exact=True)).to_be_disabled()
                state = api("/site/sub-demo/checkin/status")["status"]
                assert state["signed"] == 1 and state["accounts"][0]["confirmation_source"] == "user"
                page.goto(base + "/checkin?site=new-demo")
                page.wait_for_load_state("networkidle")
                page.get_by_role("button", name="签到", exact=True).click()
                expect(page.get_by_role("button", name="今日完成", exact=True)).to_be_disabled(timeout=10000)
                page.goto(base + "/usage?site=sub-demo")
                page.wait_for_load_state("networkidle")
                expect(page.get_by_text("当前站点：sub-demo", exact=False)).to_be_visible()
                page.goto(base + "/sites")
                page.wait_for_load_state("networkidle")
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(OUT / "site-center-mobile.png"), full_page=True, animations="disabled")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile horizontal overflow"
                assert not errors, errors
                browser.close()
                result = {"passed": True, "checks": ["check-in disabled sites in bottom fold", "disabled groups independent of result filter", "disabled sites searchable", "fold does not change daily counters", "disabled sites do not poll check-in", "single disabled site link", "check-in mobile layout", "disabled sites folded at bottom", "enable and disable moves sites", "no eager pricing requests", "Sub2API prices and search", "mobile price table", "New API auth-required and account prices", "mixed-site center", "system filter", "preset fills without auto-saving", "add Sub2API site", "update panel session", "scoped key list", "opening original page does not confirm", "explicit per-account confirmation", "confirmation survives reload", "New API check-in preserved", "scoped usage", "mobile width", "no JavaScript errors"], "external_pages_simulated": external, "upstream_request_count": len(requests)}
                (OUT / "browser-smoke.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
                print(json.dumps(result, ensure_ascii=False))
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            log.close()
            upstream.shutdown()


if __name__ == "__main__":
    main()
