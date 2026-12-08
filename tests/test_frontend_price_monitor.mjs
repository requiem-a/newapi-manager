import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { filterPriceChanges, parsePriceKeywords, priceModelCounts } from "../frontend/src/features/pricing/pricing-monitor.ts";
import { formatMultiplier } from "../frontend/src/features/sites/site-pricing.ts";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { fetchPricingMonitor, runPricingMonitor, savePricingMonitorSettings, setSitePriceMonitor } =
  await import("../frontend/src/features/pricing/pricing-monitor-api.ts");
const { setAuthToken } = await import("../frontend/src/shared/api/client.ts");
hooks.deregister();

const base = { name: "Claude-Model", has_long_context: false };
const long = { ...base, has_long_context: true };
const other = { name: "Test-Model", has_long_context: false };
const pricing = { groups: [{ models: [base] }, { models: [long, other] }] };
assert.deepEqual(priceModelCounts(pricing), { modelCount: 2, longContextCount: 1 });
assert.equal(formatMultiplier(0), "0×");
assert.equal(formatMultiplier(null), "—");
assert.deepEqual(parsePriceKeywords(" claude，Gemini,  gpt 4, "), ["claude", "Gemini", "gpt 4"]);
assert.deepEqual(parsePriceKeywords(" ,  "), []);

const changes = [
  { site_id: "one", kind: "model_added", model: "Claude-Model", before: "未上架", after: "有报价" },
  { site_id: "two", kind: "price_changed", model: "claude-other", before: "输入 2", after: "输入 1" },
  { site_id: "two", kind: "multiplier_changed", before: "默认 2×", after: "默认 1×" },
  { site_id: "one", kind: "model_removed", model: "Test-Model", before: "有报价", after: "本轮未看到报价" },
];
assert.deepEqual(filterPriceChanges(changes, "", "", ""), changes);
assert.deepEqual(filterPriceChanges(changes, "two", "multiplier_changed", ""), [changes[2]]);
assert.deepEqual(filterPriceChanges(changes, "one", "", " CLAUDE "), [changes[0]]);
assert.deepEqual(filterPriceChanges(changes, "", "model_removed", "claude"), []);

const requests = [];
const monitor = { interval_hours: 6, keywords: ["claude"], running: false, sites: [{ id: "one", pricing }], changes };
globalThis.fetch = async (url, init) => {
  requests.push([url, init.method, init.headers.get("Authorization"), init.body && JSON.parse(init.body)]);
  return Response.json(init.method === "GET" ? { success: true, data: monitor } : { success: true });
};
setAuthToken("fixture-login-token");
assert.deepEqual(await fetchPricingMonitor(), monitor);
await savePricingMonitorSettings({ interval_hours: 2, keywords: ["gpt"] });
await runPricingMonitor();
await setSitePriceMonitor("one", true);
assert.deepEqual(requests, [
  ["/api/pricing/monitor", "GET", "Bearer fixture-login-token", undefined],
  ["/api/pricing/monitor/settings", "POST", "Bearer fixture-login-token", { interval_hours: 2, keywords: ["gpt"] }],
  ["/api/pricing/monitor/run", "POST", "Bearer fixture-login-token", {}],
  ["/api/pricing/monitor/site", "POST", "Bearer fixture-login-token", { site_id: "one", enabled: true }],
]);
console.log("price monitor: full history, model counts, filters, keywords, and API requests passed");
