import { apiGet, apiPost } from "@/shared/api/client";

export interface NotificationSettings {
  email: {
    enabled: boolean;
    smtp_server: string;
    smtp_port: number;
    email_user: string;
    email_to: string;
    has_password: boolean;
  };
  onebot: {
    enabled: boolean;
    onebot_url: string;
    qq_user_id: string;
    qq_group_id: string;
    has_access_token: boolean;
  };
  webhook: {
    enabled: boolean;
    has_url: boolean;
  };
}

export interface NotificationDraft {
  email: Omit<NotificationSettings["email"], "has_password"> & { email_pass: string };
  onebot: Omit<NotificationSettings["onebot"], "has_access_token"> & { access_token: string };
  webhook: { enabled: boolean; url: string };
}

export function notificationDraft(settings: NotificationSettings): NotificationDraft {
  const { has_password: _hasPassword, ...email } = settings.email;
  const { has_access_token: _hasToken, ...onebot } = settings.onebot;
  return {
    email: { ...email, smtp_port: email.smtp_port || 465, email_pass: "" },
    onebot: { ...onebot, access_token: "" },
    webhook: { enabled: settings.webhook.enabled, url: "" },
  };
}

export const notificationSettingsKey = ["notifications", "settings"] as const;

export async function fetchNotificationSettings(signal?: AbortSignal) {
  const { settings } = await apiGet<{ settings: NotificationSettings }>("/notify/settings", { signal });
  return settings;
}

export async function saveNotificationSettings(draft: NotificationDraft) {
  const { settings } = await apiPost<{ settings: NotificationSettings }>("/notify/settings", draft);
  return settings;
}

export function sendNotificationTest() {
  return apiPost<{ message: string }>("/notify/test", {});
}
