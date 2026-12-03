import * as Dialog from "@radix-ui/react-dialog";
import { useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, X } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { accountQueries } from "@/shared/api/account-queries";
import { apiPost } from "@/shared/api/client";
import { siteAccountIdentity, siteSystem } from "@/shared/lib/site-system";
import { fetchSiteAccounts } from "@/features/accounts/accounts-api";
import { AuthManagerDialog } from "@/features/accounts/auth-manager-dialog";
import { errorMessage } from "@/features/checkin/checkin-format";
import type { NewapiSite, SiteAccount } from "@/types";
import { SitePricingDialog } from "./site-pricing-dialog";
import { formatPrice, type SitePricing } from "./site-pricing";

interface AccountOverview {
  ref: string;
  fetched_at: string;
  balance: { value?: number; used?: number; error?: string };
  groups: { count?: number; items?: { name: string; multiplier?: number | "auto" }[]; error?: string };
  keys: { count?: number; loaded?: number; exact?: boolean; error?: string };
  pricing: SitePricing | { error: string };
  key_capabilities?: KeyCapabilities;
}

interface KeyCapabilities {
  state: "available" | "partial" | "unavailable" | "no_usable_key";
  key_name?: string;
  billing?: {
    effective_rate_multiplier?: number;
    resolved_rate_multiplier?: number;
    group_rate_multiplier?: number;
    peak_rate_enabled?: boolean;
    error?: string;
  };
  models?: { ids?: string[]; error?: string };
  error?: string;
}

