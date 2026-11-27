import assert from "node:assert/strict";
import { responseCollection } from "../frontend/src/shared/api/collections.ts";
for (const bad of [undefined,null,{},1,[null],["account"],[{name:2}],[{}]]) assert.throws(()=>responseCollection(bad,["name"]),/响应格式异常/);
const good=[{name:"same",future_field:{keep:true}}];
assert.equal(responseCollection(good,["name"]),good);
assert.deepEqual(responseCollection([],["name"]),[]);
console.log("response collection: malformed arrays/items rejected and future fields preserved passed");
