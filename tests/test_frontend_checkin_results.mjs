import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const {
  checkinRequestUrl,
  checkinSummary,
  mergeCheckinResults,
  parseCheckinResponse,
} = await import("../frontend/src/features/checkin/checkin-results.ts");
const { openSiteCheckinBrowser } = await import("../frontend/src/features/checkin/checkin-api.ts");
hooks.deregister();

const accounts = [
  { name: "first", auth: "token", user_id: "1" },
  { name: "second", auth: "cookie", api_user: "2" },
];
const chips = [
  { name: "first", status: "failed", message: "浏览器未收到响应" },
  { name: "second", status: "pending", message: "等待验证" },
];
const recovered = mergeCheckinResults(chips, accounts, [
  { name: "first", auth: "token", user_id: "1", success: true, status: "already", message: "今日已签到" },
]);
assert.equal(recovered[0].status, "already", "服务端核对成功必须修正弹窗先前显示的失败");
assert.equal(checkinSummary(recovered), "新签 0 · 已签 1 · 失败 0 · 待核对 1");
assert.equal(chips[0].status, "failed", "合并不得原地改写 React 状态");

const signed = [{ ...recovered[0], status: "signed", message: "签到成功" }, recovered[1]];
assert.deepEqual(mergeCheckinResults(signed, accounts, [
  { name: "first", auth: "token", user_id: "1", success: false, verified: false, message: "HTTP 503" },
]), signed, "后续 GET 故障不能把明确 POST 成功降级");
assert.equal(mergeCheckinResults(signed, accounts, [
  { name: "first", auth: "token", user_id: "1", success: true, status: "already" },
])[0].status, "signed", "同步今日已签不应把本次新签改成已签");
assert.deepEqual(mergeCheckinResults(chips, accounts, [
  { name: "first", auth: "token", user_id: "changed", success: true },
  { name: "second", auth: "token", user_id: "2", success: true },
]), chips, "同名换身份、不同认证不能串用成功");
assert.equal(mergeCheckinResults(chips, accounts, [
  { name: "first", auth: "token", user_id: "1", success: false, message: "核对超时" },
])[0].message, chips[0].message, "未核对到成功时保留明确失败原因");

const url = new URL(checkinRequestUrl("https://example.test", "/api/user/checkin?channel=web", "a+&?"));
assert.equal(url.searchParams.get("channel"), "web");
assert.equal(url.searchParams.get("turnstile"), "a+&?");

const response = (data, status = 200) => new Response(JSON.stringify(data), { status });
assert.equal((await parseCheckinResponse(response({ success: true }))).ok, true);
assert.equal((await parseCheckinResponse(response({ success: false, message: "今日已签到" }))).already, true);
for (const data of [{ success: true }, { success: false, message: "今日已签到" }]) {
  const result = await parseCheckinResponse(response(data, 502));
  assert.equal(result.ok || result.already, false, "HTTP 拒绝不能只凭正文标记为成功");
  assert.match(result.message, /HTTP 502/);
}
assert.equal((await parseCheckinResponse(response(null))).ok, false);
await assert.rejects(parseCheckinResponse(new Response("truncated-json", { status: 200 })), /核对/, "无法解析的成功响应需只读核对，而不能直接标签到失败");

const target = { ref: "site:first:1", account: { ...accounts[1], cookies: { session: "fixture-cookie" } } };
const originalFetch = globalThis.fetch;
globalThis.localStorage = { getItem: () => "fixture-panel-session" };
globalThis.fetch = async (url, init) => {
  assert.equal(url, "/api/site/first/checkin/browser");
  assert.equal(init.method, "POST");
  assert.deepEqual(JSON.parse(init.body), { ref: "site:first:1", expected_identity: "2" });
  return Response.json({ success: true, desktop_url: "http://127.0.0.1:6080/vnc.html" });
};
try {
  assert.equal((await openSiteCheckinBrowser("first", target)).desktop_url, "http://127.0.0.1:6080/vnc.html");
} finally {
  globalThis.fetch = originalFetch;
  delete globalThis.localStorage;
}
console.log("frontend checkin result regressions passed");
