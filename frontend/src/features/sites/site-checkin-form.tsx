import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { NewapiSite } from "@/types";
import type { SiteProbeResponse } from "@/types";
import { apiPost } from "@/shared/api/client";
import { errorMessage } from "@/features/checkin/checkin-format";
import { checkinProvider, siteSystem } from "@/shared/lib/site-system";

export function SiteCheckinForm({ site, saving, onSave }: { site: NewapiSite; saving: boolean; onSave: (patch: Partial<NewapiSite>) => Promise<void> }) {
  const id = useId();
  const configuredProvider = checkinProvider(site);
  const [provider, setProvider] = useState(configuredProvider === "hubway" ? "migrate" : configuredProvider);
  const [url, setUrl] = useState(site.checkin_url ?? "");
  const [notes, setNotes] = useState(site.checkin_notes ?? "");
  const [scanning, setScanning] = useState(false);
  const [scanMessage, setScanMessage] = useState("");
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
    if (provider === "migrate") return;
    await onSave({ checkin_provider: provider, checkin_url: provider === "manual" ? url.trim() : "", checkin_notes: notes.trim(), ...(["newapi"].includes(provider) ? {} : { auto_checkin: false }) });
  }
  return <details className="mt-3 border-t pt-3">
    <summary className="cursor-pointer text-xs font-medium">本站签到设置</summary>
    <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-3">
      <div className="space-y-2"><Button type="button" size="sm" variant="secondary" disabled={saving || scanning || site.disabled} onClick={() => void scan()}>{scanning ? "扫描中…" : "扫描签到入口"}</Button>{scanMessage ? <p role="status" className="text-xs text-muted-foreground">{scanMessage}</p> : null}</div>
      <div className="space-y-1"><Label htmlFor={`${id}-provider`} className="text-xs">签到方式</Label><Select value={provider} onValueChange={setProvider}><SelectTrigger id={`${id}-provider`} className="w-full"><SelectValue /></SelectTrigger><SelectContent>
        {provider === "migrate" ? <SelectItem value="migrate" disabled>需要选择新方式</SelectItem> : null}
        <SelectItem value="none">未配置签到</SelectItem><SelectItem value="manual">原站手动签到</SelectItem>{siteSystem(site) === "newapi" ? <SelectItem value="newapi">New API 签到接口</SelectItem> : null}
      </SelectContent></Select></div>
      {provider === "migrate" ? <p role="status" className="text-xs text-muted-foreground">该站点使用已移除的签到配置。请选择原站手动签到或关闭签到后保存。</p> : null}
      {provider === "manual" ? <><div className="space-y-1"><Label htmlFor={`${id}-url`} className="text-xs">原站签到页面</Label><Input id={`${id}-url`} type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/custom/checkin" required /></div><p className="text-xs text-muted-foreground">在原站完成后，回到签到中心选择账号确认。打开页面不计为完成。</p></> : null}
      <div className="space-y-1"><Label htmlFor={`${id}-notes`} className="text-xs">操作说明</Label><Textarea id={`${id}-notes`} value={notes} onChange={(event) => setNotes(event.target.value)} maxLength={600} rows={2} placeholder="例如：登录后进入福利页，点击今日签到" /></div>
      <Button type="submit" size="sm" variant="secondary" disabled={saving || provider === "migrate"}>{saving ? "保存中…" : "保存签到设置"}</Button>
    </form>
  </details>;
}