export function SiteConnectionDialog({ site, onClose }: { site: NewapiSite; onClose: () => void }) {
  const queryClient = useQueryClient();
  const accounts = useQuery(accountQueries.site(site.id));
  const [selected, setSelected] = useState("");
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [auth, setAuth] = useState<"password" | "token" | "cookie">("password");
  const [identifier, setIdentifier] = useState("");
  const [credential, setCredential] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<{ binding: string; data: AccountOverview } | null>(null);
  const [authOpen, setAuthOpen] = useState(false);
  const [priceRef, setPriceRef] = useState<string | null>(null);
  const inFlight = useRef(false);
  const generation = useRef(0);
  const activeAccounts = (accounts.data ?? []).flatMap((account, index) => account.disabled ? [] : [{ account, index, ref: `site:${site.id}:${index}` }]);
  const selection = activeAccounts.find((item) => item.ref === selected) ?? (!selected ? activeAccounts[0] : undefined);
  const binding = selection ? JSON.stringify([selection.ref, selection.account.name, selection.account.auth, siteAccountIdentity(selection.account)]) : "";
  const shown = overview?.binding === binding ? overview.data : undefined;
  const pricing = shown?.pricing && "groups" in shown.pricing ? shown.pricing : undefined;
  const modelCount = pricing ? new Set(pricing.groups.flatMap((group) => group.models.map((model) => model.name))).size : 0;

  async function inspect(ref: string, account: SiteAccount) {
    const currentGeneration = ++generation.current;
    setError("");
    setOverview(null);
    const result = await apiPost<{ authentication: { valid: boolean; identity?: string; message?: string } }>(account.auth === "password" ? "/auth/sessions/login" : "/auth/sessions/validate", { ref, expected_name: account.name, expected_identity: siteAccountIdentity(account), expected_domain: site.domain, expected_system: siteSystem(site) });
    await queryClient.invalidateQueries({ queryKey: ["accounts"] });
    if (generation.current !== currentGeneration) return;
    if (!result.authentication.valid) {
      setError(result.authentication.message || "登录尚未完成，请在认证管理中继续验证。");
      setAuthOpen(true);
      return;
    }
    const latest = await fetchSiteAccounts(site.id);
    queryClient.setQueryData(accountQueries.site(site.id).queryKey, latest);
    const current = latest[Number(ref.split(":").at(-1))];
    const sameIdentity = current && (account.auth === "password"
      ? current.email?.trim().toLowerCase() === account.email?.trim().toLowerCase() && !!result.authentication.identity && siteAccountIdentity(current) === result.authentication.identity
      : siteAccountIdentity(current) === siteAccountIdentity(account));
    if (!current || current.name !== account.name || !sameIdentity) {
      throw new Error("账号在核验期间发生变化，请重新选择。");
    }
    const data = await apiPost<AccountOverview>(`/site/${encodeURIComponent(site.id)}/account-overview`, { ref, expected_name: current.name, expected_identity: siteAccountIdentity(current), expected_domain: site.domain, expected_system: siteSystem(site) });
    if (generation.current === currentGeneration) {
      setOverview({ binding: JSON.stringify([ref, current.name, current.auth, siteAccountIdentity(current)]), data });
    }
  }

  async function connect() {
    if (!selection || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try { await inspect(selection.ref, selection.account); }
    catch (err) { setError(errorMessage(err, "账号概况读取失败")); }
    finally { inFlight.current = false; setBusy(false); }
  }

  async function addAccount(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current || !name.trim() || !identifier.trim() || !credential) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      if (siteSystem(site) === "newapi" && auth === "password") {
        const connected = await apiPost<{ ref: string; expected_name: string; expected_identity: string }>(`/site/${encodeURIComponent(site.id)}/connect-login`, { username: identifier.trim(), password: credential, name: name.trim(), expected_domain: site.domain });
        setCredential("");
        setAdding(false);
        setSelected(connected.ref);
        await queryClient.invalidateQueries({ queryKey: ["accounts"] });
        const latest = await fetchSiteAccounts(site.id);
        queryClient.setQueryData(accountQueries.site(site.id).queryKey, latest);
        const account = latest[Number(connected.ref.split(":").at(-1))];
        if (!account || account.name !== connected.expected_name || siteAccountIdentity(account) !== connected.expected_identity) throw new Error("登录后的账号配置已变化，请重新选择。");
        await inspect(connected.ref, account);
        return;
      }
      const account: SiteAccount = auth === "password"
        ? { name: name.trim(), auth, email: identifier.trim(), password: credential }
        : auth === "cookie"
          ? { name: name.trim(), auth, api_user: identifier.trim(), cookies: { session: credential } }
          : { name: name.trim(), auth, user_id: identifier.trim(), access_token: credential };
      const saved = await apiPost<{ ref: string; expected_name: string; expected_identity: string }>(`/site/${encodeURIComponent(site.id)}/accounts/add`, { expected_domain: site.domain, expected_system: siteSystem(site), account });
      const latest = await fetchSiteAccounts(site.id);
      queryClient.setQueryData(accountQueries.site(site.id).queryKey, latest);
      const current = latest[Number(saved.ref.split(":").at(-1))];
      if (!current || current.name !== saved.expected_name || siteAccountIdentity(current) !== saved.expected_identity) throw new Error("账号保存后发生变化，请重新选择。");
      setSelected(saved.ref);
      setAdding(false);
      setCredential("");
      await inspect(saved.ref, current);
    } catch (err) { setError(errorMessage(err, "账号保存或登录失败")); }
    finally { inFlight.current = false; setBusy(false); }
  }

  const authRows = selection ? [{ ref: selection.ref, name: selection.account.name, providerLabel: site.label, identifier: siteAccountIdentity(selection.account), authLabel: selection.account.auth === "password" ? "邮箱 / 密码" : "已保存认证" }] : [];
  return <>
    <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) { generation.current++; onClose(); } }}><Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
      <Dialog.Content className="fixed inset-x-3 top-[8vh] z-50 max-h-[84vh] overflow-y-auto rounded-xl border bg-background p-5 shadow-lg sm:inset-x-auto sm:left-1/2 sm:w-[650px] sm:-translate-x-1/2">
        <Dialog.Title className="pr-8 text-lg font-semibold">{site.label} · 连接与账号概况</Dialog.Title>
        <Dialog.Description className="mt-1 text-xs text-muted-foreground">登录后读取所选账号的余额、可绑定分组、密钥数量与模型价格。</Dialog.Description>
        {accounts.isPending ? <p className="mt-5 text-sm">正在读取账号…</p> : accounts.isError ? <p className="mt-5 text-sm text-destructive">{errorMessage(accounts.error, "账号读取失败")}</p> : <>
          {activeAccounts.length ? <div className="mt-5 flex items-end gap-2"><div className="min-w-0 flex-1 space-y-1"><Label htmlFor="connection-account">账号</Label><Select value={selection?.ref ?? ""} disabled={busy} onValueChange={(value) => { generation.current++; setSelected(value); setOverview(null); setError(""); setAdding(false); }}><SelectTrigger id="connection-account"><SelectValue /></SelectTrigger><SelectContent>{activeAccounts.map((item) => <SelectItem key={item.ref} value={item.ref}>{item.account.name}</SelectItem>)}</SelectContent></Select></div><Button disabled={busy || !selection} onClick={() => void connect()}>{busy ? <Loader2 className="size-4 animate-spin" /> : null}连接并读取</Button></div> : null}
          {!adding && activeAccounts.length ? <Button className="mt-2" size="sm" variant="ghost" disabled={busy} onClick={() => setAdding(true)}>添加另一个账号</Button> : null}
          {adding || !activeAccounts.length ? <form className="mt-5 grid gap-3 sm:grid-cols-2" onSubmit={(event) => void addAccount(event)}>
            <div className="space-y-1"><Label htmlFor="connection-name">账号名称</Label><Input id="connection-name" required value={name} onChange={(event) => setName(event.target.value)} disabled={busy} autoComplete="off" /></div>
            {siteSystem(site) === "newapi" ? <div className="space-y-1"><Label htmlFor="connection-auth">认证方式</Label><Select value={auth} disabled={busy} onValueChange={(value) => { setAuth(value as "password" | "token" | "cookie"); setCredential(""); }}><SelectTrigger id="connection-auth"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="password">用户名 / 密码</SelectItem><SelectItem value="token">管理 PAT</SelectItem><SelectItem value="cookie">Cookie 会话</SelectItem></SelectContent></Select></div> : null}
            <div className="space-y-1"><Label htmlFor="connection-identifier">{auth === "password" ? siteSystem(site) === "sub2api" ? "登录邮箱" : "用户名" : "上游用户 ID"}</Label><Input id="connection-identifier" type={auth === "password" && siteSystem(site) === "sub2api" ? "email" : "text"} required value={identifier} onChange={(event) => setIdentifier(event.target.value)} disabled={busy} autoComplete={auth === "password" ? "username" : "off"} /></div>
            <div className="space-y-1"><Label htmlFor="connection-credential">{auth === "password" ? "密码" : auth === "cookie" ? "Session Cookie" : "管理 PAT"}</Label><Input id="connection-credential" type="password" required value={credential} onChange={(event) => setCredential(event.target.value)} disabled={busy} autoComplete={auth === "password" ? "current-password" : "off"} /></div>
            <div className="flex gap-2 sm:col-span-2"><Button type="submit" disabled={busy}>{busy ? "正在连接…" : "保存并连接"}</Button>{activeAccounts.length ? <Button type="button" variant="ghost" disabled={busy} onClick={() => { setAdding(false); setCredential(""); }}>取消添加</Button> : null}</div>
          </form> : null}
        </>}
        {error ? <p role="alert" className="mt-4 text-sm text-destructive">{error}</p> : null}
        {shown ? <div className="mt-5 space-y-4" aria-live="polite">
          <div className="grid gap-3 sm:grid-cols-3"><OverviewMetric label="余额 · USD" value={shown.balance.value === undefined ? undefined : formatPrice(shown.balance.value)} error={shown.balance.error} /><OverviewMetric label="可绑定分组" value={shown.groups.count === undefined ? undefined : `${shown.groups.count} 个`} error={shown.groups.error} /><OverviewMetric label="现有调用密钥" value={shown.keys.count === undefined ? undefined : `${shown.keys.exact === false ? "至少 " : ""}${shown.keys.count} 枚`} error={shown.keys.error} /></div>
          {shown.groups.items?.length ? <div className="flex flex-wrap gap-2 text-xs">{shown.groups.items.map((group, index) => <span key={`${group.name}:${index}`} className="rounded bg-muted px-2 py-1">{group.name}{group.multiplier !== undefined ? ` · 目录倍率 ${group.multiplier === "auto" ? "自动" : `${formatPrice(group.multiplier)}×`}` : ""}</span>)}</div> : null}
          {shown.keys.exact === false ? <p className="text-xs text-muted-foreground">密钥数量按已加载的列表显示，上游未给出完整总数。</p> : null}
          {siteSystem(site) === "sub2api" && shown.key_capabilities ? <KeyCapabilitySummary capabilities={shown.key_capabilities} /> : null}
          <div className="rounded-lg border p-3 text-xs">
            <h3 className="font-medium">模型价格与倍率</h3>
            {pricing ? <>
              <p className="mt-1 text-muted-foreground">{pricing.scope === "account" ? "当前账号报价" : "公开报价"} · {modelCount} 个模型</p>
              {!modelCount ? <p className="mt-2 text-muted-foreground">上游未公布模型单价</p> : null}
              <div className="mt-2 flex flex-wrap gap-2">{pricing.groups.map((group) => <span key={group.id} className="rounded bg-muted px-2 py-1">{group.name} · {formatPrice(group.multiplier)}×</span>)}</div>
              {pricing.warnings.map((warning) => <p key={warning} className="mt-2 text-muted-foreground">{warning}</p>)}
            </> : <p className="mt-2 text-destructive">{"error" in shown.pricing ? shown.pricing.error : "价格读取失败"}</p>}
            <Button className="mt-3" size="sm" variant="secondary" onClick={() => setPriceRef(selection!.ref)}>查看模型明细</Button>
          </div>
        </div> : null}
        <div className="mt-5 flex flex-wrap gap-2 border-t pt-4">{selection ? <Button size="sm" variant="secondary" disabled={busy} onClick={() => setAuthOpen(true)}>认证管理</Button> : null}<Button asChild size="sm" variant="ghost"><Link to={`/accounts?site=${encodeURIComponent(site.id)}`} onClick={onClose}>账号管理</Link></Button><Button asChild size="sm" variant="ghost"><Link to={`/checkin?site=${encodeURIComponent(site.id)}`} onClick={onClose}>签到中心</Link></Button></div>
        <Dialog.Close disabled={busy} className="absolute right-4 top-4 rounded p-1" aria-label="关闭账号概况"><X className="size-4" /></Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal></Dialog.Root>
    {authOpen ? <AuthManagerDialog open rows={authRows} onClose={() => setAuthOpen(false)} onSessionChanged={() => { setOverview(null); void queryClient.invalidateQueries({ queryKey: ["accounts"] }); }} /> : null}
    {priceRef ? <SitePricingDialog key={priceRef} site={site} initialAccountRef={priceRef} onClose={() => setPriceRef(null)} /> : null}
  </>;
}

