import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const authDialog = readFileSync(new URL("../frontend/src/features/sites/auth-manager-dialog.tsx", import.meta.url), "utf8");
const authRow = readFileSync(new URL("../frontend/src/features/sites/site-auth-account-row.tsx", import.meta.url), "utf8");
const importDialog = readFileSync(new URL("../frontend/src/features/sites/all-api-hub-import-dialog.tsx", import.meta.url), "utf8");
const accountsPage = readFileSync(new URL("../frontend/src/features/sites/sites-page.tsx", import.meta.url), "utf8");

for (const type of ["management_pat", "newapi_cookie", "agentrouter_password", "sub2api_password", "sub2api_session", "sub2api_refresh_session"]) {
  assert.ok(authRow.includes(type), `authentication management should identify ${type}`);
}
assert.ok(authDialog.includes("/auth/sessions/validate"), "authentication management should validate through the unified API");
assert.ok(authDialog.includes("/auth/sessions/refresh"), "refresh-capable adapters should expose an explicit refresh action");
assert.ok(authDialog.includes("/auth/sessions/automatic"), "authentication management should display background session renewal state");
assert.ok(authRow.includes("后台续期"), "Sub2API JWT automatic renewal should be visible to the user");
assert.ok(authRow.includes("没有 refresh token"), "static Sub2API sessions should explain why automatic renewal is unavailable");
assert.ok(authDialog.includes("manual_action_required"), "the UI should distinguish original-site verification requirements");
assert.doesNotMatch(authDialog + authRow, /access_token|upstream_refresh_token|sessionCookie/, "authentication status UI must not render credential fields");
assert.ok(accountsPage.includes("AuthManagerDialog"), "account management should provide one authentication entry point");

assert.ok(importDialog.includes("/import/all-api-hub/preview"), "All API Hub import should preview before writes");
assert.ok(importDialog.includes("/import/all-api-hub/apply"), "All API Hub import should use an explicit apply action");
assert.ok(importDialog.includes("add_only"), "add-only merge should be available");
assert.ok(importDialog.includes("replace_matching"), "credential replacement should require an explicit strategy");
assert.ok(importDialog.includes("duplicates"), "preview should explain duplicate accounts");
assert.doesNotMatch(importDialog, /console\.log|logger\./, "the importer must not log uploaded backup contents");

console.log("frontend authentication and import regression passed");
