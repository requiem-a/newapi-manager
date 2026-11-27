/**
 * 可视化 ↔ JSON 双模式的纯转换逻辑（不含 React、不含网络请求）。
 *
 * 对照 docs/frontend-contract.md 「关键交互行为 · 可视化 ↔ JSON 双模式」与
 * templates/index.html 的 syncToJsonView(:1161) / syncFromJsonView(:1170) 移植：
 *
 * JSON 数组按字段特征分流（顺序不可颠倒——一个条目可能同时满足多个粗略条件）：
 *   1. 有 cookies 且 provider 命中站点 → 站点 Cookie 账号
 *   2. 有 access_token 且 provider 命中站点 → 站点 Token 账号
 *   3. 有 access_token（其它）→ Handle Token
 *   4. 有 username + password → AgentRouter
 *   5. 其余 → Handle Cookie
 *
 * 站点被删除后，记录落回对应的 Handle 桶，并保留 provider。
 */

import type { CookieAccount, LoginAccount, NewapiSite, SiteAccount, TokenAccount } from "@/types";

import type { DedupeBuckets } from "@/features/accounts/account-dedupe";

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "";
  return String(value);
}

export interface JsonClassifyResult {
  buckets: DedupeBuckets;
  /** 数组里形状完全无法识别（非对象）的条目数，供界面提示「已忽略 N 条」 */
  skipped: number;
}

/** 把 JSON.parse 后的数组分流成四类账号桶。调用方负责保证传入的确实是数组。 */
export function classifyJsonAccounts(parsed: unknown[], sites: readonly NewapiSite[]): JsonClassifyResult {
  const siteIds = new Set(sites.map((site) => site.id));
  const token: TokenAccount[] = [];
  const cookie: CookieAccount[] = [];
  const login: LoginAccount[] = [];
  const site: Record<string, SiteAccount[]> = {};
  for (const s of sites) site[s.id] = [];

  let skipped = 0;
  for (const raw of parsed) {
    if (!isPlainObject(raw)) {
      skipped += 1;
      continue;
    }
    const name = str(raw.name);
    const accessToken = typeof raw.access_token === "string" ? raw.access_token : "";
    const provider = typeof raw.provider === "string" ? raw.provider : "";
    const hasCookies = isPlainObject(raw.cookies);
    const cookies: Record<string, string> = {};
    for (const [key, value] of Object.entries(hasCookies ? raw.cookies as Record<string, unknown> : {})) cookies[key] = str(value);
    const siteFields = {
      ...(typeof raw.access_token === "string" ? { access_token: raw.access_token } : {}),
      ...(raw.user_id != null ? { user_id: str(raw.user_id) } : {}),
      ...(typeof raw.upstream_session_token === "string" ? { upstream_session_token: raw.upstream_session_token } : {}),
      ...(typeof raw.upstream_refresh_token === "string" ? { upstream_refresh_token: raw.upstream_refresh_token } : {}),
      ...(typeof raw.upstream_session_expires_at === "number" && Number.isFinite(raw.upstream_session_expires_at) ? { upstream_session_expires_at: raw.upstream_session_expires_at } : {}),
      ...(hasCookies ? { cookies } : raw.cookies === null ? { cookies: null } : {}),
      ...(raw.api_user != null ? { api_user: str(raw.api_user) } : raw.api_user === null ? { api_user: null } : {}),
      ...(typeof raw.disabled === "boolean" ? { disabled: raw.disabled } : {}),
    };

    if ((raw.auth === "session" || raw.auth === "password") && siteIds.has(provider)) {
      site[provider].push({
        ...siteFields,
        name,
        auth: raw.auth,
        upstream_session_token: str(raw.upstream_session_token),
        ...(typeof raw.email === "string" ? { email: raw.email } : {}),
        ...(typeof raw.password === "string" ? { password: raw.password } : {}),
      });
      continue;
    }
    if (raw.auth === "session" || (raw.auth === "password" && provider)) {
      throw new Error(`账号 ${name} 的站点 ${provider} 尚未注册，请先接入站点`);
    }

    // 显式认证类型优先；Token 记录可能还保留旧 Cookie 字段，不能因 JSON 往返被改成 Cookie。
    if (siteIds.has(provider) && (raw.auth === "cookie" || (raw.auth !== "token" && hasCookies))) {
      site[provider].push({ ...siteFields, name, auth: "cookie", cookies, api_user: str(raw.api_user) });
    } else if (accessToken && siteIds.has(provider)) {
      site[provider].push({ ...siteFields, name, auth: "token", access_token: accessToken, user_id: str(raw.user_id) });
    } else if (hasCookies && raw.auth === "cookie") {
      cookie.push({ ...siteFields, name, auth: "cookie", cookies, api_user: str(raw.api_user), ...(provider ? { provider } : {}) });
    } else if (accessToken) {
      token.push({
        name, access_token: accessToken, user_id: str(raw.user_id), provider: provider || "anyrouter",
        ...(raw.auth === "token" ? { auth: "token" as const } : {}),
        ...(typeof raw.disabled === "boolean" ? { disabled: raw.disabled } : {}),
      });
    } else if (typeof raw.username === "string" && raw.username && typeof raw.password === "string" && raw.password) {
      login.push({ name, username: raw.username, password: raw.password });
    } else {
      cookie.push({ name, cookies, api_user: str(raw.api_user), ...(provider ? { provider } : {}) });
    }
  }
  return { buckets: { token, cookie, login, site }, skipped };
}

/** 四类账号桶合并序列化为一份 JSON 文本；站点账号靠 provider:"<site_id>" 标记，保证往返无损。 */
export function serializeAccountsToJson(buckets: DedupeBuckets, sites: readonly NewapiSite[]): string {
  const merged: unknown[] = [...buckets.token, ...buckets.cookie, ...buckets.login];
  const siteIds = new Set([...sites.map((site) => site.id), ...Object.keys(buckets.site)]);
  for (const siteId of siteIds) {
    for (const account of buckets.site[siteId] ?? []) {
      merged.push({ ...account, auth: account.auth ?? "token", provider: siteId });
    }
  }
  return JSON.stringify(merged, null, 2);
}

/** JSON 面板的示例覆盖三类账号及两种站点认证。 */
export const exampleAccountsJson = JSON.stringify(
  [
    { name: "示例账号1（Token 方式）", access_token: "your_access_token_here", user_id: "12345", provider: "anyrouter" },
    { name: "示例账号2（Cookie 方式）", cookies: { session: "your_session_cookie" }, api_user: "67890" },
    { name: "示例账号3（new-api 站点，provider 填站点 ID）", access_token: "your_access_token_here", user_id: "11962", provider: "gorouter" },
    { name: "示例账号4（New API Cookie）", auth: "cookie", cookies: { session: "your_session_cookie" }, api_user: "11963", provider: "gorouter" },
    { name: "示例账号5（AgentRouter）", username: "your_username", password: "your_password" },
  ],
  null,
  2,
);
