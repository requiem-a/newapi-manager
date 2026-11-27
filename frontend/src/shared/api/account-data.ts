/** Shared read contract for account configuration across management pages. */
import { apiGet } from "@/shared/api/client";
import { responseCollection } from "@/shared/api/collections";
import type { AccountsListPayload, NewapiSite, SavedConfig, SavedConfigResponse, SitesResponse, SiteAccount, TokenAccount, CookieAccount, LoginAccount } from "@/types";

/** GET /api/sites —— 站点筛选下拉、JSON 分流、_ref 站点标签都要用到 */
export function fetchSites(): Promise<NewapiSite[]> {
  return apiGet<SitesResponse>("/sites").then((r) => responseCollection(r.sites, ["id", "label", "domain"]));
}

/** GET /api/config —— accounts 字段是 cookie 账号；email/monitor 由设置页拥有，这里只读不动 */
export function fetchSavedConfig(): Promise<SavedConfig | null> {
  return apiGet<SavedConfigResponse>("/config").then((r) => {
    if (r.data != null) responseCollection<CookieAccount>(r.data.accounts ?? [], ["name", "api_user"]);
    return r.data;
  });
}

/** GET /api/token/accounts */
export function fetchTokenAccounts(): Promise<TokenAccount[]> {
  return apiGet<AccountsListPayload<TokenAccount>>("/token/accounts").then((r) => responseCollection(r.accounts, ["name", "user_id"]));
}

/** GET /api/login-accounts/accounts */
export function fetchLoginAccounts(): Promise<LoginAccount[]> {
  return apiGet<AccountsListPayload<LoginAccount>>("/login-accounts/accounts").then((r) => responseCollection(r.accounts, ["name", "username"]));
}

/** GET /api/site/{id}/accounts */
export function fetchSiteAccounts(siteId: string): Promise<SiteAccount[]> {
  return apiGet<AccountsListPayload<SiteAccount>>(`/site/${encodeURIComponent(siteId)}/accounts`).then((r) => responseCollection(r.accounts, ["name"]));
}
