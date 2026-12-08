import * as Dialog from "@radix-ui/react-dialog";
import { useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Coins, FileCode2, Plus, ShieldCheck, Upload, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { errorMessage } from "@/features/checkin/checkin-format";
import { pricingMonitorKey } from "@/features/pricing/pricing-monitor-api";
import { accountQueries, useSiteAccounts } from "@/shared/api/account-queries";
import { apiPost } from "@/shared/api/client";
import { EmptyState, ErrorState, LoadingState } from "@/shared/components/data-state";
import { PageHeader } from "@/shared/components/page-header";
import { siteRef } from "@/shared/lib/account-ref";
import { cn } from "@/shared/lib/cn";
import { siteAccountIdentity, siteAuthLabel, siteSystem } from "@/shared/lib/site-system";
import { SITE_TIERS, TIER_SITE_LABEL, tierDotClass, tierTextClass } from "@/shared/lib/site-tier";
import type { NewapiSite, NewapiSiteInput, SitesResponse } from "@/types";
import { AllAPIHubImportDialog } from "./all-api-hub-import-dialog";
import { AuthManagerDialog } from "./auth-manager-dialog";
import { SiteAccounts } from "./site-accounts";
import { SiteAccountsJson } from "./site-accounts-json";
import { SiteCard } from "./site-card";
import { SiteConnectionDialog } from "./site-connection-dialog";
import { SiteForm } from "./site-form";
import { SitePricingDialog } from "./site-pricing-dialog";
import { useSiteBalances } from "./use-site-balances";

type SiteDialog =
  | { kind: "edit" | "price" | "connect"; id: string }
  | { kind: "auth" | "json"; id?: string }
  | { kind: "import" };

export function SitesPage() {
  const client = useQueryClient();
  const [searchParams] = useSearchParams();
  const focusedId = searchParams.get("site");
  const sitesQ = useQuery(accountQueries.sites);
  const sites = useMemo(() => sitesQ.data ?? [], [sitesQ.data]);
  const accountsQ = useSiteAccounts(sites);
  const balances = useSiteBalances(accountsQ.data);
  const [search, setSearch] = useState("");
  const [system, setSystem] = useState("all");
  const [showDisabled, setShowDisabled] = useState<boolean>();
  const [showNew, setShowNew] = useState(false);
  const [expanded, setExpanded] = useState<ReadonlyMap<string, boolean>>(new Map());
  const [dialog, setDialog] = useState<SiteDialog | null>(null);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  const busy = saving || balances.refreshing.size > 0;
  const searchTerm = search.trim().toLowerCase();
  const shown = sites.filter((site) => (system === "all" || siteSystem(site) === system) &&
    `${site.label} ${site.domain} ${site.id}`.toLowerCase().includes(searchTerm));
  const enabled = shown.filter((site) => !site.disabled);
  const disabled = shown.filter((site) => site.disabled);
  const disabledOpen = showDisabled ?? disabled.some((site) => site.id === focusedId);
  const selectedSite = dialog && "id" in dialog ? sites.find((site) => site.id === dialog.id) : undefined;
  const dialogSites = selectedSite ? [selectedSite] : sites;
  const enabledAccounts = sites.some((site) => !site.disabled && accountsQ.data[site.id]?.some((account) => !account.disabled));

  function closeDialog() {
    setDialog(null);
  }

  function expand(id: string) {
    setExpanded((previous) => new Map(previous).set(id, true));
  }

  async function refreshAccounts() {
    await Promise.all([
      client.invalidateQueries({ queryKey: ["accounts"] }),
      client.invalidateQueries({ queryKey: ["checkin"] }),
      client.invalidateQueries({ queryKey: ["keys"] }),
    ]);
  }

  async function persistSites(next: NewapiSiteInput[]) {
    if (savingRef.current) throw new Error("正在保存其他站点设置，请稍后再试");
    savingRef.current = true;
    setSaving(true);
    try {
      const { sites: saved } = await apiPost<SitesResponse>("/sites", { sites: next });
      client.setQueryData(accountQueries.sites.queryKey, saved);
      await Promise.all([refreshAccounts(), client.invalidateQueries({ queryKey: pricingMonitorKey })]);
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  async function onAddSite(input: NewapiSiteInput) {
    if (sites.some((site) => site.id === input.id)) throw new Error("这个站点 ID 已经存在，请填写其他 ID");
    await persistSites([...sites, input]);
    expand(input.id);
    setShowNew(false);
    setDialog({ kind: "connect", id: input.id });
    toast.success(`已添加 ${input.label}，现在可以连接账号`);
  }

  function openExistingSite(domain: string) {
    const candidate = (domain.includes("://") ? domain : `https://${domain}`).replace(/\/+$/, "");
    const existing = sites.find((site) => site.domain.replace(/\/+$/, "") === candidate);
    if (!existing) return false;
    expand(existing.id);
    if (existing.disabled) setShowDisabled(true);
    else setDialog({ kind: "connect", id: existing.id });
    return true;
  }

  async function saveSite(site: NewapiSite, patch: Partial<NewapiSite>) {
    await persistSites(sites.map((item) => item.id === site.id ? { ...item, ...patch } : item));
    if (patch.domain !== undefined || patch.use_proxy !== undefined || patch.disabled !== undefined) balances.clear(site.id);
    toast.success(`${site.label} 设置已保存`);
  }

  async function deleteSite(site: NewapiSite) {
    if (!window.confirm(`移除站点 ${site.label}？账号和签到记录会保留。`)) return;
    try {
      await persistSites(sites.filter((item) => item.id !== site.id));
      balances.clear(site.id);
      toast.success(`已移除 ${site.label}`);
    } catch (error) {
      toast.error(errorMessage(error, "站点删除失败，请刷新后重试"));
    }
  }

  function renderSite(site: NewapiSite) {
    const expandedHere = expanded.get(site.id) ?? site.id === focusedId;
    const view = balances.forSite(site);
    return (
      <SiteCard key={site.id} site={site} count={accountsQ.data[site.id]?.length ?? 0}
        busy={busy} refreshing={balances.refreshing.has(site.id)} expanded={expandedHere}
        health={view.health} progress={view.progress} observed={view.observed} since={view.since}
        onExpand={() => setExpanded((previous) => new Map(previous).set(site.id, !expandedHere))}
        onEdit={() => setDialog({ kind: "edit", id: site.id })}
        onPricing={() => setDialog({ kind: "price", id: site.id })}
        onConnect={() => setDialog({ kind: "connect", id: site.id })}
        onDelete={() => void deleteSite(site)}
        onRefresh={() => void balances.refresh([site])}
        onChange={async (patch) => {
          try { await saveSite(site, patch); }
          catch (error) { toast.error(errorMessage(error, "站点设置保存失败，请重试")); }
        }}>
        <SiteAccounts site={site} busy={busy} observations={view.byName} baseline={balances.baseline}
          onRefresh={(selection) => void balances.refresh([site], selection)}
          onAuth={() => setDialog({ kind: "auth", id: site.id })}
          onJson={() => setDialog({ kind: "json", id: site.id })}
          onAccountChange={() => balances.clear(site.id)} />
      </SiteCard>
    );
  }

  if (sitesQ.isPending) return <LoadingState />;
  if (sitesQ.isError) return <ErrorState message={errorMessage(sitesQ.error, "站点列表加载失败")} onRetry={() => void sitesQ.refetch()} />;

  return (
    <div className="space-y-5">
      <PageHeader title="站点与账号" description="管理站点、上游账号、余额与认证"
        actions={<>
          <Button variant="secondary" disabled={busy || !enabledAccounts} onClick={() => void balances.refresh(sites)}>
            <Coins className="size-4" aria-hidden="true" />{balances.refreshing.size ? "正在查余额…" : "查全部站点余额"}
          </Button>
          <Button variant="secondary" disabled={!enabledAccounts} onClick={() => setDialog({ kind: "auth" })}><ShieldCheck className="size-4" aria-hidden="true" />认证管理</Button>
          <Button variant="secondary" disabled={busy || !sites.length || accountsQ.isLoading || accountsQ.isError} onClick={() => setDialog({ kind: "json" })}><FileCode2 className="size-4" aria-hidden="true" />批量编辑 JSON</Button>
          <Button variant="secondary" onClick={() => setDialog({ kind: "import" })}><Upload className="size-4" aria-hidden="true" />导入 All API Hub</Button>
          {sites.length ? <Button aria-expanded={showNew} onClick={() => setShowNew(!showNew)}><Plus className="size-4" aria-hidden="true" />新增站点</Button> : null}
        </>}
      />
      {showNew || !sites.length ? (
        <section className="space-y-3 rounded-lg border bg-card p-4" aria-label="接入新站点">
          <h2 className="font-medium">接入新站点</h2>
          <SiteForm onSave={onAddSite} onExisting={openExistingSite} saving={busy} />
        </section>
      ) : null}
      {accountsQ.isError ? <ErrorState message="部分账号加载失败，请重新加载" onRetry={() => void accountsQ.refetch()} /> : null}
      {sites.length ? (
        <div className="flex flex-wrap items-center gap-3">
          <Input aria-label="搜索站点" placeholder="搜索站点名称或域名" value={search} onChange={(event) => setSearch(event.target.value)} className="max-w-sm" />
          <Select value={system} onValueChange={setSystem}>
            <SelectTrigger className="w-36" aria-label="筛选站点系统"><SelectValue /></SelectTrigger>
            <SelectContent><SelectItem value="all">全部系统</SelectItem><SelectItem value="newapi">New API</SelectItem><SelectItem value="sub2api">Sub2API</SelectItem></SelectContent>
          </Select>
        </div>
      ) : null}
      {shown.length ? SITE_TIERS.map((tier) => {
        const group = enabled.filter((site) => site.tier === tier);
        if (!group.length) return null;
        return (
          <section key={tier} className="space-y-2" aria-label={TIER_SITE_LABEL[tier]}>
            <div className="flex items-center gap-2">
              <span className={tierDotClass(tier)} aria-hidden="true" />
              <h2 className={cn("text-sm font-medium", tierTextClass(tier))}>{TIER_SITE_LABEL[tier]}</h2>
              <span className="text-xs text-muted-foreground">{group.length} 个站点</span>
            </div>
            <div className="space-y-2">{group.map(renderSite)}</div>
          </section>
        );
      }) : sites.length ? <EmptyState message="没有匹配的站点" /> : null}
      {disabled.length ? (
        <section aria-label="已停用站点" className="rounded-lg border bg-card">
          <button type="button" className="flex w-full justify-between gap-3 p-4 text-left text-sm" aria-expanded={disabledOpen} aria-controls="disabled-site-list" onClick={() => setShowDisabled(!disabledOpen)}>
            <span>已停用站点（{disabled.length}）</span><span className="text-muted-foreground">{disabledOpen ? "收起" : "展开"}</span>
          </button>
          <div id="disabled-site-list" hidden={!disabledOpen} className="space-y-2 border-t p-3">{disabledOpen ? disabled.map(renderSite) : null}</div>
        </section>
      ) : null}
      {dialog?.kind === "edit" && selectedSite ? (
        <Dialog.Root open onOpenChange={(open) => { if (!open && !saving) closeDialog(); }}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
            <Dialog.Content className="fixed inset-x-3 top-[8vh] z-50 max-h-[84vh] overflow-y-auto rounded-xl border bg-background p-5 shadow-lg sm:inset-x-auto sm:left-1/2 sm:w-[600px] sm:-translate-x-1/2">
              <Dialog.Title className="mb-4 pr-8 text-lg font-semibold">编辑 {selectedSite.label}</Dialog.Title>
              <Dialog.Description className="sr-only">修改站点显示名称、域名、分区和签到页面</Dialog.Description>
              <SiteForm site={selectedSite} saving={busy} onSave={async (input) => { await saveSite(selectedSite, input); closeDialog(); }} />
              <Dialog.Close disabled={saving} className="absolute right-4 top-4 rounded p-1" aria-label="关闭站点编辑"><X className="size-4" /></Dialog.Close>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      ) : null}
      {dialog?.kind === "price" && selectedSite ? <SitePricingDialog site={selectedSite} onClose={closeDialog} /> : null}
      {dialog?.kind === "connect" && selectedSite ? <SiteConnectionDialog site={selectedSite} onShowAccounts={() => { expand(selectedSite.id); closeDialog(); }} onClose={closeDialog} /> : null}
      {dialog?.kind === "auth" ? <AuthManagerDialog open rows={dialogSites.flatMap((site) => site.disabled ? [] :
        (accountsQ.data[site.id] ?? []).flatMap((account, index) => account.disabled ? [] : [{
          ref: siteRef(site.id, index), name: account.name, providerLabel: site.label, identifier: siteAccountIdentity(account), authLabel: siteAuthLabel(account),
        }]))} onClose={closeDialog} onSessionChanged={() => void refreshAccounts()} /> : null}
      {dialog?.kind === "json" ? <SiteAccountsJson accounts={accountsQ.data} sites={dialogSites} onClose={closeDialog} /> : null}
      {dialog?.kind === "import" ? <AllAPIHubImportDialog open onClose={closeDialog} onImported={() => void refreshAccounts()} /> : null}
    </div>
  );
}
