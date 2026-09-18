import assert from "node:assert/strict";
import { buildSiteScript, filterPendingAccounts } from "../frontend/src/features/checkin/build-site-script.ts";

const accounts = [
  { name: "same", access_token: "t1", user_id: "1" },
  { name: "same", access_token: "t2", user_id: "2" },
];

const pending = filterPendingAccounts(accounts, [
  { name: "same", user_id: "1", success: true, message: "今日已签到" },
  { name: "same", user_id: "2", success: false, message: "今日未签到" },
]);

assert.deepEqual(pending.map((a) => a.user_id), ["2"], "同名账号应按 user_id 区分同步状态");
const cookieAccount = { name: "cookie", auth: "cookie", cookies: { session: "c" }, api_user: "1" };
assert.deepEqual(filterPendingAccounts([accounts[0], cookieAccount], [
  { name: "same", user_id: "1", auth: "token", success: true },
  { name: "cookie", user_id: "1", auth: "cookie", success: false },
]), [cookieAccount], "同 ID 的两种认证分别匹配同步结果");
assert.throws(() => buildSiteScript({}, [cookieAccount], {}), /Cookie/, "浏览器脚本不能把 Cookie 账号当作空 Token");

const script = buildSiteScript(
  { sign_in_path: "/api/user/checkin", api_user_key: "new-api-user" },
  [accounts[0]],
  { site_key: "site-key" },
);
assert.match(script, /callback: t => settle\(s, null, t\)/, "Turnstile 回调必须捕获当前 challenge 序号");
assert.doesNotMatch(script, /settle\(seq,/, "Turnstile 回调不能读取可变 seq");
console.log("frontend checkin helper regression passed");
