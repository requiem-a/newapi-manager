import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { classifyJsonAccounts, serializeAccountsToJson } from "../frontend/src/features/accounts/account-json.ts";

const hooks = registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return nextResolve(new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href, context);
    }
    return nextResolve(specifier, context);
  },
});
const { accountTypeLabel, accountAuthLabel, dedupeKey, planDedupe } = await import("../frontend/src/features/accounts/account-dedupe.ts");
hooks.deregister();

const sitesPage = readFileSync(new URL("../frontend/src/features/sites/sites-page.tsx", import.meta.url), "utf8");
const turnstileDialog = readFileSync(new URL("../frontend/src/features/checkin/turnstile-checkin.tsx", import.meta.url), "utf8");
const accountsPage = readFileSync(new URL("../frontend/src/features/accounts/accounts-page.tsx", import.meta.url), "utf8");
const keysPage = readFileSync(new URL("../frontend/src/features/keys/keys-page.tsx", import.meta.url), "utf8");
const appShell = readFileSync(new URL("../frontend/src/app/app-shell.tsx", import.meta.url), "utf8");
const healthDot = readFileSync(new URL("../frontend/src/shared/components/health-dot.tsx", import.meta.url), "utf8");

assert.ok(sitesPage.includes("http://") && sitesPage.includes("明文"), "新增 HTTP 站点必须提示明文传输风险");
// 签到按钮互斥、Handle 分组与原站入口由 checkin_center_browser.py 的真实 DOM/操作验收覆盖。
// 原先固定卡片标题和 JSX 写法的断言不适用于新的站点列表。
assert.doesNotMatch(turnstileDialog, /settle\(seq,/, "内嵌 Turnstile 回调不能读取可变 seq");
assert.match(turnstileDialog, /abortRef\.current\?\.abort\(\)/, "取消弹窗必须中止在途签到请求");

// ── 站点健康点 ─────────────────────────────────────────────────────────────
// 四态映射与聚合优先级的**行为**断言在 tests/test_frontend_health.mjs（真跑纯函数）；
// 这里只盯源码扫描才能发现的问题：类名能不能被 Tailwind 扫到、有没有泄凭据、状态存哪。
//
// 扫之前先剥注释：源码注释里为了说明约束会写出反例（如"别拼 bg-checkin-xxx"），
// 不剥的话断言会被自己的文档骗过。
function stripComments(source) {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|\s)\/\/[^\n]*/g, "");
}

const healthDotCode = stripComments(healthDot);

