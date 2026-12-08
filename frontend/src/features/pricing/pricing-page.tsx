import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, ScanLine } from "lucide-react";
import { Link } from "react-router-dom";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/features/checkin/checkin-format";
import { SitePricingSnapshotDialog } from "@/features/sites/site-pricing-dialog";
import { PriceGroupRates } from "@/features/sites/site-pricing-table";
import { accountQueries } from "@/shared/api/account-queries";
import { ErrorState, LoadingState } from "@/shared/components/data-state";
import { PageHeader } from "@/shared/components/page-header";
import { PriceChangeTimeline } from "./price-change-timeline";
import { fetchPricingMonitor, pricingMonitorKey, runPricingMonitor, savePricingMonitorSettings, setSitePriceMonitor } from "./pricing-monitor-api";
import { parsePriceKeywords, priceModelCounts, pricingTime, type MonitoredSite, type PriceMonitorSettings } from "./pricing-monitor";

export function PricingPage() {
  const client = useQueryClient();
  const [detailsID, setDetailsID] = useState<string>();
  const sites = useQuery(accountQueries.sites);
  const pricing = useQuery({
    queryKey: pricingMonitorKey,
    queryFn: ({ signal }) => fetchPricingMonitor(signal),
    refetchInterval: (query) => query.state.data?.running ? 2_000 : 30_000,
  });
  const refreshPricing = () => client.invalidateQueries({ queryKey: pricingMonitorKey });
  const run = useMutation({
    mutationFn: runPricingMonitor,
    onSuccess: async () => { await refreshPricing(); },
    onError: (error) => toast.error(errorMessage(error, "未能启动巡检，请重试")),
  });
  const save = useMutation({
    mutationFn: savePricingMonitorSettings,
    onSuccess: async () => { await refreshPricing(); toast.success("巡检设置已保存"); },
    onError: (error) => toast.error(errorMessage(error, "巡检设置保存失败，请重试")),
  });
  const toggle = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => setSitePriceMonitor(id, enabled),
    onSuccess: async () => {
      await Promise.all([refreshPricing(), client.invalidateQueries({ queryKey: accountQueries.sites.queryKey })]);
    },
    onError: (error) => toast.error(errorMessage(error, "站点监控设置保存失败，请重试")),
  });
  const status = pricing.data;
  const monitoredIDs = new Set(status?.sites.map((site) => site.id));
  const unmonitored = sites.data?.filter((site) => !site.disabled && !monitoredIDs.has(site.id)) ?? [];
  const selected = status?.sites.find((site) => site.id === detailsID);
  const running = status?.running || run.isPending;

  return <div className="space-y-5">
    <PageHeader title="价格监控" description="查看各站价格巡检和模型报价变动" actions={
      <Button disabled={running || toggle.isPending || !status?.sites.length} onClick={() => run.mutate()}>
        {running ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <ScanLine className="size-4" aria-hidden="true" />}
        {running ? "巡检中…" : "立即巡检"}
      </Button>
    } />
    {pricing.isPending ? <LoadingState /> : !status ? <ErrorState
      message={errorMessage(pricing.error, "价格监控读取失败，请重试")} onRetry={() => void pricing.refetch()} /> : <>
      <section className="rounded-lg border bg-card p-4 sm:p-5" aria-label="巡检设置">
        <dl className="flex flex-wrap gap-x-10 gap-y-3 border-b pb-4 text-sm">
          <div><dt className="text-xs text-muted-foreground">巡检状态</dt>
            <dd className="mt-1" aria-live="polite">{running ? "巡检中" : status.next_at ? "等待下次巡检" : "定时巡检未启动"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">上次巡检</dt>
            <dd className="mt-1 font-data">{status.last_at ? pricingTime(status.last_at) : "还未巡检"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">下次巡检</dt>
            <dd className="mt-1 font-data">{status.next_at ? pricingTime(status.next_at) : "—"}</dd></div>
        </dl>
        {status.error ? <p className="mt-3 text-sm text-destructive" role="alert">{status.error}</p> : null}
        {pricing.isRefetchError ? <p className="mt-3 text-sm text-destructive" role="status">更新巡检状态失败，请刷新页面。</p> : null}
        <PricingSettingsForm key={status.interval_hours + ":" + status.keywords.join(",")}
          settings={status} saving={save.isPending} onSave={(values) => save.mutate(values)} />
      </section>
      <section className="space-y-3" aria-labelledby="price-sites-heading">
        <h2 id="price-sites-heading" className="font-medium">监控站点</h2>
        {status.sites.length ? <div className="grid gap-3 xl:grid-cols-2">
          {status.sites.map((site) => <PriceSiteCard key={site.id} site={site} busy={toggle.isPending}
            onOpen={() => setDetailsID(site.id)} onStop={() => toggle.mutate({ id: site.id, enabled: false })} />)}
        </div> : null}
        {sites.isError ? <div className="rounded-lg border bg-card">
          <ErrorState message="站点列表加载失败，请重试" onRetry={() => void sites.refetch()} />
        </div> : null}
        {unmonitored.length ? <div className="rounded-lg border bg-card p-4">
          <p className="mb-2 text-sm text-muted-foreground">添加监控站点</p>
          <div className="flex flex-wrap gap-2">
            {unmonitored.map((site) => <Button key={site.id} size="sm" variant="secondary" disabled={toggle.isPending}
              onClick={() => toggle.mutate({ id: site.id, enabled: true })}>监控 {site.label}</Button>)}
          </div>
        </div> : null}
        {!sites.isPending && !sites.isError && !status.sites.length && !unmonitored.length ? <div className="rounded-lg border bg-card p-4 text-sm">
          请先在 <Link to="/sites" className="font-medium underline">站点与账号</Link> 添加或启用站点。
        </div> : null}
      </section>
      <PriceChangeTimeline changes={status.changes} />
      {selected?.pricing ? <SitePricingSnapshotDialog key={selected.id} label={selected.label} pricing={selected.pricing}
        onClose={() => setDetailsID(undefined)} /> : null}
    </>}
  </div>;
}

function PricingSettingsForm({ settings, saving, onSave }: {
  settings: PriceMonitorSettings;
  saving: boolean;
  onSave: (values: PriceMonitorSettings) => void;
}) {
  const [interval, setInterval] = useState(String(settings.interval_hours));
  const [keywords, setKeywords] = useState(settings.keywords.join(", "));
  function submit(event: FormEvent) {
    event.preventDefault();
    const hours = Number(interval);
    if (!Number.isSafeInteger(hours) || hours <= 0) {
      toast.error("巡检间隔请填大于 0 的整数小时");
      return;
    }
    onSave({ interval_hours: hours, keywords: parsePriceKeywords(keywords) });
  }
  return <form className="mt-4 grid gap-x-3 gap-y-2 sm:grid-cols-[10rem_1fr_auto] sm:items-end" onSubmit={submit}>
    <div className="space-y-1">
      <Label htmlFor="price-monitor-interval">巡检间隔（小时）</Label>
      <Input id="price-monitor-interval" type="number" min={1} step={1} required value={interval}
        disabled={saving} onChange={(event) => setInterval(event.target.value)} />
    </div>
    <div className="space-y-1">
      <Label htmlFor="price-monitor-keywords">关注模型关键词</Label>
      <Input id="price-monitor-keywords" placeholder="claude, gpt, gemini" value={keywords} disabled={saving}
        aria-describedby="price-monitor-keywords-help" onChange={(event) => setKeywords(event.target.value)} />
    </div>
    <Button type="submit" variant="secondary" disabled={saving}>{saving ? "正在保存…" : "保存巡检设置"}</Button>
    <p id="price-monitor-keywords-help" className="text-xs text-muted-foreground sm:col-start-2">用逗号分隔。留空时推送所有模型变动。</p>
  </form>;
}

function PriceSiteCard({ site, busy, onOpen, onStop }: { site: MonitoredSite; busy: boolean; onOpen: () => void; onStop: () => void }) {
  const pricing = site.pricing;
  const scope = site.scope ?? pricing?.scope;
  const counts = pricing && priceModelCounts(pricing);
  return <article className="min-w-0 rounded-lg border bg-card p-4" aria-label={site.label}>
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{site.label}</h3>
        {scope ? <Badge variant="outline">{scope === "account" ? "账号报价" : "公开报价"}</Badge> : null}
      </div>
      <Button size="sm" variant="ghost" disabled={busy} onClick={onStop} aria-label={site.label + " 关闭监控"}>关闭监控</Button>
    </div>
    {site.checked_at ? <p className="mt-1 text-xs text-muted-foreground">上次巡检 {pricingTime(site.checked_at)}</p> : null}
    {site.error ? <div role="status" className="mt-2 text-sm">
      <p className="text-destructive">{site.error}</p>
      {pricing ? <p className="mt-1 text-xs text-muted-foreground">下方是上次成功的报价。</p> : null}
    </div> : null}
    {pricing && counts ? <>
      <div className="my-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span><strong className="font-data">{counts.modelCount}</strong> 个模型</span>
        <span><strong className="font-data">{counts.longContextCount}</strong> 个长上下文计费模型</span>
      </div>
      {pricing.groups.length ? <ul className="max-h-40 space-y-2 overflow-y-auto rounded-md bg-muted/40 p-2.5 text-xs text-muted-foreground">
        {pricing.groups.map((group) => <li key={group.id}>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-medium text-foreground">{group.name}</span><PriceGroupRates group={group} />
          </div>
          {group.peak_summary ? <p className="mt-1 break-words">{group.peak_summary}</p> : null}
        </li>)}
      </ul> : null}
      <Button size="sm" variant="secondary" className="mt-3" onClick={onOpen}>查看完整报价</Button>
    </> : !site.error ? <p className="mt-2 text-sm text-muted-foreground">首次巡检后显示报价。</p> : null}
  </article>;
}
