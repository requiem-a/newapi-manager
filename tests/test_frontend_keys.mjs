import assert from "node:assert/strict";
import { buildKeyText } from "../frontend/src/features/keys/key-format.ts";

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
console.log("frontend key export regression passed");
