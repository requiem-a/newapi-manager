import { apiGet, apiPost } from "@/shared/api/client";
import { siteAccountIdentity } from "@/shared/lib/site-system";
import type {
  CheckinResult,
  CheckinSettings,
  CheckinSettingsResponse,
  CheckinStartResponse,
  CheckinStatusResponse,
  SiteAccount,
  SiteSyncResponse,
  SiteTurnstileResponse,
} from "@/types";

export const checkinKeys = {
  providers: ["checkin", "providers"] as const,
  settings: ["checkin", "settings"] as const,
  siteStatus: (id: string) => ["checkin", "site-status", id] as const,
};

export interface CheckinTarget {
  account: SiteAccount;
  ref: string;
}

export interface SiteCheckinConfirmation {
  name: string;
  auth: NonNullable<SiteAccount["auth"]>;
  user_id: string;
  status: "signed" | "already";
  checked_at: number;
  source?: "user";
}

export function confirmSiteCheckin(siteId: string, confirmed: SiteCheckinConfirmation[]): Promise<CheckinStatusResponse & { accepted?: number }> {
  return apiPost<CheckinStatusResponse & { accepted?: number }>(`/site/${encodeURIComponent(siteId)}/checkin/confirm`, { confirmed });
}

export function confirmManualSiteCheckin(siteId: string, accounts: SiteAccount[]) {
  const checked_at = Math.floor(Date.now() / 1000);
  return confirmSiteCheckin(siteId, accounts.map((account) => ({
    name: account.name, auth: account.auth ?? "token", user_id: siteAccountIdentity(account), status: "signed", checked_at, source: "user",
  })));
}

export function checkinSiteCookie(siteId: string, { account, ref }: CheckinTarget, turnstile: string, signal?: AbortSignal): Promise<{ result: CheckinResult }> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/cookie`, { ref, expected_identity: siteAccountIdentity(account), turnstile }, { signal });
}

export function getCheckinSettings(): Promise<CheckinSettingsResponse> {
  return apiGet<CheckinSettingsResponse>("/checkin/settings");
}

export function getCheckinProviders() {
  return apiGet<{ providers: string[] }>("/checkin/providers");
}

export function updateCheckinSettings(patch: Partial<CheckinSettings>): Promise<CheckinSettingsResponse> {
  return apiPost<CheckinSettingsResponse>("/checkin/settings", patch);
}

export function getSiteTurnstile(siteId: string): Promise<SiteTurnstileResponse> {
  return apiGet<SiteTurnstileResponse>(`/site/${encodeURIComponent(siteId)}/turnstile`);
}

export function getSiteCheckinStatus(siteId: string): Promise<CheckinStatusResponse> {
  return apiGet<CheckinStatusResponse>(`/site/${encodeURIComponent(siteId)}/checkin/status`);
}

export function startSiteCheckin(siteId: string, mode?: "slow"): Promise<CheckinStartResponse> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/start`, mode ? { mode } : undefined);
}

export function stopSiteCheckin(siteId: string): Promise<{ message: string }> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/stop`);
}

export function syncSiteCheckin(siteId: string, confirmed: SiteCheckinConfirmation[] = []): Promise<SiteSyncResponse> {
  return apiPost<SiteSyncResponse>(`/site/${encodeURIComponent(siteId)}/checkin/sync`, { confirmed });
}

export function openSiteCheckinBrowser(siteId: string, { account, ref }: CheckinTarget): Promise<{ desktop_url: string }> {
  return apiPost(`/site/${encodeURIComponent(siteId)}/checkin/browser`, { ref, expected_identity: siteAccountIdentity(account) });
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
