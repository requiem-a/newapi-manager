/** Shared read contract for account configuration across management pages. */
import { apiGet } from "@/shared/api/client";
import { responseCollection } from "@/shared/api/collections";
import type { AccountsListPayload, NewapiSite, SitesResponse, SiteAccount } from "@/types";

/** GET /api/sites —— 站点筛选下拉、JSON 分流、_ref 站点标签都要用到 */
export function fetchSites(): Promise<NewapiSite[]> {
  return apiGet<SitesResponse>("/sites").then((r) => responseCollection(r.sites, ["id", "label", "domain"]));
}

/** GET /api/site/{id}/accounts */
export function fetchSiteAccounts(siteId: string): Promise<SiteAccount[]> {
  return apiGet<AccountsListPayload<SiteAccount>>(`/site/${encodeURIComponent(siteId)}/accounts`).then((r) => responseCollection(r.accounts, ["name"]));
}
