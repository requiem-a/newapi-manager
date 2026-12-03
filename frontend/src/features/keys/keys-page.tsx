import { accountQueries, useSiteAccounts } from "@/shared/api/account-queries";
import { useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ChevronDown, ChevronRight, Copy, KeyRound, MoreHorizontal, Plus, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { siteAccountIdentity } from "@/shared/lib/site-system";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState, LoadingState } from "@/shared/components/data-state";
import { PageHeader } from "@/shared/components/page-header";
import { ApiError, apiPost } from "@/shared/api/client";
import { siteDotClass } from "@/shared/lib/site-color";
import { SITE_TIERS, TIER_LABEL, tierDotClass } from "@/shared/lib/site-tier";
import { cn } from "@/shared/lib/cn";
import type { ApiKey, CreateKeyRequest, KeyAccountKeys, KeyGroupOption, KeyGroupsRequest, KeyGroupsResult, KeyMutationResponse, KeySystem, KeysListResponse } from "@/types";

import { errorMessage } from "@/features/checkin/checkin-format";
import { buildKeyText, type CopyFormat } from "@/features/keys/key-format";
import { createGroupFields, groupOptionLabel, groupOptionValue, keyGroupLabel, noGroupValue } from "@/features/keys/key-groups";
import { interpretKeyMutation } from "@/features/keys/key-mutation";

const KEY_STATUS: Record<number, string> = { 1: "启用", 2: "已禁用", 3: "已过期", 4: "已耗尽" };

function tsDate(ts: number | null | undefined): string {
  if (!ts || ts < 0) return "-";
  return new Date(ts * 1000).toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
}

interface AccountRefEntry {
  ref: string;
  providerId: string;
  system: KeySystem;
  name: string;
  tier: "public" | "paid";
  providerLabel: string;
  identity: string;
  auth?: string;
  domain?: string;
  disabled?: boolean;
}

interface ProviderGroup {
  id: string;
  tier: "public" | "paid";
  label: string;
  refs: AccountRefEntry[];
}

interface CreationNotice {
  kind: "confirmed" | "unknown";
  message: string;
  checked?: boolean;
  requiresRefresh?: boolean;
}

function accountKey(entry: AccountRefEntry): string {
  return JSON.stringify([entry.ref, entry.system, entry.domain, entry.auth, entry.identity, entry.name, !!entry.disabled]);
}

