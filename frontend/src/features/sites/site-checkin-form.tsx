import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { NewapiSite } from "@/types";
import { checkinProvider, siteSystem } from "@/shared/lib/site-system";

export function SiteCheckinForm({ site, saving, onSave }: { site: NewapiSite; saving: boolean; onSave: (patch: Partial<NewapiSite>) => Promise<void> }) {
  const id = useId();
  const [provider, setProvider] = useState(checkinProvider(site));
  const [url, setUrl] = useState(site.checkin_url ?? "");
  const [notes, setNotes] = useState(site.checkin_notes ?? "");
  async function submit(event: FormEvent) {
    event.preventDefault();
    await onSave({ checkin_provider: provider, checkin_url: provider === "manual" ? url.trim() : provider === "hubway" ? `${site.domain}/daily-benefits` : "", checkin_notes: notes.trim(), ...(provider === "hubway" ? { checkin_mode: "auto" } : {}), ...(["newapi", "hubway"].includes(provider) ? {} : { auto_checkin: false }) });
  }
  return <details className="mt-3 border-t pt-3">
    <summary className="cursor-pointer text-xs font-medium">本站签到设置</summary>
    <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-3">
      <div className="space-y-1"><Label htmlFor={`${id}-provider`} className="text-xs">签到方式</Label><Select value={provider} onValueChange={setProvider}><SelectTrigger id={`${id}-provider`} className="w-full"><SelectValue /></SelectTrigger><SelectContent>
        <SelectItem value="none">未配置签到</SelectItem><SelectItem value="manual">原站手动签到</SelectItem>{siteSystem(site) === "newapi" ? <SelectItem value="newapi">New API 签到接口</SelectItem> : null}
        {siteSystem(site) === "sub2api" ? <SelectItem value="hubway">Hubway 每日福利接口</SelectItem> : null}
      </SelectContent></Select></div>
      {provider === "manual" ? <><div className="space-y-1"><Label htmlFor={`${id}-url`} className="text-xs">原站签到页面</Label><Input id={`${id}-url`} type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/custom/checkin" required /></div><p className="text-xs text-muted-foreground">在原站完成后，回到签到中心选择账号确认。打开页面不计为完成。</p></> : null}
      {provider === "hubway" ? <p className="text-xs text-muted-foreground">使用本站已有的上游会话，由管理器核对今日记录并领取。仅适用于 Hubway 每日福利协议。</p> : null}
      <div className="space-y-1"><Label htmlFor={`${id}-notes`} className="text-xs">操作说明</Label><Textarea id={`${id}-notes`} value={notes} onChange={(event) => setNotes(event.target.value)} maxLength={600} rows={2} placeholder="例如：登录后进入福利页，点击今日签到" /></div>
      <Button type="submit" size="sm" variant="secondary" disabled={saving}>{saving ? "保存中…" : "保存签到设置"}</Button>
    </form>
  </details>;
}
