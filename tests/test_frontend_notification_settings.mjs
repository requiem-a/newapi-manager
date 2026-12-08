import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
  return nextResolve(specifier.startsWith("@/")
    ? new URL(`../frontend/src/${specifier.slice(2)}.ts`, import.meta.url).href : specifier, context);
} });
const { fetchNotificationSettings, notificationDraft, saveNotificationSettings, sendNotificationTest } =
  await import("../frontend/src/features/settings/notification-api.ts");
const { setAuthToken } = await import("../frontend/src/shared/api/client.ts");
hooks.deregister();

const settings = {
  email: { enabled: true, smtp_server: "smtp.example.test", smtp_port: 465, email_user: "from@example.test", email_to: "to@example.test", has_password: true },
  onebot: { enabled: true, onebot_url: "http://127.0.0.1:3000", qq_user_id: "12345", qq_group_id: "", has_access_token: true },
  webhook: { enabled: true, has_url: true },
};
const requests = [];
globalThis.fetch = async (url, init) => {
  requests.push([url, init.method, init.headers.get("Authorization"), init.body && JSON.parse(init.body)]);
  if (url.endsWith("/test")) return Response.json({ success: true, message: "测试消息已发送" });
  return Response.json({ success: true, settings });
};
setAuthToken("fixture-login-token");
const draft = notificationDraft(await fetchNotificationSettings());
assert.equal(draft.email.email_pass, "");
assert.equal(draft.onebot.access_token, "");
assert.equal(draft.webhook.url, "");
assert.equal("has_password" in draft.email, false);
assert.equal("has_access_token" in draft.onebot, false);
assert.equal("has_url" in draft.webhook, false);
assert.equal(draft.onebot.qq_user_id, "12345");
draft.onebot.qq_user_id = "";
draft.onebot.qq_group_id = "67890";
assert.deepEqual(await saveNotificationSettings(draft), settings);
assert.equal((await sendNotificationTest()).message, "测试消息已发送");
assert.deepEqual(requests, [
  ["/api/notify/settings", "GET", "Bearer fixture-login-token", undefined],
  ["/api/notify/settings", "POST", "Bearer fixture-login-token", draft],
  ["/api/notify/test", "POST", "Bearer fixture-login-token", {}],
]);
console.log("notifications: persisted fields stay masked, save keeps stored credentials, and test uses saved settings");
