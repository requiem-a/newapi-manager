import { accountQueries, useSiteAccounts } from "@/shared/api/account-queries";
import { useMemo, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Coins, Filter, FileUp, Pencil, Globe2, Layers, Loader2, Plus, Search, ShieldCheck, Sparkles, Trash2, Users } from "lucide-react";
import { toast } from "sonner";
import { Link, useSearchParams } from "react-router-dom";
import { siteSystem, siteAccountIdentity } from "@/shared/lib/site-system";

import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { EmptyState, ErrorState, LoadingState } from "@/shared/components/data-state";
import { HealthDot } from "@/shared/components/health-dot";
import { KpiCard } from "@/shared/components/kpi-card";
import { PageHeader } from "@/shared/components/page-header";
import { SortableTableHead } from "@/shared/components/sortable-table-head";
import { useDebouncedValue } from "@/shared/hooks/use-debounced-value";
import { siteDotClass } from "@/shared/lib/site-color";
import { failureLabel, healthFromResult } from "@/shared/lib/site-health";
import { cn } from "@/shared/lib/cn";
import type { AccountRef } from "@/shared/lib/account-ref";
import { parseAccountRef } from "@/shared/lib/account-ref";
import type { QueryResult, QueryResultSuccess, SiteAccount } from "@/types";

import {
  fetchSitesHealth,
  fetchUsageBaseline,
  queryCookieBalances,
  queryLoginBalances,
  querySiteBalances,
  queryTokenBalances,
  saveCookieAccounts,
  saveLoginAccounts,
  saveSiteAccounts,
  saveTokenAccounts,
} from "@/features/accounts/accounts-api";
import { classifyJsonAccounts, exampleAccountsJson, serializeAccountsToJson } from "@/features/accounts/account-json";
import { accountAuthLabel, accountTypeLabel, planDedupe, type DedupeBuckets } from "@/features/accounts/account-dedupe";
import {
  computeTodayUsed,
  cookieExpiryInfo,
  formatMoney,
  maskToken,
  type CookieExpiryLevel,
} from "@/features/accounts/account-format";
import { errorMessage } from "@/features/checkin/checkin-format";
import { AuthManagerDialog } from "@/features/accounts/auth-manager-dialog";
import { AllAPIHubImportDialog } from "@/features/accounts/all-api-hub-import-dialog";
import { queryBalanceTargets } from "./balance-query";

const ALL_SITES = "__all__";

interface AccountRow {
  ref: string;
  /** 快照前缀：Handle → anyrouter，AgentRouter → agentrouter，站点 → site.id。 */
  keyPrefix: string;
  providerId: string;
  providerLabel: string;
  typeLabel: ReturnType<typeof accountTypeLabel>;
  authLabel: ReturnType<typeof accountAuthLabel>;
  name: string;
  identifier: string;
  tokenMask?: string;
  cookieExpiry?: { level: CookieExpiryLevel; label: string } | null;
  /** 站点账号专属：整站禁用或本账号禁用，都不参与查询/签到/统计 */
  disabled?: boolean;
  siteDisabled?: boolean;
}

const expiryTextClass: Record<CookieExpiryLevel, string> = {
  expired: "text-checkin-failed",
  critical: "text-checkin-failed",
  warning: "text-checkin-pending",
  ok: "text-checkin-done",
};

type Kind = "token" | "cookie" | "login" | "site";

interface FormState {
  type: "agentrouter" | "site" | "handle";
  auth: "token" | "cookie" | "password" | "session";
  siteId: string;
  name: string;
  accessToken: string;
  userId: string;
  session: string;
  apiUser: string;
  username: string;
  password: string;
  upstreamSession: string;
  upstreamRefreshToken: string;
  upstreamSessionExpiresAt: string;
}

const emptyForm: FormState = {
  type: "agentrouter",
  auth: "password",
  siteId: "",
  name: "",
  accessToken: "",
  userId: "",
  session: "",
  apiUser: "",
  username: "",
  password: "",
  upstreamSession: "",
  upstreamRefreshToken: "",
  upstreamSessionExpiresAt: "",
};

