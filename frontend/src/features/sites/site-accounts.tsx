import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { planDedupe } from "@/features/accounts/account-dedupe";
import { computeTodayUsed, cookieExpiryInfo, formatMoney } from "@/features/accounts/account-format";
import { saveSiteAccounts } from "@/features/accounts/accounts-api";
import { errorMessage } from "@/features/checkin/checkin-format";
import { fetchSiteAccounts } from "@/shared/api/account-data";
import { accountQueries } from "@/shared/api/account-queries";
import { apiPost } from "@/shared/api/client";
import { ErrorState, LoadingState } from "@/shared/components/data-state";
import { HealthDot } from "@/shared/components/health-dot";
import { SortableTableHead } from "@/shared/components/sortable-table-head";
import { siteRef } from "@/shared/lib/account-ref";
import { failureLabel, healthFromResult } from "@/shared/lib/site-health";
import { siteAccountIdentity, siteAuthLabel } from "@/shared/lib/site-system";
import type { NewapiSite, SiteAccount } from "@/types";
import { SiteAccountEditor } from "./site-account-editor";
import type { BalanceObservation } from "./use-site-balances";

type Sort = { field: string; order: "asc" | "desc" };

function sameAccount(a: SiteAccount, b: SiteAccount) {
  return a.name === b.name && siteAccountIdentity(a) === siteAccountIdentity(b);
}

function mergeAccountEdit(current: SiteAccount, previous: SiteAccount, draft: SiteAccount): SiteAccount {
  if (draft.auth !== previous.auth) return { ...draft, disabled: current.disabled };
  const keys = Object.keys(draft) as (keyof SiteAccount)[];
  const changes = Object.fromEntries(keys.filter((key) => draft[key] !== previous[key]).map((key) => [key, draft[key]]));
  return { ...current, ...changes };
}

