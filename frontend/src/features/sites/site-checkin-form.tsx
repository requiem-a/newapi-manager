import { useId, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { NewapiSite } from "@/types";
import type { SiteProbeResponse } from "@/types";
import { apiPost } from "@/shared/api/client";
import { checkinKeys, getCheckinProviders } from "@/features/checkin/checkin-api";
import { errorMessage } from "@/features/checkin/checkin-format";
import { checkinProvider, siteSystem } from "@/shared/lib/site-system";

const providerLabels: Record<string, string> = {
  none: "未配置签到",
  manual: "原站手动签到",
  newapi: "New API 签到接口",
  browser_click: "网页按钮签到（Cookie 账号）",
  agentrouter: "AgentRouter 登录签到",
};

export function SiteCheckinForm({ site, saving, onSave }: { site: NewapiSite; saving: boolean; onSave: (patch: Partial<NewapiSite>) => Promise<void> }) {
  const id = useId();
  const configuredProvider = checkinProvider(site);
  const [provider, setProvider] = useState(configuredProvider);
  const [url, setUrl] = useState(site.checkin_url ?? "");
  const [selector, setSelector] = useState(site.checkin_selector ?? "");
  const [notes, setNotes] = useState(site.checkin_notes ?? "");
  const [scanning, setScanning] = useState(false);
  const [scanMessage, setScanMessage] = useState("");
  const providers = useQuery({ queryKey: checkinKeys.providers, queryFn: getCheckinProviders });
  const available = ["none", ...(providers.data?.providers ?? []).filter((name) =>
    siteSystem(site) === "newapi" || !["newapi", "agentrouter", "browser_click"].includes(name))];
  const unsupported = !available.includes(provider);
  const browserClick = provider === "browser_click";
  const hasPage = provider === "manual" || browserClick;

  async function scan() {
    if (scanning) return;
    setScanning(true);
    try {
      const result = await apiPost<SiteProbeResponse>("/sites/probe", { domain: site.domain, system: siteSystem(site), use_proxy: site.use_proxy });
      const discovery = result.info.checkin_discovery;
      setScanMessage(discovery?.message ?? "未发现签到入口，可以手动填写。");
      if (discovery?.state === "found") { setProvider(discovery.provider); setUrl(discovery.url ?? ""); }
    } catch (err) { setScanMessage(errorMessage(err, "扫描失败，可以手动填写签到页面。")); }
    finally { setScanning(false); }
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (unsupported || (browserClick && !selector.trim())) return;
    await onSave({
      checkin_provider: provider,
      checkin_url: hasPage ? url.trim() : "",
      checkin_selector: browserClick ? selector.trim() : "",
      checkin_notes: notes.trim(),
      ...(["none", "manual"].includes(provider) ? { auto_checkin: false } : {}),
    });
  }
  return <details className="mt-3 border-t pt-3">
    <summary className="cursor-pointer text-xs font-medium">本站签到设置</summary>
    <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-3">
      <div className="space-y-2"><Button type="button" size="sm" variant="secondary" disabled={saving || scanning || site.disabled} onClick={() => void scan()}>{scanning ? "扫描中…" : "扫描签到入口"}</Button>{scanMessage ? <p role="status" className="text-xs text-muted-foreground">{scanMessage}</p> : null}</div>
      <div className="space-y-1">
        <Label htmlFor={`${id}-provider`} className="text-xs">签到方式</Label>
        <Select value={provider} onValueChange={setProvider} disabled={saving || providers.isPending}>
          <SelectTrigger id={`${id}-provider`} className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>
            {unsupported ? <SelectItem value={provider} disabled>{providerLabels[provider] ?? provider}</SelectItem> : null}
            {available.map((name) => <SelectItem key={name} value={name}>{providerLabels[name] ?? name}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      {providers.isError ? <div className="flex items-center gap-2 text-xs text-destructive" role="alert">签到方式读取失败，请重试。<Button type="button" size="sm" variant="ghost" onClick={() => void providers.refetch()}>重试</Button></div> : null}
      {unsupported && providers.data ? <p role="status" className="text-xs text-muted-foreground">当前签到方式不可用，请重新选择。</p> : null}
      {hasPage ? <div className="space-y-1"><Label htmlFor={`${id}-url`} className="text-xs">原站签到页面</Label><Input id={`${id}-url`} type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/checkin" required /></div> : null}
      {browserClick ? <div className="space-y-1">
        <Label htmlFor={`${id}-selector`} className="text-xs">签到按钮</Label>
        <Input id={`${id}-selector`} value={selector} onChange={(event) => setSelector(event.target.value)} placeholder="签到 或 css:#checkin" aria-describedby={`${id}-selector-help`} required />
        <p id={`${id}-selector-help`} className="text-xs text-muted-foreground">填写按钮上的文字，或用 css: 开头填写选择器。</p>
      </div> : null}
      {provider === "manual" ? <p className="text-xs text-muted-foreground">在原站完成后，回到签到中心选择账号确认。</p> : null}
      <div className="space-y-1"><Label htmlFor={`${id}-notes`} className="text-xs">操作说明</Label><Textarea id={`${id}-notes`} value={notes} onChange={(event) => setNotes(event.target.value)} maxLength={600} rows={2} placeholder="例如：登录后进入福利页，点击今日签到" /></div>
      <Button type="submit" size="sm" variant="secondary" disabled={saving || unsupported}>{saving ? "保存中…" : "保存签到设置"}</Button>
    </form>
  </details>;
}
