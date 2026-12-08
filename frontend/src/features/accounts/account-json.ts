import type { NewapiSite, SiteAccount } from "@/types";

const supportedAuth = new Set(["token", "cookie", "session", "password", "login"]);

export function classifyJsonAccounts(parsed: unknown[], sites: readonly NewapiSite[], defaultSiteId?: string): Record<string, SiteAccount[]> {
  const accounts = Object.fromEntries(sites.map((site) => [site.id, [] as SiteAccount[]]));
  for (const [index, entry] of parsed.entries()) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new Error(`第 ${index + 1} 条账号必须是 JSON 对象`);
    }
    const { provider, name, auth, user_id, api_user, ...fields } = entry as Record<string, unknown>;
    if (typeof name !== "string" || !name.trim()) throw new Error(`请填写第 ${index + 1} 条账号的 name`);
    const siteId = provider === undefined ? defaultSiteId : provider;
    if (typeof siteId !== "string" || !Object.hasOwn(accounts, siteId)) {
      throw new Error(`账号「${name}」的站点不存在，请将 provider 改为已接入的站点 ID`);
    }
    const mode = auth ?? (fields.cookies && !fields.access_token ? "cookie" : "token");
    if (typeof mode !== "string" || !supportedAuth.has(mode)) {
      throw new Error(`账号「${name}」的 auth 无法识别，请修改认证方式`);
    }
    accounts[siteId].push({
      ...fields,
      name,
      auth: mode as SiteAccount["auth"],
      ...(user_id != null ? { user_id: String(user_id) } : {}),
      ...(api_user !== undefined ? { api_user: api_user === null ? null : String(api_user) } : {}),
    });
  }
  return accounts;
}

export function serializeAccountsToJson(accounts: Readonly<Record<string, readonly SiteAccount[]>>, sites: readonly NewapiSite[]): string {
  const rows = sites.flatMap((site) => (accounts[site.id] ?? []).map((account) => ({
    ...account,
    auth: account.auth ?? "token",
    provider: site.id,
  })));
  return JSON.stringify(rows, null, 2);
}
