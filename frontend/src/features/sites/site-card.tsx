import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Coins, Pencil, ShieldCheck, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { getSiteTurnstile } from "@/features/checkin/checkin-api";
import { HealthDot } from "@/shared/components/health-dot";
import { cn } from "@/shared/lib/cn";
import { siteDotClass } from "@/shared/lib/site-color";
import { checkinProvider, hasCheckin, manualCheckin, siteSystem, systemLabel } from "@/shared/lib/site-system";
import type { SiteHealthEntry } from "@/shared/lib/site-health";
import type { NewapiSite, QueryResultSuccess } from "@/types";
import { SiteCheckinForm } from "./site-checkin-form";

export function SiteCard({ site, count, busy, health, refreshing, progress, observed, since, expanded, onExpand, onEdit,
  onDelete, onPricing, onConnect, onRefresh, onChange, children }: {
  site: NewapiSite;
  count: number;
  busy: boolean;
  health?: SiteHealthEntry;
  refreshing: boolean;
  progress: { done: number; total: number } | null;
  observed: readonly QueryResultSuccess[];
  since?: number;
  expanded: boolean;
  onExpand: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onPricing: () => void;
  onConnect: () => void;
  onRefresh: () => void;
  onChange: (patch: Partial<NewapiSite>) => Promise<void>;
  children: ReactNode;
}) {
  const turnstile = useQuery({
    queryKey: ["checkin", "site-turnstile", site.id],
    queryFn: () => getSiteTurnstile(site.id),
    enabled: !site.disabled && checkinProvider(site) === "newapi",
    retry: false,
  }).data?.turnstile;
  const links = `?site=${encodeURIComponent(site.id)}`;

  return (
    <article className="min-w-0 rounded-lg border bg-card p-4" aria-label={site.label}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className={siteDotClass(site.id)} aria-hidden="true" />
            <h3 className="font-medium">{site.label}</h3>
            {site.disabled ? <Badge variant="outline">已停用</Badge> : (
              <HealthDot health={health?.health ?? "unknown"} subject={site.label} detail={health?.detail} syncedAt={health?.syncedAt}
                loading={refreshing} progress={progress} readOnly={busy || count === 0} onRefresh={onRefresh} />
            )}
            <Badge variant="outline">{systemLabel(site)}</Badge>
            {manualCheckin(site) ? <Badge variant="secondary">原站手动签到</Badge> : !hasCheckin(site) ? <Badge variant="outline">未配置签到</Badge> : null}
            {checkinProvider(site) === "browser_click" ? <Badge variant="secondary">网页按钮签到</Badge> : null}
            {turnstile ? turnstile.enabled ? <Badge variant="secondary">Turnstile 验证</Badge> : (
              <Badge variant="secondary" className="text-checkin-done"><ShieldCheck className="mr-1 size-3" aria-hidden="true" />可服务器签到</Badge>
            ) : null}
          </div>
          <a href={site.domain} target="_blank" rel="noreferrer" className="mt-1 block truncate font-data text-xs text-muted-foreground hover:underline">{site.domain}</a>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
            本地代理 <Switch checked={site.use_proxy} disabled={busy} onCheckedChange={(use_proxy) => void onChange({ use_proxy })} aria-label={`${site.label} 本地代理`} />
          </label>
          <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
            启用 <Switch checked={!site.disabled} disabled={busy} onCheckedChange={(enabled) => void onChange({ disabled: !enabled })} aria-label={`${site.label} 启用状态`} />
          </label>
          <Button variant="ghost" size="icon" disabled={busy} onClick={onEdit} aria-label={`编辑 ${site.label}`}><Pencil className="size-4" aria-hidden="true" /></Button>
          <Button variant="ghost" size="icon" disabled={busy} onClick={onDelete} aria-label={`删除 ${site.label}`}><Trash2 className="size-4 text-destructive" aria-hidden="true" /></Button>
        </div>
      </div>
      {since && !site.disabled ? (
        <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {observed.length ? <>
            <span>余额 <strong className="font-data text-foreground">${observed.reduce((sum, result) => sum + result.quota, 0).toFixed(2)}</strong></span>
            <span>累计已用 <strong className="font-data text-foreground">${observed.reduce((sum, result) => sum + result.used, 0).toFixed(2)}</strong></span>
          </> : null}
          <span>{observed.length}/{count} 个账号读取成功 · {new Date(since).toLocaleString("zh-CN")}</span>
        </div>
      ) : null}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button size="sm" variant={expanded ? "secondary" : "default"} onClick={onExpand} aria-expanded={expanded} aria-controls={`site-accounts-${site.id}`}>
          {count} 个账号 <ChevronDown className={cn("size-3.5 transition-transform", expanded && "rotate-180")} aria-hidden="true" />
        </Button>
        <Button size="sm" variant="secondary" disabled={busy || site.disabled} onClick={onConnect}>连接 / 账号概况</Button>
        <Button size="sm" variant="secondary" disabled={site.disabled} onClick={onPricing}><Coins className="size-3.5" aria-hidden="true" />价格</Button>
        <Button asChild variant="ghost" size="sm"><Link to={`/keys${links}`}>密钥</Link></Button>
        <Button asChild variant="ghost" size="sm"><Link to={`/usage${links}`}>用量</Link></Button>
        {hasCheckin(site) ? <Button asChild variant="ghost" size="sm"><Link to={`/checkin${links}`}>签到</Link></Button> : null}
        {!site.disabled && siteSystem(site) === "newapi" && site.quota_per_unit > 0 ? <span className="text-xs text-muted-foreground">1 美元 = {site.quota_per_unit} 配额</span> : null}
      </div>
      <div id={`site-accounts-${site.id}`} hidden={!expanded}>{expanded ? children : null}</div>
      <SiteCheckinForm key={`${site.domain}:${site.checkin_provider}:${site.checkin_url}:${site.checkin_selector}:${site.checkin_notes}`} site={site} saving={busy} onSave={onChange} />
    </article>
  );
}
