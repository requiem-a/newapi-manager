import { accountKeys, accountQueries as sharedAccountQueries } from "@/shared/api/account-queries";
import { fetchSiteAccounts } from "@/shared/api/account-data";
import { useEffect, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { hasCheckin, manualCheckin, safeCheckinURL, siteAccountIdentity, siteAuthLabel, systemLabel } from "@/shared/lib/site-system";
import { ManualCheckinDialog } from "./manual-checkin-dialog";
import { Check, ExternalLink, Loader2, Play, Plus, RefreshCw, Search, Square } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/shared/components/page-header";
import { cn } from "@/shared/lib/cn";
import type { CheckinResult, CheckinSettings, CheckinState, NewapiSite, SiteAccount, TokenAccount, TurnstileStatus } from "@/types";
import * as api from "./checkin-api";
import { accountViews, countAccounts, matchesCheckinFilter, phaseLabels, phaseTones, planSiteCheckin, type AccountView, type CheckinFilter } from "./checkin-center";
import { errorMessage, todayStr } from "./checkin-format";
import { CheckinScriptDialog } from "./checkin-script-dialog";
import { CheckinSettingsPanel } from "./checkin-settings-panel";
import { CheckinSiteRow } from "./checkin-site-row";
import { CaptchaCheckinDialog } from "./captcha-checkin-dialog";
import { TurnstileCheckinDialog } from "./turnstile-checkin";

interface Row {
  id: string; kind: "site" | "handle" | "login"; label: string; description: string; accounts: AccountView[];
  state?: CheckinState; site?: NewapiSite; loading?: boolean; error?: string; disabled?: boolean;
}
interface TokenObservation { date: string; time: string; result: CheckinResult }
interface BrowserSelection { site: NewapiSite; accounts: SiteAccount[]; ts: TurnstileStatus; total: number }
const tokenIdentity = (account: TokenAccount) => JSON.stringify([account.name, account.user_id]);
const filters: { key: CheckinFilter; label: string }[] = [
  { key: "all", label: "全部" }, { key: "attention", label: "需处理" }, { key: "running", label: "执行中" }, { key: "completed", label: "已完成" },
];

function tokenState(accounts: TokenAccount[], observations: Record<string, TokenObservation>, today: string): CheckinState {
  return {
    date: today, running: false, trigger: "manual", started_at: null, finished_at: null, total: accounts.length, done: 0, signed: 0, failed: 0,
    accounts: accounts.flatMap((account) => {
      const observation = observations[tokenIdentity(account)];
      if (observation?.date !== today) return [];
      const result = observation.result;
      return [{ name: account.name, status: result.success ? result.already_signed ? "already" as const : "signed" as const : result.status === "manual" ? "manual" as const : "failed" as const, message: result.message, time: observation.time }];
    }),
    logs: [],
  };
}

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
  const [tokenObservations, setTokenObservations] = useState<Record<string, TokenObservation>>({});
  const [verification, setVerification] = useState<Record<string, { date: string; domain: string }>>({});
  const [embedDialog, setEmbedDialog] = useState<BrowserSelection | null>(null);
  const [captchaDialog, setCaptchaDialog] = useState<{ site: NewapiSite; accounts: SiteAccount[] } | null>(null);
  const [scriptDialog, setScriptDialog] = useState<{ site: NewapiSite; script: string; pending: number; total: number } | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);

  useEffect(() => {
    const timer = window.setInterval(() => setToday(todayStr()), 15_000);
    return () => window.clearInterval(timer);
  }, []);

  const sitesQ = useQuery(sharedAccountQueries.sites);
  const settingsQ = useQuery({ queryKey: api.checkinKeys.settings, queryFn: api.getCheckinSettings });
  const cookieQ = useQuery(sharedAccountQueries.cookie);
  const tokenQ = useQuery(sharedAccountQueries.token);
  const loginQ = useQuery(sharedAccountQueries.login);
  const cookieAccounts = cookieQ.data?.accounts ?? [];
  const tokenAccounts = tokenQ.data ?? [];
  const loginAccounts = loginQ.data ?? [];
  const cookieStatusQ = useQuery({
    queryKey: api.checkinKeys.cookieStatus, queryFn: api.getAnyrouterCheckinStatus, enabled: cookieAccounts.length > 0, retry: false,
    refetchInterval: (query) => query.state.data?.status.running ? 2000 : 30_000,
  });
  const loginStatusQ = useQuery({
    queryKey: api.checkinKeys.loginStatus, queryFn: api.getLoginCheckinStatus, enabled: loginAccounts.length > 0, retry: false,
    refetchInterval: (query) => query.state.data?.status.running || busyRows.includes("legacy:login") ? 2000 : 30_000,
  });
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
  const tokenRun = tokenState(tokenAccounts, tokenObservations, today);
  const cookieViews = accountViews(cookieAccounts.map((account) => ({ name: account.name, authLabel: "Cookie" })), cookieStatusQ.data?.status, today, { unavailable: cookieStatusQ.isError, loading: cookieStatusQ.isLoading });
  const tokenViews = accountViews(tokenAccounts.map((account) => ({ name: account.name, authLabel: "管理 PAT · 结果仅本次页面保留" })), tokenRun, today);
  const rows: Row[] = [];
  if (cookieAccounts.length || tokenAccounts.length || cookieQ.isError || tokenQ.isError) rows.push({
    id: "legacy:handle", kind: "handle", label: "Handle", description: `${cookieAccounts.length} 个 Cookie · ${tokenAccounts.length} 个 PAT 账号`,
    accounts: [...cookieViews, ...tokenViews], state: cookieStatusQ.data?.status ?? tokenRun,
    loading: cookieQ.isLoading || tokenQ.isLoading || cookieStatusQ.isLoading,
    error: cookieQ.isError || tokenQ.isError ? "部分账号读取失败，请重试" : cookieStatusQ.isError ? "Cookie 签到状态读取失败" : undefined,
  });
  if (loginAccounts.length || loginQ.isError) rows.push({
    id: "legacy:login", kind: "login", label: "AgentRouter", description: `${loginAccounts.length} 个账号 · 账密认证`,
    accounts: accountViews(loginAccounts.map((account) => ({ name: account.name, authLabel: "账号密码" })), loginStatusQ.data?.status, today, { unavailable: loginStatusQ.isError, loading: loginStatusQ.isLoading }),
    state: loginStatusQ.data?.status, loading: loginQ.isLoading || loginStatusQ.isLoading,
    error: loginQ.isError ? "账号读取失败，请重试" : loginStatusQ.isError ? "签到状态读取失败，请重试" : undefined,
  });
  sites.forEach((site, index) => {
    const accountsQ = accountQueries[index];
    const stateQ = statusQueries[index];
    const accounts = accountsQ.data ?? [];
    if (accountsQ.isSuccess && accounts.length === 0 && !site.disabled) return;
    const disabledAccounts = accounts.filter((account) => account.disabled).length;
    const disabled = site.disabled || (accountsQ.isSuccess && disabledAccounts === accounts.length);
    rows.push({
      id: `site:${site.id}`, kind: "site", site, label: site.label,
      description: `${accounts.length} 个账号${disabledAccounts ? ` · ${disabledAccounts} 个已停用` : ""} · ${systemLabel(site)} · ${site.tier === "paid" ? "付费站" : "公益站"}`,
      accounts: disabled ? [] : accountViews(accounts.map((account) => ({ name: account.name, disabled: account.disabled, authLabel: siteAuthLabel(account) })), stateQ.data?.status, today, {
        unavailable: stateQ.isError, loading: stateQ.isPending,
        needsVerification: verification[site.id]?.date === today && verification[site.id]?.domain === site.domain,
      }),
      state: stateQ.data?.status, loading: accountsQ.isLoading || (!disabled && stateQ.isLoading), disabled,
      error: accountsQ.isError ? "账号读取失败，请重试" : stateQ.isError ? "状态读取失败；其他站点仍可操作" : undefined,
    });
  });
  const activeRows = rows.filter((row) => !row.disabled);
  const counts = countAccounts(activeRows.flatMap((row) => row.accounts));
  const disabledCount = rows.filter((row) => row.disabled).length;
  const hasLoading = sitesQ.isLoading || cookieQ.isLoading || tokenQ.isLoading || loginQ.isLoading || rows.some((row) => row.loading);
  const incomplete = sitesQ.isError || rows.some((row) => row.error);
  const searchTerm = search.trim().toLocaleLowerCase();
  const matchesSiteSearch = (row: Row) => (!selectedSite || row.site?.id === selectedSite)
    && (!searchTerm || `${row.label} ${row.site?.domain ?? ""}`.toLocaleLowerCase().includes(searchTerm));
  const disabledRows = rows.filter((row) => row.disabled && matchesSiteSearch(row));
  const visibleRows = activeRows.filter((row) => matchesSiteSearch(row)
    && (busyRows.includes(row.id) || expandedRows.includes(row.id) || (Boolean(embedDialog) && embedDialog?.site.id === row.site?.id) || (Boolean(scriptDialog) && scriptDialog?.site.id === row.site?.id)
      || matchesCheckinFilter(countAccounts(row.accounts), filter, row.state?.running && row.state.date === today) || (filter === "attention" && Boolean(row.error))));
  const hasDialog = Boolean(embedDialog || scriptDialog || captchaDialog || manualDialog);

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
    setScriptDialog(null);
    setCaptchaDialog(null);
  }

  function refreshRow(row: Row) {
    const keys = row.site ? [accountKeys.site(row.site.id), api.checkinKeys.siteStatus(row.site.id)]
      : row.kind === "login" ? [accountKeys.login, api.checkinKeys.loginStatus]
        : [accountKeys.cookie, accountKeys.token, api.checkinKeys.cookieStatus];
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
    if (unknown && !manualCheckin(site)) setNotices((current) => ({ ...current, [`site:${site.id}`]: `${unknown} 个账号未能核对，请查看账号详情。` }));
    return result;
  }

  async function signSite(row: Row, background: boolean) {
    if (row.site && manualCheckin(row.site)) {
      setNotices((current) => ({ ...current, [row.id]: "请在原站完成后逐账号确认。" }));
      return;
    }
    const site = row.site!;
    // 核对最新账号与结果，避免提交已完成、已删除或换身份的旧页面记录。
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
    if (!ts.enabled) {
      const started = await api.startSiteCheckin(site.id);
      queryClient.setQueryData(api.checkinKeys.siteStatus(site.id), { status: started.status });
      return "签到已启动";
    }
    setVerification((current) => ({ ...current, [site.id]: { date: todayStr(), domain: site.domain } }));
    if (background) {
      setNotices((current) => ({ ...current, [row.id]: `${pending.length} 个账号需要浏览器验证，点击「完成验证」继续。` }));
      return;
    }
    if (ts.site_key) {
      if (reserveBrowser(site.id)) setEmbedDialog({ site, accounts: pending, ts, total: accounts.filter((account) => !account.disabled).length });
    } else await showScript(site, pending, ts, accounts.length);
  }

  async function showScript(site: NewapiSite, accounts: SiteAccount[], ts: TurnstileStatus, total: number) {
    const patAccounts = accounts.filter((account) => account.auth !== "cookie");
    if (!patAccounts.length) throw new Error("此站点需要原站验证，请打开原站完成签到后同步状态");
    if (!reserveBrowser(site.id)) return;
    try {
      const result = await api.getSiteCheckinScript(site.id, patAccounts.map(({ name, user_id }) => ({ name, user_id })), ts.site_key || "");
      setScriptDialog({ site, script: result.script, pending: result.pending, total });
    } catch (error) { closeBrowser(); throw error; }
    if (patAccounts.length < accounts.length) setNotices((current) => ({ ...current, [`site:${site.id}`]: "Cookie 账号请在原站完成签到后同步状态。" }));
  }

  async function signHandle(row: Row) {
    const cookieCount = countAccounts(cookieViews);
    if (cookieCount.total > cookieCount.completed && !cookieStatusQ.data?.status.running) {
      const result = await api.startAnyrouterCheckin();
      queryClient.setQueryData(api.checkinKeys.cookieStatus, { status: result.status });
    }
    const pending = tokenAccounts.filter((_account, index) => tokenViews[index]?.phase !== "completed");
    if (pending.length) {
      const runDate = todayStr();
      const response = await api.checkinTokenAccounts(pending);
      const time = `${runDate} ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
      setTokenObservations((current) => {
        const next = { ...current };
        for (const account of pending) {
          const result = response.results.find((item) => item.name === account.name);
          if (result) next[tokenIdentity(account)] = { date: runDate, time, result };
        }
        return next;
      });
    }
    setNotices((current) => ({ ...current, [row.id]: "PAT 账号的手动结果仅在本次页面保留；Cookie 任务进度会自动更新。" }));
    return "已处理待签账号";
  }

  function signRow(row: Row, background = false) {
    return runAction(row, async () => {
      if (row.kind === "site") return signSite(row, background);
      if (row.kind === "handle") return signHandle(row);
      const response = await api.startLoginCheckinFast();
      queryClient.setQueryData(api.checkinKeys.loginStatus, { status: response.status });
      return `本轮结束：新签 ${response.summary.new_signed} · 已签 ${response.summary.already} · 失败 ${response.summary.failed}`;
    }, background);
  }

  async function bulkAction(kind: "sync" | "checkin") {
    if (bulk || hasDialog) return;
    setBulk(kind);
    const selected = activeRows.filter((row) => (kind === "sync" || !row.site || !manualCheckin(row.site)) && !row.loading && row.accounts.length > 0 && !row.state?.running
      && (kind === "sync" || (!row.error && countAccounts(row.accounts).completed < row.accounts.length)));
    let failures = 0;
    try {
      if (!selected.length) {
        toast.info("暂无可处理的站点，请先完成读取或等待当前任务结束");
        return;
      }
      for (let index = 0; index < selected.length; index += 3) {
        const results = await Promise.all(selected.slice(index, index + 3).map((row) => kind === "checkin" ? signRow(row, true) : runAction(row, async () => {
          if (row.site) await syncSite(row.site);
          else await refreshRow(row);
        }, true)));
        failures += results.filter((ok) => !ok).length;
      }
      if (failures) toast.error(`${failures} 个站点未能完成操作，请查看对应提示`);
      else toast.success(kind === "sync" ? "状态已更新；旧平台显示本地运行结果" : "已处理待签站点，需要验证的账号请逐站继续");
    } finally { setBulk(null); }
  }

  function rowSettings(row: Row) {
    if (row.site && manualCheckin(row.site)) return <div className="space-y-2 text-xs text-muted-foreground"><p>{row.site.checkin_notes || "在原站完成签到，再选择实际完成的账号确认。"}</p><Link to="/sites" className="underline underline-offset-4">修改本站签到入口</Link></div>;
    if (row.disabled || (row.kind === "handle" && !cookieAccounts.length)) return undefined;
    const settingKey = row.site ? `${row.site.id}_auto` : row.kind === "login" ? "agentrouter_auto" : "anyrouter_auto";
    return <>
      <CheckinSettingsPanel settings={settings} settingKey={settingKey} login={row.kind === "login"} saving={savingSettings} error={settingsQ.isError ? "签到设置读取失败，请重试" : undefined} onSave={saveSettings} onRetry={() => void settingsQ.refetch()} />
      {row.kind === "login" ? <div className="flex flex-wrap items-center gap-2"><Button variant="secondary" disabled={busyRows.includes(row.id) || row.state?.running || hasDialog || Boolean(bulk)} onClick={() => void runAction(row, async () => {
        const result = await api.startLoginCheckinSlow(); queryClient.setQueryData(api.checkinKeys.loginStatus, { status: result.status }); return "缓慢签到已启动，可关闭页面";
      })}>启动缓慢签到</Button><span className="text-xs text-muted-foreground">主列表的签到按钮使用一键全签。</span></div> : null}
      {row.kind === "handle" ? <p className="text-xs text-muted-foreground">自动签到仅用于 Cookie 账号，PAT 账号仍需手动触发。</p> : null}
    </>;
  }

  function rowActions(row: Row) {
    if (row.disabled) return <Button asChild size="sm" variant="secondary"><Link to="/sites">管理站点</Link></Button>;
    const busy = busyRows.includes(row.id);
    const rowCounts = countAccounts(row.accounts);
    const running = Boolean(row.state?.running);
    const finished = rowCounts.total > 0 && rowCounts.completed === rowCounts.total;
    if (row.site && manualCheckin(row.site)) {
      const site = row.site;
      const url = safeCheckinURL(site);
      return <>{url ? <Button asChild variant="secondary" size="sm"><a href={url} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站签到</a></Button> : <span className="text-xs text-destructive">请配置有效签到地址</span>}<Button size="sm" variant={finished ? "secondary" : "default"} disabled={finished || busy || hasDialog || row.loading || Boolean(row.error) || !row.accounts.length} onClick={() => { const index = sites.findIndex((item) => item.id === site.id); const accounts = accountQueries[index]?.data ?? []; setManualDialog({ site, accounts: accounts.filter((account) => !account.disabled && row.accounts.find((view) => view.name === account.name)?.phase !== "completed") }); }}>{finished ? "今日完成 · 用户确认" : "确认今日完成"}</Button></>;
    }
    return <>
      {row.kind === "login" && (running || busy) ? <Button variant="secondary" size="sm" disabled={busyRows.includes(`${row.id}:stop`)} onClick={() => void runAction(row, async () => { await api.stopLoginCheckin(); return "已停止签到"; }, false, `${row.id}:stop`)}><Square className="size-3" aria-hidden="true" />停止</Button> : null}
      <Button size="sm" variant={finished ? "secondary" : "default"} disabled={busy || Boolean(bulk) || hasDialog || row.loading || Boolean(row.error) || running || finished || !row.accounts.length} onClick={() => void signRow(row)}>
        {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : finished ? <Check className="size-3.5" aria-hidden="true" /> : <Play className="size-3" aria-hidden="true" />}
        {busy ? "处理中" : finished ? "今日完成" : rowCounts.manual ? "完成验证" : rowCounts.unknown ? "核对后签到" : "签到"}
      </Button>
      {row.site ? <Button size="sm" variant="ghost" disabled={busy || Boolean(bulk) || running || !row.accounts.length} onClick={() => void runAction(row, async () => { await syncSite(row.site!); return "状态已同步"; })}><RefreshCw className="size-3.5" aria-hidden="true" />同步</Button> : null}
    </>;
  }

  function renderActiveRow(row: Row) {
    return <CheckinSiteRow key={row.id} {...row} today={today} onExpandedChange={(expanded) => setExpandedRows((current) => expanded ? [...new Set([...current, row.id])] : current.filter((id) => id !== row.id))} error={actionErrors[row.id] || row.error} notice={notices[row.id]} autoLabel={row.site && manualCheckin(row.site) ? "原站操作 · 用户确认" : row.kind === "handle" && !cookieAccounts.length ? "手动签到" : !settings ? "自动设置读取中" : `自动签到 · ${settings[row.site ? `${row.site.id}_auto` : row.kind === "login" ? "agentrouter_auto" : "anyrouter_auto"] ? "开" : "关"}`} actions={rowActions(row)} settings={rowSettings(row)} onRetry={() => { setActionErrors((current) => ({ ...current, [row.id]: "" })); void refreshRow(row); }} extraActions={row.site && !manualCheckin(row.site) ? <Button asChild size="sm" variant="secondary"><a href={`${row.site.domain}/console`} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站签到</a></Button> : row.kind === "handle" && cookieAccounts.length ? <Button variant="secondary" size="sm" disabled={busyRows.includes(row.id) || Boolean(bulk)} onClick={() => void runAction(row, async () => { const result = await api.renewCookieAccounts(); setNotices((current) => ({ ...current, [row.id]: result.notice ?? "Cookie 续期已完成" })); return `续期：成功 ${result.summary.renewed} · 跳过 ${result.summary.skipped} · 失败 ${result.summary.failed}`; })}>Cookie 续期</Button> : undefined} />;
  }

  return (
    <div className="space-y-5">
      <PageHeader title="签到中心" description="查看今日进度，继续处理需要验证和未完成的账号" actions={<>
        <Button variant="secondary" disabled={Boolean(bulk) || busyRows.length > 0 || hasDialog || !activeRows.length} onClick={() => void bulkAction("sync")}><RefreshCw className={cn("size-3.5", bulk === "sync" && "animate-spin")} aria-hidden="true" />同步状态</Button>
        <Button disabled={Boolean(bulk) || busyRows.length > 0 || hasDialog || !activeRows.some((row) => (!row.site || !manualCheckin(row.site)) && countAccounts(row.accounts).completed < row.accounts.length)} onClick={() => void bulkAction("checkin")}>{bulk === "checkin" ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Play className="size-3" aria-hidden="true" />}签到待签账号</Button>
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
        {!visibleRows.length ? <div className="flex flex-col items-center gap-3 px-5 py-12 text-center"><p className="text-sm">{hasLoading ? "正在加载签到站点…" : activeRows.length ? "没有匹配的站点" : disabledCount ? "当前没有启用的签到站点" : "还没有可签到的账号"}</p><p className="text-xs text-muted-foreground">{activeRows.length ? "试试其他筛选条件，或清空站点搜索。" : disabledCount ? "停用站点可在下方折叠栏目查看。" : "配置账号后，这里会显示每日进度与待处理事项。"}</p>{activeRows.length ? <Button size="sm" variant="secondary" onClick={() => { setFilter("all"); setSearch(""); }}>查看全部</Button> : <Button asChild size="sm" variant="secondary"><Link to="/accounts"><Plus className="size-3.5" aria-hidden="true" />添加账号</Link></Button>}</div> : null}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"><span>{visibleRows.length} 个启用站点 · 未配置账号的平台自动收起</span><Link to="/accounts" className="underline underline-offset-4">管理账号</Link></div>
      {disabledRows.length ? <section className="overflow-hidden rounded-lg border bg-card" aria-label="已停用站点">
        <button type="button" className="flex w-full items-center justify-between gap-3 p-4 text-left" aria-expanded={showDisabled} aria-controls="disabled-checkin-sites" onClick={() => setShowDisabled((value) => !value)}><span className="text-sm font-medium">已停用站点（{disabledRows.length}）</span><span className="text-xs text-muted-foreground">{showDisabled ? "收起 ▴" : "展开 ▾"}</span></button>
        {showDisabled ? <div id="disabled-checkin-sites" className="border-t"><p className="px-4 pt-3 text-xs text-muted-foreground">这些站点不参与签到和今日概览，可在站点中心或账号页恢复启用。</p>{disabledRows.map((row) => <CheckinSiteRow key={row.id} {...row} today={today} autoLabel="已停用" settings={undefined} actions={<Button asChild size="sm" variant="secondary"><Link to={row.site?.disabled ? "/sites" : `/accounts?site=${encodeURIComponent(row.site?.id ?? "")}`}>管理{row.site?.disabled ? "站点" : "账号"}</Link></Button>} onExpandedChange={() => undefined} onRetry={() => { void refreshRow(row); }} />)}</div> : null}
      </section> : null}

      {manualDialog ? <ManualCheckinDialog site={manualDialog.site} accounts={manualDialog.accounts} onClose={() => setManualDialog(null)} onConfirm={async (accounts) => {
        const row = rows.find((item) => item.site?.id === manualDialog.site.id);
        if (!row) return false;
        return runAction(row, async () => {
          const result = await api.confirmSiteCheckin(manualDialog.site.id, accounts.map((account) => ({ name: account.name, auth: account.auth ?? "token", user_id: siteAccountIdentity(account), status: "signed", checked_at: Math.floor(Date.now() / 1000) })));
          queryClient.setQueryData(api.checkinKeys.siteStatus(manualDialog.site.id), result);
          if (result.accepted !== accounts.length) throw new Error("部分账号配置已变化，请重新核对后确认");
          return `已保存 ${accounts.length} 个账号的今日人工确认`;
        });
      }} /> : null}
      {captchaDialog ? <CaptchaCheckinDialog {...captchaDialog} onClose={closeBrowser} /> : null}
      {embedDialog ? <TurnstileCheckinDialog key={embedDialog.site.id} {...embedDialog} onClose={closeBrowser} onFallback={() => {
        const selection = embedDialog;
        closeBrowser();
        const row = rows.find((item) => item.site?.id === selection.site.id);
        if (row) void runAction(row, async () => {
          const sync = await syncSite(selection.site);
          const { pending, unknown } = planSiteCheckin(selection.accounts, sync.results);
          if (unknown.length) throw new Error("有账号结果尚未确定，请先同步状态");
          if (!pending.length) return "今日已全部完成";
          await showScript(selection.site, pending, selection.ts, selection.total);
        });
      }} /> : null}
      {scriptDialog ? <CheckinScriptDialog {...scriptDialog} onClose={closeBrowser} onSync={async () => {
        const row = rows.find((item) => item.site?.id === scriptDialog.site.id);
        if (row) await runAction(row, async () => { await syncSite(scriptDialog.site); return "状态已同步"; });
      }} /> : null}
    </div>
  );
}
