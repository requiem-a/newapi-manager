import { useRef, useState, type FormEvent } from "react";
import { Loader2, Plus, Radar } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/features/checkin/checkin-format";
import { apiPost } from "@/shared/api/client";
import { checkinProvider, siteSystem, systemLabel } from "@/shared/lib/site-system";
import { SITE_TIERS, TIER_SITE_LABEL } from "@/shared/lib/site-tier";
import type { NewapiSite, NewapiSiteInput, SiteProbeInfo, SiteProbeResponse, SiteSystem, SiteTier } from "@/types";
import { sitePresets } from "./site-presets";

const emptyForm = {
  id: "",
  label: "",
  domain: "",
  system: "auto" as SiteSystem | "auto",
  tier: "public" as SiteTier,
  checkinURL: "",
  priceMonitor: false,
};

export function SiteForm({ site, onSave, onExisting, saving }: {
  site?: NewapiSite;
  onSave: (input: NewapiSiteInput) => Promise<void>;
  onExisting?: (domain: string) => boolean;
  saving: boolean;
}) {
  const [form, setForm] = useState(site ? {
    id: site.id,
    label: site.label,
    domain: site.domain,
    system: siteSystem(site),
    tier: site.tier,
    checkinURL: site.checkin_url ?? "",
    priceMonitor: !!site.price_monitor,
  } : emptyForm);
  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [detected, setDetected] = useState<SiteProbeInfo>();
  const generation = useRef(0);
  const busy = saving || submitting;
  const prefix = site ? "edit-site" : "new-site";
  const needsCheckinURL = site && ["manual", "browser_click"].includes(checkinProvider(site));

  function changeProbeInput(patch: Pick<Partial<typeof form>, "domain" | "system">) {
    generation.current++;
    setProbing(false);
    setDetected(undefined);
    setForm((current) => ({
      ...current,
      ...patch,
      ...(!site && current.checkinURL === detected?.checkin_discovery?.url ? { checkinURL: "" } : {}),
    }));
  }

  async function probe(): Promise<SiteProbeInfo | undefined> {
    if (!form.domain.trim()) {
      toast.error("请先填写站点域名");
      return;
    }
    const attempt = ++generation.current;
    setProbing(true);
    try {
      const { info } = await apiPost<SiteProbeResponse>("/sites/probe", {
        domain: form.domain.trim(), system: form.system, use_proxy: site?.use_proxy,
      });
      if (attempt !== generation.current) return;
      setDetected(info);
      setForm((current) => ({
        ...current,
        id: current.id || suggestedId(current.domain),
        label: current.label || info.system_name,
        checkinURL: current.checkinURL || info.checkin_discovery?.url || "",
      }));
      return info;
    } catch (error) {
      if (attempt === generation.current) toast.error(errorMessage(error, "探测失败，请检查域名和站点系统"));
    } finally {
      if (attempt === generation.current) setProbing(false);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const domain = form.domain.trim();
    if (busy || !domain || onExisting?.(domain)) return;
    setSubmitting(true);
    try {
      const info = detected ?? (!site && form.system === "auto" ? await probe() : undefined);
      const system = form.system === "auto" ? info?.system : form.system;
      if (!system) return;
      const id = form.id.trim() || suggestedId(domain);
      if (!/^[a-z0-9][a-z0-9-]*$/i.test(id)) {
        toast.error("站点 ID 只能填字母、数字和连字符");
        return;
      }
      const checkinURL = form.checkinURL.trim() || (!site ? info?.checkin_discovery?.url : "") || "";
      const quota = info?.quota_per_unit;
      const input: NewapiSiteInput = {
        id, label: form.label.trim() || info?.system_name || id, domain, system, tier: form.tier,
        ...(!site && quota && Number.isSafeInteger(quota) && quota > 0 ? { quota_per_unit: quota } : {}),
        ...(!site ? { auto_checkin: false, checkin_provider: checkinURL ? "manual" : info?.checkin_discovery?.provider ?? "none" } : {}),
        checkin_url: checkinURL,
        price_monitor: form.priceMonitor,
      };
      await onSave(input);
      if (!site) {
        setForm(emptyForm);
        setDetected(undefined);
      }
    } catch (error) {
      toast.error(errorMessage(error, "站点保存失败，请检查填写的内容"));
    } finally {
      setSubmitting(false);
    }
  }

  return <>
    <form className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" onSubmit={(event) => void submit(event)}>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-system`}>站点系统</Label>
        {site ? <p className="py-2 text-sm">{systemLabel(site)}</p> : <Select value={form.system} disabled={busy} onValueChange={(value) => changeProbeInput({ system: value as typeof form.system })}>
          <SelectTrigger id={`${prefix}-system`} className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="auto">自动识别</SelectItem>
            <SelectItem value="newapi">New API</SelectItem>
            <SelectItem value="sub2api">Sub2API</SelectItem>
          </SelectContent>
        </Select>}
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-id`}>站点 ID</Label>
        <Input id={`${prefix}-id`} value={form.id} disabled={busy || !!site} onChange={(event) => setForm({ ...form, id: event.target.value })} placeholder="gorouter" />
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-label`}>显示名称</Label>
        <Input id={`${prefix}-label`} value={form.label} disabled={busy} onChange={(event) => setForm({ ...form, label: event.target.value })} placeholder="GoRouter" />
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-domain`}>域名</Label>
        <Input id={`${prefix}-domain`} value={form.domain} required disabled={busy} onChange={(event) => changeProbeInput({ domain: event.target.value })} placeholder="https://api.example.com" />
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-tier`}>分区</Label>
        <Select value={form.tier} disabled={busy} onValueChange={(tier) => setForm({ ...form, tier: tier as SiteTier })}>
          <SelectTrigger id={`${prefix}-tier`} className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>{SITE_TIERS.map((tier) => <SelectItem key={tier} value={tier}>{TIER_SITE_LABEL[tier]}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${prefix}-checkin-url`}>原站签到页面{needsCheckinURL ? "" : "（可选）"}</Label>
        <Input id={`${prefix}-checkin-url`} type="url" value={form.checkinURL} required={needsCheckinURL} disabled={busy} onChange={(event) => setForm({ ...form, checkinURL: event.target.value })} placeholder="https://example.com/custom/checkin" />
      </div>
      <div className="flex items-center gap-2">
        <Switch id={`${prefix}-pricing`} checked={form.priceMonitor} disabled={busy} onCheckedChange={(priceMonitor) => setForm({ ...form, priceMonitor })} />
        <Label htmlFor={`${prefix}-pricing`}>开启价格监控</Label>
      </div>
      <div className="flex items-end gap-2 sm:col-span-2 xl:col-span-3">
        <Button type="button" variant="secondary" onClick={() => void probe()} disabled={busy || probing}>
          {probing ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Radar className="size-3.5" aria-hidden="true" />}
          识别站点与签到
        </Button>
        <Button type="submit" disabled={busy || probing}>
          {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : site ? null : <Plus className="size-3.5" aria-hidden="true" />}
          {site ? "保存站点" : "添加并连接账号"}
        </Button>
      </div>
    </form>
    {!site ? <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <span>填入示例</span>
      {sitePresets.map((preset) => <Button key={preset.id} type="button" variant="ghost" size="sm" disabled={busy} onClick={() => {
        changeProbeInput({ system: "sub2api", domain: preset.domain });
        setForm({ ...emptyForm, system: "sub2api", id: preset.id, label: preset.label, domain: preset.domain, checkinURL: preset.checkin_url });
      }}>{preset.label}</Button>)}
    </div> : null}
    {detected ? <div className="mt-3 space-y-1 rounded-md border p-3 text-xs">
      <p className="font-medium">{detected.system_name}{detected.version ? ` · v${detected.version}` : ""}</p>
      <p className="text-muted-foreground">{detected.system === "sub2api" ? "余额以 USD 计" : `1 美元 = ${detected.quota_per_unit} 配额`}</p>
      <p className="text-muted-foreground">{detected.checkin_discovery?.message ?? "未发现签到入口，可手动填写签到页面。"}</p>
    </div> : null}
  </>;
}

function suggestedId(domain: string): string {
  return domain.replace(/^https?:\/\//i, "").split(".")[0]?.replace(/[^a-z0-9-]/gi, "") || "site";
}
