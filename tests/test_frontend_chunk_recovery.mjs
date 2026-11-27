import assert from "node:assert/strict";
import { isChunkLoadError, loadPageModule } from "../frontend/src/app/chunk-recovery.ts";

function browser(build = "build-a", storage = new Map()) {
  const state = { reloads: 0 };
  return {
    state,
    storage,
    recovery: {
      build,
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      reload: () => { state.reloads++; },
    },
  };
}
const retiredChunk = new TypeError("Failed to fetch dynamically imported module: http://localhost/assets/accounts-old.js");
const reject = async () => { throw retiredChunk; };
const first = browser();
let settled = false;
void loadPageModule(reject, first.recovery).finally(() => { settled = true; });
await new Promise((resolve) => setImmediate(resolve));
assert.equal(first.state.reloads, 1, "a retired route chunk refreshes the document");
assert.equal(settled, false, "keep Suspense pending while the browser reloads");

const reloaded = browser("build-a", first.storage);
await assert.rejects(loadPageModule(reject, reloaded.recovery), (error) => error === retiredChunk);
assert.equal(reloaded.state.reloads, 0, "persistent failures reach the error boundary, not a reload loop");
const module = { AccountsPage: "loaded" };
assert.equal(await loadPageModule(async () => module, reloaded.recovery), module);
await assert.rejects(loadPageModule(reject, reloaded.recovery), (error) => error === retiredChunk);
assert.equal(reloaded.state.reloads, 0, "success in a different chunk must not reset loop protection");

const nextBuild = browser("build-b", first.storage);
void loadPageModule(reject, nextBuild.recovery);
await new Promise((resolve) => setImmediate(resolve));
assert.equal(nextBuild.state.reloads, 1, "a later deployment gets its own recovery attempt");

for (const message of ["Importing a module script failed.", "error loading dynamically imported module", "Loading chunk 3 failed.", "Unable to preload CSS for /assets/page-old.css"]) {
  assert.equal(isChunkLoadError(new TypeError(message)), true, message);
}
for (const error of [new Error("API returned 401"), new TypeError("Cannot read properties of undefined"), null, "Failed to fetch dynamically imported module"]) {
  const ordinary = browser();
  assert.equal(isChunkLoadError(error), false);
  await assert.rejects(loadPageModule(async () => { throw error; }, ordinary.recovery), (thrown) => thrown === error);
  assert.equal(ordinary.state.reloads, 0, "ordinary application errors must not reload");
}
for (const blockedMethod of ["getItem", "setItem"]) {
  const unavailable = browser();
  unavailable.recovery[blockedMethod] = () => { throw new Error("storage disabled"); };
  await assert.rejects(loadPageModule(reject, unavailable.recovery), (error) => error === retiredChunk);
  assert.equal(unavailable.state.reloads, 0, "storage failures fall back without unsafe automatic reload");
}
console.log("chunk recovery: retired chunk, reload guard, new build, ordinary errors and unavailable storage passed");
