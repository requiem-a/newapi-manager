import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { ExternalLink, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { safeCheckinURL, siteAccountIdentity, siteAuthLabel } from "@/shared/lib/site-system";
import type { NewapiSite, SiteAccount } from "@/types";
import { todayStr } from "./checkin-format";

export function ManualCheckinDialog({ site, accounts, onConfirm, onClose }: {
  site: NewapiSite; accounts: SiteAccount[]; onConfirm: (accounts: SiteAccount[]) => Promise<boolean>; onClose: () => void;
}) {
  const [date] = useState(todayStr);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const url = safeCheckinURL(site);
  async function confirm() {
    if (saving || !selected.size) return;
    if (todayStr() !== date) { setError("日期已变化，请关闭后重新核对今日签到。"); return; }
    setSaving(true);
    try {
      if (await onConfirm(accounts.filter((_account, index) => selected.has(index)))) onClose();
      else setError("确认未完成，请核对账号状态后重试。");
    } finally { setSaving(false); }
  }
  return <Dialog.Root open onOpenChange={(open) => { if (!open && !saving) onClose(); }}><Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
    <Dialog.Content className="fixed left-1/2 top-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-y-auto rounded-lg border bg-background p-5 shadow-lg">
      <Dialog.Title className="pr-6 text-base font-semibold">{site.label} · 确认原站签到</Dialog.Title>
      <Dialog.Description className="text-xs text-muted-foreground">{date}：只选择你已在原站完成签到的账号。这里保存的是用户确认，尚未由上游接口核验。</Dialog.Description>
      {site.checkin_notes ? <p className="whitespace-pre-wrap text-sm">{site.checkin_notes}</p> : null}
      {url ? <Button asChild size="sm" variant="secondary"><a href={url} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站签到</a></Button> : null}
      <ul className="divide-y rounded-md border px-3">{accounts.map((account, index) => <li key={`${account.name}:${siteAccountIdentity(account)}`}><label className="flex cursor-pointer items-center gap-3 py-3"><Checkbox checked={selected.has(index)} disabled={saving} onCheckedChange={(checked) => setSelected((current) => { const next = new Set(current); if (checked) next.add(index); else next.delete(index); return next; })} aria-label={`已完成 ${account.name}`} /><span><span className="block text-sm">{account.name}</span><span className="text-xs text-muted-foreground">{siteAuthLabel(account)} · {siteAccountIdentity(account)}</span></span></label></li>)}</ul>
      {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
      <div className="flex justify-end gap-2"><Button variant="ghost" disabled={saving} onClick={onClose}>取消</Button><Button disabled={saving || !selected.size} onClick={() => void confirm()}>{saving ? "正在保存…" : `确认 ${selected.size} 个账号今日完成`}</Button></div>
      <Dialog.Close disabled={saving} className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭原站签到确认"><X className="size-4" aria-hidden="true" /></Dialog.Close>
    </Dialog.Content>
  </Dialog.Portal></Dialog.Root>;
}
