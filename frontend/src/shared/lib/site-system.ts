import type { NewapiSite, SiteAccount, SiteSystem } from "@/types";

export const siteSystem = (site: Pick<NewapiSite, "system">): SiteSystem => site.system ?? "newapi";
export const systemLabel = (site: Pick<NewapiSite, "system">): string => siteSystem(site) === "sub2api" ? "Sub2API" : "New API";
export const checkinProvider = (site: Pick<NewapiSite, "system" | "checkin_provider">): string => site.checkin_provider || (siteSystem(site) === "sub2api" ? "none" : "newapi");
export const hasCheckin = (site: Pick<NewapiSite, "system" | "checkin_provider">): boolean => checkinProvider(site) !== "none";
export const manualCheckin = (site: Pick<NewapiSite, "system" | "checkin_provider">): boolean => checkinProvider(site) === "manual";
export const canSyncCheckin = (site: Pick<NewapiSite, "system" | "checkin_provider">): boolean => checkinProvider(site) === "newapi";
export const siteAccountIdentity = (account: SiteAccount): string => account.auth === "cookie" ? account.api_user ?? "" : account.user_id || account.email?.toLowerCase() || account.username || "";
export const siteAuthLabel = (account: SiteAccount): string => ({ token: "管理 PAT", cookie: "Cookie", session: "上游会话", password: "邮箱 / 密码", login: "用户名 / 密码" })[account.auth ?? "token"];

export function safeCheckinURL(site: Pick<NewapiSite, "checkin_url">): string | null {
  try {
    const url = new URL(site.checkin_url ?? "");
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}
