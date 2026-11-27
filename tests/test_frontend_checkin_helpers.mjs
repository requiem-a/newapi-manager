import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

// Execute the actual backend asset against browser/HTTP substitutes.
const script = readFileSync(new URL("../go-backend/internal/scripts/default-checkin.js", import.meta.url), "utf8");
assert.match(script, /callback: t => settle\(s, null, t\)/);
assert.doesNotMatch(script, /settle\(seq,/);
const calls = [], logs = [];
const replies = [
  { success: true }, { success: false, message: "今日已签到" },
  { success: "true" }, { success: false, message: "无法判断是否已签到" },
  { success: true },
];
const context = {
  checkinContext: {
    site: { domain: "https://site.invalid", sign_in_path: "/custom/checkin", api_user_key: "x-user" },
    accounts: replies.map((_, i) => ({ name: `a${i}`, user_id: String(i), management_pat: `fixture-pat-${i}` })),
    turnstile: { site_key: "fixture-sitekey" },
  },
  location: { origin: "https://site.invalid" }, URL,
  document: { getElementById: () => ({ remove() {} }) },
  turnstile: { render(_box, options) { assert.equal(options.sitekey, "fixture-sitekey"); queueMicrotask(() => options.callback("one-use-proof")); return 1; }, remove() {} },
  setTimeout() {},
  console: Object.fromEntries(["log", "warn", "error"].map((key) => [key, (...args) => logs.push(args.join(" "))])),
  fetch: async (url, options) => { const i = calls.length; calls.push({ url, options }); return { ok: i !== 4, json: async () => replies[i] }; },
};
context.window = { turnstile: context.turnstile };
await vm.runInNewContext(script, context);
assert.equal(calls.length, 5);
calls.forEach(({ url, options }, i) => {
  assert.equal(url, "/custom/checkin?turnstile=one-use-proof");
  assert.equal(options.credentials, "omit");
  assert.equal(options.headers.Authorization, `Bearer fixture-pat-${i}`);
  assert.equal(options.headers["x-user"], String(i));
});
assert.ok(logs.some((line) => line.includes("新签 1 · 已签 1 · 失败 3")), "strict boolean evidence and HTTP success required");
context.location.origin = "https://wrong.invalid";
await vm.runInNewContext(script, context);
assert.equal(calls.length, 5, "wrong origin must not receive PATs");
context.location.origin = "https://site.invalid";
context.checkinContext.turnstile.site_key = "";
await vm.runInNewContext(script, context);
assert.equal(calls.length, 5, "missing sitekey must not submit");
console.log("backend browser script: PAT isolation, configured paths, strict results and origin guard passed");
