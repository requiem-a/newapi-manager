import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { saveCookieAccounts } = await import("../frontend/src/features/accounts/accounts-api.ts");
hooks.deregister();

const originalFetch = globalThis.fetch;
globalThis.localStorage = { getItem: () => "mock" };
const current = {
  accounts: [], email: { smtp_server: "smtp.invalid", smtp_port: 465, email_user: "demo", email_to: "demo@invalid" },
  monitor: { interval: 12, threshold: 7 }, future_setting: { keep: true },
};
const accounts = [{ name: "test", api_user: "1", cookies: { session: "mock" } }];
const calls = [];
try {
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return Response.json(init.method === "GET" ? { success: true, data: current } : { success: true });
  };
  await saveCookieAccounts(accounts);
  assert.deepEqual(calls.map(({ init }) => init.method), ["GET", "POST"]);
  assert.deepEqual(JSON.parse(calls[1].init.body), { ...current, accounts });
  calls.length = 0;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return Response.json({ success: false, error: "read failed" }, { status: 503 });
  };
  await assert.rejects(() => saveCookieAccounts(accounts), /read failed/);
  assert.equal(calls.length, 1, "failed configuration reads must not be followed by an overwrite");
} finally {
  globalThis.fetch = originalFetch;
  delete globalThis.localStorage;
}
console.log("frontend account configuration preservation passed");
