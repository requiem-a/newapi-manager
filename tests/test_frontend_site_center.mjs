import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/") ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { classifyJsonAccounts, serializeAccountsToJson } = await import("../frontend/src/features/accounts/account-json.ts");
const { planDedupe } = await import("../frontend/src/features/accounts/account-dedupe.ts");
const { siteSystem, hasCheckin, manualCheckin, safeCheckinURL, siteAccountIdentity } = await import("../frontend/src/shared/lib/site-system.ts");
hooks.deregister();

const sites = [{ id: "new", system: "newapi" }, { id: "sub", system: "sub2api", checkin_provider: "manual", checkin_url: "https://example.test/custom/checkin" }];
const rows = [
  { name: "pat", provider: "new", auth: "token", access_token: "fake-pat", user_id: "1" },
  { name: "session", provider: "sub", auth: "session", upstream_session_token: "fake-session", user_id: "2" },
  { name: "login", provider: "sub", auth: "password", email: "user@example.test", password: "fake-password" },
];
const classified = classifyJsonAccounts(rows, sites);
assert.equal(classified.buckets.login.length, 0, "Sub2API credentials must not enter AgentRouter");
assert.equal(classified.buckets.token.length, 0);
const round = classifyJsonAccounts(JSON.parse(serializeAccountsToJson(classified.buckets, sites)), sites);
assert.equal(round.buckets.site.sub[0].upstream_session_token, "fake-session");
assert.equal(round.buckets.site.sub[1].password, "fake-password");
assert.equal(round.buckets.site.sub[1].email, "user@example.test");
assert.equal(planDedupe(round.buckets, sites).removals.length, 0);
assert.throws(() => classifyJsonAccounts([{...rows[1], provider:"missing"}],sites), /尚未注册/);
assert.equal(siteSystem({}), "newapi");
assert.equal(hasCheckin({ system:"sub2api" }), false);
assert.equal(hasCheckin(sites[1]), true);
assert.equal(manualCheckin(sites[1]), true);
assert.equal(siteAccountIdentity(rows[2]), "user@example.test");
for (const url of ["javascript:alert(1)", "https://u:p@example.test", "not-a-url"]) assert.equal(safeCheckinURL({checkin_url:url}),null);
assert.equal(safeCheckinURL(sites[1]), "https://example.test/custom/checkin");
console.log("site center: mixed credentials, JSON round trip, identity and manual links passed");
