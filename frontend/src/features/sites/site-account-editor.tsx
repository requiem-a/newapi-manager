import * as Dialog from "@radix-ui/react-dialog";
import { useState, type FormEvent } from "react";
import { X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { errorMessage } from "@/features/checkin/checkin-format";
import { checkinProvider, siteAuthLabel, siteSystem } from "@/shared/lib/site-system";
import type { NewapiSite, SiteAccount } from "@/types";

type Auth = NonNullable<SiteAccount["auth"]>;

export function SiteAccountEditor({ account, site, onClose, onSave }: {
  account?: SiteAccount;
  site: NewapiSite;
  onClose: () => void;
  onSave: (draft: SiteAccount) => Promise<void>;
}) {
  const options: Auth[] = siteSystem(site) === "sub2api" ? ["session", "password"] :
    site.id === "agentrouter" || checkinProvider(site) === "agentrouter" ? ["login", "token", "cookie"] : ["token", "cookie"];
  const [draft, setDraft] = useState<SiteAccount>(account ?? { name: "", auth: options[0] });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const auth = draft.auth ?? "token";

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setSaving(true);
    try {
      await onSave({ ...draft, name: draft.name.trim() });
      onClose();
    } catch (cause) {
      setError(errorMessage(cause, "账号保存失败，请检查填入的内容"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
        <Dialog.Content className="fixed inset-x-3 top-[8vh] z-50 max-h-[84vh] overflow-y-auto rounded-xl border bg-background p-5 shadow-lg sm:inset-x-auto sm:left-1/2 sm:w-[540px] sm:-translate-x-1/2">
          <Dialog.Title className="pr-8 text-lg font-semibold">{account ? "编辑账号" : "新增账号"} · {site.label}</Dialog.Title>
          <Dialog.Description className="sr-only">填写账号名称和所选认证方式的凭据</Dialog.Description>
          <form className="mt-4 grid gap-3 sm:grid-cols-2" onSubmit={(event) => void submit(event)}>
            <CredentialField id="site-account-name" label="账号名称" value={draft.name} onChange={(name) => setDraft({ ...draft, name })} required disabled={saving} />
            <div className="space-y-1">
              <Label htmlFor="site-account-auth">认证方式</Label>
              <Select value={auth} disabled={saving} onValueChange={(next) => {
                setDraft(next === (account?.auth ?? "token") && account ? { ...account, name: draft.name } : { name: draft.name, auth: next as Auth, disabled: draft.disabled });
              }}>
                <SelectTrigger id="site-account-auth" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>{options.map((option) => <SelectItem value={option} key={option}>{siteAuthLabel({ name: "", auth: option })}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            {auth === "token" || auth === "session" ? (
              <CredentialField id="site-account-user-id" label="上游用户 ID" value={draft.user_id} onChange={(user_id) => setDraft({ ...draft, user_id: user_id.trim() })} required disabled={saving} />
            ) : null}
            {auth === "token" ? (
              <CredentialField id="site-account-pat" label="管理 PAT" value={draft.access_token} onChange={(access_token) => setDraft({ ...draft, access_token: access_token.trim() })} type="password" required disabled={saving} />
            ) : null}
            {auth === "cookie" ? <>
              <CredentialField id="site-account-api-user" label="上游用户 ID" value={draft.api_user ?? ""} onChange={(api_user) => setDraft({ ...draft, api_user: api_user.trim() })} required disabled={saving} />
              <CredentialField id="site-account-cookie" label="Session Cookie" value={draft.cookies?.session} onChange={(session) => setDraft({ ...draft, cookies: { ...draft.cookies, session: session.trim() } })} type="password" required disabled={saving} />
            </> : null}
            {auth === "session" ? <>
              <CredentialField id="site-account-jwt" label="上游访问会话" value={draft.upstream_session_token} onChange={(upstream_session_token) => setDraft({ ...draft, upstream_session_token: upstream_session_token.trim() })} type="password" required disabled={saving} />
              <CredentialField id="site-account-refresh" label="刷新令牌（可选）" value={draft.upstream_refresh_token} onChange={(value) => setDraft({ ...draft, upstream_refresh_token: value.trim() || undefined })} type="password" disabled={saving} />
              <CredentialField id="site-account-expiry" label="会话到期时间（Unix 秒，可选）" value={draft.upstream_session_expires_at?.toString()} onChange={(value) => setDraft({ ...draft, upstream_session_expires_at: value ? Number(value) : undefined })} type="number" disabled={saving} />
            </> : null}
            {auth === "password" ? <CredentialField id="site-account-email" label="登录邮箱" value={draft.email} onChange={(email) => setDraft({ ...draft, email: email.trim() })} type="email" required disabled={saving} /> : null}
            {auth === "login" ? <CredentialField id="site-account-username" label="用户名" value={draft.username} onChange={(username) => setDraft({ ...draft, username: username.trim() })} required disabled={saving} /> : null}
            {auth === "password" || auth === "login" ? <CredentialField id="site-account-password" label="密码" value={draft.password} onChange={(password) => setDraft({ ...draft, password })} type="password" required disabled={saving} /> : null}
            {error ? <p className="text-xs text-destructive sm:col-span-2" role="alert">{error}</p> : null}
            <div className="flex gap-2 sm:col-span-2">
              <Button type="submit" disabled={saving}>{saving ? "正在保存…" : "保存账号"}</Button>
              <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>取消</Button>
            </div>
          </form>
          <Dialog.Close className="absolute right-4 top-4 rounded p-1" disabled={saving} aria-label="关闭账号编辑"><X className="size-4" /></Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function CredentialField({ id, label, value, onChange, type = "text", required = false, disabled }: {
  id: string;
  label: string;
  value?: string;
  onChange: (value: string) => void;
  type?: "text" | "password" | "number" | "email";
  required?: boolean;
  disabled: boolean;
}) {
  return <div className="space-y-1">
    <Label htmlFor={id}>{label}</Label>
    <Input id={id} type={type} required={required} disabled={disabled} value={value ?? ""}
      min={type === "number" ? 1 : undefined} autoComplete={type === "password" ? "new-password" : "off"} onChange={(event) => onChange(event.target.value)} />
  </div>;
}
