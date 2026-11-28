import * as Dialog from "@radix-ui/react-dialog";
import { Loader2, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { apiGet, apiPost } from "@/shared/api/client";
import { errorMessage } from "@/features/checkin/checkin-format";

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
  identity?: string;
  expires_at?: number;
  refresh_supported: boolean;
  message?: string;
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
  const [pending, setPending] = useState<string | null>(null);
  const [statuses, setStatuses] = useState<Record<string, AuthStatus>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const automaticRenewal = useQuery({
    queryKey: ["auth", "automatic-session-renewal"],
    queryFn: () => apiGet<{ automatic: AutomaticRenewalState }>("/auth/sessions/automatic").then((response) => response.automatic),
    enabled: open,
    refetchInterval: open ? 30_000 : false,
  });
  const automaticByRef = new Map((automaticRenewal.data?.accounts ?? []).map((item) => [item.ref, item]));

  async function run(row: AuthRow, action: "validate" | "refresh") {
    setPending(row.ref);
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
      setPending(null);
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={(nextOpen) => { if (!nextOpen) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
        <Dialog.Content className="fixed inset-3 z-50 flex min-h-0 flex-col gap-4 overflow-hidden rounded-xl border bg-background p-4 shadow-lg sm:inset-y-[8vh] sm:inset-x-[12vw] sm:p-6 lg:inset-x-[20vw]">
          <div className="pr-8">
            <Dialog.Title className="text-lg font-semibold">站点认证管理</Dialog.Title>
            <Dialog.Description className="mt-1 text-xs leading-5 text-muted-foreground">
              New API PAT 与 Cookie 直接按对应协议核验。AgentRouter 与 Sub2API 账密由各自适配器换取站点会话。验证码或两步验证需要在原站完成。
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
              const busy = pending === row.ref;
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
                    {errors[row.ref] ? <p role="alert" className="mt-2 text-xs text-destructive">{errors[row.ref]}</p> : null}
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <Button size="sm" variant="secondary" disabled={busy || Boolean(pending)} onClick={() => void run(row, "validate")}>
                      {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : <ShieldCheck className="size-3.5" aria-hidden="true" />}
                      验证
                    </Button>
                    {status?.refresh_supported ? (
                      <Button size="sm" variant="ghost" disabled={busy || Boolean(pending)} onClick={() => void run(row, "refresh")}>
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
