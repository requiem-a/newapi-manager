import { accountQueries, useSiteAccounts } from "@/shared/api/account-queries";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, Loader2, Plus, Radar, ShieldCheck, Trash2, Ban } from "lucide-react";
import { toast } from "sonner";
import { Link } from "react-router-dom";
import { checkinProvider, hasCheckin, manualCheckin, siteSystem, systemLabel } from "@/shared/lib/site-system";
import { SiteCheckinForm } from "./site-checkin-form";
import { sitePresets } from "./site-presets";
import { SitePricingDialog } from "./site-pricing-dialog";
import { SiteConnectionDialog } from "./site-connection-dialog";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, LoadingState } from "@/shared/components/data-state";
import { HealthDot } from "@/shared/components/health-dot";
import { PageHeader } from "@/shared/components/page-header";
import { apiPost } from "@/shared/api/client";
import { getSiteTurnstile } from "@/features/checkin/checkin-api";
import { siteDotClass } from "@/shared/lib/site-color";
import { aggregateHealth, worstFailureText, healthFromErrorText, healthFromRecord, healthFromResult, type SiteHealthEntry } from "@/shared/lib/site-health";
import { SITE_TIERS, TIER_DESCRIPTION, TIER_SITE_LABEL, tierDotClass, tierTextClass } from "@/shared/lib/site-tier";
import { cn } from "@/shared/lib/cn";
import type { NewapiSite, SiteProbeInfo, SiteProbeResponse, SiteSystem, SiteTier, SitesResponse } from "@/types";

import { fetchSitesHealth, querySiteBalances } from "@/features/accounts/accounts-api";
import { errorMessage } from "@/features/checkin/checkin-format";

