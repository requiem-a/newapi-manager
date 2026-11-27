import assert from "node:assert/strict";
import { hubwayPreset } from "../frontend/src/features/sites/hubway-preset.ts";
import { checkinProvider, hasCheckin, manualCheckin, safeCheckinURL } from "../frontend/src/shared/lib/site-system.ts";
import { classifyJsonAccounts, serializeAccountsToJson } from "../frontend/src/features/accounts/account-json.ts";

assert.equal(hubwayPreset.system, "sub2api");
assert.equal(checkinProvider(hubwayPreset), "hubway");
assert.equal(hasCheckin(hubwayPreset), true);
assert.equal(manualCheckin(hubwayPreset), false);
assert.equal(hubwayPreset.auto_checkin, false);
assert.equal(safeCheckinURL(hubwayPreset), "https://hubway.cc/daily-benefits");
const row = { name: "fixture", auth: "session", upstream_session_token: "fixture-jwt", user_id: "7", provider: "hubway" };
const first = classifyJsonAccounts([row], [hubwayPreset]).buckets;
const second = classifyJsonAccounts(JSON.parse(serializeAccountsToJson(first, [hubwayPreset])), [hubwayPreset]).buckets;
assert.deepEqual(second, first);
assert.equal(first.site.hubway[0].auth, "session");
assert.equal(first.site.hubway[0].access_token, undefined);
assert.equal(checkinProvider({ system: "sub2api" }), "none", "Other Sub2API sites must not inherit Hubway check-in");
console.log("Hubway preset reuses Sub2API sessions and selects the dedicated check-in provider");
