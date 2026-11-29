import * as Dialog from "@radix-ui/react-dialog";
import { Loader2, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError, apiGet, apiPost } from "@/shared/api/client";
import { errorMessage } from "@/features/checkin/checkin-format";
import { createBrowserLoginPoller } from "./browser-login-polling";

type AuthRow = {
  ref: string;
  name: string;
  providerLabel: string;
  authLabel: string;
  identifier: string;
  disabled?: boolean;
};

type AuthStatus = {
  type: string;
  status: "valid" | "invalid" | "manual_action_required";
  valid: boolean;
  interactive_login_supported?: boolean;
  identity?: string;
  expires_at?: number;
  refresh_supported: boolean;
  message?: string;
};

type LoginChallenge = {
  id: string;
  kind: "totp" | "browser";
  masked_email?: string;
  expires_at?: number;
};

type AutomaticRenewalState = {
  enabled: boolean;
  interval_seconds: number;
  last_scan_at?: number;
  accounts: Array<{
    ref: string;
    status: string;
    message: string;
    expires_at?: number;
    last_attempt_at?: number;
  }>;
};

const authTypeLabels: Record<string, string> = {
  management_pat: "New API 管理 PAT",
  newapi_cookie: "New API Cookie 会话",
  agentrouter_password: "AgentRouter 账密会话",
  sub2api_password: "Sub2API 账密登录",
  sub2api_session: "Sub2API JWT 会话",
  sub2api_refresh_session: "Sub2API 可续期 JWT 会话",
};

