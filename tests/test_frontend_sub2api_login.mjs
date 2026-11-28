import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const authDialog = readFileSync(new URL("../frontend/src/features/accounts/auth-manager-dialog.tsx", import.meta.url), "utf8");

assert.ok(authDialog.includes("/auth/sessions/login"), "Sub2API login should be initiated through the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/2fa"), "TOTP completion should use the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/browser"), "browser challenges should continue in an isolated site login window");
assert.ok(authDialog.includes("/auth/sessions/login/browser/status"), "browser login completion should be checked through the manager adapter");
assert.ok(authDialog.includes("/auth/sessions/login/browser/cancel"), "browser login challenges should be cancellable");
assert.ok(authDialog.includes("登录并启用自动续期"), "users should be able to establish a renewable session without copying tokens");
assert.ok(authDialog.includes("完成两步验证"), "the login UI should collect an account's TOTP code when required");
assert.ok(authDialog.includes("masked_email"), "the challenge should display only the server-masked account address");
assert.ok(authDialog.includes("maxLength={6}"), "the TOTP input should be limited to six digits");
assert.ok(authDialog.includes("不需要复制令牌"), "users should not be asked to copy the resulting session token");
assert.ok(authDialog.includes("queryClient.invalidateQueries({ queryKey: [\"accounts\"] })"), "successful login should refresh account authentication state");
assert.doesNotMatch(authDialog, /temp_token|refresh_token|upstream_refresh_token/, "browser-side login UI must never receive or expose the upstream token pair");

console.log("Sub2API integrated login regression passed");
