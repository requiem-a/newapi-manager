import { Loader2, RefreshCw, ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export type AuthRow = {
  ref: string;
  name: string;
  providerLabel: string;
  authLabel: string;
  identifier: string;
  disabled?: boolean;
};

export type AuthStatus = {
  type: string;
  status: "valid" | "invalid" | "manual_action_required";
  valid: boolean;
  interactive_login_supported?: boolean;
  identity?: string;
  expires_at?: number;
  refresh_supported: boolean;
  message?: string;
};

export type LoginChallenge = {
  id: string;
  kind: "totp" | "browser";
  desktop_url?: string;
  masked_email?: string;
  expires_at?: number;
};

export type RenewalAccount = {
  ref: string;
  status: string;
  message: string;
  expires_at?: number;
  last_attempt_at?: number;
};

const authTypeLabels: Record<string, string> = {
  management_pat: "New API 管理 PAT",
  newapi_cookie: "New API Cookie 会话",
  agentrouter_password: "AgentRouter 账密会话",
  sub2api_password: "Sub2API 账密登录",
  sub2api_session: "Sub2API JWT 会话",
  sub2api_refresh_session: "Sub2API 可续期 JWT 会话",
};

export function AuthAccountRow({ row, status, renewal, challenge, busy, error, totpCode, onValidate, onRefresh,
  onLogin, onTotpChange, onTwoFactor, onBrowserCheck, onBrowserCancel }: {
  row: AuthRow;
  status?: AuthStatus;
  renewal?: RenewalAccount;
  challenge?: LoginChallenge;
  busy: boolean;
  error?: string;
  totpCode: string;
  onValidate: () => void;
  onRefresh: () => void;
  onLogin: () => void;
  onTotpChange: (value: string) => void;
  onTwoFactor: () => void;
  onBrowserCheck: () => void;
  onBrowserCancel: () => void;
}) {
  return (
    <div className="grid gap-3 border-b p-3 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <p className="truncate text-sm font-medium">{row.name}</p>
          <Badge variant="outline" className="text-[10px]">{row.providerLabel}</Badge>
        </div>
        <p className="mt-1 break-all text-[11px] text-muted-foreground">{row.authLabel}{row.identifier ? ` · ${row.identifier}` : ""}</p>
        {status ? (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
            <Badge variant={status.status === "valid" ? "secondary" : status.status === "manual_action_required" ? "outline" : "destructive"}>
              {status.status === "valid" ? "有效" : status.status === "manual_action_required" ? "需要原站验证" : "待处理"}
            </Badge>
            <span className="text-muted-foreground">{authTypeLabels[status.type] ?? "认证方式"} · {status.message ?? ""}</span>
            {status.expires_at ? <span className="text-muted-foreground">到期 {new Date(status.expires_at * 1000).toLocaleString("zh-CN")}</span> : null}
          </div>
        ) : null}
        {renewal ? (
          <p className="mt-1 text-[11px] text-muted-foreground">
            后台续期 · {renewal.status === "valid" ? "会话有效" : renewal.status === "scheduled" ? "等待到期窗口" : renewal.status === "manual_action_required" ? "需要原站验证" : "续期暂未成功"}
            {renewal.expires_at ? ` · 到期 ${new Date(renewal.expires_at * 1000).toLocaleString("zh-CN")}` : ""}
            {renewal.message ? ` · ${renewal.message}` : ""}
          </p>
        ) : null}
        {status?.type === "sub2api_session" && !status.refresh_supported ? (
          <p className="mt-1 text-[11px] text-muted-foreground">此 Sub2API JWT 没有 refresh token，无法后台自动续期。</p>
        ) : null}
        {challenge ? (
          challenge.kind === "browser" ? (
            <div className="mt-3 flex flex-wrap items-center gap-2 rounded-md border bg-muted/30 p-3">
              <p className="min-w-48 flex-1 text-[11px] text-muted-foreground">请在浏览器中完成登录和验证，成功后会自动保存会话。</p>
                {challenge.desktop_url ? <Button asChild size="sm"><a href={challenge.desktop_url} target="_blank" rel="noreferrer">打开远程浏览器</a></Button> : null}
              <Button size="sm" variant="secondary" disabled={busy} onClick={onBrowserCheck}>检查登录结果</Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={onBrowserCancel}>取消</Button>
            </div>
          ) : (
            <div className="mt-3 flex flex-wrap items-end gap-2 rounded-md border bg-muted/30 p-3">
              <div className="min-w-36 flex-1 space-y-1">
                <label htmlFor={`totp-${row.ref}`} className="text-[11px] text-muted-foreground">
                  {challenge.masked_email ? `${challenge.masked_email} · ` : ""}输入站点 6 位两步验证码
                </label>
                <input
                  id={`totp-${row.ref}`}
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={6}
                  pattern="[0-9]{6}"
                  value={totpCode}
                  onChange={(event) => onTotpChange(event.target.value.replace(/\D/g, "").slice(0, 6))}
                  className="h-8 w-full rounded-md border bg-background px-3 font-data text-sm"
                  aria-label={`${row.name} 的六位两步验证码`}
                />
              </div>
              <Button size="sm" disabled={busy || (totpCode).length !== 6} onClick={onTwoFactor}>
                完成两步验证
              </Button>
            </div>
          )
        ) : null}
        {error ? <p role="alert" className="mt-2 text-xs text-destructive">{error}</p> : null}
      </div>
      <div className="flex shrink-0 gap-2">
        <Button size="sm" variant="secondary" disabled={busy || Boolean(challenge)} onClick={onValidate}>
          {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <ShieldCheck className="size-3.5" aria-hidden="true" />}
          验证
        </Button>
        {(row.authLabel === "邮箱 / 密码" || status?.interactive_login_supported) ? (
          <Button size="sm" variant="outline" disabled={busy || Boolean(challenge)} onClick={onLogin}>
            {busy && !challenge ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
            登录并启用自动续期
          </Button>
        ) : null}
        {status?.refresh_supported ? (
          <Button size="sm" variant="ghost" disabled={busy || Boolean(challenge)} onClick={onRefresh}>
            {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <RefreshCw className="size-3.5" aria-hidden="true" />}
            续期
          </Button>
        ) : null}
      </div>
    </div>
  );
}
