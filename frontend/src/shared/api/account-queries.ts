import { useQueries, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import type { NewapiSite, SiteAccount } from "@/types";
import { fetchSites, fetchSiteAccounts } from "@/shared/api/account-data";

export const accountKeys = {
  all: ["accounts"] as const,
  sites: ["accounts", "sites"] as const,
  site: (id: string) => ["accounts", "site-accounts", id] as const,
};

// Every consumer caches the same raw shape; selections never replace that data.
const staleTime = 30_000;
export const accountQueries = {
  sites: { queryKey: accountKeys.sites, queryFn: fetchSites, staleTime },
  site: (id: string) => ({ queryKey: accountKeys.site(id), queryFn: () => fetchSiteAccounts(id), staleTime }),
};

// Aggregate views subscribe to individual sites, so edits and cross-page reads
// share one cache instead of storing a second all-sites map or count cache.
export function useSiteAccounts(sites: NewapiSite[]) {
  const combine = useMemo(() => (results: UseQueryResult<SiteAccount[]>[]) => ({
    data: Object.fromEntries(sites.map((site, i) => [site.id, results[i].data ?? []])) as Record<string, SiteAccount[]>,
    isLoading: results.some((result) => result.isLoading),
    isError: results.some((result) => result.isError),
    error: results.find((result) => result.isError)?.error,
    refetch: () => Promise.all(results.map((result) => result.refetch())),
  }), [sites]);
  return useQueries({ queries: sites.map((site) => accountQueries.site(site.id)), combine });
}
