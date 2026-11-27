import assert from "node:assert/strict";
import { queryBalanceTargets } from "../frontend/src/features/accounts/balance-query.ts";
const rows = [
  {ref:"site:a:0",providerId:"a",keyPrefix:"a",name:"same"},
  {ref:"site:a:1",providerId:"a",keyPrefix:"a",name:"other"},
  {ref:"site:b:0",providerId:"b",keyPrefix:"b",name:"same"},
  {ref:"site:c:0",providerId:"c",keyPrefix:"c",name:"disabled",disabled:true},
];
const calls=[];
const mixed=await queryBalanceTargets(rows,undefined,async targets=>{
  calls.push(targets);
  if(targets[0].providerId==="b") throw new Error("HTTP 503");
  return [{name:"same",success:true,quota:0,used:1,username:"same"}];
});
assert.equal(calls.length,2,"disabled groups must not be queried");
assert.equal(mixed["a:same"].success,true); assert.equal(mixed["a:same"].quota,0);
assert.equal(mixed["a:other"].success,false,"missing row cannot be silently successful");
assert.equal(mixed["b:same"].error,"HTTP 503");
assert.equal(Object.keys(mixed).length,3);
calls.length=0;
await queryBalanceTargets(rows,new Set(["site:a:1","site:c:0"]),async targets=>{calls.push(targets);return targets.map(t=>({name:t.name,success:true,quota:9,used:0}));});
assert.deepEqual(calls.map(group=>group.map(t=>t.ref)),[["site:a:1"]]);
const empty=await queryBalanceTargets(rows,new Set(),async()=>{throw new Error("must not run")});
assert.deepEqual(empty,{});
const malformed=await queryBalanceTargets(rows,undefined,async()=>null);
assert.equal(Object.values(malformed).every(row=>row.success===false),true);
console.log("balance fault injection: partial/all failure, zero vs missing, scope and disabled targets passed");
