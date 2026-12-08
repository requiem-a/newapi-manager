import { useState, type ComponentProps, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Send } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/features/checkin/checkin-format";
import { ErrorState, LoadingState } from "@/shared/components/data-state";
import { fetchNotificationSettings, notificationDraft, notificationSettingsKey, saveNotificationSettings, sendNotificationTest, type NotificationDraft, type NotificationSettings } from "./notification-api";

export function NotificationPanel() {
  const client = useQueryClient();
  const notifications = useQuery({
    queryKey: notificationSettingsKey,
    queryFn: ({ signal }) => fetchNotificationSettings(signal),
  });
  return <section className="rounded-lg bg-card p-4 sm:p-5" aria-labelledby="notification-heading">
    <h2 id="notification-heading" className="mb-1 text-sm font-medium">通知渠道</h2>
    <p className="mb-4 text-xs text-muted-foreground">签到失败、价格变动和低余额提醒共用这些渠道。</p>
    {notifications.isPending ? <LoadingState className="min-h-20" /> : notifications.data ? <NotificationForm
      settings={notifications.data} onSaved={(settings) => client.setQueryData(notificationSettingsKey, settings)} /> :
      <ErrorState message="通知设置读取失败，请重试" onRetry={() => void notifications.refetch()} />}
  </section>;
}

