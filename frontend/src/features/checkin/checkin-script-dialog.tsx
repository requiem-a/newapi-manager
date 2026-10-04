import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { Copy, ExternalLink, RefreshCw, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import type { NewapiSite } from "@/types";

export function CheckinScriptDialog({ site, script, pending, total, onClose, onSync }: {
  site: NewapiSite; script: string; pending: number; total: number; onClose: () => void; onSync: () => Promise<void>;
}) {
  const [syncing, setSyncing] = useState(false);
  async function sync() {
    setSyncing(true);
    try { await onSync(); } finally { setSyncing(false); }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(script); toast.success("脚本已复制"); }
    catch { toast.error("复制失败，请在文本框中全选复制"); }
  }
  return <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}><Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
    <Dialog.Content className="fixed left-1/2 top-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-y-auto rounded-lg border bg-background p-5 shadow-lg">
      <Dialog.Title className="pr-6 text-base font-semibold">{site.label} · 原站签到脚本</Dialog.Title>
      <Dialog.Description className="text-xs text-muted-foreground">当前站点 {total} 个账号，本脚本处理 {pending} 个待签 PAT 账号。</Dialog.Description>
      <ol className="list-decimal space-y-2 pl-5 text-xs text-muted-foreground"><li>打开原站，按页面要求完成登录。</li><li>按 F12 打开 Console，粘贴脚本并运行，完成页面上的验证。</li><li>回到这里同步状态，核对实际签到结果。</li></ol>
      <Button asChild variant="secondary" size="sm"><a href={`${site.domain}/console`} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />打开原站</a></Button>
      <textarea readOnly aria-label="原站签到脚本" value={script} rows={8} className="w-full rounded-md border bg-muted/30 p-3 font-data text-xs" onFocus={(event) => event.currentTarget.select()} />
      <div className="flex flex-wrap justify-end gap-2"><Button variant="secondary" disabled={syncing} onClick={() => void sync()}><RefreshCw className="size-3.5" aria-hidden="true" />{syncing ? "同步中…" : "同步状态"}</Button><Button onClick={() => void copy()}><Copy className="size-3.5" aria-hidden="true" />复制脚本</Button><Dialog.Close asChild><Button variant="ghost">关闭</Button></Dialog.Close></div>
      <Dialog.Close className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭脚本弹窗"><X className="size-4" aria-hidden="true" /></Dialog.Close>
    </Dialog.Content>
  </Dialog.Portal></Dialog.Root>;
}
