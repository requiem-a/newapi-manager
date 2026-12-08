import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";

import { fetchSitesHealth, fetchUsageBaseline, querySiteBalances } from "@/features/accounts/accounts-api";
import { queryBalanceTargets } from "@/features/accounts/balance-query";
import { siteRef } from "@/shared/lib/account-ref";
import { aggregateHealth, healthFromRecord, healthFromResult, parseRecordTime, worstFailureText } from "@/shared/lib/site-health";
import type { NewapiSite, QueryResult, SiteAccount } from "@/types";

export interface BalanceObservation {
  result: QueryResult;
  time: number;
}

export function useSiteBalances(accounts: Record<string, SiteAccount[]>) {
  const [refreshing, setRefreshing] = useState<ReadonlySet<string>>(new Set());
  const [latest, setLatest] = useState<Record<string, { useProxy: boolean; results: Record<string, BalanceObservation> }>>({});
  const inFlight = useRef(false);
  const healthQ = useQuery({
    queryKey: ["accounts", "sites-health"],
    queryFn: fetchSitesHealth,
    refetchInterval: refreshing.size ? 1000 : false,
  });
  const baselineQ = useQuery({ queryKey: ["accounts", "baseline"], queryFn: fetchUsageBaseline });

  async function refresh(sites: readonly NewapiSite[], selected?: ReadonlySet<string>) {
    if (inFlight.current) return;
    const targets = sites.flatMap((site) => site.disabled ? [] : (accounts[site.id] ?? []).flatMap((account, i) => {
      const ref = siteRef(site.id, i);
      return account.disabled || (selected && !selected.has(ref)) ? [] : [{ ref, providerId: site.id, keyPrefix: site.id, name: account.name }];
    }));
    if (!targets.length) {
      toast.info("没有可查询的启用账号");
      return;
    }

    inFlight.current = true;
    const siteIds = new Set(targets.map((target) => target.providerId));
    setRefreshing(siteIds);
    try {
      const results = await queryBalanceTargets(targets, undefined, (group) => querySiteBalances(group[0].providerId, selected ? group.map((target) => target.name) : undefined));
      const time = Date.now();
      setLatest((previous) => {
        const next = { ...previous };
        for (const site of sites) {
          if (!siteIds.has(site.id)) continue;
          const older = previous[site.id];
          const observed = Object.fromEntries(targets.filter((target) => target.providerId === site.id).map((target) => [
            target.name, { result: results[`${site.id}:${target.name}`], time },
          ]));
          next[site.id] = {
            useProxy: site.use_proxy,
            results: { ...(selected && older && older.useProxy === site.use_proxy ? older.results : {}), ...observed },
          };
        }
        return next;
      });
      const values = Object.values(results);
      const success = values.filter((result) => result.success).length;
      const failed = values.length - success;
      if (failed === 0) toast.success(`已更新 ${success} 个账号的余额`);
      else if (success === 0) toast.error(`${failed} 个账号查询失败，请查看健康圆点`);
      else toast.warning(`已更新 ${success} 个账号，${failed} 个查询失败`);
      await Promise.all([healthQ.refetch(), baselineQ.refetch()]);
    } finally {
      inFlight.current = false;
      setRefreshing(new Set());
    }
  }

  function clear(siteId: string) {
    setLatest((previous) => {
      const next = { ...previous };
      delete next[siteId];
      return next;
    });
  }

  function forSite(site: NewapiSite) {
    const record = healthQ.data?.health[site.id];
    const snapshot = latest[site.id];
    const current = snapshot && snapshot.useProxy === site.use_proxy ? snapshot.results : {};
    const since = record && record.use_proxy === site.use_proxy ? parseRecordTime(record.time, Date.now()) : 0;
    const persisted = Object.fromEntries((since && record ? record.results : []).map((row): [string, BalanceObservation] => [row.name, {
      result: row.success
        ? { name: row.name, success: true, quota: row.quota ?? 0, used: row.used ?? 0, username: "" }
        : { name: row.name, success: false, error: row.error || "查询失败", reason: row.reason ?? undefined },
      time: since,
    }]));
    const byName = { ...persisted, ...Object.fromEntries(Object.entries(current).filter(([name, item]) => item.time >= (persisted[name]?.time ?? 0))) };
    const observed = (accounts[site.id] ?? []).flatMap((account) => !account.disabled && Object.hasOwn(byName, account.name) ? [byName[account.name].result] : []);
    const time = Math.max(since, 0, ...Object.values(current).map((entry) => entry.time));
    return {
      byName,
      observed: observed.filter((result) => result.success),
      since: time || undefined,
      health: Object.keys(current).length
        ? { health: aggregateHealth(observed.map(healthFromResult)), detail: worstFailureText(observed), syncedAt: time }
        : healthFromRecord(record, site.use_proxy),
      progress: refreshing.has(site.id) && record?.running && record.total ? { done: record.results.length, total: record.total } : null,
    };
  }

  return { forSite, clear, refresh, refreshing, baseline: baselineQ.data?.baseline ?? {} };
}