function NotificationForm({ settings, onSaved }: { settings: NotificationSettings; onSaved: (settings: NotificationSettings) => void }) {
  const [draft, setDraft] = useState(() => notificationDraft(settings));
  const [dirty, setDirty] = useState(false);
  const [working, setWorking] = useState<"save" | "test">();
  const { email, onebot, webhook } = draft;
  const canTest = settings.email.enabled || settings.onebot.enabled || settings.webhook.enabled;

  function edit<K extends keyof NotificationDraft>(channel: K, patch: Partial<NotificationDraft[K]>) {
    setDraft((previous) => ({ ...previous, [channel]: { ...previous[channel], ...patch } }));
    setDirty(true);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setWorking("save");
    try {
      const saved = await saveNotificationSettings(draft);
      setDraft(notificationDraft(saved));
      setDirty(false);
      onSaved(saved);
      toast.success("通知设置已保存");
    } catch (error) {
      toast.error(errorMessage(error, "通知设置保存失败，请检查填写的内容"));
    } finally {
      setWorking(undefined);
    }
  }

  async function testNotification() {
    setWorking("test");
    try {
      const { message } = await sendNotificationTest();
      toast.success(message || "测试消息已发送");
    } catch (error) {
      toast.error(errorMessage(error, "测试消息发送失败，请检查通知设置"));
    } finally {
      setWorking(undefined);
    }
  }

  return <form onSubmit={(event) => void save(event)}>
    <fieldset disabled={!!working} className="grid min-w-0 gap-3 xl:grid-cols-3">
      <fieldset className="min-w-0 rounded-md border p-3">
        <legend className="px-1 text-sm font-medium">SMTP 邮件</legend>
        <div className="mb-3 flex items-center gap-2">
          <Switch id="notify-email-enabled" checked={email.enabled} onCheckedChange={(enabled) => edit("email", { enabled })} />
          <Label htmlFor="notify-email-enabled" className="text-xs">启用邮件</Label>
        </div>
        <div className="grid grid-cols-[minmax(0,1fr)_5.25rem] gap-3">
          <NotificationField id="notify-smtp-server" label="SMTP 服务器" placeholder="smtp.qq.com" value={email.smtp_server}
            onChange={(event) => edit("email", { smtp_server: event.target.value })} />
          <NotificationField id="notify-smtp-port" label="端口" type="number" min={1} max={65535} value={email.smtp_port || ""}
            onChange={(event) => edit("email", { smtp_port: Number(event.target.value) })} />
        </div>
        <div className="mt-3 space-y-3">
          <NotificationField id="notify-email-user" label="发件邮箱" type="email" value={email.email_user}
            onChange={(event) => edit("email", { email_user: event.target.value })} />
          <NotificationField id="notify-email-password" label="SMTP 密码或授权码" type="password" autoComplete="new-password" value={email.email_pass}
            placeholder={settings.email.has_password ? "已保存，留空沿用" : undefined}
            onChange={(event) => edit("email", { email_pass: event.target.value })} />
          <NotificationField id="notify-email-to" label="收件邮箱" value={email.email_to}
            onChange={(event) => edit("email", { email_to: event.target.value })} />
        </div>
      </fieldset>
      <fieldset className="min-w-0 rounded-md border p-3">
        <legend className="px-1 text-sm font-medium">QQ · OneBot v11</legend>
        <div className="mb-3 flex items-center gap-2">
          <Switch id="notify-onebot-enabled" checked={onebot.enabled} onCheckedChange={(enabled) => edit("onebot", { enabled })} />
          <Label htmlFor="notify-onebot-enabled" className="text-xs">启用 QQ</Label>
        </div>
        <div className="space-y-3">
          <NotificationField id="notify-onebot-url" label="OneBot HTTP 地址" type="url" placeholder="http://127.0.0.1:3000" value={onebot.onebot_url}
            onChange={(event) => edit("onebot", { onebot_url: event.target.value })} />
          <NotificationField id="notify-onebot-token" label="访问令牌（可选）" type="password" autoComplete="new-password" value={onebot.access_token}
            placeholder={settings.onebot.has_access_token ? "已保存，留空沿用" : undefined}
            onChange={(event) => edit("onebot", { access_token: event.target.value })} />
          <div className="grid gap-3 sm:grid-cols-2">
            <NotificationField id="notify-qq-user" label="QQ 私聊号" inputMode="numeric" placeholder="私聊时填写" value={onebot.qq_user_id}
              onChange={(event) => edit("onebot", { qq_user_id: event.target.value, qq_group_id: "" })} />
            <NotificationField id="notify-qq-group" label="QQ群号" inputMode="numeric" placeholder="群聊时填写" value={onebot.qq_group_id}
              onChange={(event) => edit("onebot", { qq_user_id: "", qq_group_id: event.target.value })} />
          </div>
        </div>
      </fieldset>
      <fieldset className="min-w-0 rounded-md border p-3">
        <legend className="px-1 text-sm font-medium">Webhook</legend>
        <div className="mb-3 flex items-center gap-2">
          <Switch id="notify-webhook-enabled" checked={webhook.enabled} onCheckedChange={(enabled) => edit("webhook", { enabled })} />
          <Label htmlFor="notify-webhook-enabled" className="text-xs">启用 Webhook</Label>
        </div>
        <NotificationField id="notify-webhook-url" label="Webhook 地址" type="password" autoComplete="new-password"
          placeholder={settings.webhook.has_url ? "已保存，留空沿用" : "https://…"} value={webhook.url}
          onChange={(event) => edit("webhook", { url: event.target.value })} />
        <p className="mt-2 text-xs text-muted-foreground">支持 Qmsg、企业微信、飞书和普通 Webhook。</p>
      </fieldset>
    </fieldset>
    <div className="mt-4 flex flex-wrap items-center gap-2">
      <Button type="submit" disabled={!!working || !dirty}>{working === "save" ? "正在保存…" : "保存通知设置"}</Button>
      <Button type="button" variant="secondary" disabled={!!working || dirty || !canTest} onClick={() => void testNotification()}>
        {working === "test" ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <Send className="size-3.5" aria-hidden="true" />}
        {working === "test" ? "正在发送…" : "发送测试消息"}
      </Button>
      {dirty ? <span className="text-xs text-muted-foreground">先保存，再发送测试消息。</span> :
        !canTest ? <span className="text-xs text-muted-foreground">启用并保存至少一个渠道后可发送测试。</span> : null}
    </div>
  </form>;
}

function NotificationField({ label, id, ...props }: ComponentProps<typeof Input> & { label: string; id: string }) {
  return <div className="space-y-1">
    <Label htmlFor={id} className="text-xs">{label}</Label>
    <Input id={id} {...props} />
  </div>;
}
