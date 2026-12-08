import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/") ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { classifyJsonAccounts, serializeAccountsToJson } = await import("../frontend/src/features/accounts/account-json.ts");
const { planDedupe } = await import("../frontend/src/features/accounts/account-dedupe.ts");
const { siteSystem, canSyncCheckin, hasCheckin, manualCheckin, safeCheckinURL, siteAccountIdentity } = await import("../frontend/src/shared/lib/site-system.ts");
const { getCheckinProviders, startSiteCheckin, openSiteCheckinBrowser, confirmManualSiteCheckin } = await import("../frontend/src/features/checkin/checkin-api.ts");
const { setAuthToken } = await import("../frontend/src/shared/api/client.ts");
hooks.deregister();

const sites = [
  { id: "new", system: "newapi" },
  { id: "sub", system: "sub2api", checkin_provider: "manual", checkin_url: "https://example.test/custom/checkin" },
  { id: "agentrouter", system: "newapi", checkin_provider: "agentrouter" },
];
const rows = [
  { name: "pat", provider: "new", auth: "token", access_token: "fake-pat", user_id: "1" },
  { name: "session", provider: "sub", auth: "session", upstream_session_token: "fake-session", user_id: "2" },
  { name: "login", provider: "sub", auth: "password", email: "user@example.test", password: "fake-password" },
  { name: "agent", provider: "agentrouter", auth: "login", username: "agent-user", password: "fake-password", disabled: true },
];
const classified = classifyJsonAccounts(rows, sites);
assert.equal(classified.agentrouter.length, 1);
const round = classifyJsonAccounts(JSON.parse(serializeAccountsToJson(classified, sites)), sites);
assert.equal(round.sub[0].upstream_session_token, "fake-session");
assert.equal(round.sub[1].password, "fake-password");
assert.equal(round.sub[1].email, "user@example.test");
assert.equal(round.agentrouter[0].auth, "login");
assert.equal(round.agentrouter[0].disabled, true);
assert.equal(siteAccountIdentity(round.agentrouter[0]), "agent-user");
assert.equal(planDedupe(round.sub).removals.length, 0);
assert.throws(() => classifyJsonAccounts([{ ...rows[1], provider: "missing" }], sites), /站点不存在/);
assert.equal(siteSystem({}), "newapi");
assert.equal(hasCheckin({ system:"sub2api" }), false);
assert.equal(hasCheckin(sites[1]), true);
assert.equal(manualCheckin(sites[1]), true);
assert.equal(siteAccountIdentity(rows[2]), "user@example.test");
for (const url of ["javascript:alert(1)", "https://u:p@example.test", "not-a-url"]) assert.equal(safeCheckinURL({checkin_url:url}),null);
assert.equal(safeCheckinURL(sites[1]), "https://example.test/custom/checkin");

const browserSite = { system: "newapi", checkin_provider: "browser_click" };
assert.equal(hasCheckin(browserSite), true);
assert.equal(canSyncCheckin(browserSite), false);
assert.equal(canSyncCheckin(sites[0]), true);

const requests = [];
const methods = ["newapi", "browser_click", "agentrouter", "manual", "custom"];
globalThis.fetch = async (url, init) => {
  requests.push({ url, method: init.method, authorization: init.headers.get("Authorization"), body: init.body && JSON.parse(init.body) });
  if (url === "/api/checkin/providers") return Response.json({ success: true, providers: methods });
  if (url.endsWith("/start")) return Response.json({ success: true, status: { running: true } });
  if (url.endsWith("/browser")) return Response.json({ success: true, desktop_url: "http://localhost:6080/vnc.html" });
  if (url.endsWith("/confirm")) return Response.json({ success: true, accepted: 1 });
  assert.fail(`unexpected request to ${url}`);
};
setAuthToken("fixture-login-token");
assert.deepEqual((await getCheckinProviders()).providers, methods);
assert.equal((await startSiteCheckin("web")).status.running, true);
const selected = { account: { name: "cookie", auth: "cookie", api_user: "42", cookies: { session: "fixture-session" } }, ref: "site:web:2" };
await openSiteCheckinBrowser("web", selected);
assert.equal((await confirmManualSiteCheckin("web", [selected.account])).accepted, 1);
assert.deepEqual(requests.map(({ url, method, authorization }) => [url, method, authorization]), [
  ["/api/checkin/providers", "GET", "Bearer fixture-login-token"],
  ["/api/site/web/checkin/start", "POST", "Bearer fixture-login-token"],
  ["/api/site/web/checkin/browser", "POST", "Bearer fixture-login-token"],
  ["/api/site/web/checkin/confirm", "POST", "Bearer fixture-login-token"],
]);
assert.deepEqual(requests[2].body, { ref: "site:web:2", expected_identity: "42" });
const [{ checked_at, ...confirmation }] = requests[3].body.confirmed;
assert.ok(Number.isSafeInteger(checked_at) && checked_at > 0);
assert.deepEqual(confirmation, { name: "cookie", auth: "cookie", user_id: "42", status: "signed", source: "user" });
console.log("site center: mixed credentials, JSON round trip, identity and manual links passed");
