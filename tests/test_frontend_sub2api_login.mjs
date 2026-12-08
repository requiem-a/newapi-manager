import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { setImmediate as settle } from "node:timers/promises";
import { createBrowserLoginPoller } from "../frontend/src/features/accounts/browser-login-polling.ts";

const authDialog = readFileSync(new URL("../frontend/src/features/sites/auth-manager-dialog.tsx", import.meta.url), "utf8");
const authRow = readFileSync(new URL("../frontend/src/features/sites/site-auth-account-row.tsx", import.meta.url), "utf8");

assert.ok(authDialog.includes("/auth/sessions/login"), "Sub2API login should be initiated through the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/2fa"), "TOTP completion should use the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/browser"), "browser challenges should continue in an isolated site login window");
assert.ok(authDialog.includes("/auth/sessions/login/browser/status"), "browser login completion should be checked through the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/browser/cancel"), "browser login challenges should be cancellable");
assert.ok(authRow.includes("登录并启用自动续期"), "users should be able to establish a renewable session without copying tokens");
assert.ok(authRow.includes("完成两步验证"), "the login UI should collect an account's TOTP code when required");
assert.ok(authRow.includes("masked_email"), "the challenge should display only the server-masked account address");
assert.ok(authRow.includes("maxLength={6}"), "the TOTP input should be limited to six digits");
assert.ok(authRow.includes("成功后会自动保存会话"), "users should not be asked to copy the resulting session token");
assert.ok(authDialog.includes("queryClient.invalidateQueries({ queryKey: [\"accounts\"] })"), "successful login should refresh account authentication state");
assert.doesNotMatch(authDialog, /temp_token|refresh_token|upstream_refresh_token/, "browser-side login UI must never receive or expose the upstream token pair");

console.log("Sub2API integrated login regression passed");

test("one pending account does not hold up the other or publish after disposal", async () => {
  let tick;
  let release;
  let pendingSignal;
  const requests = [];
  const results = [];
  const stop = createBrowserLoginPoller({
    challenges: [{ ref: "a", id: "first" }, { ref: "b", id: "second", expires_at: 1 }],
    schedule: (callback) => { tick = callback; return () => {}; },
    read: async (id, signal) => {
      requests.push(id);
      if (id === "first") {
        pendingSignal = signal;
        await new Promise((resolve) => { release = resolve; });
      }
      return { valid: true, status: "valid" };
    },
    onResult: ({ id }) => results.push(id),
    onError: assert.fail,
  });
  await settle();
  tick();
  assert.deepEqual(requests, ["first", "second"]);
  assert.deepEqual(results, ["second"]);
  stop();
  assert.equal(pendingSignal.aborted, true);
  release();
  await settle();
  assert.deepEqual(results, ["second"]);
});
