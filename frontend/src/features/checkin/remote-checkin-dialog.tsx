import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { ExternalLink, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { canSyncCheckin } from "@/shared/lib/site-system";
import type { NewapiSite } from "@/types";
import { checkinKeys, confirmManualSiteCheckin, openSiteCheckinBrowser, syncSiteCheckin, type CheckinTarget } from "./checkin-api";
import { errorMessage, todayStr } from "./checkin-format";
import { mergeCheckinResults } from "./checkin-results";

export function RemoteCheckinDialog({ site, targets, onClose }: {
  site: NewapiSite;
  targets: CheckinTarget[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState(targets[0].ref);
  const [desktopURL, setDesktopURL] = useState("");
  const [busy, setBusy] = useState<"open" | "sync" | "confirm" | null>(null);
  const [date] = useState(todayStr);
  const [completed, setCompleted] = useState<string[]>([]);
  const [error, setError] = useState("");
  const target = targets.find((item) => item.ref === selected)!;
  const done = completed.includes(selected);
  const syncSupported = canSyncCheckin(site);

  async function prepareBrowser() {
    setBusy("open");
    setError("");
    try {
      const { desktop_url } = await openSiteCheckinBrowser(site.id, target);
      setDesktopURL(desktop_url);
    } catch (cause) {
      setError(errorMessage(cause, "远程浏览器打开失败，请重试"));
    } finally {
      setBusy(null);
    }
  }

  async function sync() {
    setBusy("sync");
    setError("");
    try {
      const { status, results } = await syncSiteCheckin(site.id);
      queryClient.setQueryData(checkinKeys.siteStatus(site.id), { status });
      const [current] = mergeCheckinResults([{ name: target.account.name, status: "pending", message: "" }], [target.account], results);
      if (current.status === "signed" || current.status === "already") {
        setCompleted((previous) => [...previous, selected]);
      } else {
        setError("状态还没同步，请确认原站已签到后再试");
      }
    } catch {
      setError("同步失败，请稍后重试");
    } finally {
      setBusy(null);
    }
  }

  async function confirm() {
    if (todayStr() !== date) {
      setError("日期已变化，请关闭后重新核对今日签到");
      return;
    }
    setBusy("confirm");
    setError("");
    try {
      const result = await confirmManualSiteCheckin(site.id, [target.account]);
      queryClient.setQueryData(checkinKeys.siteStatus(site.id), { status: result.status });
      if (result.accepted === 1) setCompleted((previous) => [...previous, selected]);
      else setError("账号已变化，请关闭并刷新后重试");
    } catch (cause) {
      setError(errorMessage(cause, "保存失败，请重试"));
    } finally {
      setBusy(null);
    }
  }

  return <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
      <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-4 rounded-lg border bg-card p-5 shadow-lg">
        <Dialog.Title className="text-base font-semibold">{site.label} · 远程浏览器签到</Dialog.Title>
        <Dialog.Description className="text-xs text-muted-foreground">
          {syncSupported ? "在远程桌面登录原站并签到，再回来点「同步状态」。" : "登录原站并完成签到后，再回来保存结果。"}
        </Dialog.Description>
        <div className="space-y-2">
          <Label htmlFor="remote-checkin-account">签到账号</Label>
          <select id="remote-checkin-account" className="w-full rounded-md border bg-background p-2 text-sm" value={selected} disabled={Boolean(busy)} onChange={(event) => {
            setSelected(event.target.value);
            setDesktopURL("");
            setError("");
          }}>
            {targets.map(({ account, ref }) => <option key={ref} value={ref}>{account.name}{completed.includes(ref) ? " · 已签" : ""}</option>)}
          </select>
        </div>
        {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
        {done ? <p role="status" className="text-sm text-checkin-done">{syncSupported ? `${target.account.name} 今日已签到` : `已手动标记 ${target.account.name} 为今日已签`}</p> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" disabled={Boolean(busy)} onClick={onClose}>关闭</Button>
          {!done ? <>
            {syncSupported ? <Button variant="secondary" disabled={Boolean(busy)} onClick={() => void sync()}>
              <RefreshCw className="size-3.5" aria-hidden="true" />{busy === "sync" ? "正在同步…" : "同步状态"}
            </Button> : <Button variant="secondary" disabled={Boolean(busy)} onClick={() => void confirm()}>{busy === "confirm" ? "正在保存…" : "已在原站签到，保存结果"}</Button>}
            {desktopURL ? <Button asChild><a href={desktopURL} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="size-3.5" aria-hidden="true" />打开远程桌面
            </a></Button> : <Button disabled={Boolean(busy)} onClick={() => void prepareBrowser()}>{busy === "open" ? "正在启动…" : "启动远程浏览器"}</Button>}
          </> : null}
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
