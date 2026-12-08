import * as Dialog from "@radix-ui/react-dialog";
import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { classifyJsonAccounts, serializeAccountsToJson } from "@/features/accounts/account-json";
import { saveSiteAccounts } from "@/features/accounts/accounts-api";
import { errorMessage } from "@/features/checkin/checkin-format";
import type { NewapiSite, SiteAccount } from "@/types";

export function SiteAccountsJson({ accounts, sites, onClose }: {
  accounts: Record<string, SiteAccount[]>;
  sites: NewapiSite[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [original] = useState(() => serializeAccountsToJson(accounts, sites));
  const [text, setText] = useState(original);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const singleSite = sites.length === 1 ? sites[0] : undefined;

  async function apply(event: FormEvent) {
    event.preventDefault();
    setError("");
    let initial;
    let next;
    try {
      const rows: unknown = JSON.parse(text);
      if (!Array.isArray(rows)) throw new Error("请将账号写成 JSON 数组");
      initial = classifyJsonAccounts(JSON.parse(original), sites);
      next = classifyJsonAccounts(rows, sites, singleSite?.id);
    } catch (cause) {
      setError(errorMessage(cause, "JSON 格式有误，请检查后重试"));
      return;
    }
    const changed = sites.filter((site) => JSON.stringify(initial[site.id]) !== JSON.stringify(next[site.id]));
    if (changed.some((site) => initial[site.id].length > next[site.id].length) &&
      !window.confirm("这次保存会删除部分账号。确定应用当前 JSON 吗？")) return;

    setSaving(true);
    const results = await Promise.allSettled(changed.map((site) => saveSiteAccounts(site.id, next[site.id])));
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["accounts"] }),
      queryClient.invalidateQueries({ queryKey: ["checkin"] }),
      queryClient.invalidateQueries({ queryKey: ["keys"] }),
    ]);
    setSaving(false);
    const failures = results.flatMap((result, i) => result.status === "rejected"
      ? [`${changed[i].label}：${errorMessage(result.reason, "保存失败")}`]
      : []);
    if (failures.length) {
      setError(`${failures.join("。")}。请修正未保存的站点后重试。`);
      return;
    }
    toast.success(changed.length ? `已保存 ${changed.length} 个站点的账号` : "账号没有改动");
    onClose();
  }

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
        <Dialog.Content className="fixed inset-x-3 top-[8vh] z-50 rounded-xl border bg-background p-5 shadow-lg sm:inset-x-auto sm:left-1/2 sm:w-[700px] sm:-translate-x-1/2">
          <Dialog.Title className="pr-8 text-lg font-semibold">批量编辑账号（JSON）{singleSite ? ` · ${singleSite.label}` : ""}</Dialog.Title>
          <Dialog.Description className="my-2 text-xs text-muted-foreground">
            {singleSite ? "可直接粘贴本站的账号数组。" : "每个账号的 provider 填站点 ID。"} 内容含完整凭据，请妥善保管。
          </Dialog.Description>
          <form className="space-y-3" onSubmit={(event) => void apply(event)}>
            <Textarea aria-label="账号 JSON" rows={14} value={text} onChange={(event) => setText(event.target.value)}
              spellCheck={false} autoComplete="off" disabled={saving} className="max-h-[52vh] font-mono text-xs" />
            {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
            <div className="flex gap-2">
              <Button type="submit" disabled={saving}>{saving ? "正在保存…" : "应用 JSON"}</Button>
              <Button type="button" variant="ghost" disabled={saving} onClick={onClose}>取消</Button>
            </div>
          </form>
          <Dialog.Close disabled={saving} className="absolute right-4 top-4 rounded p-1" aria-label="关闭 JSON 编辑"><X className="size-4" /></Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
