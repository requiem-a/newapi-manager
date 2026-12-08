import { siteAccountIdentity } from "@/shared/lib/site-system";
import type { CheckinState, SiteAccount, SiteSyncResult } from "@/types";

/** 展示分类；running/unknown 只用于页面，不写入后端的签到结果枚举。 */
export type CheckinPhase = "completed" | "running" | "pending" | "manual" | "failed" | "unknown";
export type CheckinFilter = "all" | "attention" | "running" | "completed";
export interface CenterAccount {
  name: string;
  authLabel: string;
  disabled?: boolean;
}
export interface AccountView extends CenterAccount {
  phase: CheckinPhase;
  message: string;
  time: string | null;
  previousDate?: string;
}
export type CheckinCounts = Record<CheckinPhase, number> & { total: number };

export const phaseLabels: Record<CheckinPhase, string> = {
  completed: "已完成", running: "执行中", pending: "待签", manual: "需验证", failed: "失败", unknown: "待核对",
};
export const phaseTones: Record<CheckinPhase, string> = {
  completed: "text-checkin-done", running: "text-checkin-pending", pending: "text-muted-foreground",
  manual: "text-checkin-manual", failed: "text-checkin-failed", unknown: "text-checkin-pending",
};

/** 通用站点的状态已由后端按当前身份过滤；这里只与当前配置交集，且严格核对日期。 */
export function accountViews(
  accounts: CenterAccount[], state: CheckinState | undefined, today: string,
  options: { unavailable?: boolean; loading?: boolean; needsVerification?: boolean } = {},
): AccountView[] {
  const current = state?.date === today;
  const records = new Map((state?.accounts ?? []).map((account) => [account.name, account]));
  return accounts.filter((account) => !account.disabled).map((account) => {
    const record = records.get(account.name);
    const view: AccountView = { ...account, phase: "pending", message: "今日尚无签到结果", time: null };
    if (!current) {
      if (record && state?.date) {
        view.previousDate = state.date;
        view.message = `上次记录 ${state.date}，今日尚未核对`;
      }
      if (options.unavailable || options.loading) {
        view.phase = "unknown";
        view.message = options.loading ? "正在读取签到状态" : "状态读取失败，请重试";
      }
      return view;
    }
    view.time = record?.time ?? null;
    view.message = record?.message || "等待签到";
    if (record?.status === "signed" || record?.status === "already") view.phase = "completed";
    else if (record?.status === "manual") view.phase = "manual";
    else if (record?.status === "failed") view.phase = "failed";
    else if (options.unavailable || options.loading || view.message.startsWith("状态核对失败")) {
      view.phase = "unknown";
      if (options.unavailable) view.message = "状态读取失败，请重试核对";
    } else if (state?.running && (state.current === account.name || (!state.current && !state.next_at))) {
      view.phase = "running";
    } else if (options.needsVerification) {
      view.phase = "manual";
      view.message = "需要在浏览器中完成验证";
    }
    return view;
  });
}

export function countAccounts(accounts: AccountView[]): CheckinCounts {
  const counts: CheckinCounts = { total: accounts.length, completed: 0, running: 0, pending: 0, manual: 0, failed: 0, unknown: 0 };
  for (const account of accounts) counts[account.phase]++;
  return counts;
}

export function matchesCheckinFilter(counts: CheckinCounts, filter: CheckinFilter, running = false): boolean {
  if (filter === "attention") return counts.pending + counts.manual + counts.failed + counts.unknown > 0;
  if (filter === "running") return running || counts.running > 0;
  if (filter === "completed") return counts.total > 0 && counts.completed === counts.total;
  return true;
}

/** 只对已核对为未签到的同一身份进行提交；缺失、换身份或核对失败均留待处理。 */
export function planSiteCheckin(accounts: SiteAccount[], results: SiteSyncResult[]) {
  const pending: SiteAccount[] = [];
  const unknown: SiteAccount[] = [];
  for (const account of accounts.filter((item) => !item.disabled)) {
    const auth = account.auth ?? "token";
    const identity = siteAccountIdentity(account);
    const result = results.find((item) => item.name === account.name && (item.auth ?? "token") === auth && item.user_id === identity);
    if (result?.success) continue;
    if (result?.verified === true) pending.push(account);
    else unknown.push(account);
  }
  return { pending, unknown };
}

export function manualVerificationAccounts(accounts: SiteAccount[], state: CheckinState | undefined, today: string): SiteAccount[] {
  if (state?.date !== today) return [];
  const needsVerification = new Map(state.accounts.filter((record) => record.status === "manual").map((record) => [record.name, record]));
  return accounts.filter((account) => {
    const record = needsVerification.get(account.name);
    return !account.disabled && record?.auth === (account.auth ?? "token") && record.user_id === siteAccountIdentity(account);
  });
}

export function validateCheckinGap(min: number, max: number): string | null {
  if (![min, max].every((value) => Number.isInteger(value) && value >= 1 && value <= 1440)) return "间隔须为 1–1440 之间的整数分钟";
  if (min > max) return "间隔下限不能大于上限";
  return null;
}