assert.match(healthDotCode, /<button/, "健康点要用 button 包圆点（要可点击、可聚焦），不是 span");
assert.match(healthDotCode, /aria-label=\{label\}/, "健康点必须有 aria-label");
assert.doesNotMatch(healthDotCode, /-checkin-\$\{/, "颜色不许运行时拼类名——Tailwind v4 扫不到就会静默失效");
assert.doesNotMatch(healthDotCode, /access_token/, "tooltip 里绝不能出现 access_token");
assert.match(
  sitesPage,
  /const \[health, setHealth\] = useState<Record<string, SiteHealthEntry>>\(\{\}\)/,
  "健康态必须存在组件本地 useState，不能塞进 React Query 缓存（会和 site-accounts 键打架）",
);
assert.match(
  sitesPage,
  /setHealth\(\(prev\) => \{[\s\S]{0,200}delete next\[site\.id\]/,
  "切换代理后必须把该站点健康重置为灰（健康与出口绑定）",
);
assert.match(
  stripComments(accountsPage),
  /health=\{healthFromResult\(result\)\}[\s\S]{0,400}readOnly/,
  "账号行的健康点只读：数据源复用 balances，不新增请求",
);
const sites = [{ id: "sample", label: "Sample" }];
const legacyToken = { name: "legacy-token", access_token: "t", user_id: "1", provider: "anyrouter" };
const legacyCookie = { name: "legacy-cookie", cookies: { session: "c" }, api_user: "2" };
const siteToken = { name: "site-token", auth: "token", access_token: "t", user_id: "3", disabled: true };
const siteCookie = { name: "site-cookie", auth: "cookie", cookies: { session: "c", extra: "v" }, api_user: "3", disabled: true };
const buckets = {
  token: [legacyToken], cookie: [legacyCookie],
  login: [{ name: "agent", username: "u", password: "p" }],
  site: { sample: [siteToken, siteCookie] },
};
const sub2ApiRefreshSession = {
  name: "sub2api-user", auth: "session", user_id: "31", upstream_session_token: "access-jwt",
  upstream_refresh_token: "refresh-jwt", upstream_session_expires_at: 1795744800,
};
const refreshBuckets = { ...buckets, site: { sample: [sub2ApiRefreshSession] } };
assert.deepEqual(
  classifyJsonAccounts(JSON.parse(serializeAccountsToJson(refreshBuckets, sites)), sites).buckets,
  refreshBuckets,
  "Sub2API access and refresh session credentials must round-trip without loss",
);
const serialized = serializeAccountsToJson(buckets, sites);
assert.deepEqual(classifyJsonAccounts(JSON.parse(serialized), sites).buckets, buckets, "JSON roundtrip preserves authentication, cookies and disabled flags");
const tokenWithOldCookie = { ...siteToken, cookies: { session: "old-session" }, api_user: "old-id" };
const tokenBuckets = { ...buckets, site: { sample: [tokenWithOldCookie] } };
assert.deepEqual(classifyJsonAccounts(JSON.parse(serializeAccountsToJson(tokenBuckets, sites)), sites).buckets, tokenBuckets,
  "explicit token authentication survives roundtrip even with leftover cookie fields");
const orphan = classifyJsonAccounts(JSON.parse(serialized), []).buckets;
assert.equal(orphan.token.length, 2, "deleted site tokens fall back to Handle");
assert.equal(orphan.cookie.length, 2, "deleted site cookies fall back to Handle");
assert.deepEqual(orphan.cookie[1].cookies, siteCookie.cookies);
assert.equal(orphan.cookie[1].provider, "sample");
assert.equal(JSON.parse(serializeAccountsToJson(buckets, [])).length, 5, "serialization must retain orphan site buckets");
assert.equal(classifyJsonAccounts([{ ...siteCookie, access_token: "stale", provider: "sample" }], sites).buckets.site.sample[0].auth, "cookie", "site cookie routing precedes access_token");
assert.equal(classifyJsonAccounts([{ name: "old-site", access_token: "t", user_id: 7, provider: "sample" }], sites).buckets.site.sample[0].auth, "token", "old site records default to token");
assert.equal(accountTypeLabel("login"), "AgentRouter");
assert.equal(accountAuthLabel("login", buckets.login[0]), "账号密码");
assert.equal(accountTypeLabel("site"), "New API 站点");
assert.equal(accountAuthLabel("site", siteCookie), "Cookie");
assert.equal(accountAuthLabel("site", siteToken), "Token");
for (const type of ["token", "cookie"]) assert.equal(accountTypeLabel(type), "Handle", "legacy buckets retain their storage and render as Handle");
assert.notEqual(dedupeKey("site", siteToken, "sample"), dedupeKey("site", siteCookie, "sample"));
assert.equal(planDedupe(buckets, sites).removals.length, 0);
const duplicate = structuredClone(buckets);
duplicate.site.sample.push({ ...siteCookie, name: "duplicate-cookie" });
assert.equal(planDedupe(duplicate, sites).removals[0].name, "duplicate-cookie");
assert.match(accountsPage, /r\.typeLabel !== typeFilter/);
assert.match(accountsPage, /row\.authLabel/);
assert.doesNotMatch(accountsPage, /keyPrefix: "provider"/);
assert.match(turnstileDialog, /confirmedRef/);
assert.match(turnstileDialog, /打开站点签到页/);
assert.match(keysPage, /TIER_LABEL/);
assert.match(keysPage, /TIER_LABEL\[tier\]/);
assert.match(keysPage, /collapsedProviders/);
assert.match(keysPage, /collapsedAccounts/);
assert.match(keysPage, /<TableHead>名称<\/TableHead>/);
assert.match(appShell, /aria-expanded=\{keysExpanded\}/);
assert.match(appShell, /\/keys\?scope=\$\{tier\}/);
assert.match(appShell, /tier === "public" \? "公益" : "付费"/);
console.log("frontend site contract regression passed");
