/**
 * 签到功能的后端调用：自动签到开关、四套独立签到状态机
 * （AnyRouter cookie / AnyRouter token / AgentRouter / 各 new-api 站点）、Turnstile 探测、
 * Cookie 续期。只做路径 + 类型的薄封装，业务判断（今天是否已运行过、按站点分组、
 * 乐观更新等）留给调用方——具体见 checkin-format.ts 与各 panel 组件。
 *
 * `checkinKeys` 集中管理 react-query 缓存键：键必须完全一致才能共享缓存、
 * 避免同一个接口被重复请求两次。
 */
import { apiGet, apiPost } from "@/shared/api/client";
import type {
  CheckinFastResponse,
  CheckinResponse,
  CheckinResult,
  CheckinSettings,
  CheckinSettingsResponse,
  CheckinStartResponse,
  CheckinStatusResponse,
  RenewResponse,
  SiteAccount,
  SiteSyncResponse,
  SiteTurnstileResponse,
  TokenAccount,
} from "@/types";

export const checkinKeys = {
  settings: ["checkin", "settings"] as const,
  loginStatus: ["checkin", "login-status"] as const,
  cookieStatus: ["checkin", "cookie-status"] as const,
  siteStatus: (id: string) => ["checkin", "site-status", id] as const,
};

export interface SiteCheckinConfirmation {
  name: string;
  auth: NonNullable<SiteAccount["auth"]>;
  user_id: string;
  status: "signed" | "already";
  checked_at: number;
}

export function confirmSiteCheckin(siteId: string, confirmed: SiteCheckinConfirmation[]): Promise<CheckinStatusResponse & { accepted?: number }> {
  return apiPost<CheckinStatusResponse & { accepted?: number }>(`/site/${encodeURIComponent(siteId)}/checkin/confirm`, { confirmed });
}

export function checkinSiteCookie(siteId: string, name: string, turnstile: string, signal?: AbortSignal): Promise<{ result: CheckinResult }> {
  return apiPost<{ result: CheckinResult }>(`/site/${encodeURIComponent(siteId)}/checkin/cookie`, { name, turnstile }, { signal });
}

// ── 自动签到开关：<provider>_auto 布尔键 + AgentRouter 专属分钟间隔 ──────────

export function getCheckinSettings(): Promise<CheckinSettingsResponse> {
  return apiGet<CheckinSettingsResponse>("/checkin/settings");
}

/** 一次只改一部分也可以：布尔开关与分钟间隔可以分开传，未传的键后端保持原值 */
export function updateCheckinSettings(patch: Partial<CheckinSettings>): Promise<CheckinSettingsResponse> {
  return apiPost<CheckinSettingsResponse>("/checkin/settings", patch);
}

// ── AnyRouter · Cookie ────────────────────────────────────────────────────

export function getAnyrouterCheckinStatus(): Promise<CheckinStatusResponse> {
  return apiGet<CheckinStatusResponse>("/anyrouter/checkin/status");
}

/** 并发签到全部 cookie 账号（数秒完成），带进度状态机，与 AnyRouter 自动签到共用同一状态 */
export function startAnyrouterCheckin(): Promise<CheckinStartResponse> {
  return apiPost<CheckinStartResponse>("/anyrouter/checkin/start");
}

export function renewCookieAccounts(names?: string[]): Promise<RenewResponse> {
  return apiPost<RenewResponse>("/anyrouter/renew", names ? { names } : {}, { timeoutMs: 300_000 });
}

// ── AnyRouter · Token（★ 补缺口：旧前端从未给这个端点接过按钮）─────────────

/**
 * 签到 access_token 方式的 AnyRouter 账号。不传 `accounts` 则签到配置文件里的全部账号；
 * 传入一个元素即为单账号签到。这个端点没有进度状态机，也不在每日自动签到范围内
 * （daily_checkin_scheduler 只签 cookie / login 账号与各 new-api 站点），
 * 几秒内同步返回结果——结果只能靠这次调用的响应展示，刷新页面不会保留。
 */
export function checkinTokenAccounts(accounts?: TokenAccount[]): Promise<CheckinResponse> {
  return apiPost<CheckinResponse>("/token/checkin", accounts ? { accounts } : undefined, { timeoutMs: 300_000 });
}

// ── AgentRouter（账号密码）────────────────────────────────────────────────

export function getLoginCheckinStatus(): Promise<CheckinStatusResponse> {
  return apiGet<CheckinStatusResponse>("/login-accounts/checkin/status");
}

/** 一键全签：轮换出口 IP 分批登录，约 1~2 分钟，今日已签到的账号自动跳过 */
export function startLoginCheckinFast(): Promise<CheckinFastResponse> {
  return apiPost<CheckinFastResponse>("/login-accounts/checkin/fast", undefined, { timeoutMs: 300_000 });
}

/** 缓慢签到：随机顺序逐个签到，账号间随机等待（间隔见 CheckinSettings.agentrouter_gap_*） */
export function startLoginCheckinSlow(): Promise<CheckinStartResponse> {
  return apiPost<CheckinStartResponse>("/login-accounts/checkin/start");
}

export function stopLoginCheckin(): Promise<{ message: string }> {
  return apiPost<{ message: string }>("/login-accounts/checkin/stop");
}

// ── 通用 new-api 站点 ─────────────────────────────────────────────────────

export function getSiteTurnstile(siteId: string): Promise<SiteTurnstileResponse> {
  return apiGet<SiteTurnstileResponse>(`/site/${encodeURIComponent(siteId)}/turnstile`);
}

export function getSiteCheckinStatus(siteId: string): Promise<CheckinStatusResponse> {
  return apiGet<CheckinStatusResponse>(`/site/${encodeURIComponent(siteId)}/checkin/status`);
}

/** 服务器端一键签到（仅 Turnstile 关闭时可用），并发数秒完成 */
export function startSiteCheckin(siteId: string): Promise<CheckinStartResponse> {
  return apiPost<CheckinStartResponse>(`/site/${encodeURIComponent(siteId)}/checkin/start`);
}

/** 浏览器脚本跑完后核对真实签到状态（GET，不挂 Turnstile），顺带刷新余额快照 */
export function syncSiteCheckin(siteId: string, confirmed: SiteCheckinConfirmation[] = []): Promise<SiteSyncResponse> {
  return apiPost<SiteSyncResponse>(`/site/${encodeURIComponent(siteId)}/checkin/sync`, { confirmed });
}

/** Fetch a verified backend script with request-local PAT bindings. */
export function getSiteCheckinScript(siteId: string, accounts: Pick<SiteAccount, "name" | "user_id">[], siteKey: string): Promise<{ script: string; pending: number }> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/script`, { accounts, site_key: siteKey });
}

export interface CaptchaOCRResult {
  status: "disabled" | "recognized" | "needs_review" | "unrecognized" | "unavailable";
  text: string;
  confidence: number;
  engine?: string;
}
export interface CheckinCaptchaChallenge {
  ocr?: CaptchaOCRResult;
  challenge_id: string;
  image: string;
  expires_in: number;
}
export function beginSiteCaptcha(siteId: string, name: string, userId: string): Promise<CheckinCaptchaChallenge> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/captcha`, { name, user_id: userId });
}
export function completeSiteCaptcha(siteId: string, name: string, userId: string, challengeId: string, code: string): Promise<CheckinStatusResponse & { result: CheckinResult }> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/captcha`, { name, user_id: userId, challenge_id: challengeId, captcha_code: code });
}