export function KeysPage() {
  const queryClient = useQueryClient();
  const [format, setFormat] = useState<CopyFormat>("key");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [draftAccount, setCreating] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [newName, setNewName] = useState("");
  const [newQuota, setNewQuota] = useState("");
  const [newDays, setNewDays] = useState("");
  const [newGroup, setNewGroup] = useState("");
  const createInFlight = useRef(false);
  const [groupRefreshCount, setGroupRefreshCount] = useState(0);
  const [creationNotices, setCreationNotices] = useState<Record<string, CreationNotice>>({});
  const [collapsedProviders, setCollapsedProviders] = useState<Set<string>>(new Set());
  const [collapsedAccounts, setCollapsedAccounts] = useState<Set<string>>(new Set());
  const [searchParams] = useSearchParams();
  const scope = searchParams.get("scope");
  const selectedSite = searchParams.get("site");
  const selectedTier = scope === "public" || scope === "paid" ? scope : null;

  const sitesQ = useQuery(accountQueries.sites);
  const tokenQ = useQuery(accountQueries.token);
  const cookieQ = useQuery(accountQueries.cookie);
  const loginQ = useQuery(accountQueries.login);
  // useMemo 稳定引用：避免兜底空数组每次渲染新建引用，扰动下游 useQuery 的依赖判断
  const sites = useMemo(() => sitesQ.data ?? [], [sitesQ.data]);
  const siteAccountsQ = useSiteAccounts(sites);

  const refs: AccountRefEntry[] = useMemo(() => {
    const out: AccountRefEntry[] = [];
    (tokenQ.data ?? []).forEach((a, i) => out.push({ ref: `token:${i}`, providerId: "token", system: "newapi", name: a.name, identity: a.user_id, disabled: a.disabled, tier: "public", providerLabel: "Handle · Token" }));
    (cookieQ.data?.accounts ?? []).forEach((a, i) => out.push({ ref: `cookie:${i}`, providerId: "cookie", system: "newapi", name: a.name, identity: a.api_user, disabled: a.disabled, tier: "public", providerLabel: "Handle · Cookie" }));
    (loginQ.data ?? []).forEach((a, i) => out.push({ ref: `login:${i}`, providerId: "agentrouter", system: "newapi", name: a.name, identity: a.username, disabled: a.disabled, tier: "public", providerLabel: "AgentRouter" }));
    for (const s of sites) {
      (siteAccountsQ.data?.[s.id] ?? []).forEach((a, i) => out.push({ ref: `site:${s.id}:${i}`, providerId: s.id, system: s.system ?? "newapi", name: a.name, domain: s.domain, auth: a.auth ?? "token", identity: siteAccountIdentity(a), disabled: s.disabled || a.disabled, tier: s.tier ?? "public", providerLabel: s.label }));
    }
    return out.filter((entry) => (selectedTier === null || entry.tier === selectedTier) && (!selectedSite || entry.providerId === selectedSite));
  }, [tokenQ.data, cookieQ.data, loginQ.data, siteAccountsQ.data, sites, selectedTier, selectedSite]);

  const providerGroups = useMemo<ProviderGroup[]>(() => {
    const groups: ProviderGroup[] = [];
    for (const tier of SITE_TIERS) {
      const tierRefs = refs.filter((entry) => entry.tier === tier);
      const ids = [...new Set(tierRefs.map((entry) => entry.providerId))];
      for (const id of ids) {
        const entries = tierRefs.filter((entry) => entry.providerId === id);
        groups.push({ id: `${tier}:${id}`, tier, label: entries[0]?.providerLabel ?? id, refs: entries });
      }
    }
    return groups;
  }, [refs]);

  const creatingEntry = refs.find((entry) => !entry.disabled && accountKey(entry) === draftAccount);
  const creating = creatingEntry?.ref;
  const keysQueryKey = ["keys", "list", refs.map(accountKey)] as const;
  const keysQ = useQuery({
    queryKey: keysQueryKey,
    queryFn: ({ signal }) => apiPost<KeysListResponse>("/keys/list", { refs: refs.map((r) => r.ref) }, { signal }),
    enabled: refs.length > 0,
  });
  const groupQuery = useQuery({
    queryKey: ["key-groups", draftAccount, groupRefreshCount],
    queryFn: ({ signal }) => {
      if (!creatingEntry) throw new Error("请重新选择账号");
      const request: KeyGroupsRequest = {
        ref: creatingEntry.ref, refresh: groupRefreshCount > 0,
        expected_name: creatingEntry.name, expected_identity: creatingEntry.identity,
      };
      return apiPost<KeyGroupsResult>("/keys/groups", request, { signal });
    },
    enabled: !!creating,
    gcTime: 0,
    retry: false,
    staleTime: 120_000,
  });

  if (sitesQ.isError) return <ErrorState message={errorMessage(sitesQ.error, "加载失败")} onRetry={() => void sitesQ.refetch()} />;
  const failedSource = [tokenQ, cookieQ, loginQ, siteAccountsQ].find((query) => query.isError);
  if (failedSource) return <ErrorState message={errorMessage(failedSource.error, "账号加载失败")} onRetry={() => void failedSource.refetch()} />;

  const accounts = (keysQ.data?.accounts ?? []).filter((account) => refs.some((entry) => entry.ref === account.ref));
  const selectedCount = accounts.filter((account) => selected.has(account.ref)).length;
  const byRef = new Map(accounts.map((a) => [a.ref, a]));
  const createSystem = creatingEntry?.system ?? "newapi";
  const directory = groupQuery.data;
  const groupError = groupQuery.error instanceof ApiError ? groupQuery.error : undefined;
  const binding = groupQuery.isError ? groupError?.accountBinding : directory?.account_binding;
  const groups = !groupQuery.isError && directory?.ref === creating && directory?.system === createSystem && Array.isArray(directory.groups)
    ? directory.groups : [];
  const selectableGroupValues = new Set(groups.filter((group) => group.selectable).map(groupOptionValue));
  const validGroupSelection = !!binding && !groupQuery.isFetching && (newGroup === noGroupValue(createSystem) || selectableGroupValues.has(newGroup));
  const groupSystemMismatch = !!directory && (directory.system !== createSystem || directory.ref !== creating);
  const groupQueryProblem = groupSystemMismatch
    ? "账号协议在读取期间发生变化，请重新选择账号"
    : groupQuery.isError
      ? errorMessage(groupQuery.error, "分组读取失败")
      : "";

  function toggleRef(ref: string, next: boolean) {
    setSelected((current) => {
      const next2 = new Set(current);
      if (next) next2.add(ref);
      else next2.delete(ref);
      return next2;
    });
  }

  async function copyKeys(scope: "selected" | "all") {
    const targets = scope === "all" ? accounts : accounts.filter((a) => selected.has(a.ref));
    const { text, count, skipped } = buildKeyText(targets, format);
    if (count === 0) {
      toast.info(skipped > 0 ? `没有可复制的密钥（${skipped} 个仍为脱敏状态，可刷新列表重新读取）` : "没有可复制的密钥");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`已复制 ${count} 个密钥${skipped > 0 ? `，跳过 ${skipped} 个脱敏未取到的` : ""}`);
    } catch {
      toast.error("复制失败（需要 HTTPS 或 localhost 环境）");
    }
  }

  function updateAccounts(patches: KeyAccountKeys[]) {
    // 直接展示本次结果；随后再读缓存会把上游失败或不完整的新结果覆盖掉。
    void queryClient.invalidateQueries({ queryKey: ["keys"], refetchType: "none" });
    queryClient.setQueryData<KeysListResponse>(keysQueryKey, (current) => {
      const byRef = new Map((current?.accounts ?? []).map((account) => [account.ref, account]));
      for (const patch of patches) byRef.set(patch.ref, patch);
      return { accounts: refs.flatMap((entry) => byRef.has(entry.ref) ? [byRef.get(entry.ref)!] : []) };
    });
  }

  function setCreationNotice(ref: string, notice: CreationNotice | null) {
    setCreationNotices((current) => {
      const next = { ...current };
      if (notice) next[ref] = notice;
      else delete next[ref];
      return next;
    });
  }

  function openCreate(ref: string, acknowledgeUnknown = false) {
    const notice = creationNotices[ref];
    if (notice?.requiresRefresh || (notice?.kind === "unknown" && (!notice.checked || !acknowledgeUnknown))) return;
    setCreating(ref);
    setNewName("");
    setNewQuota("");
    setNewDays("");
    setNewGroup("");

    setGroupRefreshCount(0);
    setCreationNotice(ref, null);
  }

  function acceptUnknownAndCreate(ref: string) {
    const notice = creationNotices[ref];
    if (notice?.kind !== "unknown" || !notice.checked) return;
    openCreate(ref, true);
  }

  async function refreshAccounts(targetRefs: string[]) {
    if (refreshing || targetRefs.length === 0) return;
    setRefreshing(true);
    try {
      await queryClient.cancelQueries({ queryKey: keysQueryKey, exact: true });
      const result = await apiPost<KeysListResponse>("/keys/list", { refs: targetRefs, refresh: true });
      updateAccounts(result.accounts);
      setCreationNotices((current) => {
        const next = { ...current };
        for (const account of result.accounts) {
          if (!account.success) continue;
          const entry = refs.find((item) => item.ref === account.ref);
          if (!entry) continue;
          const key = accountKey(entry);
          const notice = next[key];
          if (notice?.kind === "confirmed") delete next[key];
          else if (notice?.kind === "unknown") next[key] = { ...notice, checked: true };
        }
        return next;
      });
      const failed = result.accounts.filter((account) => !account.success);
      if (failed.length) toast.error(`${failed.length} 个账号刷新失败：${failed[0].error}`);
      else toast.success("已刷新");
    } catch (err) {
      toast.error(errorMessage(err, "刷新失败"));
    } finally {
      setRefreshing(false);
    }
  }

  async function createKey(now: number) {
    if (!creating || !draftAccount || !newName.trim() || createInFlight.current || mutating || groupQuery.isPending || groupSystemMismatch || !validGroupSelection) return;
    try {
      const unlimited = newQuota.trim() === "";
      const quotaNum = unlimited ? undefined : Number(newQuota);
      if (!unlimited && (!Number.isFinite(quotaNum) || (quotaNum ?? 0) < 0)) {
        toast.error("额度必须是正数，留空表示不限额度");
        return;
      }
      const days = newDays.trim() === "" ? undefined : Number(newDays);
      if (days !== undefined && (!Number.isFinite(days) || days <= 0)) {
        toast.error("有效天数必须是正数，留空表示永不过期");
        return;
      }
      const expired = days === undefined ? -1 : Math.floor(now / 1000) + Math.ceil(days * 86400);
      const groupFields = createGroupFields(createSystem, newGroup);
      if (createSystem === "newapi" && groupFields.group === undefined) return;
      if (createSystem === "sub2api" && newGroup !== noGroupValue(createSystem) && groupFields.group_id === undefined) return;
      createInFlight.current = true;
      setMutating(true);
      await queryClient.cancelQueries({ queryKey: keysQueryKey, exact: true });
      const request: CreateKeyRequest = {
        ref: creating,
        name: newName.trim(),
        unlimited_quota: unlimited,
        ...(unlimited ? {} : { remain_quota: quotaNum }),
        expired_time: expired,
        operation_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join(""),
        account_binding: binding,
        ...groupFields,
      };
      const result = await apiPost<KeyMutationResponse>("/keys/create", request);
      const mutation = interpretKeyMutation(result);
      if (mutation.refreshedAccount) updateAccounts([mutation.refreshedAccount]);
      const outcome = mutation.outcome;
      if (outcome === "unknown") {
        setCreationNotice(draftAccount, {
          kind: "unknown",
          checked: mutation.refreshedAccount !== undefined,
          message: mutation.warning ?? "创建结果不明。先刷新列表核对，确认前不要再次创建。",
        });
        toast.error("创建结果不明，请先刷新列表核对");
      } else if (outcome === "rejected") {
        toast.error(mutation.warning ?? "上游拒绝了密钥创建");

        return;
      } else if (mutation.refreshedAccount) {
        setCreationNotice(draftAccount, mutation.warning ? { kind: "confirmed", message: mutation.warning } : null);
        toast.success(`已创建密钥 ${newName.trim()}`);
      } else {
        setCreationNotice(draftAccount, {
          kind: "confirmed",
          requiresRefresh: true,
          message: mutation.warning ?? "已确认创建，但列表刷新失败。可刷新列表，暂不重复创建。",
        });
        toast.success(`已创建密钥 ${newName.trim()}`);
      }
      setCreating(null);
      setNewName("");
      setNewQuota("");
      setNewDays("");
      setNewGroup("");
    } catch (err) {
      const definiteFailure = err instanceof ApiError && (err.outcome === "not_sent" || err.outcome === "rejected" || err.status === 401);
      if (!definiteFailure) {
        setCreationNotice(draftAccount, {
          kind: "unknown",
          checked: false,
          message: "请求结果不明。先刷新列表核对，确认前不要再次创建。",
        });
        setCreating(null);
        toast.error("创建结果不明，请先刷新列表核对");
      } else {
        toast.error(errorMessage(err, "创建失败"));

      }
    } finally {
      createInFlight.current = false;
      setMutating(false);
    }
  }

  async function deleteKey(ref: string, key: ApiKey) {
    if (mutating) return;
    if (!window.confirm(`删除密钥「${key.name}」？此操作不可撤销。`)) return;
    setMutating(true);
    try {
      await queryClient.cancelQueries({ queryKey: keysQueryKey, exact: true });
      const result = await apiPost<KeyMutationResponse>("/keys/delete", { ref, id: key.id });
      updateAccounts([result.account]);
      toast.success(`已删除 ${key.name}`);
    } catch (err) {
      toast.error(errorMessage(err, "删除失败"));
    } finally {
      setMutating(false);
    }
  }

  const totalKeys = accounts.filter((a) => a.success).reduce((n, a) => n + a.keys.length, 0);

  return (
    <div className="space-y-5">
      <PageHeader
        title={selectedSite ? `${sites.find((site) => site.id === selectedSite)?.label ?? selectedSite} · 密钥` : selectedTier ? `${TIER_LABEL[selectedTier]}密钥` : "密钥"}
        description={`${refs.length} 个账号 · ${totalKeys} 个密钥`}
        actions={
          <Button variant="secondary" size="sm" disabled={refreshing || mutating || refs.length === 0} onClick={() => void refreshAccounts(refs.map((entry) => entry.ref))}>
            <RefreshCw className="size-3.5" aria-hidden="true" />
            {refreshing ? "刷新中…" : "刷新"}
          </Button>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-3 py-2">
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <Checkbox
            checked={accounts.length > 0 && selectedCount === accounts.length ? true : selectedCount > 0 ? "indeterminate" : false}
            onCheckedChange={(checked) => setSelected(checked === true ? new Set(accounts.map((a) => a.ref)) : new Set())}
            aria-label="全选"
          />
          全选（已选 {selectedCount}）
        </label>
        <div className="flex flex-wrap items-center gap-1.5">
          <Select value={format} onValueChange={(v) => setFormat(v as CopyFormat)}>
            <SelectTrigger className="w-32"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="key">纯密钥</SelectItem>
              <SelectItem value="named">带账号名</SelectItem>
              <SelectItem value="json">JSON</SelectItem>
            </SelectContent>
          </Select>
          <Button variant="secondary" size="sm" onClick={() => void copyKeys("selected")} disabled={selectedCount === 0}>
            <Copy className="size-3.5" aria-hidden="true" />
            复制选中
          </Button>
          <Button size="sm" onClick={() => void copyKeys("all")}>
            <Copy className="size-3.5" aria-hidden="true" />
            复制已加载
          </Button>
        </div>
      </div>

      {keysQ.isError ? (
        <ErrorState message={errorMessage(keysQ.error, "密钥加载失败")} onRetry={() => void keysQ.refetch()} />
      ) : keysQ.isLoading || sitesQ.isLoading || siteAccountsQ.isLoading || tokenQ.isLoading || cookieQ.isLoading || loginQ.isLoading ? (
        <LoadingState />
      ) : refs.length === 0 ? (
        <EmptyState message={selectedTier ? `${TIER_LABEL[selectedTier]}分区暂无账号` : "还没有账号——先去「账号管理」添加"} />
      ) : (
        <div className="min-w-0 space-y-4">
          {SITE_TIERS.filter((tier) => selectedTier === null || tier === selectedTier).map((tier) => {
            const tierGroups = providerGroups.filter((group) => group.tier === tier);
            return (
              <section key={tier} className="min-w-0 space-y-2">
                <div className="flex items-center gap-2 px-1">
                  <span className={tierDotClass(tier)} aria-hidden="true" />
                  <h3 className="text-xs font-semibold uppercase tracking-[0.16em] text-muted-foreground">{TIER_LABEL[tier]}</h3>
                  <span className="font-data text-[11px] text-muted-foreground">{tierGroups.reduce((n, group) => n + group.refs.length, 0)} 个账号</span>
                </div>
                {tierGroups.length === 0 ? <p className="rounded-md border border-dashed px-3 py-2 text-xs text-muted-foreground">暂无账号</p> : null}
                <div className="min-w-0 space-y-2">
          {tierGroups.map((group) => {
            const providerCollapsed = collapsedProviders.has(group.id);
            return (
              <section key={group.id} className="overflow-hidden rounded-lg border bg-card">
                <button type="button" className="flex w-full items-center justify-between gap-3 border-b px-4 py-3 text-left hover:bg-muted/30" onClick={() => setCollapsedProviders((current) => { const next = new Set(current); if (next.has(group.id)) next.delete(group.id); else next.add(group.id); return next; })} aria-expanded={!providerCollapsed}>
                  <span className="flex min-w-0 items-center gap-2">
                    {providerCollapsed ? <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" /> : <ChevronDown className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />}
                    <span className={siteDotClass(group.refs[0]?.providerId ?? group.id)} aria-hidden="true" />
                    <span className="truncate text-sm font-medium">{group.label}</span>
                    <Badge variant="secondary" className="text-[11px]">{group.refs.length} 个账号</Badge>
                  </span>
                  <span className="text-[11px] text-muted-foreground">{providerCollapsed ? "展开" : "折叠"}</span>
                </button>
                {!providerCollapsed ? <div className="space-y-2 p-2">
          {group.refs.map((entry, i) => {
            const entryKey = accountKey(entry);
            const notice = creationNotices[entryKey];
            const data = byRef.get(entry.ref);
            const failed = data && !data.success;
            const accountCollapsed = collapsedAccounts.has(entry.ref) && creating !== entry.ref;
            return (
              <section
                key={entry.ref}
                className="animate-in fade-in slide-in-from-bottom-1 fill-mode-both overflow-hidden rounded-md border bg-background duration-300"
                style={{ animationDelay: `${Math.min(i, 10) * 40}ms` }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3">
                  <label className="flex min-w-0 flex-wrap items-center gap-2">
                    <Checkbox checked={selected.has(entry.ref)} onCheckedChange={(c) => toggleRef(entry.ref, c === true)} aria-label={`选择 ${entry.name}`} />
                    <span className={siteDotClass(entry.providerId)} aria-hidden="true" />
                    <span className="truncate text-sm font-medium">{entry.name}</span>
                    {data?.success ? <Badge variant="secondary" className="text-[11px]">{data.keys.length}{data.truncated && data.total_known !== false ? `/${data.total}` : ""} 个密钥{data.cached ? " · 缓存" : ""}</Badge> : null}
                    {failed ? <Badge variant="destructive" className="text-[11px]">加载失败</Badge> : null}
                  </label>
                  <div className="flex items-center gap-1">
                    <Button variant="ghost" size="icon" className="size-7" aria-expanded={!accountCollapsed} onClick={() => setCollapsedAccounts((current) => { const next = new Set(current); if (next.has(entry.ref)) next.delete(entry.ref); else next.add(entry.ref); return next; })} aria-label={`${accountCollapsed ? "展开" : "折叠"} ${entry.name}`}>
                      {accountCollapsed ? <ChevronRight className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
                    </Button>
                    <Button variant="ghost" size="sm" disabled={refreshing || mutating} onClick={() => void refreshAccounts([entry.ref])}>
                      <RefreshCw className="size-3.5" aria-hidden="true" />
                      刷新
                    </Button>
                    <Button variant="ghost" size="sm" disabled={entry.disabled || mutating || refreshing || notice?.kind === "unknown" || notice?.requiresRefresh} onClick={() => openCreate(entryKey)}>
                      <Plus className="size-3.5" aria-hidden="true" />
                      新建
                    </Button>
                  </div>
                </div>

                {!accountCollapsed && (failed ? (
                  <p className="px-4 py-3 text-xs text-destructive">{(data as { error: string }).error}</p>
                ) : data?.success && data.keys.length > 0 ? (
                  <Table className="min-w-[760px] table-fixed">
                    <colgroup>
                      <col style={{ width: "28%" }} />
                      <col style={{ width: "10%" }} />
                      <col style={{ width: "18%" }} />
                      <col style={{ width: "12%" }} />
                      <col style={{ width: "13%" }} />
                      <col style={{ width: "13%" }} />
                      <col style={{ width: "6%" }} />
                    </colgroup>
                    <TableHeader>
                      <TableRow className="hover:bg-transparent">
                        <TableHead>名称</TableHead>
                        <TableHead>状态</TableHead>
                        <TableHead className="text-right">剩余额度</TableHead>
                        <TableHead className="text-right">已用</TableHead>
                        <TableHead>到期</TableHead>
                        <TableHead>最近使用</TableHead>
                        <TableHead className="w-20 text-right">操作</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.keys.map((key) => (
                        <TableRow key={key.id}>
                          <TableCell>
                            <div className="flex items-center gap-1.5 text-xs">
                              <KeyRound className="size-3 text-muted-foreground" aria-hidden="true" />
                              <span className="truncate font-medium" title={key.name}>{key.name}</span>
                              {key.masked ? <Badge variant="outline" className="text-[10px] text-muted-foreground">脱敏</Badge> : null}
                            </div>
                            <div className="mt-0.5 truncate text-[10px] text-muted-foreground">{keyGroupLabel(key, entry.system) ?? "分组信息不可用"}</div>
                            <div className="font-data mt-0.5 truncate text-[10px] text-muted-foreground">{key.masked ? key.key : `${key.key.slice(0, 10)}…`}</div>
                          </TableCell>
                          <TableCell>
                            <span className={cn("text-xs", key.status === 1 ? "text-checkin-done" : key.status === 3 || key.status === 4 ? "text-checkin-failed" : "text-muted-foreground")}>
                              {KEY_STATUS[key.status] ?? `状态 ${key.status}`}
                            </span>
                          </TableCell>
                          <TableCell className="text-right">
                            {key.unlimited_quota ? (
                              <span className="font-data text-xs text-muted-foreground">无限额度</span>
                            ) : (
                              <div className="flex items-center justify-end gap-2">
                                <div className="h-1.5 w-16 overflow-hidden rounded-full bg-muted">
                                  <div
                                    className={cn("h-full rounded-full transition-all duration-500", key.remain_quota / Math.max(0.01, key.used_quota + key.remain_quota) < 0.15 ? "bg-checkin-failed" : "bg-foreground/60")}
                                    style={{ width: `${Math.max(2, (key.remain_quota / Math.max(0.01, key.used_quota + key.remain_quota)) * 100)}%` }}
                                  />
                                </div>
                                <span className="font-data text-xs tabular-nums">${key.remain_quota.toFixed(2)}</span>
                              </div>
                            )}
                          </TableCell>
                          <TableCell className="font-data text-right text-xs">${key.used_quota.toFixed(2)}</TableCell>
                          <TableCell className="font-data text-xs">{tsDate(key.expired_time)}</TableCell>
                          <TableCell className="font-data text-xs">{tsDate(key.accessed_time)}</TableCell>
                          <TableCell className="text-right">
                            <DropdownMenu>
                              <DropdownMenuTrigger asChild>
                                <Button variant="ghost" size="icon" className="size-7" aria-label={`${key.name} 操作`}>
                                  <MoreHorizontal className="size-4" aria-hidden="true" />
                                </Button>
                              </DropdownMenuTrigger>
                              <DropdownMenuContent align="end">
                                {!key.masked ? (
                                  <DropdownMenuItem
                                    onClick={() => {
                                      void navigator.clipboard?.writeText(key.key).then(() => toast.success("已复制"), () => toast.error("复制失败"));
                                    }}
                                  >
                                    <Copy className="size-3.5" aria-hidden="true" />
                                    复制密钥
                                  </DropdownMenuItem>
                                ) : (
                                  <DropdownMenuItem disabled>尚未取得完整密钥</DropdownMenuItem>
                                )}
                                <DropdownMenuItem disabled={mutating || refreshing} className="text-destructive focus:text-destructive" onClick={() => void deleteKey(entry.ref, key)}>
                                  <Trash2 className="size-3.5" aria-hidden="true" />
                                  删除
                                </DropdownMenuItem>
                              </DropdownMenuContent>
                            </DropdownMenu>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                ) : (
                  <p className="px-4 py-3 text-xs text-muted-foreground">{data ? "暂无密钥" : "等待加载密钥"}</p>
                ))}

                {!accountCollapsed && data?.success && data.truncated ? (
                  <p className="px-4 py-2 text-xs text-checkin-pending" role="status">
                    当前列表不完整，已加载 {data.keys.length} 条{data.total_known === false ? "，总数未知" : `，共 ${data.total} 条`}。仅可复制已加载的完整密钥。
                  </p>
                ) : null}
                {!accountCollapsed && data?.success && data.warning ? <p className="px-4 py-2 text-xs text-checkin-pending">{data.warning}</p> : null}
                {!accountCollapsed && notice ? (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-2 text-xs" role="status">
                    <span className={notice.kind === "unknown" ? "text-destructive" : "text-checkin-pending"}>{notice.message}</span>
                    {notice.kind === "unknown" ? (
                      <span className="flex flex-wrap gap-2">
                        <Button size="sm" variant="secondary" disabled={refreshing || mutating} onClick={() => void refreshAccounts([entry.ref])}>刷新列表核对</Button>
                        {notice.checked ? <Button size="sm" variant="ghost" disabled={refreshing || mutating} onClick={() => acceptUnknownAndCreate(entryKey)}>我已核对，开始新建</Button> : null}
                      </span>
                    ) : null}
                    {notice.requiresRefresh ? <Button size="sm" variant="secondary" disabled={refreshing || mutating} onClick={() => void refreshAccounts([entry.ref])}>刷新列表</Button> : null}
                  </div>
                ) : null}

                {creating === entry.ref ? (
                  <div className="space-y-3 border-t bg-muted/20 px-4 py-3">
                    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
                      <div className="space-y-1">
                        <Label htmlFor="create-key-group" className="text-xs">分组</Label>
                        {groupQueryProblem ? <p className="text-[11px] text-checkin-pending">{groupQueryProblem}{binding ? "。仍可明确选择不指定分组。" : "。请刷新分组后再创建。"}</p> : null}
                        {!groupQueryProblem && groupQuery.data?.state === "unsupported" ? <p className="text-[11px] text-muted-foreground">当前站点不支持分组目录查询，可以选择不指定分组。</p> : null}
                        {!groupQueryProblem && groupQuery.data?.state === "empty" ? <p className="text-[11px] text-muted-foreground">当前账号没有可选分组，请明确选择协议允许的不指定分组行为。</p> : null}
                        {!groupQueryProblem && groupQuery.data?.warning ? <p className="text-[11px] text-checkin-pending">{groupQuery.data.warning}</p> : null}
                        <Select
                          value={newGroup}
                          onValueChange={setNewGroup}
                          disabled={mutating || groupQuery.isFetching || groupSystemMismatch || !binding}
                        >
                          <SelectTrigger id="create-key-group" className="h-8 text-xs"><SelectValue placeholder={groupQuery.isPending ? "读取分组中…" : "选择分组"} /></SelectTrigger>
                          <SelectContent>
                            {groups.map((group: KeyGroupOption) => (
                              <SelectItem key={groupOptionValue(group)} value={groupOptionValue(group)} disabled={!group.selectable} title={group.disabled_reason}>
                                {groupOptionLabel(group)}
                              </SelectItem>
                            ))}
                            <SelectItem value={noGroupValue(entry.system)}>
                              {entry.system === "newapi" ? "继承账号分组" : "不绑定分组"}
                            </SelectItem>
                          </SelectContent>
                        </Select>
                        {creating === entry.ref && !groupQuery.isPending ? (
                          <Button type="button" size="sm" variant="ghost" className="h-7 px-1 text-[11px]" disabled={mutating || refreshing} onClick={() => { setNewGroup(""); setGroupRefreshCount((count) => count + 1); }}>
                            刷新分组
                          </Button>
                        ) : null}
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor="create-key-name" className="text-xs">名称</Label>
                        <Input id="create-key-name" maxLength={50} value={newName} onChange={(e) => setNewName(e.target.value)} className="h-8 text-xs" placeholder="my-key" disabled={mutating} />
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor="create-key-quota" className="text-xs">额度（$，留空=无限）</Label>
                        <Input id="create-key-quota" value={newQuota} onChange={(e) => setNewQuota(e.target.value)} className="h-8 text-xs" placeholder="无限" inputMode="decimal" disabled={mutating} />
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor="create-key-days" className="text-xs">有效天数（留空=永不）</Label>
                        <Input id="create-key-days" value={newDays} onChange={(e) => setNewDays(e.target.value)} className="h-8 text-xs" placeholder="永不" inputMode="numeric" disabled={mutating} />
                      </div>
                      <div className="flex items-end gap-2">
                        <Button size="sm" disabled={mutating || refreshing || !newName.trim() || groupQuery.isPending || groupSystemMismatch || !validGroupSelection || notice?.kind === "unknown"} onClick={() => void createKey(Date.now())}>
                          {mutating ? "创建中…" : "创建"}
                        </Button>
                        <Button variant="ghost" size="sm" disabled={mutating || notice?.kind === "unknown" || notice?.requiresRefresh} onClick={() => setCreating(null)}>取消</Button>
                      </div>
                    </div>
                  </div>
                ) : null}
              </section>
            );
          })}
                </div> : null}
              </section>
            );
          })}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