export function SiteAccounts({ site, busy, observations, baseline, onRefresh, onAuth, onJson, onAccountChange }: {
  site: NewapiSite;
  busy: boolean;
  observations: Record<string, BalanceObservation>;
  baseline: Record<string, number>;
  onRefresh: (selection?: ReadonlySet<string>) => void;
  onAuth: () => void;
  onJson: () => void;
  onAccountChange: () => void;
}) {
  const queryClient = useQueryClient();
  const query = useQuery(accountQueries.site(site.id));
  const accounts = query.data ?? [];
  const [edit, setEdit] = useState<SiteAccount | "new" | null>(null);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<Sort>({ field: "", order: "asc" });
  const [selected, setSelected] = useState<ReadonlyMap<string, string>>(new Map());

  function selectedAccount(account: SiteAccount) {
    return selected.get(account.name) === siteAccountIdentity(account);
  }

  function setSelection(rows: SiteAccount[], checked: boolean) {
    setSelected((previous) => {
      const next = new Map(previous);
      for (const account of rows) {
        if (checked) next.set(account.name, siteAccountIdentity(account));
        else next.delete(account.name);
      }
      return next;
    });
  }

  async function refreshAfterSave() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["accounts"] }),
      queryClient.invalidateQueries({ queryKey: ["checkin"] }),
      queryClient.invalidateQueries({ queryKey: ["keys"] }),
    ]);
    onAccountChange();
  }

  async function updateAccounts(transform: (latest: SiteAccount[]) => SiteAccount[]) {
    setSaving(true);
    try {
      const current = await fetchSiteAccounts(site.id);
      await saveSiteAccounts(site.id, transform(current));
      await refreshAfterSave();
    } finally {
      setSaving(false);
    }
  }

  async function saveAccount(draft: SiteAccount) {
    if (edit && edit !== "new") {
      await updateAccounts((current) => {
        const position = current.findIndex((account) => sameAccount(account, edit));
        if (position < 0) throw new Error("账号已变化，请刷新后重新编辑");
        return current.map((account, index) => index === position ? mergeAccountEdit(account, edit, draft) : account);
      });
    } else {
      await apiPost(`/site/${encodeURIComponent(site.id)}/accounts/add`, { account: draft });
      await refreshAfterSave();
    }
    toast.success(`已保存账号「${draft.name}」`);
  }

  async function removeAccounts(removals: SiteAccount[]) {
    if (!window.confirm(`确定删除 ${removals.length} 个账号？\n${removals.map((account) => account.name).join("、")}`)) return;
    try {
      await updateAccounts((current) => current.filter((account) => !removals.some((removed) => sameAccount(account, removed))));
      setSelection(removals, false);
      toast.success("已删除选中的账号");
    } catch (error) {
      toast.error(errorMessage(error, "删除失败，请刷新账号后重试"));
    }
  }

  async function toggleAccount(account: SiteAccount) {
    try {
      await updateAccounts((current) => current.map((item) => sameAccount(item, account) ? { ...item, disabled: !item.disabled } : item));
      toast.success(account.disabled ? "账号已启用" : "账号已停用");
    } catch (error) {
      toast.error(errorMessage(error, "账号状态保存失败，请刷新后重试"));
    }
  }

  if (query.isPending) return <LoadingState />;
  if (query.isError) return <ErrorState message={errorMessage(query.error, "账号加载失败")} onRetry={() => void query.refetch()} />;

  const needle = search.trim().toLowerCase();
  const shown = accounts.map((account, index) => ({ account, ref: siteRef(site.id, index) })).filter(({ account }) =>
    !needle || `${account.name} ${siteAccountIdentity(account)}`.toLowerCase().includes(needle));
  const selectedAccounts = accounts.filter(selectedAccount);
  const selectedRefs = new Set(accounts.flatMap((account, index) => selectedAccount(account) ? [siteRef(site.id, index)] : []));
  const locked = saving || busy;
  const isEnabled = (account: SiteAccount) => !site.disabled && !account.disabled;
  const selectedEnabled = selectedAccounts.some(isEnabled);
  const allSelected = shown.length > 0 && shown.every(({ account }) => selectedAccount(account));

  function metrics(account: SiteAccount) {
    const observed = Object.hasOwn(observations, account.name) ? observations[account.name] : undefined;
    const result = isEnabled(account) ? observed?.result : undefined;
    const today = computeTodayUsed(result, baseline[`${site.id}:${account.name}`]);
    return { result, today, time: observed?.time };
  }

  function onSort(field: string, order: Sort["order"]) {
    setSort((before) => ({ field, order: before.field !== field ? order : before.order === "asc" ? "desc" : "asc" }));
  }

  function sortedMetric(account: SiteAccount) {
    const { result, today } = metrics(account);
    return sort.field === "today" ? today ?? -1 : result?.success ? (sort.field === "quota" ? result.quota : result.used) : -1;
  }

  shown.sort((a, b) => {
    if (Boolean(a.account.disabled) !== Boolean(b.account.disabled)) return a.account.disabled ? 1 : -1;
    return sort.field ? (sortedMetric(a.account) - sortedMetric(b.account)) * (sort.order === "asc" ? 1 : -1) : 0;
  });

  return (
    <div className="mt-3 space-y-3 border-t pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={locked || site.disabled} onClick={() => setEdit("new")}>新增账号</Button>
        <Button size="sm" variant="secondary" disabled={locked || !accounts.some(isEnabled)} onClick={() => onRefresh()}>查本站余额</Button>
        {selectedEnabled ? <Button size="sm" variant="secondary" disabled={locked} onClick={() => onRefresh(selectedRefs)}>查选中余额</Button> : null}
        <Button size="sm" variant="secondary" disabled={locked || !accounts.some(isEnabled)} onClick={() => onAuth()}>认证管理</Button>
        <Button size="sm" variant="secondary" disabled={locked} onClick={onJson}>批量编辑 JSON</Button>
        {selectedAccounts.length ? <Button size="sm" variant="ghost" disabled={locked} onClick={() => void removeAccounts(selectedAccounts)}>删除选中</Button> : null}
        {accounts.length > 1 ? (
          <Button size="sm" variant="ghost" disabled={locked} onClick={() => {
            const { removals } = planDedupe(accounts);
            if (removals.length) void removeAccounts(removals);
            else toast.info("本站没有重复账号");
          }}>去重</Button>
        ) : null}
      </div>
      {accounts.length > 4 ? <Input className="max-w-xs" value={search} onChange={(event) => setSearch(event.target.value)} aria-label="搜索本站账号" placeholder="搜索账号名称或用户 ID" /> : null}
      {shown.length ? (
        <div className="overflow-x-auto rounded-md border">
          <Table aria-label={`${site.label} 的账号`}>
            <TableHeader>
              <TableRow>
                <TableHead className="w-8"><Checkbox aria-label="全选本站账号" checked={allSelected ? true : shown.some(({ account }) => selectedAccount(account)) ? "indeterminate" : false}
                  onCheckedChange={(value) => setSelection(shown.map(({ account }) => account), value === true)} /></TableHead>
                <TableHead>账号</TableHead>
                <SortableTableHead field="quota" sortBy={sort.field} sortOrder={sort.order} align="right" onSort={onSort}>余额</SortableTableHead>
                <SortableTableHead field="used" sortBy={sort.field} sortOrder={sort.order} align="right" onSort={onSort}>已用</SortableTableHead>
                <SortableTableHead field="today" sortBy={sort.field} sortOrder={sort.order} align="right" onSort={onSort}>今日</SortableTableHead>
                <TableHead className="text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map(({ account, ref }) => {
                const enabled = isEnabled(account);
                const { result, today, time } = metrics(account);
                const expiry = account.auth === "cookie" ? cookieExpiryInfo(account.cookies?.session) : null;
                const identity = siteAccountIdentity(account);
                return (
                  <TableRow key={ref} className={enabled ? "" : "opacity-70"}>
                    <TableCell><Checkbox aria-label={`选择账号 ${account.name}`} checked={selectedAccount(account)} onCheckedChange={(value) => setSelection([account], value === true)} /></TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1.5 text-xs font-medium">
                        {enabled ? <HealthDot health={healthFromResult(result)} subject={`${site.label} ${account.name}`}
                          detail={result && !result.success ? failureLabel(result) : undefined} syncedAt={time} readOnly={locked}
                          onRefresh={() => onRefresh(new Set([ref]))} /> : <Badge variant="outline">已停用</Badge>}
                        {account.name}
                      </div>
                      <div className="mt-1 text-[11px] text-muted-foreground">{[siteAuthLabel(account), identity, expiry?.label].filter(Boolean).join(" · ")}</div>
                    </TableCell>
                    <TableCell className="text-right font-data">{formatMoney(result?.success ? result.quota : undefined)}</TableCell>
                    <TableCell className="text-right font-data">{formatMoney(result?.success ? result.used : undefined)}</TableCell>
                    <TableCell className="text-right font-data">{formatMoney(today)}</TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-1 whitespace-nowrap">
                        <Button size="sm" variant="ghost" disabled={locked} onClick={() => setEdit(account)}>编辑</Button>
                        <Button size="sm" variant="ghost" disabled={locked} onClick={() => void toggleAccount(account)}>{account.disabled ? "启用" : "停用"}</Button>
                        <Button size="sm" variant="ghost" disabled={locked} onClick={() => void removeAccounts([account])}>删除</Button>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      ) : <p className="text-sm text-muted-foreground">{accounts.length ? "没有匹配的账号" : "本站还没有账号"}</p>}
      {edit ? <SiteAccountEditor site={site} account={edit === "new" ? undefined : edit} onSave={saveAccount} onClose={() => setEdit(null)} /> : null}
    </div>
  );
}
