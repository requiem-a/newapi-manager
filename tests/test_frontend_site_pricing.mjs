import assert from "node:assert/strict";
import { formatPrice, filterPriceRows, priceUnit } from "../frontend/src/features/sites/site-pricing.ts";

assert.equal(formatPrice(null), "—");
assert.equal(formatPrice(0), "0");
assert.equal(formatPrice(0.000025), "0.000025");
assert.equal(priceUnit("image"), "USD / 张");
assert.equal(priceUnit("request"), "USD / 次");
const pricing = { groups: [{id:"g1",name:"普通",models:[{name:"model-a",rows:[{label:"base"},{label:"long"}]}]},{id:"g2",name:"VIP",models:[{name:"model-b",rows:[{label:"base"}]}]}] };
assert.equal(filterPriceRows(pricing, "all", "").length, 3);
assert.equal(filterPriceRows(pricing, "g1", "").length, 2);
assert.equal(filterPriceRows(pricing, "all", "vip")[0].model.name, "model-b");
assert.equal(filterPriceRows(pricing, "all", "MODEL-A").length, 2);
console.log("site pricing: missing vs zero, small prices, units and group filters passed");
