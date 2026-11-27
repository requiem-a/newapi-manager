import assert from "node:assert/strict";
import { test } from "node:test";
import { apiGet, apiPost, getAuthToken, setAuthToken, clearAuthToken, onUnauthorized } from "../frontend/src/shared/api/client.ts";

const stored = new Map();
globalThis.localStorage = { getItem: (key) => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value), removeItem: (key) => stored.delete(key) };
const realFetch = globalThis.fetch;
test.after(() => { globalThis.fetch = realFetch; delete globalThis.localStorage; });

test("invalid success responses cannot masquerade as saved data", async () => {
  for (const body of ["<html>bad gateway</html>", "{", "null", "[]", '"ok"']) {
    globalThis.fetch = async () => new Response(body, { status: 200 });
    await assert.rejects(apiPost("/sites", { sites: [] }), /响应|格式/);
  }
  globalThis.fetch = async () => Response.json({});
  await assert.rejects(apiPost("/sites", {}), /未确认操作结果/);
});
test("valid false, null business fields and zero remain distinguishable", async () => {
  globalThis.fetch = async () => Response.json({ success: true, quota: 0, data: null, running: false });
  assert.deepEqual(await apiGet("/fixture"), { quota: 0, data: null, running: false });
  globalThis.fetch = async () => Response.json({ success: false, error: "write rejected" });
  await assert.rejects(apiPost("/sites", {}), /write rejected/);
});
test("late 401 from an older session does not log out a new session", async () => {
  setAuthToken("old-session");
  let finish;
  let notices = 0;
  const unsubscribe = onUnauthorized(() => notices++);
  globalThis.fetch = () => new Promise((resolve) => { finish = resolve; });
  const pending = apiGet("/sites");
  setAuthToken("new-session");
  finish(Response.json({ error: "expired" }, { status: 401 }));
  await assert.rejects(pending);
  assert.equal(getAuthToken(), "new-session");
  assert.equal(notices, 0);
  globalThis.fetch = async () => new Response("gateway auth failure", { status: 401 });
  await assert.rejects(apiGet("/sites"));
  assert.equal(getAuthToken(), null);
  assert.equal(notices, 1);
  unsubscribe();
});
test("bad JSON during auth check must preserve the local session", async () => {
  setAuthToken("valid-session");
  globalThis.fetch = async () => new Response("bad gateway", { status: 200 });
  await assert.rejects(apiGet("/check-auth"), /响应|格式/);
  assert.equal(getAuthToken(), "valid-session");
});
test("deadline includes a stalled body after successful headers", async () => {
  let observedSignal;
  globalThis.fetch = async (_url, init) => {
    observedSignal = init.signal;
    return { status: 200, ok: true, json: () => new Promise((_resolve, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason), { once: true })) };
  };
  const keepAlive = setTimeout(() => {}, 500);
  try {
    await assert.rejects(apiGet("/fixture", { timeoutMs: 15 }), /超时/);
    assert.equal(observedSignal.aborted, true);
  } finally { clearTimeout(keepAlive); }
});
test("default requests have a deadline and failed writes are never replayed", async () => {
  let calls = 0;
  let observedSignal;
  globalThis.fetch = async (_url, init) => {
    calls++;
    observedSignal = init.signal;
    throw new TypeError("connection reset");
  };
  await assert.rejects(apiPost("/keys/create", {}), /网络/);
  assert.ok(observedSignal, "must bound waiting");
  assert.equal(calls, 1);
});
test("caller cancellation remains cancellation, including while reading body", async () => {
  const controller = new AbortController();
  globalThis.fetch = async () => ({ status: 200, ok: true, json: async () => { controller.abort(); throw new DOMException("cancelled", "AbortError"); } });
  await assert.rejects(apiGet("/fixture", { signal: controller.signal }), (error) => error.name === "AbortError");
});
test("blocked browser storage does not crash the application", () => {
  globalThis.localStorage = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }, removeItem() { throw new Error("blocked"); } };
  assert.doesNotThrow(() => getAuthToken());
  setAuthToken("memory-only");
  assert.equal(getAuthToken(), "memory-only");
  clearAuthToken();
  assert.equal(getAuthToken(), null);
});
