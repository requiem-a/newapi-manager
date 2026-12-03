import assert from "node:assert/strict";
import { buildKeyText } from "../frontend/src/features/keys/key-format.ts";
import { createGroupFields, groupOptionLabel, groupOptionValue, keyGroupLabel, noGroupValue } from "../frontend/src/features/keys/key-groups.ts";
import { interpretKeyMutation } from "../frontend/src/features/keys/key-mutation.ts";

const accounts = [{
  ref: "site:demo:0", name: 'account "one"', success: true,
  keys: [
    { name: 'key\n1', key: 'sk-one', masked: false },
    { name: 'key2', key: 'sk-two', masked: false },
    { name: 'masked', key: 'sk-***', masked: true },
    { name: 'empty', key: '', masked: false },
  ],
}, { ref: "site:demo:1", name: "failed", success: false, error: "HTTP 502" }];
const json = buildKeyText(accounts, "json");
assert.deepEqual(JSON.parse(json.text), [
  { account: 'account "one"', name: 'key\n1', key: 'sk-one' },
  { account: 'account "one"', name: 'key2', key: 'sk-two' },
]);
assert.equal(json.count, 2);
assert.equal(json.skipped, 2);
assert.equal(buildKeyText(accounts, "key").text, 'sk-one\nsk-two');
assert.equal(buildKeyText(accounts, "named").text, 'account "one"｜key\n1：sk-one\naccount "one"｜key2：sk-two');
assert.deepEqual(JSON.parse(buildKeyText([], "json").text), []);

const newApiGroup = { system: "newapi", value: "team:vip", name: "VIP" };
const sub2ApiGroup = { system: "sub2api", value: "7", group_id: 7, name: "VIP" };
assert.equal(groupOptionValue(newApiGroup), "group:team%3Avip");
assert.equal(groupOptionValue(sub2ApiGroup), "group:7");
assert.equal(groupOptionLabel(newApiGroup), "VIP · team:vip");
assert.equal(groupOptionLabel(sub2ApiGroup), "VIP · ID 7");
assert.notEqual(groupOptionValue({ ...newApiGroup, value: noGroupValue("newapi") }), noGroupValue("newapi"));
assert.deepEqual(createGroupFields("newapi", groupOptionValue(newApiGroup)), { group: "team:vip" });
assert.deepEqual(createGroupFields("sub2api", groupOptionValue(sub2ApiGroup)), { group_id: 7 });
assert.deepEqual(createGroupFields("sub2api", "group:7.5"), {});
assert.deepEqual(createGroupFields("newapi", noGroupValue("newapi")), { group: "" });
assert.deepEqual(createGroupFields("sub2api", noGroupValue("sub2api")), {});
assert.equal(keyGroupLabel({ group: "", group_key: "" }), "继承账号分组");
assert.equal(keyGroupLabel({ group: "", group_id: null }), "不绑定分组");
assert.equal(keyGroupLabel({ group: "" }, "sub2api"), undefined);
assert.equal(keyGroupLabel({ group: "" }, "newapi"), undefined);
assert.equal(keyGroupLabel({ group: "VIP", group_name: "VIP", group_id: 7 }), "VIP · ID 7");
const confirmedWithoutList = interpretKeyMutation({
  outcome: "confirmed",
  account: { ref: "site:demo:0", name: "demo", provider: "demo", success: false, error: "列表超时" },
  warning: "已创建，列表超时",
});
assert.equal(confirmedWithoutList.outcome, "confirmed");
assert.equal(confirmedWithoutList.refreshedAccount, undefined);
assert.equal(confirmedWithoutList.warning, "已创建，列表超时");
assert.equal(interpretKeyMutation({ account: { ref: "site:demo:0", name: "demo", provider: "demo", success: false, error: "列表超时" } }).outcome, "confirmed");
assert.equal(interpretKeyMutation({ outcome: "unknown", account: { ref: "site:demo:0", name: "demo", provider: "demo", success: false, error: "请求超时" } }).outcome, "unknown");
console.log("frontend key export regression passed");
