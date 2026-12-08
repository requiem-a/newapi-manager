import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Radio, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/features/checkin/checkin-format";
import { accountQueries } from "@/shared/api/account-queries";
import { apiGet, apiPost } from "@/shared/api/client";
import { ErrorState, LoadingState } from "@/shared/components/data-state";
import { PageHeader } from "@/shared/components/page-header";
import type { MonitorConfig, MonitorStartRequest, MonitorStatus, NewapiSite } from "@/types";
import { NotificationPanel } from "./notification-panel";

interface ProxyInfo {
  proxy: { url: string; source: string; has_credentials: boolean; reachable: boolean | null };
  mihomo: { group: string; rotation_enabled: boolean; config_path: string; config_exists: boolean };
}

function MonitorForm({ config, sites, submitting, onSubmit }: {
  config: MonitorConfig | null | undefined;
  sites: NewapiSite[];
  submitting: boolean;
  onSubmit: (values: MonitorStartRequest) => void;
}) {
  const [siteId, setSiteId] = useState(config?.site_id ?? sites[0]?.id ?? "");
  const [interval, setInterval] = useState(String(config?.interval_hours ?? 6));
  const [threshold, setThreshold] = useState(String(config?.threshold ?? 10));
  const selectedSite = sites.find((site) => site.id === siteId) ?? sites[0];

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (selectedSite) onSubmit({ site_id: selectedSite.id, interval_hours: Number(interval), threshold: Number(threshold) });
  }

  return <form className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4" onSubmit={handleSubmit}>
    <div className="space-y-1">
      <Label htmlFor="monitor-site" className="text-xs">监控站点</Label>
      <select id="monitor-site" className="h-8 w-full rounded-md border bg-background px-2 text-xs" value={selectedSite?.id ?? ""}
        onChange={(event) => setSiteId(event.target.value)} disabled={!sites.length || submitting}>
        {sites.map((site) => <option key={site.id} value={site.id}>{site.label}</option>)}
        {!sites.length ? <option value="">请先添加或启用站点</option> : null}
      </select>
    </div>
    <div className="space-y-1">
      <Label htmlFor="monitor-interval" className="text-xs">检查间隔（小时）</Label>
      <Input id="monitor-interval" value={interval} onChange={(event) => setInterval(event.target.value)} className="h-8 font-data text-xs"
        type="number" min={1} step={1} required disabled={submitting} />
    </div>
    <div className="space-y-1">
      <Label htmlFor="monitor-threshold" className="text-xs">低余额阈值（美元）</Label>
      <Input id="monitor-threshold" value={threshold} onChange={(event) => setThreshold(event.target.value)} className="h-8 font-data text-xs"
        type="number" min={0.01} step="any" required disabled={submitting} />
    </div>
    <div className="flex items-end">
      <Button type="submit" className="w-full sm:w-auto" disabled={!selectedSite || submitting}>
        {submitting ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
        {submitting ? "正在启动…" : "启动监控"}
      </Button>
    </div>
  </form>;
}

