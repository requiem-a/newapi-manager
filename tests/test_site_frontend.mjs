import assert from "node:assert/strict";
import { cssId, formatAccountRef, parseAccountRef, siteRef } from "../frontend/src/shared/lib/account-ref.ts";
import { siteBgClass, siteColorClass, siteDotClass } from "../frontend/src/shared/lib/site-color.ts";
import { computeTodayUsed, formatMoney } from "../frontend/src/features/accounts/account-format.ts";

for (const ref of [
  { type: "token", index: 2 },
  { type: "cookie", index: 1 },
  { type: "login", index: 0 },
  { type: "site", siteId: "new-site", index: 3 },
]) {
  assert.deepEqual(parseAccountRef(formatAccountRef(ref)), ref);
}
assert.deepEqual(parseAccountRef(siteRef("first", 0)), { type: "site", siteId: "first", index: 0 });
assert.deepEqual(parseAccountRef(siteRef("second", 0)), { type: "site", siteId: "second", index: 0 });
for (const ref of ["unknown:0", "site::0", "site:sample", "site:sample:invalid"]) {
  assert.equal(parseAccountRef(ref), null);
}
assert.equal(cssId(siteRef("new-site", 3)), "site_new-site_3");

for (const siteId of ["gorouter", "new-site", "中文站点", ""]) {
  const text = siteColorClass(siteId);
  assert.match(text, /^text-site-[0-5]$/);
  assert.equal(siteColorClass(siteId), text);
  const color = text.slice("text-".length);
  assert.equal(siteBgClass(siteId), `bg-${color}`);
  assert.equal(siteDotClass(siteId), `inline-block size-2 rounded-full bg-${color}`);
}

assert.equal(formatMoney(undefined), "--");
assert.equal(formatMoney(null), "--");
assert.equal(formatMoney(0), "$0.00");
assert.equal(formatMoney(12.345), "$12.35");
assert.equal(computeTodayUsed({ success: true, used: 12.345 }, 10), 2.35);
assert.equal(computeTodayUsed({ success: true, used: 10 }, 10), 0);
assert.equal(computeTodayUsed({ success: true, used: 8 }, 10), 0);
assert.equal(computeTodayUsed({ success: true, used: 12 }, undefined), null);
assert.equal(computeTodayUsed({ success: false, used: 12 }, 10), null);

console.log("current frontend: account references, site colors and usage formatting passed");