export function SitesPage() {
  const queryClient = useQueryClient();
  const sitesQ = useQuery(accountQueries.sites);
  const sites = useMemo(() => sitesQ.data ?? [], [sitesQ.data]);

  const siteAccountsQ = useSiteAccounts(sites);

  const [pricingSite, setPricingSite] = useState<NewapiSite | null>(null);
  const [connectionSiteId, setConnectionSiteId] = useState<string | null>(null);
  const [showDisabled, setShowDisabled] = useState(false);
  const [systemFilter, setSystemFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [newSystem, setNewSystem] = useState<SiteSystem | "auto">("auto");
  const [newCheckinURL, setNewCheckinURL] = useState("");
  const [newId, setNewId] = useState("");
  const [newLabel, setNewLabel] = useState("");
  const [newDomain, setNewDomain] = useState("");
  const [newTier, setNewTier] = useState<SiteTier>("public");
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<(SiteProbeInfo & { domain: string }) | null>(null);
  const probeGeneration = useRef(0);
  const [adding, setAdding] = useState(false);
  const [savingTier, setSavingTier] = useState<string | null>(null);
  // 健康态只活在组件本地：不落盘、不进 React Query 缓存。绝不能复用 accounts 的
  // "site-accounts" / "site-account-counts" 键——那两个键存的是数组和数字，
  // 塞进去会让账号页渲染 (1 ?? []).entries() 时崩掉。
  const [health, setHealth] = useState<Record<string, SiteHealthEntry>>({});
  const [healthLoading, setHealthLoading] = useState<string | null>(null);
  const loadingRef = useRef<string | null>(null);
  useEffect(() => {
    loadingRef.current = healthLoading;
  }, [healthLoading]);

  // 上次查询结论（落盘在服务器）：刷新/切页回来据此种子出健康点，不再回灰点（BUG#1）。
  // 查询进行中时每秒轮询，把「已查完 X / Y」的实时进度喂给 tooltip。
  const healthQ = useQuery({
    queryKey: ["accounts", "sites-health"],
    queryFn: fetchSitesHealth,
    refetchInterval: () => (loadingRef.current ? 1000 : false),
  });
  const persistedHealth = useMemo(() => {
    const records = healthQ.data?.health;
    const next: Record<string, SiteHealthEntry> = {};
    if (!records) return next;
    for (const site of sites) {
      // 出口与记录时不符的作废（健康结论与出口绑定），保持灰点等手查
      const seeded = healthFromRecord(records[site.id], site.use_proxy);
      if (seeded) next[site.id] = seeded;
    }
    return next;
  }, [healthQ.data, sites]);

  if (sitesQ.isError) return <ErrorState message={errorMessage(sitesQ.error, "站点列表加载失败")} onRetry={() => void sitesQ.refetch()} />;

  async function onProbe() {
    if (!newDomain.trim()) {
      toast.error("先填域名，例如 api.example.com");
      return;
    }
    setProbing(true);
    setProbeResult(null);
    const requestGeneration = ++probeGeneration.current;
    const domain = newDomain.trim();
    try {
      const res = await apiPost<SiteProbeResponse>("/sites/probe", { domain, system: newSystem });
      if (requestGeneration !== probeGeneration.current) return undefined;
      setProbeResult({ domain, ...res.info });
      toast.success(`探测成功：${res.info.system_name}`);
      if (!newId) setNewId(newDomain.trim().replace(/^https?:\/\//, "").split(".")[0]?.replace(/[^a-z0-9-]/gi, "") ?? "");
      if (!newLabel) setNewLabel(res.info.system_name);
      if (res.info.checkin_discovery?.state === "found" && !newCheckinURL) setNewCheckinURL(res.info.checkin_discovery.url ?? "");
      return res.info;
    } catch (err) {
      toast.error(errorMessage(err, "探测失败：所选系统不匹配或站点无法访问"));
    } finally {
      if (requestGeneration === probeGeneration.current) setProbing(false);
    }
  }

  async function onAdd(event: FormEvent) {
    event.preventDefault();
    if (!newDomain.trim()) {
      toast.error("请填写站点网址");
      return;
    }
    const normalizedDomain = (newDomain.trim().includes("://") ? newDomain.trim() : `https://${newDomain.trim()}`).replace(/\/+$/, "");
    const existing = sites.find((site) => site.domain.replace(/\/+$/, "") === normalizedDomain);
    if (existing) {
      setConnectionSiteId(existing.id);
      return;
    }
    const detected = probeResult?.domain === newDomain.trim() ? probeResult : await onProbe();
    const system = newSystem === "auto" ? detected?.system : newSystem;
    if (!system) return;
    const id = newId.trim() || newDomain.trim().replace(/^https?:\/\//, "").split(".")[0]?.replace(/[^a-z0-9-]/gi, "") || "site";
    const label = newLabel.trim() || detected?.system_name || id;
    if (!/^[a-z0-9][a-z0-9-]*$/i.test(id)) {
      toast.error("站点 ID 只能含字母、数字和连字符");
      return;
    }
    if (sites.some((s) => s.id === id)) {
      toast.error(`站点 ID「${id}」已存在，可在已有站点中连接账号`);
      return;
    }
    const domain = newDomain.trim();
    if (/^http:\/\//i.test(domain)) {
      const proceed = window.confirm("你输入的是 http:// 站点。内嵌签到会通过明文 HTTP 发送账号访问密钥，存在被窃听风险。仍要添加吗？");
      if (!proceed) return;
    }
    setAdding(true);
    try {
      // 原样提交用户输入：后端对不带 scheme 的裸域名补 https://，
      // 这里若先把 scheme 剥掉，会把用户显式写的 http:// 也强行变成 https://
      const checkinURL = newCheckinURL.trim() || detected?.checkin_discovery?.url || "";
      const checkinProvider = checkinURL ? "manual" : detected?.checkin_discovery?.provider ?? "none";
      const quotaPerUnit = detected?.quota_per_unit;
      const input = { id, label, domain, tier: newTier, system, checkin_provider: checkinProvider,
        ...(quotaPerUnit && Number.isSafeInteger(quotaPerUnit) && quotaPerUnit > 0 ? { quota_per_unit: quotaPerUnit } : {}),
        auto_checkin: false, ...(checkinURL ? { checkin_url: checkinURL } : {}) };
      await apiPost<SitesResponse>("/sites", { sites: [...sites, input] });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      setHealth({}); // 整表替换：站点集合变了，旧的逐站结论不再对应得上
      toast.success(`已接入 ${input.label}，继续连接账号`);
      setConnectionSiteId(input.id);
      setNewId("");
      setNewLabel("");
      setNewDomain("");
      setNewTier("public");
      setNewCheckinURL("");
      setProbeResult(null);
    } catch (err) {
      toast.error(errorMessage(err, "添加失败"));
    } finally {
      setAdding(false);
    }
  }

  async function onDelete(site: NewapiSite) {
    if (!window.confirm(`删除站点 ${site.label}？\n\n只从站点清单移除，账号数据与签到状态会保留在服务器上——重新添加同 ID 站点即可恢复。`)) return;
    try {
      await apiPost<SitesResponse>("/sites", { sites: sites.filter((s) => s.id !== site.id) });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      setHealth({}); // 同上：整表替换后逐站结论作废
      toast.success(`已移除 ${site.label}（账号数据已保留）`);
    } catch (err) {
      toast.error(errorMessage(err, "删除失败"));
    }
  }

  /** 改分区。POST /api/sites 是整表替换，所以要把改完的完整清单回写（分区只影响统计口径，不动账号数据） */
  async function onTierChange(site: NewapiSite, tier: SiteTier) {
    if (site.tier === tier) return;
    setSavingTier(site.id);
    try {
      await apiPost<SitesResponse>("/sites", { sites: sites.map((s) => (s.id === site.id ? { ...s, tier } : s)) });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      toast.success(`${site.label} 已归入${TIER_SITE_LABEL[tier]}`);
    } catch (err) {
      toast.error(errorMessage(err, "切换分区失败"));
    } finally {
      setSavingTier(null);
    }
  }

  /**
   * 点健康点：只重查这一个站点，不碰其它站点。
   *
   * 整站被拒（站点不存在 / 没账号 / 重名）走 catch——后端这几种都是 HTTP 200 +
   * `{success:false}`，被 client.ts 的 unwrapEnvelope 抛成 ApiError。它们是配置问题而非
   * 网络问题，所以统一交给 healthFromErrorText 按文案分流，并把后端原文原样塞进 tooltip。
   */
  async function onRefreshHealth(site: NewapiSite) {
    if (healthLoading) return;
    if (site.disabled) {
      toast.info(`${site.label} 已禁用，不参与查询。先在卡片上打开「启用」再查`);
      return;
    }
    setHealthLoading(site.id);
    try {
      const results = await querySiteBalances(site.id);
      setHealth((prev) => ({
        ...prev,
        [site.id]: {
          health: aggregateHealth(results.map(healthFromResult)),
          detail: worstFailureText(results),
          syncedAt: Date.now(),
        },
      }));
    } catch (err) {
      const detail = errorMessage(err, "查询失败");
      setHealth((prev) => ({ ...prev, [site.id]: { health: healthFromErrorText(detail), detail, syncedAt: Date.now() } }));
      toast.error(`${site.label} 查询失败：${detail}`);
    } finally {
      // 落盘记录在查询期间已被增量更新，拉一次让 tooltip 的「上次同步」对上
      void healthQ.refetch();
      setHealthLoading(null);
    }
  }

  /** 切代理开关。同样是整表回写；后端连接池缓存键带代理模式，改完立刻生效、不用重启 */
  async function onToggleProxy(site: NewapiSite, useProxy: boolean) {
    setSavingTier(site.id);
    try {
      await apiPost<SitesResponse>("/sites", { sites: sites.map((s) => (s.id === site.id ? { ...s, use_proxy: useProxy } : s)) });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      // 健康态和出口绑定（后端 Turnstile 缓存键就是 turnstile:{id}:{domain}:{proxy|direct}），
      // 换了出口上一轮的结论立刻失效，必须退回灰点重查
      setHealth((prev) => {
        const next = { ...prev };
        delete next[site.id];
        return next;
      });
      toast.success(useProxy ? `${site.label} 已改为走本地代理` : `${site.label} 已改为直连`);
    } catch (err) {
      toast.error(errorMessage(err, "保存失败"));
    } finally {
      setSavingTier(null);
    }
  }

  /** 禁用整站：余额查询 / 签到 / 每日快照 / 总览统计全部跳过，其下账号随之不参与 */
  async function onToggleDisabled(site: NewapiSite, disabled: boolean) {
    setSavingTier(site.id);
    try {
      await apiPost<SitesResponse>("/sites", { sites: sites.map((s) => (s.id === site.id ? { ...s, disabled } : s)) });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      setHealth((prev) => {
        const next = { ...prev };
        delete next[site.id];
        return next;
      });
      toast.success(disabled ? `${site.label} 已禁用：不再查询、签到或计入统计` : `${site.label} 已重新启用`);
    } catch (err) {
      toast.error(errorMessage(err, "保存失败"));
    } finally {
      setSavingTier(null);
    }
  }

  async function saveSiteCheckin(site: NewapiSite, patch: Partial<NewapiSite>) {
    setSavingTier(site.id);
    try {
      await apiPost<SitesResponse>("/sites", { sites: sites.map((item) => item.id === site.id ? { ...item, ...patch } : item) });
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["accounts"] }), queryClient.invalidateQueries({ queryKey: ["checkin"] })]);
      toast.success("本站签到设置已保存");
    } catch (error) { toast.error(errorMessage(error, "保存失败")); } finally { setSavingTier(null); }
  }
  const shownSites = sites.filter((site) => (systemFilter === "all" || siteSystem(site) === systemFilter) && `${site.label} ${site.domain}`.toLowerCase().includes(search.trim().toLowerCase()));

  const disabledSites = shownSites.filter((site) => site.disabled);
  function renderCard(site: NewapiSite, index: number) {
    const rec = healthQ.data?.health[site.id];
    const progress = healthLoading === site.id && rec?.running && rec.total ? { done: rec.results.length, total: rec.total } : null;
    return <SiteCard key={site.id} site={site} count={siteAccountsQ.data[site.id]?.length ?? 0} observed={rec?.results.filter((result) => result.success) ?? []} observedAt={rec?.time} index={index} saving={savingTier === site.id} health={health[site.id] ?? persistedHealth[site.id]} healthLoading={healthLoading === site.id} progress={progress} onRefreshHealth={() => void onRefreshHealth(site)} onTierChange={(next) => void onTierChange(site, next)} onToggleProxy={(useProxy) => void onToggleProxy(site, useProxy)} onToggleDisabled={(disabled) => void onToggleDisabled(site, disabled)} onDelete={() => void onDelete(site)} onSaveCheckin={(patch) => saveSiteCheckin(site, patch)} onPricing={() => setPricingSite(site)} onConnect={() => setConnectionSiteId(site.id)} />;
  }

  return (
    <div className="space-y-5">
      <PageHeader title="站点中心" description="统一管理 New API 与 Sub2API 的账号、余额、密钥和用量，签到按站点配置" />
      <div className="grid grid-cols-3 gap-3 rounded-lg border bg-card p-4"><div><p className="text-xs text-muted-foreground">已接入站点</p><p className="mt-1 font-data text-2xl">{sites.length}</p></div><div><p className="text-xs text-muted-foreground">New API</p><p className="mt-1 font-data text-2xl">{sites.filter((site) => siteSystem(site) === "newapi").length}</p></div><div><p className="text-xs text-muted-foreground">Sub2API</p><p className="mt-1 font-data text-2xl">{sites.filter((site) => siteSystem(site) === "sub2api").length}</p></div></div>

      <section className="rounded-lg bg-card p-4 sm:p-5">
        <h2 className="text-sm font-medium">接入新站点</h2>
        <form className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3" onSubmit={onAdd}>
          <div className="space-y-1"><Label htmlFor="site-system" className="text-xs">站点系统</Label><Select value={newSystem} onValueChange={(value) => { probeGeneration.current++; setProbing(false); setNewSystem(value as SiteSystem | "auto"); setProbeResult(null); }}><SelectTrigger id="site-system" className="w-full"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="auto">自动识别</SelectItem><SelectItem value="newapi">New API</SelectItem><SelectItem value="sub2api">Sub2API</SelectItem></SelectContent></Select></div>
          <div className="space-y-1">
            <Label htmlFor="site-id" className="text-xs">站点 ID（唯一，创建后勿改）</Label>
            <Input id="site-id" value={newId} onChange={(e) => setNewId(e.target.value)} className="h-8 font-data text-xs" placeholder="gorouter" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="site-label" className="text-xs">显示名称</Label>
            <Input id="site-label" value={newLabel} onChange={(e) => setNewLabel(e.target.value)} className="h-8 text-xs" placeholder="GoRouter" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="site-domain" className="text-xs">域名</Label>
            <Input id="site-domain" value={newDomain} onChange={(e) => { probeGeneration.current++; setProbing(false); if (newCheckinURL === probeResult?.checkin_discovery?.url) setNewCheckinURL(""); if (newLabel === probeResult?.system_name) setNewLabel(""); setProbeResult(null); setNewDomain(e.target.value); }} className="h-8 font-data text-xs" placeholder="https://sub.omniai.cc/" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="site-tier" className="text-xs">分区</Label>
            <Select value={newTier} onValueChange={(v) => setNewTier(v as SiteTier)}>
              <SelectTrigger id="site-tier" className="w-full xl:w-28" aria-label="新站点分区">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SITE_TIERS.map((tier) => (
                  <SelectItem key={tier} value={tier} className="text-xs">{TIER_SITE_LABEL[tier]}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1"><Label htmlFor="site-checkin-url" className="text-xs">原站签到页面（可选）</Label><Input id="site-checkin-url" type="url" value={newCheckinURL} onChange={(event) => setNewCheckinURL(event.target.value)} placeholder="https://example.com/custom/checkin" /></div>
          <div className="flex items-end gap-2">
            <Button type="button" variant="secondary" onClick={() => void onProbe()} disabled={probing}>
              {probing ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Radar className="size-3.5" aria-hidden="true" />}
              识别站点与签到
            </Button>
            <Button type="submit" disabled={adding || probing}>
              {adding ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Plus className="size-3.5" aria-hidden="true" />}
              添加并连接账号
            </Button>
          </div>
        </form>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground"><span>填入示例：</span>{sitePresets.map((preset) => <Button key={preset.id} type="button" variant="ghost" size="sm" onClick={() => { setNewSystem("sub2api"); setNewId(preset.id); setNewLabel(preset.label); setNewDomain(preset.domain); setNewCheckinURL(preset.checkin_url); setProbeResult(null); }}>{preset.label}</Button>)}</div>
        {probeResult ? (
          <div className="animate-in fade-in slide-in-from-top-1 mt-3 rounded-md border p-3 text-xs duration-300">
            <p className="font-medium">
              <Globe className="mr-1 inline size-3.5" aria-hidden="true" />
              {probeResult.system_name} <span className="text-muted-foreground">{probeResult.system === "sub2api" ? "Sub2API" : "New API"}{probeResult.version ? ` · v${probeResult.version}` : ""}</span>
            </p>
            <p className="mt-1 text-muted-foreground">
              {probeResult.system === "sub2api" ? "余额以 USD 计" : `1 美元 = ${probeResult.quota_per_unit} 配额`}
            </p>
            <p className="mt-1 text-muted-foreground">{probeResult.checkin_discovery?.message ?? "未发现签到入口，可手动填写签到页面。"}</p>
          </div>
        ) : null}
      </section>

      <div className="flex flex-wrap items-center gap-3"><Input aria-label="搜索站点" placeholder="搜索站点名称或域名" value={search} onChange={(event) => setSearch(event.target.value)} className="max-w-sm" /><Select value={systemFilter} onValueChange={setSystemFilter}><SelectTrigger className="w-36" aria-label="筛选站点系统"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">全部系统</SelectItem><SelectItem value="newapi">New API</SelectItem><SelectItem value="sub2api">Sub2API</SelectItem></SelectContent></Select><span className="text-xs text-muted-foreground">{shownSites.length} 个站点</span></div>
      {sitesQ.isLoading ? <LoadingState /> : null}

      {sites.length === 0 && !sitesQ.isLoading ? (
        <EmptyState message="还没有接入站点，请先选择系统并添加" />
      ) : (
        SITE_TIERS.map((tier) => {
          const group = shownSites.filter((s) => !s.disabled && s.tier === tier);
          const accountCount = group.reduce((sum, s) => sum + (siteAccountsQ.data[s.id]?.length ?? 0), 0);
          return (
            <section key={tier} className="space-y-2">
              <header className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                <h2 className={cn("flex items-center gap-1.5 text-sm font-medium", tierTextClass(tier))}>
                  <span className={tierDotClass(tier)} aria-hidden="true" />
                  {TIER_SITE_LABEL[tier]}
                </h2>
                <span className="font-data text-xs text-muted-foreground">
                  {group.length} 个站点 · {accountCount} 个账号
                </span>
                <p className="w-full text-xs text-muted-foreground">{TIER_DESCRIPTION[tier]}</p>
              </header>
              {group.length === 0 ? (
                <p className="rounded-lg border border-dashed p-4 text-xs text-muted-foreground">
                  还没有{TIER_SITE_LABEL[tier]}——加站点时把「分区」选成{TIER_SITE_LABEL[tier]}，或直接改已有站点卡片底部的分区
                </p>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2">
                  {group.map(renderCard)}
                </div>
              )}
            </section>
          );
        })
      )}
      {disabledSites.length ? <section className="rounded-lg border bg-card" aria-label="已停用站点"><button type="button" className="flex w-full items-center justify-between gap-3 p-4 text-left" aria-expanded={showDisabled} aria-controls="disabled-site-list" onClick={() => setShowDisabled((value) => !value)}><span className="text-sm font-medium">已停用站点（{disabledSites.length}）</span><span className="text-xs text-muted-foreground">{showDisabled ? "收起 ▴" : "展开 ▾"}</span></button>{showDisabled ? <div id="disabled-site-list" className="grid gap-2 border-t p-3 sm:grid-cols-2"><p className="text-xs text-muted-foreground sm:col-span-2">停用站点保留配置和历史；重新启用后回到上方列表。</p>{disabledSites.map(renderCard)}</div> : null}</section> : null}
      {pricingSite ? <SitePricingDialog key={pricingSite.id} site={pricingSite} onClose={() => setPricingSite(null)} /> : null}
      {connectionSiteId && sites.find((site) => site.id === connectionSiteId) ? <SiteConnectionDialog key={connectionSiteId} site={sites.find((site) => site.id === connectionSiteId)!} onClose={() => setConnectionSiteId(null)} /> : null}
    </div>
  );
}

function SiteCard({
  site,
  count,
  observed,
  observedAt,
  index,
  saving,
  health,
  healthLoading,
  progress,
  onRefreshHealth,
  onTierChange,
  onToggleProxy,
  onToggleDisabled,
  onDelete,
  onSaveCheckin,
  onPricing,
  onConnect,
}: {
  site: NewapiSite;
  count: number;
  observed: { quota?: number | null; used?: number | null }[];
  observedAt?: string;
  index: number;
  saving: boolean;
  /** undefined = 这一轮还没查过，渲染成灰点 */
  health: SiteHealthEntry | undefined;
  healthLoading: boolean;
  /** 查询中的实时进度，来自后端增量落盘的健康记录 */
  progress: { done: number; total: number } | null;
  onRefreshHealth: () => void;
  onTierChange: (tier: SiteTier) => void;
  onToggleProxy: (useProxy: boolean) => void;
  onToggleDisabled: (disabled: boolean) => void;
  onDelete: () => void;
  onPricing: () => void;
  onConnect: () => void;
  onSaveCheckin: (patch: Partial<NewapiSite>) => Promise<void>;
}) {
  const turnstileQ = useQuery({
    queryKey: ["checkin", "site-turnstile", site.id],
    queryFn: () => getSiteTurnstile(site.id),
    enabled: !site.disabled && checkinProvider(site) === "newapi",
    retry: false,
  });
  const turnstile = turnstileQ.data?.turnstile;

  return (
    <section
      className={cn(
        "animate-in fade-in slide-in-from-bottom-2 fill-mode-both rounded-lg bg-card p-4 duration-300",
        site.disabled && "opacity-60",
      )}
      style={{ animationDelay: `${index * 60}ms` }}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className={siteDotClass(site.id)} aria-hidden="true" />
            <h3 className="truncate text-sm font-medium">{site.label}</h3>
            {site.disabled ? (
              <Badge variant="outline" className="text-[10px] text-muted-foreground">
                <Ban className="mr-1 size-3" aria-hidden="true" />
                已禁用
              </Badge>
            ) : (
              <HealthDot
                health={health?.health ?? "unknown"}
                subject={site.label}
                detail={health?.detail}
                syncedAt={health?.syncedAt}
                loading={healthLoading}
                progress={progress}
                readOnly={saving}
                onRefresh={onRefreshHealth}
              />
            )}
            <span className="font-data shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">{site.id}</span>
          </div>
          <a href={site.domain.startsWith("http") ? site.domain : `https://${site.domain}`} target="_blank" rel="noreferrer" className="font-data mt-1 block truncate text-xs text-muted-foreground hover:text-foreground hover:underline">
            {site.domain}
          </a>
        </div>
        <Button variant="ghost" size="icon" className="size-7 text-destructive hover:text-destructive" onClick={onDelete} aria-label={`删除 ${site.label}`}>
          <Trash2 className="size-3.5" aria-hidden="true" />
        </Button>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        <Badge variant="outline" className="text-[11px]">{systemLabel(site)}</Badge>
        <Badge variant="secondary" className="text-[11px]">{count} 个账号</Badge>
        {manualCheckin(site) ? <Badge variant="secondary" className="text-[11px]">原站手动签到</Badge> : !hasCheckin(site) ? <Badge variant="outline" className="text-[11px]">未配置签到</Badge> : null}
        {turnstile ? (
          turnstile.enabled ? (
            <Badge variant="secondary" className="text-[11px] text-checkin-pending">Turnstile · 浏览器验证</Badge>
          ) : (
            <Badge variant="secondary" className="text-[11px] text-checkin-done">
              <ShieldCheck className="mr-1 size-3" aria-hidden="true" />
              可服务器端签到
            </Badge>
          )
        ) : null}
        <Badge variant="outline" className="text-[11px] text-muted-foreground">{siteSystem(site) === "sub2api" ? "余额 · USD" : `1 美元 = ${site.quota_per_unit} 配额`}</Badge>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3 rounded-md bg-muted/30 p-3"><div><p className="text-[11px] text-muted-foreground">已观测余额 · USD</p><p className="mt-1 font-data text-lg">{observed.length ? `${observed.reduce((sum, item) => sum + (item.quota ?? 0), 0).toFixed(2)}` : "—"}</p></div><div><p className="text-[11px] text-muted-foreground">累计消耗 · USD</p><p className="mt-1 font-data text-lg">{observed.length ? `${observed.reduce((sum, item) => sum + (item.used ?? 0), 0).toFixed(2)}` : "—"}</p></div><p className="col-span-2 text-[10px] text-muted-foreground">{observedAt ? `${observed.length} / ${count} 个账号 · ${observedAt}` : "点击站点健康点刷新余额"}</p></div>
      <label className="mt-3 flex cursor-pointer items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 hover:bg-muted/50">
        <span className="text-xs text-muted-foreground" title="开启后经本地代理（HTTPS_PROXY，默认 127.0.0.1:7890）访问该站点；直连被 Cloudflare 拦 403 的站点应保持开启">
          走本地代理
        </span>
        <Switch checked={site.use_proxy ?? true} onCheckedChange={onToggleProxy} disabled={saving} aria-label={`${site.label} 走本地代理`} />
      </label>
      <label className="mt-2 flex cursor-pointer items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 hover:bg-muted/50">
        <span className="text-xs text-muted-foreground" title="站点跑路 / 长期 502 / 账号全被封时关掉：余额查询、签到、每日快照与总览统计全部跳过，不再报错刷屏">
          启用（参与查询与签到）
        </span>
        <Switch checked={!site.disabled} onCheckedChange={(on) => onToggleDisabled(!on)} disabled={saving} aria-label={`${site.label} 启用状态`} />
      </label>
      <div className="mt-2 flex items-center justify-between gap-2 border-t pt-2">
        <p className="min-w-0 truncate text-[11px] text-muted-foreground">{manualCheckin(site) ? "原站完成后逐账号确认" : hasCheckin(site) ? "接口签到" : "余额与密钥可正常管理"}</p>
        <div className="flex shrink-0 items-center gap-1.5">
          {saving ? <Loader2 className="size-3 animate-spin text-muted-foreground" aria-hidden="true" /> : null}
          <Select value={site.tier} onValueChange={(v) => onTierChange(v as SiteTier)} disabled={saving}>
            <SelectTrigger className="h-7 w-24 text-[11px]" aria-label={`${site.label} 的分区`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SITE_TIERS.map((tier) => (
                <SelectItem key={tier} value={tier} className="text-xs">{TIER_SITE_LABEL[tier]}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" disabled={site.disabled} onClick={onConnect}>连接 / 账号概况</Button><Button size="sm" variant="secondary" disabled={site.disabled} onClick={onPricing}>模型 / 分组价格</Button><Button asChild variant="secondary" size="sm"><Link to={`/accounts?site=${encodeURIComponent(site.id)}`}>账号</Link></Button><Button asChild variant="secondary" size="sm"><Link to={`/keys?site=${encodeURIComponent(site.id)}`}>密钥</Link></Button><Button asChild variant="ghost" size="sm"><Link to={`/usage?site=${encodeURIComponent(site.id)}`}>用量</Link></Button>{hasCheckin(site) ? <Button asChild variant="ghost" size="sm"><Link to={`/checkin?site=${encodeURIComponent(site.id)}`}>签到</Link></Button> : null}</div>
      <SiteCheckinForm key={`${site.checkin_provider}:${site.checkin_url}`} site={site} saving={saving} onSave={onSaveCheckin} />
    </section>
  );
}
