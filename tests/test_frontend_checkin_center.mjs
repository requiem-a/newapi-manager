import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { accountViews, countAccounts, manualVerificationAccounts, matchesCheckinFilter, planSiteCheckin, validateCheckinGap } = await import("../frontend/src/features/checkin/checkin-center.ts");
const { runningSummary } = await import("../frontend/src/features/checkin/checkin-format.ts");
hooks.deregister();

const today = "2026-10-03";
const configured = ["new", "old", "verify", "failed", "active", "waiting"].map((name) => ({ name, authLabel: "PAT" }));
const state = {
  date: today, running: true, current: "active", next_at: null,
  accounts: ["signed", "already", "manual", "failed", "pending", "pending"].map((status, index) => ({ name: configured[index].name, status, message: status, time: null })),
};
const counts = countAccounts(accountViews(configured, state, today));
assert.deepEqual(counts, { total: 6, completed: 2, manual: 1, failed: 1, running: 1, pending: 1, unknown: 0 });
assert.equal(Object.entries(counts).filter(([key]) => key !== "total").reduce((sum, [, value]) => sum + value, 0), counts.total, "六个展示分类必须互斥且可对账");
assert.equal(matchesCheckinFilter(counts, "attention"), true);
assert.equal(matchesCheckinFilter(counts, "completed"), false);
assert.equal(matchesCheckinFilter(counts, "running"), true);
assert.equal(matchesCheckinFilter(countAccounts([]), "completed"), false, "空站点不算今日完成");

const yesterday = accountViews(configured, { ...state, date: "2026-10-02" }, today);
assert.equal(countAccounts(yesterday).completed, 0, "昨日成功不能计入今日完成");
assert.equal(countAccounts(yesterday).running, 0, "昨日运行标记不计入今日执行账号");
assert.equal(yesterday[0].previousDate, "2026-10-02");
assert.equal(countAccounts(accountViews([{ name: "replaced", authLabel: "PAT" }], { ...state, accounts: [] }, today)).completed, 0, "后端剔除旧身份记录后，当前账号保持待签");
assert.equal(accountViews([...configured, { name: "off", disabled: true }], state, today).length, 6, "停用账号不进入统计");
assert.equal(accountViews([{ name: "deleted", authLabel: "PAT" }], state, today).length, 1, "历史账号不能扩充当前账号清单");

const unavailable = accountViews(configured, undefined, today, { unavailable: true });
assert.equal(countAccounts(unavailable).unknown, 6, "读取失败不能伪装成未签到或签到失败");
assert.equal(countAccounts(accountViews(configured, state, today, { unavailable: true })).completed, 2, "后续读取错误保留当前日已确认成功");
assert.equal(countAccounts(accountViews(configured, { ...state, current: null, next_at: "2026-10-03 12:00:00" }, today)).running, 0, "慢速间隔等待不虚构在执行账号");
assert.equal(runningSummary({ ...state, current: "active", next_at: "2026-10-03 12:00:00" }), "active · 下次尝试 2026-10-03 12:00:00");
assert.equal(accountViews([{ name: "unknown", authLabel: "PAT" }], { ...state, running: false, accounts: [{ name: "unknown", status: "pending", message: "状态核对失败：HTTP 503" }] }, today)[0].phase, "unknown");

const accounts = [
  { name: "done", auth: "token", user_id: "1" },
  { name: "next", auth: "cookie", api_user: "2" },
  { name: "timeout", auth: "token", user_id: "3" },
  { name: "changed", auth: "token", user_id: "new" },
  { name: "disabled", auth: "token", user_id: "4", disabled: true },
];
const plan = planSiteCheckin(accounts, [
  { name: "done", auth: "token", user_id: "1", success: true, verified: false },
  { name: "next", auth: "cookie", user_id: "2", success: false, verified: true },
  { name: "timeout", auth: "token", user_id: "3", success: false, verified: false },
  { name: "changed", auth: "token", user_id: "old", success: true, verified: true },
]);
assert.deepEqual(plan.pending.map((item) => item.name), ["next"]);
assert.deepEqual(plan.unknown.map((item) => item.name), ["timeout", "changed"], "结果未知和身份变化不能自动重放签到");
const manualState = { date: today, accounts: [
  { name: "next", auth: "cookie", user_id: "2", status: "manual" },
  { name: "changed", auth: "token", user_id: "old", status: "manual" },
  { name: "disabled", auth: "token", user_id: "4", status: "manual" },
  { name: "done", auth: "token", user_id: "1", status: "signed" },
] };
assert.deepEqual(manualVerificationAccounts(accounts, manualState, today).map((item) => item.name), ["next"]);
assert.deepEqual(manualVerificationAccounts(accounts, manualState, "2026-10-04"), []);
assert.equal(validateCheckinGap(30, 60), null);
for (const [min, max] of [[0, 60], [30, 1441], [1.5, 2], [60, 30], [NaN, 30]]) assert.ok(validateCheckinGap(min, max));
console.log("checkin center: date, counts, partial failure, identity, retry and settings regressions passed");
