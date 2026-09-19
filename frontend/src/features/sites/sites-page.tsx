import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, Loader2, Plus, Radar, ShieldCheck, Trash2, Ban } from "lucide-react";
import { toast } from "sonner";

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
import type { NewapiSite, SiteProbeResponse, SiteTier, SitesResponse } from "@/types";

import { fetchSiteAccounts, fetchSites, fetchSitesHealth, querySiteBalances } from "@/features/accounts/accounts-api";
import { errorMessage } from "@/features/checkin/checkin-format";

export function SitesPage() {
  const queryClient = useQueryClient();
  const sitesQ = useQuery({ queryKey: ["accounts", "sites"], queryFn: fetchSites });
  const sites = sitesQ.data ?? [];

  const countsQ = useQuery({
    // 只取各站点账号数量；不能与 accounts-page/keys-page 共用 "site-accounts" 键，
    // 否则数字会覆盖缓存里的数组，账号页渲染 (1 ?? []).entries() 时崩溃
    queryKey: ["accounts", "site-account-counts", sites.map((s) => s.id)] as const,
    queryFn: async () => {
      const entries = await Promise.all(sites.map(async (s) => [s.id, (await fetchSiteAccounts(s.id)).length] as const));
      return Object.fromEntries(entries) as Record<string, number>;
    },
    enabled: sitesQ.isSuccess && sites.length > 0,
  });

  const [newId, setNewId] = useState("");
  const [newLabel, setNewLabel] = useState("");
  const [newDomain, setNewDomain] = useState("");
  const [newTier, setNewTier] = useState<SiteTier>("public");
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<{ domain: string; ok: boolean; system_name: string; version: string; checkin_enabled: boolean; turnstile_check: boolean; quota_per_unit: number } | null>(null);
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
  useEffect(() => {
    const records = healthQ.data?.health;
    if (!records) return;
    // 只补没有本地结论的站点：刚手动查过的更准，不能被落盘记录覆盖
    setHealth((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const s of sites) {
        if (next[s.id]) continue;
        // 出口与记录时不符的作废（健康结论与出口绑定），保持灰点等手查
        const seeded = healthFromRecord(records[s.id], s.use_proxy);
        if (seeded) {
          next[s.id] = seeded;
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [healthQ.data, sites]);

  if (sitesQ.isError) return <ErrorState message={errorMessage(sitesQ.error, "站点列表加载失败")} onRetry={() => void sitesQ.refetch()} />;

  async function onProbe() {
    if (!newDomain.trim()) {
      toast.error("先填域名，例如 api.example.com");
      return;
    }
    setProbing(true);
    setProbeResult(null);
    try {
      const res = await apiPost<SiteProbeResponse>("/sites/probe", { domain: newDomain.trim() });
      setProbeResult({ domain: newDomain.trim(), ok: true, ...res.info });
      toast.success(`探测成功：${res.info.system_name}`);
      if (!newId) setNewId(newDomain.trim().replace(/^https?:\/\//, "").split(".")[0]?.replace(/[^a-z0-9-]/gi, "") ?? "");
      if (!newLabel) setNewLabel(res.info.system_name);
    } catch (err) {
      toast.error(errorMessage(err, "探测失败：不是 new-api 站点或无法访问"));
    } finally {
      setProbing(false);
    }
  }

  async function onAdd(event: FormEvent) {
    event.preventDefault();
    if (!newId.trim() || !newLabel.trim() || !newDomain.trim()) {
      toast.error("站点 ID、显示名称、域名都要填");
      return;
    }
    if (!/^[a-z0-9][a-z0-9-]*$/i.test(newId.trim())) {
      toast.error("站点 ID 只能含字母、数字和连字符");
      return;
    }
    if (sites.some((s) => s.id === newId.trim())) {
      toast.error(`站点 ID「${newId.trim()}」已存在`);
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
      const input = { id: newId.trim(), label: newLabel.trim(), domain, tier: newTier };
      await apiPost<SitesResponse>("/sites", { sites: [...sites, input] });
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
      setHealth({}); // 整表替换：站点集合变了，旧的逐站结论不再对应得上
      toast.success(`已接入 ${input.label}（${TIER_SITE_LABEL[newTier]}），去「账号管理」添加它的账号`);
      setNewId("");
      setNewLabel("");
      setNewDomain("");
      setNewTier("public");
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
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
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
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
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
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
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
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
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

  return (
    <div className="space-y-5">
      <PageHeader title="站点管理" description="接入任意 new-api 同构站点，按公益 / 付费分区统计额度" />

      <section className="rounded-lg bg-card p-4 sm:p-5">
        <h2 className="text-sm font-medium">接入新站点</h2>
        <p className="mt-1 text-xs text-muted-foreground">填个域名即可接入，后端零改动；建议先「探测一下」确认是 new-api 站点</p>
        <form className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-[1fr_1fr_1.4fr_auto_auto]" onSubmit={onAdd}>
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
            <Input id="site-domain" value={newDomain} onChange={(e) => setNewDomain(e.target.value)} className="h-8 font-data text-xs" placeholder="kktoken.cc 或 https://gorouter.app" />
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
          <div className="flex items-end gap-2">
            <Button type="button" variant="secondary" onClick={() => void onProbe()} disabled={probing}>
              {probing ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Radar className="size-3.5" aria-hidden="true" />}
              探测
            </Button>
            <Button type="submit" disabled={adding}>
              {adding ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Plus className="size-3.5" aria-hidden="true" />}
              添加
            </Button>
          </div>
        </form>
        {probeResult ? (
          <div className="animate-in fade-in slide-in-from-top-1 mt-3 rounded-md border p-3 text-xs duration-300">
            <p className="font-medium">
              <Globe className="mr-1 inline size-3.5" aria-hidden="true" />
              {probeResult.system_name} <span className="text-muted-foreground">v{probeResult.version}</span>
            </p>
            <p className="mt-1 text-muted-foreground">
              签到功能：{probeResult.checkin_enabled ? <span className="text-checkin-done">已开启</span> : "未开启"}
              {" · "}
              Turnstile 校验：{probeResult.turnstile_check ? <span className="text-checkin-pending">需要（走浏览器验证签到）</span> : "不需要（可服务器端签到）"}
              {` · 1 美元 = ${probeResult.quota_per_unit} 配额`}
            </p>
          </div>
        ) : null}
      </section>

      {sitesQ.isLoading ? <LoadingState /> : null}

      {sites.length === 0 && !sitesQ.isLoading ? (
        <EmptyState message="还没有接入任何 new-api 站点——用上面的表单加一个" />
      ) : (
        SITE_TIERS.map((tier) => {
          const group = sites.filter((s) => s.tier === tier);
          const accountCount = group.reduce((sum, s) => sum + (countsQ.data?.[s.id] ?? 0), 0);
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
                  {group.map((site, i) => {
                    const rec = healthQ.data?.health[site.id];
                    const progress =
                      healthLoading === site.id && rec?.running && rec.total
                        ? { done: rec.results.length, total: rec.total }
                        : null;
                    return (
                    <SiteCard
                      key={site.id}
                      site={site}
                      count={countsQ.data?.[site.id] ?? 0}
                      index={i}
                      saving={savingTier === site.id}
                      health={health[site.id]}
                      healthLoading={healthLoading === site.id}
                      progress={progress}
                      onRefreshHealth={() => void onRefreshHealth(site)}
                      onTierChange={(next) => void onTierChange(site, next)}
                      onToggleProxy={(useProxy) => void onToggleProxy(site, useProxy)}
                      onToggleDisabled={(disabled) => void onToggleDisabled(site, disabled)}
                      onDelete={() => void onDelete(site)}
                    />
                    );
                  })}
                </div>
              )}
            </section>
          );
        })
      )}
    </div>
  );
}

function SiteCard({
  site,
  count,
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
}: {
  site: NewapiSite;
  count: number;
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
}) {
  const turnstileQ = useQuery({
    queryKey: ["checkin", "site-turnstile", site.id],
    queryFn: () => getSiteTurnstile(site.id),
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
        <Badge variant="secondary" className="text-[11px]">{count} 个账号</Badge>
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
        <Badge variant="outline" className="text-[11px] text-muted-foreground">${site.quota_per_unit}/配额单位</Badge>
      </div>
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
        <p className="min-w-0 truncate text-[11px] text-muted-foreground">签到路径 <span className="font-data">{site.sign_in_path || "/api/user/checkin"}</span></p>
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
    </section>
  );
}