export function SettingsPage() {
  const queryClient = useQueryClient();
  const sitesQ = useQuery(accountQueries.sites);
  const monitorQ = useQuery({
    queryKey: ["monitor", "status"],
    queryFn: ({ signal }) => apiGet<MonitorStatus>("/monitor/status", { signal }),
    refetchInterval: (query) => query.state.data?.running ? 5000 : false,
  });
  const proxyQ = useQuery({ queryKey: ["system", "proxy-info"], queryFn: () => apiGet<ProxyInfo>("/system/proxy-info"), retry: false });
  const [probingProxy, setProbingProxy] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const monitor = monitorQ.data;

  async function startMonitor(values: MonitorStartRequest) {
    setSubmitting(true);
    try {
      await apiPost("/monitor/start", values);
      await queryClient.invalidateQueries({ queryKey: ["monitor"] });
      toast.success("余额监控已启动");
    } catch (error) {
      toast.error(errorMessage(error, "余额监控启动失败，请重试"));
    } finally {
      setSubmitting(false);
    }
  }

  async function stopMonitor() {
    setSubmitting(true);
    try {
      await apiPost("/monitor/stop");
      await queryClient.invalidateQueries({ queryKey: ["monitor"] });
      toast.success("余额监控已停止");
    } catch (error) {
      toast.error(errorMessage(error, "余额监控停止失败，请重试"));
    } finally {
      setSubmitting(false);
    }
  }

  async function probeProxy() {
    setProbingProxy(true);
    try {
      await queryClient.invalidateQueries({ queryKey: ["system", "proxy-info"] });
      await apiGet<ProxyInfo>("/system/proxy-info?probe=true");
      await queryClient.invalidateQueries({ queryKey: ["system", "proxy-info"] });
      toast.success("连通性测试完成");
    } catch (error) {
      toast.error(errorMessage(error, "代理连通性测试失败，请检查代理后重试"));
    } finally {
      setProbingProxy(false);
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader title="设置" description="通知渠道、余额监控与运行环境" />
      <NotificationPanel />

      <section className="rounded-lg bg-card p-4 sm:p-5">
        <div className="flex min-h-8 items-center justify-between gap-3">
          <h2 className="text-sm font-medium">余额监控告警</h2>
          {monitor ? <div className="flex items-center gap-2">
            <Badge variant="secondary" className={monitor.running ? "text-checkin-done" : "text-muted-foreground"}>
              {monitor.running ? "运行中" : "未启动"}
            </Badge>
            {monitor.running ? <Button variant="secondary" size="sm" disabled={submitting} onClick={() => void stopMonitor()}>停止</Button> : null}
          </div> : null}
        </div>
        {monitor?.running && monitor.config ? (
          <p className="mt-1 text-xs text-muted-foreground">
            每 {monitor.config.interval_hours} 小时检查一次 · 阈值 ${monitor.config.threshold} · 监控 {monitor.config.account_count} 个账号 · 上次 {monitor.last_check ?? "—"} · 下次 {monitor.next_check ?? "—"}
          </p>
        ) : null}
        {monitorQ.isPending || sitesQ.isPending ? <LoadingState className="min-h-24" /> :
          !monitor || !sitesQ.data ? <ErrorState message="余额监控设置读取失败，请重试"
            onRetry={() => void Promise.all([monitorQ.refetch(), sitesQ.refetch()])} /> :
          !monitor.running ? <MonitorForm config={monitor.config} sites={sitesQ.data.filter((site) => !site.disabled)}
            submitting={submitting} onSubmit={(values) => void startMonitor(values)} /> : null}
        {monitor?.logs?.length ? (
          <div className="mt-4 max-h-32 space-y-0.5 overflow-y-auto rounded-md bg-muted/40 p-2">
            {monitor.logs.slice(-10).reverse().map((log, index) => (
              <p key={log.time + ":" + index} className="font-data text-[11px] text-muted-foreground">
                <span className="mr-1.5 opacity-60">{log.time}</span>
                {log.message}
              </p>
            ))}
          </div>
        ) : null}
      </section>

      <section className="rounded-lg bg-card p-4 sm:p-5">
        <div className="flex min-h-8 items-center justify-between gap-3">
          <h2 className="text-sm font-medium">代理与出口</h2>
          <Button variant="secondary" size="sm" onClick={() => void probeProxy()} disabled={probingProxy}>
            {probingProxy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Radio className="size-3.5" aria-hidden="true" />}
            测试连通性
          </Button>
        </div>
        <p className="mt-1 text-xs text-muted-foreground">在站点设置里可以开启代理。修改服务端代理环境变量后，请重启服务。</p>
        {proxyQ.isLoading ? (
          <LoadingState className="min-h-16" />
        ) : proxyQ.isError ? (
          <ErrorState message={errorMessage(proxyQ.error, "代理信息加载失败")} onRetry={() => void proxyQ.refetch()} />
        ) : proxyQ.data ? (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div className="rounded-md border p-3">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium">上游代理</span>
                {proxyQ.data.proxy.reachable === false ? (
                  <Badge variant="secondary" className="text-[11px] text-checkin-failed">✗ 不可达</Badge>
                ) : proxyQ.data.proxy.reachable === true ? (
                  <Badge variant="secondary" className="text-[11px] text-checkin-done">✓ 可达</Badge>
                ) : null}
              </div>
              <p className="font-data mt-1.5 text-xs">{proxyQ.data.proxy.url}</p>
              <p className="mt-1 text-[11px] text-muted-foreground">
                来源：{proxyQ.data.proxy.source}
                {proxyQ.data.proxy.has_credentials ? " · 凭据已隐藏" : ""}
                {proxyQ.data.proxy.reachable === false ? " —— 代理未运行时余额查询会静默失败，请先启动 mihomo" : ""}
              </p>
            </div>
            <div className="rounded-md border p-3">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium">mihomo 出口轮换</span>
                <Badge variant="secondary" className="text-[11px]">
                  {proxyQ.data.mihomo.rotation_enabled ? "已启用" : "未配置"}
                </Badge>
              </div>
              <p className="font-data mt-1.5 text-xs">{proxyQ.data.mihomo.group || "--"}</p>
              <p className="mt-1 text-[11px] text-muted-foreground">
                {proxyQ.data.mihomo.rotation_enabled
                  ? "AgentRouter 查询可使用已配置的出口节点"
                  : "当前使用单一代理出口"}
                {" · "}
                {proxyQ.data.mihomo.config_exists ? "已找到配置" : "未找到 mihomo 配置文件"}
              </p>
            </div>
          </div>
        ) : null}
        <Button variant="ghost" size="sm" className="mt-2 text-muted-foreground" onClick={() => void proxyQ.refetch()}>
          <RefreshCw className="size-3.5" aria-hidden="true" />
          刷新
        </Button>
      </section>
    </div>
  );
}
