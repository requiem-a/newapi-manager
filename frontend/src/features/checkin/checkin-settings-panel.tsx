import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { CheckinSettings } from "@/types";
import { AutoCheckinRow } from "./checkin-card";
import { validateCheckinGap } from "./checkin-center";

export function CheckinSettingsPanel({ settings, settingKey, agentRouter, saving, error, onSave, onRetry }: {
  settings?: CheckinSettings; settingKey: string; agentRouter: boolean; saving: boolean; error?: string;
  onSave: (patch: Partial<CheckinSettings>) => Promise<boolean>; onRetry: () => void;
}) {
  if (!settings) return <div className="flex items-center gap-2 text-xs text-muted-foreground">{error || "正在读取设置…"}{error ? <Button size="sm" variant="secondary" onClick={onRetry}>重试</Button> : null}</div>;
  return <>
    {error ? <p className="text-xs text-destructive" role="alert">{error}</p> : null}
    <AutoCheckinRow checked={Boolean(settings[settingKey])} disabled={saving || Boolean(error)} onCheckedChange={(enabled) => void onSave({ [settingKey]: enabled })} hint={agentRouter ? "每日 0 点缓慢签到，关闭后仍可手动签到。" : "需要浏览器验证时，可在此页继续处理。"} />
    {agentRouter ? <GapForm key={`${settings.agentrouter_gap_min}:${settings.agentrouter_gap_max}`} min={settings.agentrouter_gap_min} max={settings.agentrouter_gap_max} saving={saving || Boolean(error)} onSave={onSave} /> : null}
  </>;
}

function GapForm({ min, max, saving, onSave }: { min: number; max: number; saving: boolean; onSave: (patch: Partial<CheckinSettings>) => Promise<boolean> }) {
  const id = useId();
  const [lower, setLower] = useState(String(min));
  const [upper, setUpper] = useState(String(max));
  const [error, setError] = useState<string | null>(null);
  async function save(event: FormEvent) {
    event.preventDefault();
    const invalid = validateCheckinGap(Number(lower), Number(upper));
    setError(invalid);
    if (!invalid) await onSave({ agentrouter_gap_min: Number(lower), agentrouter_gap_max: Number(upper) });
  }
  return <form onSubmit={(event) => void save(event)} className="space-y-3 rounded-md border p-3">
    <p className="text-xs font-medium">缓慢模式 · 账号间隔</p>
    <div className="flex flex-wrap items-end gap-3">
      <div className="space-y-1"><Label htmlFor={`${id}-min`} className="text-xs">下限（分钟）</Label><Input id={`${id}-min`} type="number" min={1} max={1440} step={1} value={lower} onChange={(event) => setLower(event.target.value)} className="w-28" required /></div>
      <div className="space-y-1"><Label htmlFor={`${id}-max`} className="text-xs">上限（分钟）</Label><Input id={`${id}-max`} type="number" min={1} max={1440} step={1} value={upper} onChange={(event) => setUpper(event.target.value)} className="w-28" required /></div>
      <Button type="submit" variant="secondary" disabled={saving}>{saving ? "保存中…" : "保存间隔"}</Button>
    </div>
    {error ? <p className="text-xs text-destructive" role="alert">{error}</p> : null}
  </form>;
}