function OverviewMetric({ label, value, error }: { label: string; value?: string; error?: string }) {
  return <div className="rounded-lg bg-muted/40 p-3"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-2 font-data text-xl">{value ?? "—"}</p>{error ? <p className="mt-1 text-xs text-destructive">{error}</p> : null}</div>;
}

function KeyCapabilitySummary({ capabilities }: { capabilities: KeyCapabilities }) {
  const billing = capabilities.billing;
  const modelIds = capabilities.models?.ids;
  const multipliers = [
    ["当前有效倍率", billing?.effective_rate_multiplier],
    ["高峰调整前倍率", billing?.resolved_rate_multiplier],
    ["分组默认倍率", billing?.group_rate_multiplier],
  ] as const;
  const hasMultiplier = multipliers.some(([, value]) => value !== undefined && Number.isFinite(value));
  return <section className="space-y-3 rounded-lg border p-3 text-xs" aria-label="调用密钥探测结果">
    <div>
      <h3 className="font-medium">调用密钥可用信息</h3>
      {capabilities.key_name ? <p className="mt-1 text-muted-foreground">使用密钥「{capabilities.key_name}」探测</p> : null}
      {capabilities.state === "no_usable_key" ? <p className="mt-2 text-muted-foreground">{capabilities.error ?? "当前没有可用于探测的完整有效调用密钥。"}</p> : capabilities.error ? <p className="mt-2 text-destructive">{capabilities.error}</p> : null}
    </div>
    {capabilities.state !== "no_usable_key" ? <>
      <div>
        <h4 className="font-medium">Token 计费倍率</h4>
        {hasMultiplier ? <dl className="mt-2 grid gap-2 sm:grid-cols-3">{multipliers.map(([label, value]) => value !== undefined && Number.isFinite(value) ? <div key={label}><dt className="text-muted-foreground">{label}</dt><dd className="mt-1 font-data">{formatPrice(value)}×</dd></div> : null)}</dl> : !billing?.error ? <p className="mt-1 text-muted-foreground">上游未提供计费倍率。</p> : null}
        {billing?.peak_rate_enabled !== undefined ? <p className="mt-2 text-muted-foreground">高峰倍率{billing.peak_rate_enabled ? "已启用" : "未启用"}</p> : null}
        {billing?.error ? <p className="mt-2 text-destructive">{billing.error}</p> : null}
      </div>
      <div>
        <h4 className="font-medium">可见模型{modelIds ? `（${modelIds.length} 个）` : ""}</h4>
        {modelIds?.length ? <details className="mt-2"><summary className="cursor-pointer text-muted-foreground">查看模型列表</summary><ul className="mt-2 max-h-44 space-y-1 overflow-y-auto break-all font-data">{modelIds.map((id, index) => <li key={`${id}:${index}`}>{id}</li>)}</ul></details> : modelIds ? <p className="mt-1 text-muted-foreground">该密钥未返回可见模型。</p> : !capabilities.models?.error ? <p className="mt-1 text-muted-foreground">尚未取得模型列表。</p> : null}
        {capabilities.models?.error ? <p className="mt-2 text-destructive">{capabilities.models.error}</p> : null}
        <p className="mt-2 text-muted-foreground">模型可见性来自该密钥的查询结果，单价以模型报价区提供的信息为准。</p>
      </div>
    </> : null}
  </section>;
}
