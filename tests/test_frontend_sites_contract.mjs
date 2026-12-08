import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { classifyJsonAccounts, serializeAccountsToJson } = await import("../frontend/src/features/accounts/account-json.ts");
const { planDedupe } = await import("../frontend/src/features/accounts/account-dedupe.ts");
hooks.deregister();

const sites = [{ id: "sample", system: "newapi" }, { id: "sub", system: "sub2api" }];
const pat = { name: "site-pat", auth: "token", access_token: "t", user_id: "3", disabled: true };
const cookie = { name: "site-cookie", auth: "cookie", cookies: { session: "c", extra: "v" }, api_user: "3" };
const session = {
  name: "sub2api-user", auth: "session", user_id: "31", upstream_session_token: "access-jwt",
  upstream_refresh_token: "refresh-jwt", upstream_session_expires_at: 1795744800,
};
const groups = { sample: [pat, cookie], sub: [session] };
const serialized = serializeAccountsToJson(groups, sites);
assert.deepEqual(classifyJsonAccounts(JSON.parse(serialized), sites), groups);
assert.equal(classifyJsonAccounts([{ ...pat, api_user: "old", provider: "sample" }], sites).sample[0].auth, "token");
assert.equal(classifyJsonAccounts([{ name: "old-site", access_token: "t", user_id: 7, provider: "sample" }], sites).sample[0].user_id, "7");
assert.equal(planDedupe(groups.sample).removals.length, 0, "PAT and Cookie keep separate authentication even on identical upstream IDs");
const duplicate = { ...cookie, name: "duplicate-cookie" };
assert.deepEqual(planDedupe([...groups.sample, duplicate]).removals, [duplicate]);

const source = (name) => readFileSync(new URL(`../frontend/src/${name}`, import.meta.url), "utf8");
const router = source("app/router.tsx");
const appShell = source("app/app-shell.tsx");
const turnstile = source("features/checkin/turnstile-checkin.tsx");
const healthDot = source("shared/components/health-dot.tsx").replace(/\/\*[\s\S]*?\*\//g, "");
const keysPage = source("features/keys/keys-page.tsx");

assert.match(router, /path:\s*"\/accounts"/);
assert.match(router, /<Navigate to=\{\{ pathname: "\/sites", search, hash \}\} replace/);
assert.doesNotMatch(appShell, /["']\/accounts["']/);
assert.match(appShell, /站点与账号/);
assert.match(router, /path:\s*"\/pricing", element: <DeferredPricingPage/);
assert.match(appShell, /href:\s*"\/pricing", label:\s*"价格监控"/);
assert.match(source("features/sites/site-form.tsx"), /price_monitor:\s*form\.priceMonitor/);
assert.match(appShell, /\/keys\?scope=\$\{tier\}/);
assert.match(keysPage, /TIER_LABEL\[tier\]/);
assert.match(keysPage, /<TableHead>名称<\/TableHead>/);
assert.match(turnstile, /abortRef\.current\?\.abort\(\)/, "close cancels the ongoing request");
assert.match(turnstile, /远程浏览器/);
assert.doesNotMatch(turnstile, /settle\(seq,|F12/);
assert.match(healthDot, /<button/);
assert.match(healthDot, /aria-label=\{label\}/);
assert.doesNotMatch(healthDot, /-checkin-\$\{|access_token/);

for (const name of readdirSync(new URL("../frontend/src/features/sites/", import.meta.url))) {
  if (!name.endsWith(".tsx")) continue;
  const lines = source(`features/sites/${name}`).trimEnd().split(/\r?\n/).length;
  assert.ok(lines <= 350, `${name} has ${lines} lines`);
}
console.log("frontend site contract regression passed");
