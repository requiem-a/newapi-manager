import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { pathToFileURL } from "node:url";
import { createRequire } from "node:module";

const requireFrontend = createRequire(new URL("../frontend/package.json", import.meta.url));
const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  if (specifier.startsWith("@/")) return nextResolve(new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href, context);
  if (specifier === "@tanstack/react-query" || specifier === "react") return ({ url: pathToFileURL(requireFrontend.resolve(specifier)).href, shortCircuit: true });
  return nextResolve(specifier, context);
} });
const { QueryClient, QueryObserver } = await import("@tanstack/react-query");
const { accountQueries, accountKeys } = await import("../frontend/src/shared/api/account-queries.ts");
hooks.deregister();
const realFetch = globalThis.fetch;
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
globalThis.localStorage = { getItem: () => "fixture-session" };
let calls = 0, generation = 1;
globalThis.fetch = async () => {
  calls++;
  return Response.json({ success: true, accounts: [{ name: `account-${generation}`, auth: "token", user_id: String(generation) }] });
};
const options = accountQueries.site("shared");
const arrayObserver = new QueryObserver(client, options);
const countObserver = new QueryObserver(client, { ...accountQueries.site("shared"), select: (data) => data.length });
const unsubscribeArray = arrayObserver.subscribe(() => {});
const unsubscribeCount = countObserver.subscribe(() => {});
try {
  await client.fetchQuery(options);
  assert.equal(calls, 1, "simultaneous page consumers share one request");
  assert.equal(countObserver.getCurrentResult().data, 1);
  assert.equal(arrayObserver.getCurrentResult().data[0].name, "account-1");
  await client.fetchQuery(accountQueries.site("shared"));
  assert.equal(calls, 1, "cross-page navigation reuses fresh data");
  generation = 2;
  await client.invalidateQueries({ queryKey: accountKeys.all });
  assert.equal(calls, 2, "one invalidation refreshes both consumers once");
  assert.equal(arrayObserver.getCurrentResult().data[0].user_id, "2");
  assert.equal(countObserver.getCurrentResult().data, 1);
  assert.ok(Array.isArray(client.getQueryData(accountKeys.site("shared"))), "count selection cannot overwrite account arrays");
} finally {
  unsubscribeArray(); unsubscribeCount(); client.clear(); globalThis.fetch = realFetch; delete globalThis.localStorage;
}
console.log("shared account cache: request deduplication, raw shape, navigation reuse and invalidation passed");
