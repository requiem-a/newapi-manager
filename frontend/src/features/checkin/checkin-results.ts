import { siteAccountIdentity } from "@/shared/lib/site-system";
import type { CheckinAccountRunStatus, SiteAccount, SiteSyncResult } from "@/types";

export type CheckinChip = { name: string; status: CheckinAccountRunStatus; message: string };

export function mergeCheckinResults(chips: CheckinChip[], accounts: SiteAccount[], results: SiteSyncResult[]): CheckinChip[] {
  return chips.map((chip, index) => {
    const account = accounts[index];
    const auth = account.auth ?? "token";
    const identity = siteAccountIdentity(account);
    const result = results.find((r) => r.name === account.name && (r.auth ?? "token") === auth && r.user_id === identity);
    if (!result) return chip;
    if (result.success) {
      return {
        name: chip.name,
        status: chip.status === "signed" || result.status === "signed" ? "signed" : "already",
        message: result.message || "今日已签到",
      };
    }
    // 后续 GET 不降级明确成功，也不抹掉已收到的 HTTP/业务拒绝原因。
    if (chip.status === "signed" || chip.status === "already" || chip.status === "failed") return chip;
    return { ...chip, status: "pending", message: result.message };
  });
}

export function checkinSummary(chips: CheckinChip[]): string {
  const count = (status: CheckinAccountRunStatus) => chips.filter((c) => c.status === status).length;
  const pending = count("pending") + count("manual");
  return `新签 ${count("signed")} · 已签 ${count("already")} · 失败 ${count("failed")}${pending ? ` · 待核对 ${pending}` : ""}`;
}

export function checkinRequestUrl(domain: string, path: string, token: string): string {
  const url = new URL(domain + path);
  url.searchParams.set("turnstile", token);
  return url.href;
}

export async function parseCheckinResponse(response: Response): Promise<{ ok: boolean; already: boolean; message: string }> {
  let data: { success?: boolean; message?: string };
  try {
    data = await response.json();
  } catch {
    if (response.ok) throw new Error("签到响应无法解析，需同步核对结果");
    return { ok: false, already: false, message: `HTTP ${response.status}，响应不是 JSON（可能被 Cloudflare 拦截）` };
  }
  const message = typeof data?.message === "string" ? data.message : "";
  // 非 2xx 是明确的 HTTP 拒绝，不能被正文 success 或「已签」覆盖。
  if (!response.ok) return { ok: false, already: false, message: `HTTP ${response.status}${message ? `：${message}` : ""}` };
  if (data?.success === true) return { ok: true, already: false, message: message || "签到成功" };
  return { ok: false, already: message.includes("已签"), message: message || "签到失败" };
}
