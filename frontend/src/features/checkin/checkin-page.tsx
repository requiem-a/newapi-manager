import { accountKeys, accountQueries as sharedAccountQueries } from "@/shared/api/account-queries";
import { fetchSiteAccounts } from "@/shared/api/account-data";
import { useEffect, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { siteRef } from "@/shared/lib/account-ref";
import { canSyncCheckin, checkinProvider, hasCheckin, manualCheckin, safeCheckinURL, siteAuthLabel, systemLabel } from "@/shared/lib/site-system";
import { ManualCheckinDialog } from "./manual-checkin-dialog";
import { Check, ExternalLink, Loader2, Play, Plus, RefreshCw, Search, Square } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/shared/components/page-header";
import { cn } from "@/shared/lib/cn";
import type { CheckinSettings, CheckinState, NewapiSite, SiteAccount, TurnstileStatus } from "@/types";
import * as api from "./checkin-api";
import { accountViews, countAccounts, manualVerificationAccounts, matchesCheckinFilter, phaseLabels, phaseTones, planSiteCheckin, type AccountView, type CheckinFilter } from "./checkin-center";
import { errorMessage, todayStr } from "./checkin-format";
import { CheckinSettingsPanel } from "./checkin-settings-panel";
import { CheckinSiteRow } from "./checkin-site-row";
import { CaptchaCheckinDialog } from "./captcha-checkin-dialog";
import { RemoteCheckinDialog } from "./remote-checkin-dialog";
import { TurnstileCheckinDialog } from "./turnstile-checkin";

interface Row {
  id: string; label: string; description: string; accounts: AccountView[]; site: NewapiSite;
  state?: CheckinState; loading?: boolean; error?: string; disabled?: boolean;
}
interface BrowserSelection { site: NewapiSite; targets: api.CheckinTarget[] }
const filters: { key: CheckinFilter; label: string }[] = [
  { key: "all", label: "全部" }, { key: "attention", label: "需处理" }, { key: "running", label: "执行中" }, { key: "completed", label: "已完成" },
];

export function CheckinPage() {
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const selectedSite = searchParams.get("site");
  const [manualDialog, setManualDialog] = useState<{ site: NewapiSite; accounts: SiteAccount[] } | null>(null);
  const [today, setToday] = useState(todayStr);
  const [filter, setFilter] = useState<CheckinFilter>("all");
  const [search, setSearch] = useState("");
  const [showDisabled, setShowDisabled] = useState(false);
  const [expandedRows, setExpandedRows] = useState<string[]>([]);
  const [busyRows, setBusyRows] = useState<string[]>([]);
  const operations = useRef(new Set<string>());
  const browserOwner = useRef<string | null>(null);
  const [bulk, setBulk] = useState<"sync" | "checkin" | null>(null);
  const [actionErrors, setActionErrors] = useState<Record<string, string>>({});
  const [notices, setNotices] = useState<Record<string, string>>({});
  const [verification, setVerification] = useState<Record<string, { date: string; domain: string }>>({});
  const [embedDialog, setEmbedDialog] = useState<(BrowserSelection & { ts: TurnstileStatus; total: number }) | null>(null);
  const [captchaDialog, setCaptchaDialog] = useState<{ site: NewapiSite; accounts: SiteAccount[] } | null>(null);
  const [remoteDialog, setRemoteDialog] = useState<BrowserSelection | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);

  useEffect(() => {
    const timer = window.setInterval(() => setToday(todayStr()), 15_000);
    return () => window.clearInterval(timer);
  }, []);

  const sitesQ = useQuery(sharedAccountQueries.sites);
  const settingsQ = useQuery({ queryKey: api.checkinKeys.settings, queryFn: api.getCheckinSettings });
  const allSites = sitesQ.data ?? [];
  const sites = allSites.filter((site) => hasCheckin(site) || site.disabled);
  const unconfiguredCount = allSites.filter((site) => !hasCheckin(site)).length;
  const accountQueries = useQueries({ queries: sites.map((site) => ({
    ...sharedAccountQueries.site(site.id), retry: false,
  })) });
  const statusQueries = useQueries({ queries: sites.map((site, index) => ({
    queryKey: api.checkinKeys.siteStatus(site.id), queryFn: () => api.getSiteCheckinStatus(site.id), retry: false,
    enabled: !site.disabled && Boolean(accountQueries[index].data?.some((account) => !account.disabled)),
    refetchInterval: (query: { state: { data?: { status: CheckinState } } }) => query.state.data?.status.running ? 2000 : 30_000,
  })) });

  const settings = settingsQ.data?.settings;
  const rows: Row[] = [];
  sites.forEach((site, index) => {
    const accountsQ = accountQueries[index];
    const stateQ = statusQueries[index];
    const accounts = accountsQ.data ?? [];
    if (accountsQ.isSuccess && accounts.length === 0 && !site.disabled) return;
    const disabledAccounts = accounts.filter((account) => account.disabled).length;
    const disabled = site.disabled || (accountsQ.isSuccess && disabledAccounts === accounts.length);
    const provider = checkinProvider(site);
    const method = provider === "agentrouter" ? "账密签到" : provider === "browser_click" ? "网页按钮签到" : systemLabel(site);
    rows.push({
      id: `site:${site.id}`, site, label: site.label,
      description: `${accounts.length} 个账号${disabledAccounts ? ` · ${disabledAccounts} 个已停用` : ""} · ${method} · ${site.tier === "paid" ? "付费站" : "公益站"}`,
      accounts: disabled ? [] : accountViews(accounts.map((account) => ({ name: account.name, disabled: account.disabled, authLabel: siteAuthLabel(account) })), stateQ.data?.status, today, {
        unavailable: stateQ.isError, loading: stateQ.isPending,
        needsVerification: verification[site.id]?.date === today && verification[site.id]?.domain === site.domain,
      }),
      state: stateQ.data?.status, loading: accountsQ.isLoading || (!disabled && stateQ.isLoading), disabled,
      error: accountsQ.isError ? "账号读取失败，请重试" : stateQ.isError ? "状态读取失败，请重试" : undefined,
    });
  });
  const activeRows = rows.filter((row) => !row.disabled);
  const counts = countAccounts(activeRows.flatMap((row) => row.accounts));
  const disabledCount = rows.filter((row) => row.disabled).length;
  const hasLoading = sitesQ.isLoading || rows.some((row) => row.loading);
  const incomplete = sitesQ.isError || rows.some((row) => row.error);
  const searchTerm = search.trim().toLocaleLowerCase();
  const matchesSiteSearch = (row: Row) => (!selectedSite || row.site.id === selectedSite)
    && (!searchTerm || `${row.label} ${row.site.domain}`.toLocaleLowerCase().includes(searchTerm));
  const disabledRows = rows.filter((row) => row.disabled && matchesSiteSearch(row));
  const visibleRows = activeRows.filter((row) => matchesSiteSearch(row)
    && (busyRows.includes(row.id) || expandedRows.includes(row.id) || embedDialog?.site.id === row.site.id || remoteDialog?.site.id === row.site.id
      || matchesCheckinFilter(countAccounts(row.accounts), filter, row.state?.running && row.state.date === today) || (filter === "attention" && Boolean(row.error))));
  const hasDialog = Boolean(embedDialog || remoteDialog || captchaDialog || manualDialog);

  function reserveBrowser(siteId: string): boolean {
    if (browserOwner.current !== null) {
      setNotices((current) => ({ ...current, [`site:${siteId}`]: "已有验证窗口正在处理，请完成或关闭后再继续此站点。" }));
      return false;
    }
    browserOwner.current = siteId;
    return true;
  }

  function closeBrowser() {
    browserOwner.current = null;
    setEmbedDialog(null);
    setRemoteDialog(null);
    setCaptchaDialog(null);
  }

  function refreshRow(row: Row) {
    const keys = [accountKeys.site(row.site.id), api.checkinKeys.siteStatus(row.site.id)];
    return Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })));
  }

  async function runAction(row: Row, work: () => Promise<string | void>, quiet = false, operationKey = row.id): Promise<boolean> {
    if (operations.current.has(operationKey)) return false;
    operations.current.add(operationKey);
    setBusyRows((current) => [...current, operationKey]);
    setActionErrors((current) => ({ ...current, [row.id]: "" }));
    setNotices((current) => ({ ...current, [row.id]: "" }));
    try {
      const message = await work();
      if (message && !quiet) toast.success(message);
      return true;
    } catch (error) {
      const message = errorMessage(error, "操作失败，请稍后重试");
      setActionErrors((current) => ({ ...current, [row.id]: message }));
      if (!quiet) toast.error(`${row.label}：${message}`);
      return false;
    } finally {
      operations.current.delete(operationKey);
      setBusyRows((current) => current.filter((id) => id !== operationKey));
      void refreshRow(row);
    }
  }

  async function saveSettings(patch: Partial<CheckinSettings>): Promise<boolean> {
    setSavingSettings(true);
    try {
      const result = await api.updateCheckinSettings(patch);
      queryClient.setQueryData(api.checkinKeys.settings, result);
      await queryClient.invalidateQueries({ queryKey: accountKeys.sites });
      toast.success("签到设置已保存");
      return true;
    } catch (error) {
      toast.error(errorMessage(error, "设置保存失败"));
      return false;
    } finally { setSavingSettings(false); }
  }

  async function syncSite(site: NewapiSite) {
    const result = await api.syncSiteCheckin(site.id);
    queryClient.setQueryData(api.checkinKeys.siteStatus(site.id), { status: result.status });
    const unknown = result.results.filter((item) => !item.success && !item.verified).length;
    if (unknown) {
      setNotices((current) => ({ ...current, [`site:${site.id}`]: `${unknown} 个账号未能核对，请查看账号详情。` }));
    }
    return result;
  }

  async function refreshSiteStatus(site: NewapiSite) {
    if (canSyncCheckin(site)) await syncSite(site);
    else queryClient.setQueryData(api.checkinKeys.siteStatus(site.id), await api.getSiteCheckinStatus(site.id));
  }

  async function openRemoteVerification(row: Row) {
    const { site } = row;
    const accounts = await fetchSiteAccounts(site.id);
    queryClient.setQueryData(accountKeys.site(site.id), accounts);
    const selected = manualVerificationAccounts(accounts, row.state, todayStr());
    if (!selected.length) throw new Error("账号或签到状态已变化，请刷新后重试");
    if (reserveBrowser(site.id)) {
      setRemoteDialog({ site, targets: selected.map((account) => ({ account, ref: siteRef(site.id, accounts.indexOf(account)) })) });
    }
  }

  async function startSite(site: NewapiSite, mode?: "slow") {
    const started = await api.startSiteCheckin(site.id, mode);
    queryClient.setQueryData(api.checkinKeys.siteStatus(site.id), { status: started.status });
    return mode === "slow" ? "缓慢签到已启动，可关闭页面" : "签到已启动";
  }

  async function signSite(row: Row, background: boolean) {
    const site = row.site;
    if (!canSyncCheckin(site)) return startSite(site);
    const accounts = await fetchSiteAccounts(site.id);
    queryClient.setQueryData(accountKeys.site(site.id), accounts);
    const sync = await syncSite(site);
    if (sync.status.running) return "签到正在运行，可在列表查看进度";
    const { pending, unknown } = planSiteCheckin(accounts, sync.results);
    if (!pending.length && !unknown.length) return "今日已全部完成";
    if (unknown.length) throw new Error(`${unknown.length} 个账号的结果尚未确定，请先同步核对后再签到`);
    const ts = (await api.getSiteTurnstile(site.id)).turnstile;
    if (ts.checkin_captcha_enabled) {
      setVerification((current) => ({ ...current, [site.id]: { date: todayStr(), domain: site.domain } }));
      if (background) {
        setNotices((current) => ({ ...current, [row.id]: "需要图形验证码，请逐账号完成验证。" }));
        return;
      }
      if (ts.enabled) throw new Error("此站点同时要求 Turnstile 和图形验证码，请在原站完成后同步状态");
      const patAccounts = pending.filter((account) => (account.auth ?? "token") === "token");
      if (!patAccounts.length) throw new Error("图形验证码签到当前只支持 PAT 账号，请在原站完成后同步状态");
      if (reserveBrowser(site.id)) setCaptchaDialog({ site, accounts: patAccounts });
      return;
    }
    if (!ts.enabled) return startSite(site);
    setVerification((current) => ({ ...current, [site.id]: { date: todayStr(), domain: site.domain } }));
    if (background) {
      setNotices((current) => ({ ...current, [row.id]: `${pending.length} 个账号需要浏览器验证，点击「完成验证」继续。` }));
      return;
    }
    if (!reserveBrowser(site.id)) return;
    const targets = pending.map((account) => ({ account, ref: siteRef(site.id, accounts.indexOf(account)) }));
    if (ts.site_key) setEmbedDialog({ site, targets, ts, total: accounts.filter((account) => !account.disabled).length });
    else setRemoteDialog({ site, targets });
  }

  function signRow(row: Row, background = false) {
    return runAction(row, () => signSite(row, background), background);
  }

  async function bulkAction(kind: "sync" | "checkin") {
    if (bulk || hasDialog) return;
    setBulk(kind);
    const selected = activeRows.filter((row) => (kind === "sync" || !manualCheckin(row.site)) && !row.loading && row.accounts.length > 0 && !row.state?.running
      && (kind === "sync" || (!row.error && countAccounts(row.accounts).completed < row.accounts.length)));
    let failures = 0;
    try {
      if (!selected.length) {
        toast.info("暂无可处理的站点，请先完成读取或等待当前任务结束");
        return;
      }
      for (let index = 0; index < selected.length; index += 3) {
        const results = await Promise.all(selected.slice(index, index + 3).map((row) => kind === "checkin" ? signRow(row, true) : runAction(row, async () => {
          await refreshSiteStatus(row.site);
        }, true)));
        failures += results.filter((ok) => !ok).length;
      }
      if (failures) toast.error(`${failures} 个站点未能完成操作，请查看对应提示`);
      else toast.success(kind === "sync" ? "状态已更新" : "已处理待签站点，需要验证的账号请逐站继续");
    } finally { setBulk(null); }
  }

  function rowSettings(row: Row) {
    if (row.disabled) return undefined;
    if (manualCheckin(row.site)) return <div className="space-y-2 text-xs text-muted-foreground"><p>{row.site.checkin_notes || "在原站完成签到，再选择实际完成的账号确认。"}</p><Link to={`/sites?site=${encodeURIComponent(row.site.id)}`} className="underline underline-offset-4">修改本站签到入口</Link></div>;
    const agentRouter = checkinProvider(row.site) === "agentrouter";
    return <>
      <CheckinSettingsPanel settings={settings} settingKey={`${row.site.id}_auto`} agentRouter={agentRouter} saving={savingSettings} error={settingsQ.isError ? "签到设置读取失败，请重试" : undefined} onSave={saveSettings} onRetry={() => void settingsQ.refetch()} />
      {agentRouter ? <Button variant="secondary" disabled={busyRows.includes(row.id) || row.state?.running || hasDialog || Boolean(bulk)} onClick={() => void runAction(row, () => startSite(row.site, "slow"))}>启动缓慢签到</Button> : null}
    </>;
  }

  function rowActions(row: Row) {
    if (row.disabled) return <Button asChild size="sm" variant="secondary"><Link to="/sites">管理站点</Link></Button>;
    const busy = busyRows.includes(row.id);
    const rowCounts = countAccounts(row.accounts);
    const running = Boolean(row.state?.running);
    const finished = rowCounts.total > 0 && rowCounts.completed === rowCounts.total;
    const hasRemoteVerification = row.state?.date === today && row.state.accounts.some((account) => account.status === "manual");
    const syncSupported = canSyncCheckin(row.site);
    if (manualCheckin(row.site)) {
      const site = row.site;
      const url = safeCheckinURL(site);
      return <>{url ? <Button asChild variant="secondary" size="sm"><a href={url} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站签到</a></Button> : <span className="text-xs text-destructive">请配置有效签到地址</span>}<Button size="sm" variant={finished ? "secondary" : "default"} disabled={finished || busy || hasDialog || row.loading || Boolean(row.error) || !row.accounts.length} onClick={() => { const index = sites.findIndex((item) => item.id === site.id); const accounts = accountQueries[index]?.data ?? []; setManualDialog({ site, accounts: accounts.filter((account) => !account.disabled && row.accounts.find((view) => view.name === account.name)?.phase !== "completed") }); }}>{finished ? "今日完成 · 用户确认" : "确认今日完成"}</Button></>;
    }
    return <>
      {running ? <Button variant="secondary" size="sm" disabled={busyRows.includes(`${row.id}:stop`)} onClick={() => void runAction(row, async () => { await api.stopSiteCheckin(row.site.id); return "已停止签到"; }, false, `${row.id}:stop`)}><Square className="size-3" aria-hidden="true" />停止</Button> : null}
      <Button size="sm" variant={finished ? "secondary" : "default"} disabled={busy || Boolean(bulk) || hasDialog || row.loading || Boolean(row.error) || running || finished || !row.accounts.length} onClick={() => void signRow(row)}>
        {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : finished ? <Check className="size-3.5" aria-hidden="true" /> : <Play className="size-3" aria-hidden="true" />}
        {busy ? "处理中" : finished ? "今日完成" : syncSupported && rowCounts.manual ? "完成验证" : syncSupported && rowCounts.unknown ? "核对后签到" : "签到"}
      </Button>
      {hasRemoteVerification ? <Button size="sm" variant="secondary" disabled={busy || Boolean(bulk) || running || hasDialog} onClick={() => void runAction(row, () => openRemoteVerification(row))}>远程浏览器处理</Button> : null}
      <Button size="sm" variant="ghost" disabled={busy || Boolean(bulk) || running || !row.accounts.length} onClick={() => void runAction(row, async () => { await refreshSiteStatus(row.site); return "状态已更新"; })}><RefreshCw className="size-3.5" aria-hidden="true" />{syncSupported ? "同步" : "刷新"}</Button>
    </>;
  }

  function renderActiveRow(row: Row) {
    const url = safeCheckinURL({ checkin_url: row.site.checkin_url || `${row.site.domain}/console` });
    const autoLabel = manualCheckin(row.site) ? "原站操作 · 用户确认"
      : settings ? `自动签到 · ${settings[`${row.site.id}_auto`] ? "开" : "关"}` : "自动设置读取中";
    return <CheckinSiteRow
      key={row.id} {...row} today={today} error={actionErrors[row.id] || row.error} notice={notices[row.id]}
      autoLabel={autoLabel} actions={rowActions(row)} settings={rowSettings(row)}
      onExpandedChange={(expanded) => setExpandedRows((current) => expanded ? [...new Set([...current, row.id])] : current.filter((id) => id !== row.id))}
      onRetry={() => { setActionErrors((current) => ({ ...current, [row.id]: "" })); void refreshRow(row); }}
      extraActions={url && !manualCheckin(row.site) ? <Button asChild size="sm" variant="secondary"><a href={url} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站签到</a></Button> : undefined}
    />;
  }

  return (
    <div className="space-y-5">
      <PageHeader title="签到中心" description="查看今日进度，继续处理需要验证和未完成的账号" actions={<>
        <Button variant="secondary" disabled={Boolean(bulk) || busyRows.length > 0 || hasDialog || !activeRows.length} onClick={() => void bulkAction("sync")}><RefreshCw className={cn("size-3.5", bulk === "sync" && "animate-spin")} aria-hidden="true" />同步状态</Button>
        <Button disabled={Boolean(bulk) || busyRows.length > 0 || hasDialog || !activeRows.some((row) => !manualCheckin(row.site) && countAccounts(row.accounts).completed < row.accounts.length)} onClick={() => void bulkAction("checkin")}>{bulk === "checkin" ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Play className="size-3" aria-hidden="true" />}签到待签账号</Button>
      </>} />

      {selectedSite ? <p className="text-xs text-muted-foreground">当前显示单个站点。<Link to="/checkin" className="ml-2 underline">查看全部签到站点</Link></p> : null}
      <section aria-label="今日签到概览" className="overflow-hidden rounded-lg border bg-card">
        <div className="grid gap-5 px-5 py-5 sm:grid-cols-[minmax(170px,1fr)_2fr] sm:items-center sm:gap-8">
          <div><p className="text-xs text-muted-foreground">{today} · 今日进度</p><p className="mt-2 flex items-baseline gap-2"><span className="font-data text-4xl font-medium tracking-tight">{counts.completed}</span><span className="font-data text-lg text-muted-foreground">/ {counts.total}</span><span className="ml-1 text-xs text-muted-foreground">账号已完成</span></p></div>
          <dl className="grid grid-cols-3 gap-x-4 gap-y-4 sm:grid-cols-5">
            {(["pending", "running", "manual", "failed", "unknown"] as const).map((phase) => <div key={phase}><dt className="text-xs text-muted-foreground">{phaseLabels[phase]}</dt><dd className={cn("mt-1.5 font-data text-2xl tabular-nums", counts[phase] ? phaseTones[phase] : "text-muted-foreground")}>{counts[phase]}</dd></div>)}
          </dl>
        </div>
        <div className="flex h-1 bg-muted" aria-hidden="true">{(["completed", "running", "manual", "failed", "unknown"] as const).map((phase) => <span key={phase} style={{ width: `${counts.total ? counts[phase] / counts.total * 100 : 0}%` }} className={cn("h-full flex-none", phase === "completed" ? "bg-checkin-done" : phase === "manual" ? "bg-checkin-manual" : phase === "failed" ? "bg-checkin-failed" : "bg-checkin-pending")} />)}</div>
      </section>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <p>统计已配置签到的启用账号，筛选不改变概览。{unconfiguredCount ? ` ${unconfiguredCount} 个站点尚未配置签到。` : ""}{disabledCount ? ` ${disabledCount} 个停用站点未计入。` : ""}</p>
        {hasLoading ? <span role="status" className="inline-flex items-center gap-1"><Loader2 className="size-3 animate-spin" aria-hidden="true" />部分状态读取中</span> : incomplete ? <span className="text-checkin-pending">部分数据未读到，当前计数可能不完整</span> : null}
      </div>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex flex-wrap gap-1" role="group" aria-label="筛选签到站点">{filters.map((item) => <Button key={item.key} size="sm" variant={filter === item.key ? "secondary" : "ghost"} aria-pressed={filter === item.key} onClick={() => { setFilter(item.key); setExpandedRows([]); }}>{item.label}</Button>)}</div>
        <div className="relative w-full sm:w-56"><Search className="absolute left-2.5 top-2.5 size-3.5 text-muted-foreground" aria-hidden="true" /><Input aria-label="搜索站点" placeholder="搜索站点" value={search} onChange={(event) => setSearch(event.target.value)} className="pl-8" /></div>
      </div>
      {sitesQ.isError ? <div className="flex flex-wrap items-center gap-2 rounded-lg border px-4 py-3 text-xs" role="alert"><span className="flex-1 text-destructive">站点列表读取失败，已加载的平台仍可操作。</span><Button size="sm" variant="secondary" onClick={() => void sitesQ.refetch()}>重试站点列表</Button></div> : null}
      <div className="overflow-hidden rounded-lg border">
        {visibleRows.map(renderActiveRow)}
        {!visibleRows.length ? <div className="flex flex-col items-center gap-3 px-5 py-12 text-center"><p className="text-sm">{hasLoading ? "正在加载签到站点…" : activeRows.length ? "没有匹配的站点" : disabledCount ? "当前没有启用的签到站点" : "还没有可签到的账号"}</p><p className="text-xs text-muted-foreground">{activeRows.length ? "试试其他筛选条件，或清空站点搜索。" : disabledCount ? "停用站点可在下方折叠栏目查看。" : "配置账号后，这里会显示每日进度与待处理事项。"}</p>{activeRows.length ? <Button size="sm" variant="secondary" onClick={() => { setFilter("all"); setSearch(""); }}>查看全部</Button> : <Button asChild size="sm" variant="secondary"><Link to="/sites"><Plus className="size-3.5" aria-hidden="true" />添加账号</Link></Button>}</div> : null}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"><span>{visibleRows.length} 个启用站点 · 未配置账号的平台自动收起</span><Link to="/sites" className="underline underline-offset-4">管理账号</Link></div>
      {disabledRows.length ? <section className="overflow-hidden rounded-lg border bg-card" aria-label="已停用站点">
        <button type="button" className="flex w-full items-center justify-between gap-3 p-4 text-left" aria-expanded={showDisabled} aria-controls="disabled-checkin-sites" onClick={() => setShowDisabled((value) => !value)}><span className="text-sm font-medium">已停用站点（{disabledRows.length}）</span><span className="text-xs text-muted-foreground">{showDisabled ? "收起 ▴" : "展开 ▾"}</span></button>
        {showDisabled ? <div id="disabled-checkin-sites" className="border-t"><p className="px-4 pt-3 text-xs text-muted-foreground">可在「站点与账号」恢复启用。</p>{disabledRows.map((row) => <CheckinSiteRow key={row.id} {...row} today={today} autoLabel="已停用" actions={<Button asChild size="sm" variant="secondary"><Link to={`/sites?site=${encodeURIComponent(row.site.id)}`}>管理{row.site.disabled ? "站点" : "账号"}</Link></Button>} onExpandedChange={() => undefined} onRetry={() => { void refreshRow(row); }} />)}</div> : null}
      </section> : null}

      {manualDialog ? <ManualCheckinDialog site={manualDialog.site} accounts={manualDialog.accounts} onClose={() => setManualDialog(null)} onConfirm={async (accounts) => {
        const row = rows.find((item) => item.site.id === manualDialog.site.id);
        if (!row) return false;
        return runAction(row, async () => {
          const result = await api.confirmManualSiteCheckin(manualDialog.site.id, accounts);
          queryClient.setQueryData(api.checkinKeys.siteStatus(manualDialog.site.id), result);
          if (result.accepted !== accounts.length) throw new Error("部分账号配置已变化，请重新核对后确认");
          return `已手动标记 ${accounts.length} 个账号为今日已签`;
        });
      }} /> : null}
      {captchaDialog ? <CaptchaCheckinDialog {...captchaDialog} onClose={closeBrowser} /> : null}
      {embedDialog ? <TurnstileCheckinDialog key={embedDialog.site.id} {...embedDialog} onClose={closeBrowser} onRemote={(targets) => {
        setRemoteDialog({ site: embedDialog.site, targets });
        setEmbedDialog(null);
      }} /> : null}
      {remoteDialog ? <RemoteCheckinDialog {...remoteDialog} onClose={closeBrowser} /> : null}
    </div>
  );
}