export function AuthManagerDialog({
  open,
  rows,
  onClose,
  onSessionChanged,
}: {
  open: boolean;
  rows: AuthRow[];
  onClose: () => void;
  onSessionChanged: () => void;
}) {
  const queryClient = useQueryClient();
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const operations = useRef(new Set<string>());
  const dismissedChallenges = useRef(new Set<string>());
  const [pollGeneration, setPollGeneration] = useState(0);
  const notifySessionChanged = useEffectEvent(onSessionChanged);

  function beginOperation(ref: string) {
    if (operations.current.has(ref)) return false;
    operations.current.add(ref);
    setPending((current) => ({ ...current, [ref]: true }));
    return true;
  }
  function endOperation(ref: string) {
    operations.current.delete(ref);
    setPending((current) => ({ ...current, [ref]: false }));
  }
  const [statuses, setStatuses] = useState<Record<string, AuthStatus>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [loginChallenges, setLoginChallenges] = useState<Record<string, LoginChallenge>>({});
  const [totpCodes, setTotpCodes] = useState<Record<string, string>>({});
  const automaticRenewal = useQuery({
    queryKey: ["auth", "automatic-session-renewal"],
    queryFn: () => apiGet<{ automatic: AutomaticRenewalState }>("/auth/sessions/automatic").then((response) => response.automatic),
    enabled: open,
    refetchInterval: open ? 30_000 : false,
  });
  const automaticByRef = new Map((automaticRenewal.data?.accounts ?? []).map((item) => [item.ref, item]));

  async function run(row: AuthRow, action: "validate" | "refresh") {
    if (!beginOperation(row.ref)) return;
    setStatuses((current) => {
      const next = { ...current };
      delete next[row.ref];
      return next;
    });
    setErrors((current) => ({ ...current, [row.ref]: "" }));
    try {
      const endpoint = action === "validate" ? "/auth/sessions/validate" : "/auth/sessions/refresh";
      const response = await apiPost<{ authentication: AuthStatus }>(
        endpoint,
        { ref: row.ref },
      );
      setStatuses((current) => ({ ...current, [row.ref]: response.authentication }));
      if (action === "refresh") {
        await queryClient.invalidateQueries({ queryKey: ["auth", "automatic-session-renewal"] });
        onSessionChanged();
      }
    } catch (error) {
      setErrors((current) => ({ ...current, [row.ref]: errorMessage(error, "认证状态读取失败") }));
    } finally {
      endOperation(row.ref);
    }
  }

  async function loginWithSite(row: AuthRow) {
    if (!beginOperation(row.ref)) return;
    setErrors((current) => ({ ...current, [row.ref]: "" }));
    setLoginChallenges((current) => {
      const next = { ...current };
      delete next[row.ref];
      return next;
    });
    setTotpCodes((current) => ({ ...current, [row.ref]: "" }));
    try {
      const response = await apiPost<{ authentication: AuthStatus; challenge?: LoginChallenge; browser_required?: boolean; challenge_kind?: string }>(
        "/auth/sessions/login",
        { ref: row.ref },
      );
      setStatuses((current) => ({ ...current, [row.ref]: response.authentication }));
      if (response.challenge) {
        setLoginChallenges((current) => ({ ...current, [row.ref]: response.challenge! }));
      } else if (response.authentication.valid) {
        await queryClient.invalidateQueries({ queryKey: ["accounts"] });
        await queryClient.invalidateQueries({ queryKey: ["auth", "automatic-session-renewal"] });
        onSessionChanged();
      } else if (response.browser_required) {
        const challengeLabel = response.challenge_kind === "cloudflare" ? "Cloudflare 浏览器验证" : response.challenge_kind === "turnstile" ? "Turnstile 人机验证" : "站点浏览器验证码";
        setStatuses((current) => ({ ...current, [row.ref]: { ...response.authentication, message: `${challengeLabel}，正在打开隔离的站点登录窗口。`, status: "manual_action_required" } }));
        await startBrowserLogin(row);
      }
    } catch (error) {
      setErrors((current) => ({ ...current, [row.ref]: errorMessage(error, "站点登录未完成") }));
    } finally {
      endOperation(row.ref);
    }
  }

  async function completeTwoFactor(row: AuthRow) {
    const challenge = loginChallenges[row.ref];
    const totpCode = totpCodes[row.ref]?.trim() ?? "";
    if (!challenge || !/^\d{6}$/.test(totpCode) || operations.current.has(row.ref)) return;
    if (!beginOperation(row.ref)) return;
    setErrors((current) => ({ ...current, [row.ref]: "" }));
    try {
      const response = await apiPost<{ authentication: AuthStatus; browser_required?: boolean }>(
        "/auth/sessions/login/2fa",
        { challenge_id: challenge.id, totp_code: totpCode },
      );
      setStatuses((current) => ({ ...current, [row.ref]: response.authentication }));
      setTotpCodes((current) => ({ ...current, [row.ref]: "" }));
      if (response.authentication.valid) {
        setLoginChallenges((current) => {
          const next = { ...current };
          delete next[row.ref];
          return next;
        });
        await queryClient.invalidateQueries({ queryKey: ["accounts"] });
        await queryClient.invalidateQueries({ queryKey: ["auth", "automatic-session-renewal"] });
        onSessionChanged();
      } else if (response.authentication.message?.includes("已过期") || response.authentication.message?.includes("已结束")) {
        setLoginChallenges((current) => {
          const next = { ...current };
          delete next[row.ref];
          return next;
        });
      } else if (response.browser_required) {
        await startBrowserLogin(row);
      }
    } catch (error) {
      setErrors((current) => ({ ...current, [row.ref]: errorMessage(error, "两步验证未完成，请检查验证码后重试") }));
    } finally {
      endOperation(row.ref);
    }
  }

  async function startBrowserLogin(row: AuthRow) {
    const response = await apiPost<{ challenge: LoginChallenge; authentication: AuthStatus }>(
      "/auth/sessions/login/browser",
      { ref: row.ref },
    );
    setLoginChallenges((current) => ({ ...current, [row.ref]: response.challenge }));
    setStatuses((current) => ({ ...current, [row.ref]: response.authentication }));
  }

  async function cancelBrowserLogin(row: AuthRow) {
    const challenge = loginChallenges[row.ref];
    if (!challenge || challenge.kind !== "browser" || operations.current.has(row.ref)) return;
    if (!beginOperation(row.ref)) return;
    dismissedChallenges.current.add(challenge.id);
    setLoginChallenges((current) => {
      const next = { ...current };
      delete next[row.ref];
      return next;
    });
    try {
      await apiPost("/auth/sessions/login/browser/cancel", { challenge_id: challenge.id });
      setStatuses((current) => ({ ...current, [row.ref]: { type: "sub2api_password", status: "invalid", valid: false, refresh_supported: false, message: "已取消浏览器登录" } }));
    } catch (error) {
      setErrors((current) => ({ ...current, [row.ref]: errorMessage(error, "取消浏览器登录失败") }));
      if (!(error instanceof ApiError && (error.status === 404 || error.status === 410))) {
        dismissedChallenges.current.delete(challenge.id);
        setLoginChallenges((current) => ({ ...current, [row.ref]: challenge }));
      }
    } finally {
      endOperation(row.ref);
    }
  }

  useEffect(() => {
    if (!open) return;
    return createBrowserLoginPoller<AuthStatus>({
      challenges: Object.entries(loginChallenges)
        .filter(([, challenge]) => challenge.kind === "browser")
        .map(([ref, challenge]) => ({ ref, ...challenge })),
      read: async (id, signal) => {
        const response = await apiGet<{ authentication: AuthStatus }>(
          `/auth/sessions/login/browser/status?challenge_id=${encodeURIComponent(id)}`,
          { signal, timeoutMs: 10_000 },
        );
        return response.authentication;
      },
      onResult: (challenge, authentication) => {
        if (dismissedChallenges.current.has(challenge.id)) return;
        setStatuses((current) => ({ ...current, [challenge.ref]: authentication }));
        setErrors((current) => ({ ...current, [challenge.ref]: "" }));
        if (authentication.valid || authentication.status === "invalid") {
          setLoginChallenges((current) => {
            if (current[challenge.ref]?.id !== challenge.id) return current;
            const next = { ...current };
            delete next[challenge.ref];
            return next;
          });
        }
        if (authentication.valid) {
          void queryClient.invalidateQueries({ queryKey: ["accounts"] });
          void queryClient.invalidateQueries({ queryKey: ["auth", "automatic-session-renewal"] });
          notifySessionChanged();
        }
      },
      onError: (challenge, error, terminal, paused) => {
        if (dismissedChallenges.current.has(challenge.id)) return;
        const message = errorMessage(error, "浏览器登录状态读取失败");
        setErrors((current) => ({ ...current, [challenge.ref]: `${message}${paused && !terminal ? "。自动检查已暂停，可点击检查登录结果重试。" : ""}` }));
        if (terminal) {
          setLoginChallenges((current) => {
            if (current[challenge.ref]?.id !== challenge.id) return current;
            const next = { ...current };
            delete next[challenge.ref];
            return next;
          });
          setStatuses((current) => ({ ...current, [challenge.ref]: { type: "sub2api_password", status: "invalid", valid: false, refresh_supported: false, message } }));
        }
      },
    });
  }, [open, loginChallenges, pollGeneration, queryClient]);

  return (
    <Dialog.Root open={open} onOpenChange={(nextOpen) => { if (!nextOpen) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
        <Dialog.Content className="fixed inset-3 z-50 flex min-h-0 flex-col gap-4 overflow-hidden rounded-xl border bg-background p-4 shadow-lg sm:inset-y-[8vh] sm:inset-x-[12vw] sm:p-6 lg:inset-x-[20vw]">
          <div className="pr-8">
            <Dialog.Title className="text-lg font-semibold">站点认证管理</Dialog.Title>
            <Dialog.Description className="mt-1 text-xs leading-5 text-muted-foreground">
              New API PAT 与 Cookie 可直接核验。Sub2API 支持账密和两步验证，遇到原站验证时会打开独立浏览器窗口。
            </Dialog.Description>
          </div>

          <div className="flex flex-wrap gap-2 text-[11px] text-muted-foreground">
            <span>认证凭据按站点类型处理</span>
            <span>·</span>
            <span>上游身份会与账号配置核对</span>
            <span>·</span>
            <span>验证结果不显示凭据</span>
          </div>
          {automaticRenewal.isError ? <p role="status" className="text-xs text-muted-foreground">自动续期状态暂不可读取。</p> : (
            <div className="rounded-md bg-muted/50 px-3 py-2 text-xs text-muted-foreground" role="status">
              {automaticRenewal.data?.enabled
                ? `Sub2API refresh JWT 后台续期已运行，每 ${Math.round(automaticRenewal.data.interval_seconds / 60)} 分钟扫描一次。仅配置 refresh token 的账号参与。`
                : "Sub2API refresh JWT 后台续期尚未启动。"}
              {automaticRenewal.data?.last_scan_at ? ` 最近检查 ${new Date(automaticRenewal.data.last_scan_at * 1000).toLocaleTimeString("zh-CN")}` : ""}
            </div>
          )}

          <div className="min-h-0 flex-1 overflow-y-auto rounded-md border">
            {rows.length ? rows.map((row) => {
              const status = statuses[row.ref];
              const renewal = automaticByRef.get(row.ref);
              const challenge = loginChallenges[row.ref];
              const busy = Boolean(pending[row.ref]);
              return (
                <div key={row.ref} className="grid gap-3 border-b p-3 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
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
                          <p className="min-w-48 flex-1 text-[11px] text-muted-foreground">请在对应账号的浏览器窗口完成登录和验证。管理器会核验并保存会话，不需要复制令牌。</p>
                          <Button size="sm" variant="secondary" disabled={busy} onClick={() => setPollGeneration((current) => current + 1)}>检查登录结果</Button>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void cancelBrowserLogin(row)}>取消</Button>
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
                              value={totpCodes[row.ref] ?? ""}
                              onChange={(event) => setTotpCodes((current) => ({ ...current, [row.ref]: event.target.value.replace(/\D/g, "").slice(0, 6) }))}
                              className="h-8 w-full rounded-md border bg-background px-3 font-data text-sm"
                              aria-label={`${row.name} 的六位两步验证码`}
                            />
                          </div>
                          <Button size="sm" disabled={busy || (totpCodes[row.ref] ?? "").length !== 6} onClick={() => void completeTwoFactor(row)}>
                            完成两步验证
                          </Button>
                        </div>
                      )
                    ) : null}
                    {errors[row.ref] ? <p role="alert" className="mt-2 text-xs text-destructive">{errors[row.ref]}</p> : null}
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <Button size="sm" variant="secondary" disabled={busy || Boolean(challenge)} onClick={() => void run(row, "validate")}>
                      {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <ShieldCheck className="size-3.5" aria-hidden="true" />}
                      验证
                    </Button>
                    {(row.authLabel === "邮箱 / 密码" || status?.interactive_login_supported) ? (
                      <Button size="sm" variant="outline" disabled={busy || Boolean(challenge)} onClick={() => void loginWithSite(row)}>
                        {busy && !challenge ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
                        登录并启用自动续期
                      </Button>
                    ) : null}
                    {status?.refresh_supported ? (
                      <Button size="sm" variant="ghost" disabled={busy || Boolean(challenge)} onClick={() => void run(row, "refresh")}>
                        {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <RefreshCw className="size-3.5" aria-hidden="true" />}
                        续期
                      </Button>
                    ) : null}
                  </div>
                </div>
              );
            }) : (
              <p className="p-8 text-center text-sm text-muted-foreground">当前没有账号配置</p>
            )}
          </div>

          <div className="flex items-center justify-between gap-3 text-xs text-muted-foreground">
            <span>共 {rows.length} 个账号</span>
            <Button variant="secondary" size="sm" onClick={onClose}>完成</Button>
          </div>
          <Dialog.Close className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭认证管理">
            <X className="size-4" aria-hidden="true" />
          </Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
