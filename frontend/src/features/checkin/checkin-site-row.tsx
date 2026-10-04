import { useId, useState, type ReactNode } from "react";
import { ChevronDown, CircleCheck, Loader2, Settings2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/shared/lib/cn";
import { siteDotClass } from "@/shared/lib/site-color";
import type { CheckinState } from "@/types";
import { countAccounts, phaseLabels, phaseTones, type AccountView } from "./checkin-center";
import { runningSummary, triggerLabel } from "./checkin-format";

export function CheckinSiteRow({
  id, label, description, accounts, state, today, loading, disabled, error, notice, autoLabel,
  actions, settings, extraActions, onRetry, onExpandedChange,
}: {
  id: string; label: string; description: string; accounts: AccountView[]; state?: CheckinState; today: string;
  loading?: boolean; disabled?: boolean; error?: string; notice?: string; autoLabel: string;
  actions?: ReactNode; settings?: ReactNode; extraActions?: ReactNode; onRetry: () => void; onExpandedChange: (expanded: boolean) => void;
}) {
  const panelId = useId();
  const headingId = useId();
  const [panel, setPanel] = useState<"accounts" | "logs" | "settings" | null>(null);
  function selectPanel(next: typeof panel) {
    setPanel(next);
    onExpandedChange(next !== null);
  }
  const counts = countAccounts(accounts);
  const running = state?.running && state.date === today;
  const completed = counts.total > 0 && counts.completed === counts.total;
  const lastTime = [state?.finished_at, ...accounts.map((account) => account.time)].filter((time): time is string => Boolean(time)).sort().at(-1);

  return (
    <section aria-labelledby={headingId} data-site-id={id} className={cn("min-w-0 border-b last:border-b-0", disabled && "text-muted-foreground")}>
      <div className="grid min-w-0 gap-3 px-4 py-4 sm:px-5 xl:grid-cols-[minmax(160px,1.3fr)_minmax(180px,1fr)_auto] xl:items-center">
        <div className="flex min-w-0 items-start gap-3">
          <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", siteDotClass(id))} aria-hidden="true" />
          <div className="min-w-0">
            <h2 id={headingId} className="break-words text-sm font-semibold">{label}</h2>
            <p className="mt-1 break-words text-xs text-muted-foreground">{description}</p>
          </div>
        </div>
        <div className="min-w-0 pl-5 xl:pl-0">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            {disabled ? <span>已停用 · 不计入今日概览</span> : loading ? <span className="inline-flex items-center gap-1.5"><Loader2 className="size-3 animate-spin" aria-hidden="true" />读取中</span> : (
              <>
                <span className={cn("inline-flex items-center gap-1.5 tabular-nums", completed && "text-checkin-done")}>
                  {completed ? <CircleCheck className="size-3.5" aria-hidden="true" /> : null}
                  <strong className="font-medium">{counts.completed} / {counts.total}</strong> 已完成
                </span>
                {(["manual", "failed", "unknown"] as const).filter((phase) => counts[phase] > 0).map((phase) => (
                  <span key={phase} className={phaseTones[phase]}>{counts[phase]} {phaseLabels[phase]}</span>
                ))}
                {running ? <span className="inline-flex items-center gap-1 text-checkin-pending"><Loader2 className="size-3 animate-spin" aria-hidden="true" />执行中</span> : null}
              </>
            )}
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
            <span>{autoLabel}</span><span aria-hidden="true">·</span>
            <span>{lastTime ? `更新 ${lastTime.startsWith(today) ? lastTime.slice(11) : lastTime}` : "尚无结果"}</span>
          </div>
          {running ? <p className="mt-1 text-xs text-checkin-pending">{runningSummary(state)}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 pl-5 xl:justify-end xl:pl-0">
          {actions}
          {settings ? <Button variant="ghost" size="icon" className="size-8" aria-label={`${label} 签到设置`} aria-expanded={panel === "settings"} aria-controls={panelId} onClick={() => selectPanel(panel === "settings" ? null : "settings")}><Settings2 className="size-3.5" aria-hidden="true" /></Button> : null}
          <Button variant="ghost" size="sm" aria-label={`${label} 详情`} aria-expanded={panel !== null} aria-controls={panelId} onClick={() => selectPanel(panel === null ? "accounts" : null)}>
            详情<ChevronDown className={cn("size-3.5 transition-transform duration-150", panel !== null && "rotate-180")} aria-hidden="true" />
          </Button>
        </div>
      </div>
      {error ? <div className="mx-4 mb-3 flex flex-wrap items-center gap-2 rounded-md bg-destructive/8 px-3 py-2 text-xs text-destructive" role="alert"><span className="min-w-0 flex-1 break-words">{error}</span><Button variant="ghost" size="sm" onClick={onRetry}>重试读取</Button></div> : null}
      {notice ? <p className="mx-4 mb-3 rounded-md bg-checkin-manual/8 px-3 py-2 text-xs text-checkin-manual" role="status">{notice}</p> : null}
      {panel ? (
        <div id={panelId} className="border-t border-dashed bg-muted/20 px-4 pb-4 sm:px-5">
          <div className="flex flex-wrap items-center gap-1 border-b py-2" role="group" aria-label={`${label} 详情内容`}>
            {(["accounts", "logs", ...(settings ? ["settings" as const] : [])] as const).map((tab) => (
              <Button key={tab} size="sm" variant={panel === tab ? "secondary" : "ghost"} aria-pressed={panel === tab} onClick={() => selectPanel(tab)}>{tab === "accounts" ? "账号详情" : tab === "logs" ? "运行日志" : "签到设置"}</Button>
            ))}
          </div>
          {panel === "accounts" ? <>
            {extraActions ? <div className="flex flex-wrap items-center gap-2 pt-3">{extraActions}</div> : null}
            <ul className="divide-y" aria-label={`${label} 账号状态`}>
              {accounts.map((account, index) => <li key={`${account.authLabel}:${account.name}:${index}`} className="grid min-w-0 gap-1.5 py-3 sm:grid-cols-[minmax(100px,1fr)_100px_minmax(160px,2fr)] sm:gap-3">
                <div className="min-w-0"><p className="break-words text-xs font-medium">{account.name}</p><p className="mt-0.5 text-[11px] text-muted-foreground">{account.authLabel}</p></div>
                <span className={cn("text-xs", phaseTones[account.phase])}>{phaseLabels[account.phase]}</span>
                <div className="min-w-0"><p className="break-words text-xs text-muted-foreground">{account.message}</p>{account.time ? <p className="mt-1 font-data text-[11px] text-muted-foreground">{account.time}</p> : null}</div>
              </li>)}
            </ul>
            {!accounts.length ? <p className="py-4 text-xs text-muted-foreground">{disabled ? "此站点已停用，可在站点管理中恢复。" : loading ? "正在读取账号…" : "暂无可展示的账号结果"}</p> : null}
          </> : panel === "logs" ? <div className="pt-3">
            <p className="mb-3 text-[11px] text-muted-foreground">{state?.date ? `记录日期 ${state.date} · ${triggerLabel(state.trigger)}` : "尚无运行记录"}</p>
            <ol className="max-h-64 space-y-2 overflow-y-auto" aria-label={`${label} 运行日志`}>{[...(state?.logs ?? [])].reverse().map((entry, index) => <li key={`${entry.time}:${index}`} className="flex flex-col gap-0.5 text-xs sm:flex-row sm:gap-3"><time className="shrink-0 font-data text-[11px] text-muted-foreground">{entry.time}</time><span className="min-w-0 break-words">{entry.message}</span></li>)}</ol>
            {!state?.logs.length ? <p className="text-xs text-muted-foreground">本轮暂无日志</p> : null}
          </div> : <div className="space-y-3 pt-3">{settings}</div>}
        </div>
      ) : null}
    </section>
  );
}
