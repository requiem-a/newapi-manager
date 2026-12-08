import { apiGet, apiPost } from "@/shared/api/client";
import type { QueryResponse, QueryResult, SiteAccount, SitesHealthResponse, UsageBaseline } from "@/types";

export function fetchUsageBaseline(): Promise<UsageBaseline> {
  return apiGet<UsageBaseline>("/usage/today");
}

export function saveSiteAccounts(siteId: string, accounts: SiteAccount[]): Promise<void> {
  return apiPost<unknown>(`/site/${encodeURIComponent(siteId)}/accounts`, { accounts }).then(() => undefined);
}

export function querySiteBalances(siteId: string, names?: string[]): Promise<QueryResult[]> {
  return apiPost<QueryResponse>(`/site/${encodeURIComponent(siteId)}/query`, names ? { names } : undefined, { timeoutMs: 300_000 }).then((r) => r.results);
}

export function fetchSitesHealth(): Promise<SitesHealthResponse> {
  return apiGet<SitesHealthResponse>("/sites/health");
}
