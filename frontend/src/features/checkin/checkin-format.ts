import type { CheckinAccountRunStatus, CheckinState, CheckinTrigger } from "@/types";

export function todayStr(): string {
  const now = new Date();
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const dd = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${mm}-${dd}`;
}

/** signed/already 视为"已签到"，pending/failed/manual 视为"未签到"——对应筛选框的两个桶。
 * manual（需浏览器验证）确实还没签上，归未签到没错，只是颜色和文案要和真失败区分开。 */
export function isCheckedStatus(status: CheckinAccountRunStatus): boolean {
  return status === "signed" || status === "already";
}

export function statusToneClass(status: CheckinAccountRunStatus): string {
  if (isCheckedStatus(status)) return "text-checkin-done";
  if (status === "failed") return "text-checkin-failed";
  if (status === "manual") return "text-checkin-manual";
  return "text-checkin-pending";
}

export function statusDotClass(status: CheckinAccountRunStatus): string {
  if (isCheckedStatus(status)) return "bg-checkin-done";
  if (status === "failed") return "bg-checkin-failed";
  if (status === "manual") return "bg-checkin-manual";
  return "bg-checkin-pending";
}

export function statusLabel(status: CheckinAccountRunStatus): string {
  if (status === "signed") return "签到成功";
  if (status === "already") return "今日已签";
  if (status === "failed") return "签到失败";
  if (status === "manual") return "需浏览器验证";
  return "未签到";
}

export function triggerLabel(trigger: CheckinTrigger | undefined): string {
  if (trigger === "auto") return "自动触发";
  if (trigger === "fast") return "一键全签";
  if (trigger === "browser") return "浏览器验证";
  if (trigger === "manual") return "手动触发";
  return "触发";
}

export function runningSummary(state: CheckinState): string {
  if (state.next_at) return `${state.current ? `${state.current} · ` : ""}下次尝试 ${state.next_at}`;
  if (state.current) return `正在签到：${state.current}`;
  return "签到进行中…";
}

export function finishedSummary(state: CheckinState): string {
  if (!state.finished_at) return "尚未运行";
  const manual = state.manual ?? 0;
  const manualPart = manual > 0 ? ` · ${manual} 个需浏览器验证` : "";
  return `完成于 ${state.finished_at}（${triggerLabel(state.trigger)}${manualPart}）`;
}

/** 一个状态机是否"看起来有内容可展示"——没跑过就别渲染空的进度条 */
export function hasRunHistory(state: CheckinState | null | undefined): state is CheckinState {
  return Boolean(state && (state.total > 0 || state.started_at));
}

/** 从任意 catch 到的错误里抠一句人话；ApiError/Error 都直接用 message，其余用兜底文案 */
export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}