export function AccountsPage() {
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const [siteFilter, setSiteFilter] = useState(searchParams.get("site") || ALL_SITES);
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search, 250);
  const [mode, setMode] = useState<"visual" | "json">("visual");
  const [jsonText, setJsonText] = useState("");
  const [applyingJson, setApplyingJson] = useState(false);
  const [querying, setQuerying] = useState(false);
  const queryInFlight = useRef(false);
  const [sortBy, setSortBy] = useState<string | null>(null);
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [showDisabled, setShowDisabled] = useState(false);
  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [queriedBalances, setQueriedBalances] = useState<Record<string, QueryResult>>({});
  // 每行的上次同步时间，键与 balances 相同（`${keyPrefix}:${name}`）。健康颜色直接从
  // balances 推导（见 healthFromResult），这里只补一个"什么时候查的"。
  const [queriedHealthMeta, setQueriedHealthMeta] = useState<Record<string, { time: number }>>({});
  const [form, setForm] = useState<FormState | null>(null);
  const [authManagerOpen, setAuthManagerOpen] = useState(false);
  const [allAPIHubImportOpen, setAllAPIHubImportOpen] = useState(false);
  const [editingRef, setEditingRef] = useState<AccountRef | null>(null);

  const sitesQ = useQuery(accountQueries.sites);
  const cookieQ = useQuery(accountQueries.cookie);
  const tokenQ = useQuery(accountQueries.token);
  const loginQ = useQuery(accountQueries.login);
  // useMemo 稳定引用：data 未就绪时的兜底空数组若每次渲染都新建，下游 useMemo/useQuery 的
  // 结构化依赖会被判为「每次都变」，引发无意义的重算与请求重建
  const sites = useMemo(() => sitesQ.data ?? [], [sitesQ.data]);
  const formSite = sites.find((site) => site.id === form?.siteId);
  const subForm = form?.type === "site" && formSite && siteSystem(formSite) === "sub2api";
  function newAccountForm(): FormState {
    const site = sites.find((item) => item.id === siteFilter) ?? sites[0];
    return { ...emptyForm, type: site ? "site" : "agentrouter", siteId: site?.id ?? "", auth: site ? siteSystem(site) === "sub2api" ? "session" : "token" : "password" };
  }
  const siteAccountsQ = useSiteAccounts(sites);
  const baselineQ = useQuery({ queryKey: ["accounts", "baseline"], queryFn: fetchUsageBaseline });
  // 上次查询结论（落盘在服务器）：进来就种子出每行的余额结果与「上次查询时间」，
  // 刷新页面不再全回灰点（BUG#1）。手动查过的行更准，不能被覆盖。
  const healthQ = useQuery({ queryKey: ["accounts", "sites-health"], queryFn: fetchSitesHealth });
  const persistedHealth = useMemo(() => {
    const records = healthQ.data?.health;
    const nextBalances: Record<string, QueryResult> = {};
    const nextMeta: Record<string, { time: number }> = {};
    if (!records) return { balances: nextBalances, meta: nextMeta };
    for (const site of sites) {
      const record = records[site.id];
      if (!record?.results?.length || record.use_proxy !== site.use_proxy) continue;
      const parsedTime = Date.parse(record.time.replace(" ", "T"));
      const syncedAt = Number.isNaN(parsedTime) ? Date.now() : parsedTime;
      for (const result of record.results) {
        const key = `${site.id}:${result.name}`;
        nextBalances[key] = result.success
          ? { name: result.name, success: true, quota: result.quota ?? 0, used: result.used ?? 0, username: "" }
          : { name: result.name, success: false, error: result.error || "失败", reason: result.reason ?? undefined };
        nextMeta[key] = { time: syncedAt };
      }
    }
    return { balances: nextBalances, meta: nextMeta };
  }, [healthQ.data, sites]);
  // 页面本地刚查询到的数据优先，服务器落盘的历史结果作为首次渲染的回退。
  const balances = useMemo(() => ({ ...persistedHealth.balances, ...queriedBalances }), [persistedHealth.balances, queriedBalances]);
  const healthMeta = useMemo(() => ({ ...persistedHealth.meta, ...queriedHealthMeta }), [persistedHealth.meta, queriedHealthMeta]);

  const buckets: DedupeBuckets = useMemo(
    () => ({
      token: tokenQ.data ?? [],
      cookie: cookieQ.data?.accounts ?? [],
      login: loginQ.data ?? [],
      site: Object.fromEntries(sites.map((s) => [s.id, siteAccountsQ.data?.[s.id] ?? []])),
    }),
    [tokenQ.data, cookieQ.data, loginQ.data, siteAccountsQ.data, sites],
  );

  const rows: AccountRow[] = useMemo(() => {
    const out: AccountRow[] = [];
    buckets.cookie.forEach((a, i) =>
      out.push({
        ref: `cookie:${i}`,
        keyPrefix: "anyrouter",
        providerId: "cookie",
        providerLabel: "Handle 旧账号",
        typeLabel: accountTypeLabel("cookie"),
        authLabel: accountAuthLabel("cookie", a),
        name: a.name,
        identifier: a.api_user,
        cookieExpiry: cookieExpiryInfo(a.cookies?.session),
      }),
    );
    buckets.token.forEach((a, i) =>
      out.push({
        ref: `token:${i}`,
        keyPrefix: "anyrouter",
        providerId: "token",
        providerLabel: "Handle 旧账号",
        typeLabel: accountTypeLabel("token"),
        authLabel: accountAuthLabel("token", a),
        name: a.name,
        identifier: a.user_id,
        tokenMask: maskToken(a.access_token),
      }),
    );
    buckets.login.forEach((a, i) =>
      out.push({
        ref: `login:${i}`,
        keyPrefix: "agentrouter",
        providerId: "agentrouter",
        providerLabel: "AgentRouter",
        typeLabel: accountTypeLabel("login"),
        authLabel: accountAuthLabel("login", a),
        name: a.name,
        identifier: a.username,
      }),
    );
    for (const s of sites) {
      for (const [i, a] of (buckets.site[s.id] ?? []).entries()) {
        out.push({
          ref: `site:${s.id}:${i}`,
          keyPrefix: s.id,
          providerId: s.id,
          providerLabel: s.label,
          typeLabel: accountTypeLabel("site", s.system),
          authLabel: accountAuthLabel("site", a),
          name: a.name,
          identifier: siteAccountIdentity(a),
          tokenMask: a.auth === "cookie" ? undefined : maskToken(a.access_token ?? ""),
          cookieExpiry: a.auth === "cookie" ? cookieExpiryInfo(a.cookies?.session) : undefined,
          disabled: s.disabled || Boolean(a.disabled),
          siteDisabled: Boolean(s.disabled),
        });
      }
    }
    return out;
  }, [buckets, sites]);

  const filtered = useMemo(() => {
    const q = debouncedSearch.trim().toLowerCase();
    const list = rows.filter((r) => {
      if (siteFilter !== ALL_SITES && (siteFilter === "__handle__" ? r.typeLabel !== "Handle" : r.providerId !== siteFilter)) return false;
      if (typeFilter !== "all" && r.typeLabel !== typeFilter) return false;
      if (!q) return true;
      return r.name.toLowerCase().includes(q) || r.identifier.toLowerCase().includes(q);
    });
    if (!sortBy) return list;
    const bal = (r: AccountRow) => balances[`${r.keyPrefix}:${r.name}`];
    const val = (r: AccountRow) => {
      if (sortBy === "quota") {
        const b = bal(r);
        return b?.success ? (b as QueryResultSuccess).quota : -1;
      }
      if (sortBy === "used") {
        const b = bal(r);
        return b?.success ? (b as QueryResultSuccess).used : -1;
      }
      if (sortBy === "today") {
        const t = computeTodayUsed(bal(r)?.success ? bal(r) : undefined, baselineQ.data?.baseline[`${r.keyPrefix}:${r.name}`]);
        return t ?? -1;
      }
      return r.name.toLowerCase();
    };
    const sorted = [...list].sort((a, b) => {
      const av = val(a);
      const bv = val(b);
      const c = typeof av === "string" || typeof bv === "string" ? String(av).localeCompare(String(bv)) : (av as number) - (bv as number);
      return sortOrder === "asc" ? c : -c;
    });
    return sorted;
  }, [rows, siteFilter, typeFilter, debouncedSearch, sortBy, sortOrder, balances, baselineQ.data]);

  const enabledAccounts = filtered.filter((row) => !row.disabled);
  const disabledAccounts = filtered.filter((row) => row.disabled);

  const filterOptions = useMemo(
    () => [
      { id: "agentrouter", label: "AgentRouter" },
      { id: "__handle__", label: "Handle 旧账号" },
      ...sites.filter((s) => !s.disabled).map((s) => ({ id: s.id, label: s.label })),
      ...sites.filter((s) => s.disabled).map((s) => ({ id: s.id, label: `${s.label}（已停用）` })),
    ],
    [sites],
  );

  function onSort(field: string, initialOrder: "asc" | "desc") {
    if (sortBy === field) setSortOrder((o) => (o === "asc" ? "desc" : "asc"));
    else {
      setSortBy(field);
      setSortOrder(initialOrder);
    }
  }

  function onBatchDelete() {
    if (selected.size === 0) return;
    const names = rows.filter((r) => selected.has(r.ref)).map((r) => r.name);
    if (!window.confirm(`删除选中的 ${names.length} 个账号？\n\n${names.slice(0, 8).join("、")}${names.length > 8 ? ` 等 ${names.length} 个` : ""}\n\n此操作不可撤销。`)) return;
    const next: DedupeBuckets = {
      token: buckets.token.filter((_, i) => !selected.has(`token:${i}`)),
      cookie: buckets.cookie.filter((_, i) => !selected.has(`cookie:${i}`)),
      login: buckets.login.filter((_, i) => !selected.has(`login:${i}`)),
      site: copySiteBuckets(),
    };
    for (const s of sites) next.site[s.id] = (buckets.site[s.id] ?? []).filter((_, i) => !selected.has(`site:${s.id}:${i}`));
    const kinds: Kind[] = [];
    if (selected.size > 0) {
      if (["token"].some((t) => selected.has(`${t}:0`) || buckets.token.some((_, i) => selected.has(`${t}:${i}`)))) kinds.push("token");
      if (buckets.cookie.some((_, i) => selected.has(`cookie:${i}`))) kinds.push("cookie");
      if (buckets.login.some((_, i) => selected.has(`login:${i}`))) kinds.push("login");
      if (sites.some((s) => (buckets.site[s.id] ?? []).some((_, i) => selected.has(`site:${s.id}:${i}`)))) kinds.push("site");
    }
    void persist(next, kinds).then(
      () => {
        toast.success(`已删除 ${names.length} 个账号`);
        setSelected(new Set());
      },
      (err) => toast.error(errorMessage(err, "删除失败")),
    );
  }

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["accounts"] });
    void queryClient.invalidateQueries({ queryKey: ["checkin"] });
    void queryClient.invalidateQueries({ queryKey: ["keys"] });
  }

  function copySiteBuckets(): Record<string, SiteAccount[]> {
    const copy: Record<string, SiteAccount[]> = {};
    for (const s of sites) copy[s.id] = [...(buckets.site[s.id] ?? [])];
    return copy;
  }

  async function persist(next: DedupeBuckets, kinds: Kind[]) {
    const jobs: Promise<unknown>[] = [];
    if (kinds.includes("token")) jobs.push(saveTokenAccounts(next.token));
    if (kinds.includes("cookie")) jobs.push(saveCookieAccounts(next.cookie));
    if (kinds.includes("login")) jobs.push(saveLoginAccounts(next.login));
    if (kinds.includes("site")) {
      for (const s of sites) jobs.push(saveSiteAccounts(s.id, next.site[s.id] ?? []));
    }
    await Promise.all(jobs);
    invalidateAll();
  }

  async function onQueryBalances(onlySelected = false) {
    if (queryInFlight.current) return;
    queryInFlight.current = true;
    setQuerying(true);
    try {
      const merged = await queryBalanceTargets(rows, onlySelected ? selected : undefined, async (targets) => {
        const first = targets[0];
        const refs = new Set(targets.map((row) => row.ref));
        if (first.providerId === "token") return queryTokenBalances(buckets.token.filter((_, index) => refs.has(`token:${index}`)));
        if (first.providerId === "cookie") return queryCookieBalances(buckets.cookie.filter((_, index) => refs.has(`cookie:${index}`)));
        if (first.providerId === "agentrouter") return queryLoginBalances(targets.map((row) => row.name));
        return querySiteBalances(first.providerId, onlySelected ? targets.map((row) => row.name) : undefined);
      });
      setQueriedBalances((previous) => ({ ...previous, ...merged }));
      const syncedAt = Date.now();
      setQueriedHealthMeta((previous) => ({ ...previous, ...Object.fromEntries(Object.keys(merged).map((key) => [key, { time: syncedAt }])) }));
      void queryClient.invalidateQueries({ queryKey: ["accounts", "baseline"] });
      const results = Object.values(merged);
      const succeeded = results.filter((result) => result.success).length;
      const failed = results.length - succeeded;
      if (!results.length) toast.info("没有可查询的启用账号");
      else if (!failed) toast.success(`已获取 ${succeeded} 个账号的余额`);
      else if (!succeeded) toast.error(`余额查询失败（${failed} 个账号），请查看各账号错误原因`);
      else toast.warning(`已获取 ${succeeded} 个账号，${failed} 个查询失败`);
    } finally {
      queryInFlight.current = false;
      setQuerying(false);
    }
  }

  function onOpenDedupe() {
    const plan = planDedupe(buckets, sites);
    if (plan.removals.length === 0) {
      toast.info("没有发现重复账号");
      return;
    }
    const detail = plan.removals.map((r) => `· ${r.name}（${r.identifier}）`).join("\n");
    if (!window.confirm(`将删除 ${plan.removals.length} 个重复账号：\n\n${detail}\n\n保留策略：优先保留有效期最长的 cookie。确认删除？`)) return;
    void persist(plan.next, ["token", "cookie", "login", "site"]).then(
      () => toast.success(`已去重：删除 ${plan.removals.length} 个重复账号`),
      (err) => toast.error(errorMessage(err, "去重保存失败")),
    );
  }

  function onSwitchMode(next: string) {
    if (next === "json") setJsonText(serializeAccountsToJson(buckets, sites));
    setMode(next as "visual" | "json");
  }

  async function onApplyJson() {
    if (applyingJson) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(jsonText);
    } catch (err) {
      toast.error(`JSON 解析失败：${errorMessage(err, "格式错误")}`);
      return;
    }
    if (!Array.isArray(parsed)) {
      toast.error("JSON 顶层必须是数组");
      return;
    }
    setApplyingJson(true);
    try {
      const { buckets: next, skipped } = classifyJsonAccounts(parsed, sites);
      await persist(next, ["token", "cookie", "login", "site"]);
      setMode("visual");
      toast.success(`已应用：AgentRouter ${next.login.length} · 站点账号 ${Object.values(next.site).reduce((n, a) => n + a.length, 0)} · Handle ${next.token.length + next.cookie.length}${skipped ? `，忽略无法识别 ${skipped} 条` : ""}`);
    } catch (err) {
      toast.error(errorMessage(err, "应用失败"));
    } finally {
      setApplyingJson(false);
    }
  }

  function onSubmitForm(event: FormEvent) {
    event.preventDefault();
    if (!form) return;
    if (form.type === "site" && !sites.some((s) => s.id === form.siteId)) {
      toast.error("请选择站点");
      return;
    }
    const next: DedupeBuckets = {
      token: [...buckets.token],
      cookie: [...buckets.cookie],
      login: [...buckets.login],
      site: copySiteBuckets(),
    };
    const make = {
      agentrouter: {
        password: () => next.login.push({ name: form.name, username: form.username, password: form.password }),
      },
      handle: {
        token: () => next.token.push({ name: form.name, access_token: form.accessToken, user_id: form.userId, provider: "anyrouter" }),
        cookie: () => next.cookie.push({ name: form.name, cookies: { session: form.session }, api_user: form.apiUser }),
      },
      site: {
        session: () => (next.site[form.siteId] ??= []).push({
          name: form.name,
          auth: "session",
          upstream_session_token: form.upstreamSession,
          user_id: form.userId,
          ...(form.upstreamRefreshToken.trim() ? { upstream_refresh_token: form.upstreamRefreshToken.trim() } : {}),
          ...(form.upstreamSessionExpiresAt.trim() && Number.isFinite(Number(form.upstreamSessionExpiresAt)) && Number(form.upstreamSessionExpiresAt) > 0 ? { upstream_session_expires_at: Number(form.upstreamSessionExpiresAt) } : {}),
        }),
        password: () => (next.site[form.siteId] ??= []).push({ name: form.name, auth: "password", email: form.username, password: form.password }),
        token: () => (next.site[form.siteId] ??= []).push({ name: form.name, auth: "token", access_token: form.accessToken, user_id: form.userId }),
        cookie: () => (next.site[form.siteId] ??= []).push({ name: form.name, auth: "cookie", cookies: { session: form.session }, api_user: form.apiUser }),
      },
    };
    const create = (make[form.type] as Partial<Record<FormState["auth"], () => void>>)[form.auth];
    if (!create) return;
    create();
    if (editingRef?.type === "site" && form.type === "site") {
      const original = buckets.site[editingRef.siteId]?.[editingRef.index];
      if (!original) { toast.error("账号已变化，请刷新后重试"); return; }
      const replacement = next.site[form.siteId].pop()!;
      const preserved: SiteAccount = { ...original };
      delete preserved.access_token; delete preserved.upstream_session_token; delete preserved.upstream_refresh_token; delete preserved.upstream_session_expires_at; delete preserved.email; delete preserved.password; delete preserved.user_id; delete preserved.api_user;
      if (replacement.auth !== "cookie") delete preserved.cookies;
      else replacement.cookies = { ...original.cookies, ...replacement.cookies };
      next.site[editingRef.siteId][editingRef.index] = { ...preserved, ...replacement };
    }
    const kind: Kind = form.type === "site" ? "site" : form.type === "agentrouter" ? "login" : form.auth as "token" | "cookie";
    void persist(next, [kind]).then(
      () => {
        toast.success(`已${editingRef ? "更新" : "添加"}账号 ${form.name}`);
        setForm(null);
        setEditingRef(null);
      },
      (err) => toast.error(errorMessage(err, "保存失败")),
    );
  }

  function editSiteAccount(row: AccountRow) {
    const ref = parseAccountRef(row.ref);
    if (ref?.type !== "site") return;
    const account = buckets.site[ref.siteId]?.[ref.index];
    if (!account) return;
    setEditingRef(ref);
    setForm({ ...emptyForm, type: "site", siteId: ref.siteId, auth: account.auth ?? "token", name: account.name, accessToken: account.access_token ?? "", userId: account.user_id ?? "", upstreamSession: account.upstream_session_token ?? "", upstreamRefreshToken: account.upstream_refresh_token ?? "", upstreamSessionExpiresAt: account.upstream_session_expires_at ? String(account.upstream_session_expires_at) : "", username: account.email ?? "", password: account.password ?? "", session: account.cookies?.session ?? "", apiUser: account.api_user ?? "" });
  }

  function onDeleteRow(row: AccountRow) {
    if (!window.confirm(`删除账号 ${row.name}？此操作不可撤销。`)) return;
    const next: DedupeBuckets = {
      token: [...buckets.token],
      cookie: [...buckets.cookie],
      login: [...buckets.login],
      site: copySiteBuckets(),
    };
    if (row.providerId === "cookie") next.cookie = next.cookie.filter((a) => a.name !== row.name || a.api_user !== row.identifier);
    else if (row.providerId === "token") next.token = next.token.filter((a) => a.name !== row.name || a.user_id !== row.identifier);
    else if (row.providerId === "agentrouter") next.login = next.login.filter((a) => a.name !== row.name);
    else next.site[row.providerId] = (next.site[row.providerId] ?? []).filter((a) => a.name !== row.name);
    const kind: Kind = row.providerId === "cookie" ? "cookie" : row.providerId === "token" ? "token" : row.providerId === "agentrouter" ? "login" : "site";
    void persist(next, [kind]).then(
      () => toast.success(`已删除 ${row.name}`),
      (err) => toast.error(errorMessage(err, "删除失败")),
    );
  }

  /** 逐账号禁用（仅站点账号）：不参与余额查询、签到、健康检查与总览统计 */
  function onToggleAccountDisabled(row: AccountRow) {
    const accs = buckets.site[row.providerId] ?? [];
    const target = accs.find((a) => a.name === row.name);
    if (!target) return;
    const nextDisabled = !target.disabled;
    const next: DedupeBuckets = {
      ...buckets,
      site: { ...buckets.site, [row.providerId]: accs.map((a) => (a.name === row.name ? { ...a, disabled: nextDisabled } : a)) },
    };
    void persist(next, ["site"]).then(
      () => toast.success(nextDisabled ? `${row.name} 已禁用：不再查询、签到或计入统计` : `${row.name} 已重新启用`),
      (err) => toast.error(errorMessage(err, "保存失败")),
    );
  }

  function renderAccountTable(tableRows: AccountRow[], label: string) {
    return (
      <Table aria-label={label}>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead className="w-10">
              <Checkbox
                checked={tableRows.length > 0 && tableRows.every((r) => selected.has(r.ref)) ? true : tableRows.some((r) => selected.has(r.ref)) ? "indeterminate" : false}
                disabled={tableRows.length === 0}
                onCheckedChange={(checked) => {
                  setSelected((previous) => {
                    const next = new Set(previous);
                    for (const row of tableRows) {
                      if (checked === true) next.add(row.ref);
                      else next.delete(row.ref);
                    }
                    return next;
                  });
                }}
                aria-label={`全选${label}`}
              />
            </TableHead>
            <TableHead>站点</TableHead>
            <TableHead>账号</TableHead>
            <TableHead>类型</TableHead>
            <SortableTableHead field="quota" sortBy={sortBy ?? ""} sortOrder={sortOrder} align="right" onSort={onSort}>余额</SortableTableHead>
            <SortableTableHead field="used" sortBy={sortBy ?? ""} sortOrder={sortOrder} align="right" onSort={onSort}>已用</SortableTableHead>
            <SortableTableHead field="today" sortBy={sortBy ?? ""} sortOrder={sortOrder} align="right" onSort={onSort}>今日</SortableTableHead>
            <TableHead>Cookie 有效期</TableHead>
            <TableHead className="w-20 text-right">操作</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {tableRows.map((row, i) => {
            const balanceKey = `${row.keyPrefix}:${row.name}`;
            const result = balances[balanceKey];
            const today = computeTodayUsed(result?.success ? result : undefined, baselineQ.data?.baseline[balanceKey]);
            // 只有站点账号有逐账号禁用：cookie/token/login 三类没有这个字段
            const isSiteAccount = row.providerId !== "cookie" && row.providerId !== "token" && row.providerId !== "agentrouter";
            return (
              <TableRow
                key={row.ref}
                className={cn("animate-in fade-in slide-in-from-bottom-1 fill-mode-both duration-300", selected.has(row.ref) && "bg-accent/40", row.disabled && "opacity-60")}
                style={{ animationDelay: `${Math.min(i, 12) * 35}ms` }}
              >
                <TableCell className="w-10">
                  <Checkbox
                    checked={selected.has(row.ref)}
                    onCheckedChange={(c) => {
                      const next = new Set(selected);
                      if (c === true) next.add(row.ref);
                      else next.delete(row.ref);
                      setSelected(next);
                    }}
                    aria-label={`选择 ${row.name}`}
                  />
                </TableCell>
                <TableCell>
                  <span className="flex items-center gap-1.5 text-xs">
                    <span className={siteDotClass(row.providerId)} aria-hidden="true" />
                    {row.providerLabel}
                  </span>
                </TableCell>
                <TableCell>
                  {/* 健康点跟账号名放一起，不和「站点」列的身份色点挤在一行——
                      那里已经有站点标识色点，两颗点并排谁也认不出谁 */}
                  <div className="flex items-center gap-1.5 text-xs font-medium">
                    {row.disabled ? (
                      <Badge variant="outline" className="text-[10px] text-muted-foreground">
                        <Ban className="mr-1 size-3" aria-hidden="true" />
                        已禁用
                      </Badge>
                    ) : (
                      <HealthDot
                        health={healthFromResult(result)}
                        subject={`${row.providerLabel} ${row.name}`}
                        detail={result && !result.success ? failureLabel(result) : undefined}
                        syncedAt={healthMeta[balanceKey]?.time}
                        readOnly
                      />
                    )}
                    {row.name}
                  </div>
                  <div className="font-data text-[11px] text-muted-foreground">{row.identifier}</div>
                  {row.tokenMask ? <div className="font-data text-[11px] text-muted-foreground">{row.tokenMask}</div> : null}
                </TableCell>
                <TableCell>
                  <Badge variant="secondary" className="text-[11px]">
                    {row.typeLabel}
                  </Badge>
                  <span className="ml-1.5 text-[11px] text-muted-foreground">{row.authLabel}</span>
                </TableCell>
                <TableCell className={cn("text-right font-data text-xs", result?.success === false && "text-checkin-failed")}>
                  {result ? (result.success ? formatMoney(result.quota) : <span title={result.error}>失败</span>) : "--"}
                </TableCell>
                <TableCell className="text-right font-data text-xs">{result?.success ? formatMoney(result.used) : "--"}</TableCell>
                <TableCell className="text-right font-data text-xs">{today === null ? "--" : formatMoney(today)}</TableCell>
                <TableCell className="text-xs">
                  {row.cookieExpiry ? <span className={expiryTextClass[row.cookieExpiry.level]}>{row.cookieExpiry.label}</span> : "--"}
                </TableCell>
                <TableCell className="text-right">
                  {isSiteAccount ? <Button variant="ghost" size="icon" className="size-7" onClick={() => editSiteAccount(row)} aria-label={`编辑 ${row.name}`}><Pencil className="size-3.5" aria-hidden="true" /></Button> : null}
                  {isSiteAccount && row.siteDisabled ? (
                    <Button asChild variant="ghost" size="sm" className="h-7 px-2 text-xs"><Link to="/sites">管理站点</Link></Button>
                  ) : isSiteAccount ? (
                    <Button
                      variant="ghost"
                      size="icon"
                      className="size-7"
                      onClick={() => onToggleAccountDisabled(row)}
                      aria-label={`${row.disabled ? "启用" : "禁用"} ${row.name}`}
                      title={row.disabled ? "重新启用（参与查询与签到）" : "禁用：不查询、不签到、不计入统计"}
                    >
                      <Ban className={cn("size-3.5", row.disabled && "text-checkin-failed")} aria-hidden="true" />
                    </Button>
                  ) : null}
                  <Button variant="ghost" size="icon" className="size-7" onClick={() => onDeleteRow(row)} aria-label={`删除 ${row.name}`}>
                    <Trash2 className="size-3.5" aria-hidden="true" />
                  </Button>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    );
  }

  if (sitesQ.isError) return <ErrorState message={errorMessage(sitesQ.error, "站点列表加载失败")} onRetry={() => void sitesQ.refetch()} />;
  const failedAccounts = [cookieQ, tokenQ, loginQ, siteAccountsQ].find((query) => query.isError);
  if (failedAccounts) return <ErrorState message={errorMessage(failedAccounts.error, "账号配置读取失败，请重试")} onRetry={() => { void cookieQ.refetch(); void tokenQ.refetch(); void loginQ.refetch(); void siteAccountsQ.refetch(); }} />;

  // 禁用的账号/站点一律不计入总额与今日用量（后端快照已排除，前端聚合也要排除）
  const activeRows = rows.filter((r) => !r.disabled);
  const queried = activeRows.map((row) => balances[`${row.keyPrefix}:${row.name}`]).filter(Boolean);
  const successfulQueries = queried.filter((r) => r.success);
  const totalBalance = successfulQueries
    .map((r) => (r.success ? r.quota : 0))
    .reduce((a, b) => a + b, 0);
  const todayValues = activeRows
    .map((row) => computeTodayUsed(balances[`${row.keyPrefix}:${row.name}`]?.success ? balances[`${row.keyPrefix}:${row.name}`] : undefined, baselineQ.data?.baseline[`${row.keyPrefix}:${row.name}`]))
    .filter((value) => value !== null);
  const totalToday = todayValues.reduce<number>((sum, value) => sum + value, 0);

  return (
    <div className="space-y-5">
      <PageHeader
        title="账号管理"
        description="全部站点账号的聚合视图"
        actions={
          <>
            <Button onClick={() => void onQueryBalances()} disabled={querying}>
              {querying ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
              {querying ? "查询中…" : "查询余额"}
            </Button>
            <Button variant="secondary" onClick={() => setAuthManagerOpen(true)}>
              <ShieldCheck className="size-4" aria-hidden="true" />
              认证管理
            </Button>
            <Button variant="secondary" onClick={() => setAllAPIHubImportOpen(true)}>
              <FileUp className="size-4" aria-hidden="true" />
              导入 All API Hub
            </Button>
            <Button variant="secondary" onClick={onOpenDedupe}>
              ID 去重
            </Button>
            <Button
              variant="secondary"
              onClick={() => {
                setForm(newAccountForm());
                setEditingRef(null);
              }}
            >
              <Plus className="size-4" aria-hidden="true" />
              添加账号
            </Button>
          </>
        }
      />

      <section className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="总余额" value={successfulQueries.length ? formatMoney(totalBalance) : "未获取"} sub={`已获取 ${successfulQueries.length} / ${activeRows.length} 个启用账号${successfulQueries.length < activeRows.length ? " · 合计不完整" : ""}`} icon={Coins} iconClass="text-site-0" delay={0} />
        <KpiCard label="今日用量" value={todayValues.length ? formatMoney(totalToday) : "未获取"} sub={`可计算 ${todayValues.length} / ${activeRows.length} 个账号 · 相对当日首次快照`} icon={Layers} iconClass="text-site-1" delay={60} />
        <KpiCard label="账号总数" value={rows.length} sub={`Token ${buckets.token.length} · Cookie ${buckets.cookie.length} · Login ${buckets.login.length}`} icon={Users} iconClass="text-site-2" delay={120} />
        <KpiCard label="站点数" value={sites.length} sub={sites.length > 0 ? `启用 ${sites.filter((s) => !s.disabled).length} · 已停用 ${sites.filter((s) => s.disabled).length}` : "未接入站点"} icon={Globe2} iconClass="text-site-3" delay={180} />
      </section>

      {selected.size > 0 ? (
        <div className="flex animate-in fade-in slide-in-from-top-1 items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2 duration-200">
          <p className="text-xs text-muted-foreground">
            已选 <span className="font-medium text-foreground">{selected.size}</span> 个账号
          </p>
          <div className="flex items-center gap-1.5">
            <Button variant="secondary" size="sm" disabled={querying} onClick={() => void onQueryBalances(true)}>
              {querying ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
              查询选中余额
            </Button>
            <Button size="sm" className="bg-destructive/10 text-destructive hover:bg-destructive/15 hover:text-destructive" onClick={onBatchDelete}>
              <Trash2 className="size-3.5" aria-hidden="true" />
              批量删除
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setSelected(new Set())}>取消</Button>
          </div>
        </div>
      ) : null}

      <Tabs value={mode} onValueChange={onSwitchMode}>
        <div className="flex flex-wrap items-center gap-2">
          <TabsList>
            <TabsTrigger value="visual">可视化</TabsTrigger>
            <TabsTrigger value="json">JSON</TabsTrigger>
          </TabsList>
          {mode === "visual" ? (
            <>
              <Select value={siteFilter} onValueChange={(value) => { setSiteFilter(value); setSelected(new Set()); }}>
                <SelectTrigger className="w-44">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_SITES}>全部站点（{rows.length}）</SelectItem>
                  {filterOptions.map((o) => (
                    <SelectItem key={o.id} value={o.id}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <Input value={search} onChange={(e) => { setSearch(e.target.value); setSelected(new Set()); }} placeholder="搜索账号名 / ID" className="h-8 w-52 pl-8 text-xs" />
              </div>
              <Popover>
                <PopoverTrigger asChild>
                  <Button variant="secondary" size="sm" className="h-8 gap-1.5 text-xs" aria-label="筛选">
                    <Filter className="size-3.5" aria-hidden="true" />
                    筛选
                    {typeFilter !== "all" ? <span className="rounded-full bg-foreground/15 px-1.5 text-[10px]">{typeFilter}</span> : null}
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="start" className="w-44 p-1.5">
                  <p className="px-2 py-1 text-[11px] font-medium text-muted-foreground">账号类型</p>
                  {[
                    { id: "all", label: "全部" },
                    { id: "AgentRouter", label: "AgentRouter" },
                    { id: "New API 站点", label: "New API 站点" },
                    { id: "Sub2API 站点", label: "Sub2API 站点" },
                    { id: "Handle", label: "Handle 旧账号" },
                  ].map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => { setTypeFilter(t.id); setSelected(new Set()); }}
                      className={cn(
                        "flex w-full items-center justify-between rounded-md px-2 py-1.5 text-xs transition-colors hover:bg-accent",
                        typeFilter === t.id && "bg-accent text-foreground",
                      )}
                    >
                      {t.label}
                      {typeFilter === t.id ? <span className="size-1.5 rounded-full bg-foreground" aria-hidden="true" /> : null}
                    </button>
                  ))}
                </PopoverContent>
              </Popover>
            </>
          ) : null}
        </div>

        <TabsContent value="visual" className="mt-3 space-y-3">
          <div className="overflow-hidden rounded-lg border bg-card">
            {renderAccountTable(enabledAccounts, "启用账号")}
            {tokenQ.isLoading || cookieQ.isLoading || loginQ.isLoading || siteAccountsQ.isLoading ? (
              <LoadingState className="min-h-32" />
            ) : enabledAccounts.length === 0 ? (
              <EmptyState
                message={rows.length === 0 ? "还没有账号" : disabledAccounts.length > 0 ? "当前没有匹配的启用账号，停用项可在下方展开查看" : "没有匹配的账号"}
                action={
                  rows.length === 0 ? (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => {
                        setForm(newAccountForm());
                        setEditingRef(null);
                      }}
                    >
                      <Plus className="size-3.5" aria-hidden="true" />
                      添加账号
                    </Button>
                  ) : undefined
                }
              />
            ) : null}
          </div>
          <p className="text-xs text-muted-foreground">{enabledAccounts.length} 个启用账号{disabledAccounts.length ? ` · ${disabledAccounts.length} 个已停用账号` : ""}</p>
          {disabledAccounts.length > 0 ? (
            <section className="overflow-hidden rounded-lg border bg-card" aria-label="已停用站点及账号">
              <button
                type="button"
                className="flex w-full items-center justify-between gap-3 p-4 text-left"
                aria-expanded={showDisabled}
                aria-controls="disabled-account-list"
                onClick={() => {
                  if (showDisabled) setSelected((previous) => new Set(enabledAccounts.filter((row) => previous.has(row.ref)).map((row) => row.ref)));
                  setShowDisabled((value) => !value);
                }}
              >
                <span className="text-sm font-medium">已停用站点及账号（{disabledAccounts.length}）</span>
                <span className="text-xs text-muted-foreground">{showDisabled ? "收起 ▴" : "展开 ▾"}</span>
              </button>
              {showDisabled ? (
                <div id="disabled-account-list" className="border-t">
                  <p className="px-4 py-3 text-xs text-muted-foreground">这些账号或所属站点已停用，不参与查询、签到和金额统计。整站停用可在站点中心恢复。</p>
                  {renderAccountTable(disabledAccounts, "已停用账号")}
                </div>
              ) : null}
            </section>
          ) : null}
        </TabsContent>

        <TabsContent value="json" className="mt-3 space-y-2">
          <Textarea value={jsonText} onChange={(e) => setJsonText(e.target.value)} rows={16} className="font-data text-xs" spellCheck={false} />
          <div className="flex items-center gap-2">
            <Button onClick={() => void onApplyJson()} disabled={applyingJson}>
              {applyingJson ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <Sparkles className="size-4" aria-hidden="true" />}
              应用 JSON
            </Button>
            <Button variant="secondary" onClick={() => setJsonText(exampleAccountsJson)}>
              加载示例
            </Button>
          </div>
        </TabsContent>
      </Tabs>

      {form ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true" aria-labelledby="account-form-title">
          <form onSubmit={onSubmitForm} className="max-h-[calc(100dvh-2rem)] w-full max-w-md overflow-y-auto animate-in fade-in zoom-in-95 space-y-4 rounded-lg border bg-card p-5">
            <h2 id="account-form-title" className="text-sm font-medium">{editingRef ? "编辑账号" : "添加账号"}</h2>
            <Tabs
              value={form.type}
              onValueChange={(v) => {
                if (!form) return;
                setForm({ ...form, type: v as FormState["type"], auth: v === "agentrouter" ? "password" : v === "site" && formSite?.system === "sub2api" ? "session" : "token", siteId: v === "site" ? (form.siteId || sites[0]?.id || "") : form.siteId });
              }}
            >
              <Label className="mb-1.5">账号类型</Label>
              <TabsList className="grid h-auto w-full grid-cols-3">
                <TabsTrigger value="agentrouter" disabled={Boolean(editingRef)} className="min-w-0 px-1 text-xs">AgentRouter</TabsTrigger>
                <TabsTrigger value="site" className="min-w-0 px-1 text-xs" disabled={sites.length === 0}>站点账号</TabsTrigger>
                <TabsTrigger value="handle" disabled={Boolean(editingRef)} className="min-w-0 px-1 text-xs">Handle 旧账号</TabsTrigger>
              </TabsList>
            </Tabs>

            {form.type === "site" ? (
              <div className="space-y-1.5">
                <Label>站点</Label>
                <Select value={form.siteId} disabled={Boolean(editingRef)} onValueChange={(v) => setForm({ ...form, siteId: v, auth: sites.find((site) => site.id === v)?.system === "sub2api" ? "session" : "token" })}>
                  <SelectTrigger className="w-full"><SelectValue placeholder="选择站点" /></SelectTrigger>
                  <SelectContent>
                    {sites.map((s) => (
                      <SelectItem key={s.id} value={s.id}>{s.label}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : null}

            <Tabs value={form.auth} onValueChange={(v) => setForm({ ...form, auth: v as FormState["auth"] })}>
              <Label className="mb-1.5">认证方式</Label>
              <TabsList className="w-full">
                {form.type === "agentrouter" ? (
                  <TabsTrigger value="password" className="flex-1">账号密码</TabsTrigger>
                ) : subForm ? (
                  <><TabsTrigger value="session" className="flex-1">上游会话</TabsTrigger><TabsTrigger value="password" className="flex-1">邮箱 / 密码</TabsTrigger></>
                ) : (
                  <>
                    <TabsTrigger value="token" className="flex-1">管理 PAT</TabsTrigger>
                    <TabsTrigger value="cookie" className="flex-1">Cookie</TabsTrigger>
                  </>
                )}
              </TabsList>
            </Tabs>

            <div className="space-y-1.5">
              <Label htmlFor="acc-name">账号名称</Label>
              <Input id="acc-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="text-xs" required />
            </div>

            {form.auth === "session" ? <div className="space-y-3">
              <p className="text-xs text-muted-foreground">填入该 Sub2API 账号的面板访问会话。可另存站点签发的刷新会话，管理器按该站协议续期；模型调用密钥不能用于管理账号。</p>
              <div className="space-y-1.5"><Label htmlFor="acc-upstream-session">上游登录会话</Label><Input id="acc-upstream-session" type="password" autoComplete="off" value={form.upstreamSession} onChange={(e) => setForm({ ...form, upstreamSession: e.target.value })} required /></div>
              <div className="space-y-1.5"><Label htmlFor="acc-upstream-refresh">上游刷新会话（可选）</Label><Input id="acc-upstream-refresh" type="password" autoComplete="off" value={form.upstreamRefreshToken} onChange={(e) => setForm({ ...form, upstreamRefreshToken: e.target.value })} /></div>
              <div className="space-y-1.5"><Label htmlFor="acc-session-expiry">会话过期时间（Unix 秒，可选）</Label><Input id="acc-session-expiry" type="number" min="1" step="1" value={form.upstreamSessionExpiresAt} onChange={(e) => setForm({ ...form, upstreamSessionExpiresAt: e.target.value })} placeholder="优先读取 JWT 中的 exp" /></div>
              <div className="space-y-1.5"><Label htmlFor="acc-session-user">上游用户 ID</Label><Input id="acc-session-user" value={form.userId} onChange={(e) => setForm({ ...form, userId: e.target.value })} required /></div>
            </div> : null}
            {form.auth === "token" ? (
              <>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-token">access_token</Label>
                  <Input id="acc-token" type="password" value={form.accessToken} onChange={(e) => setForm({ ...form, accessToken: e.target.value })} className="font-data text-xs" required />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-uid">user_id</Label>
                  <Input id="acc-uid" value={form.userId} onChange={(e) => setForm({ ...form, userId: e.target.value })} className="font-data text-xs" required />
                </div>
              </>
            ) : null}
            {form.auth === "cookie" ? (
              <>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-session">session cookie</Label>
                  <Textarea id="acc-session" value={form.session} onChange={(e) => setForm({ ...form, session: e.target.value })} rows={3} className="font-data text-xs" required />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-apiuser">api_user</Label>
                  <Input id="acc-apiuser" value={form.apiUser} onChange={(e) => setForm({ ...form, apiUser: e.target.value })} className="font-data text-xs" required />
                </div>
              </>
            ) : null}
            {form.auth === "password" ? (
              <>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-username">{subForm ? "登录邮箱" : "用户名"}</Label>
                  <Input id="acc-username" type={subForm ? "email" : "text"} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} className="text-xs" required />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="acc-password">密码</Label>
                  <Input id="acc-password" type="password" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} className="text-xs" required />
                </div>
              </>
            ) : null}

            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="ghost" onClick={() => setForm(null)}>取消</Button>
              <Button type="submit">保存</Button>
            </div>
          </form>
        </div>
      ) : null}
      <AuthManagerDialog
        open={authManagerOpen}
        rows={rows}
        onClose={() => setAuthManagerOpen(false)}
        onSessionChanged={() => { void queryClient.invalidateQueries({ queryKey: ["accounts"] }); }}
      />
      <AllAPIHubImportDialog
        open={allAPIHubImportOpen}
        onClose={() => setAllAPIHubImportOpen(false)}
        onImported={() => {
          void queryClient.invalidateQueries({ queryKey: ["accounts"] });
          void queryClient.invalidateQueries({ queryKey: ["checkin"] });
        }}
      />
    </div>
  );
}
