/**
 * Web UI 内嵌 Turnstile 签到（Turnstile 站点专用，替代「去站点 Console 粘贴脚本」的原始流程）。
 *
 * 与 build-site-script.ts（浏览器脚本）同一套约束，差别只在验证组件渲染在哪：
 *
 * 1. widget 直接渲染在本页 —— token 由用户浏览器解决；提交也由**同一个浏览器**直连站点
 *    （fetch site.domain），solve 与 redeem 的出口 IP 天然一致。服务器端代签反而有风险：
 *    new-api 的 TurnstileCheck 会把 remoteip（站点看到的请求 IP）传给 siteverify，
 *    后端走代理时与解 token 的浏览器 IP 不一致可能被拒。
 * 2. 提交直连依赖 new-api 的 CORS 全开放（AllowAllOrigins，见 new-api middleware/cors.go）；
 *    个别魔改部署若关了 CORS 或被 Cloudflare 拦成 HTML，失败原因写进对应账号的 chip，
 *    一个都没签成时整轮终止并引导一键回退「浏览器脚本」老路（onFallback）。
 * 3. credentials:'omit' —— 与脚本版同理：new-api 的 authHelper 是 session 优先，带上浏览器
 *    登录态会让除当前登录者外的账号全部 401；omit 后各账号用自己的 access_token。
 * 4. sitekey 来自探测接口，绝不硬编码；站点若把 sitekey 限制在其自身域名，widget 会渲染失败
 *    （error-callback），同样走回退。
 * 5. widget 用 seq + settle 序号隔离；每个账号重建 widget 并让回调捕获本次序号，
 *    防止上一账号的迟到回调 resolve 到下一账号。
 * 6. token 一次性、有效期 5 分钟：解一个立刻提交一个，成功后再取下一个。
 */

import { useEffect, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Terminal } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { StatusChip } from "@/features/checkin/checkin-card";
import { checkinSiteCookie, confirmSiteCheckin, syncSiteCheckin, type SiteCheckinConfirmation } from "@/features/checkin/checkin-api";
import { checkinRequestUrl, checkinSummary, mergeCheckinResults, parseCheckinResponse, type CheckinChip } from "@/features/checkin/checkin-results";
import { siteDotClass } from "@/shared/lib/site-color";
import type { NewapiSite, SiteAccount, TurnstileStatus } from "@/types";

interface TurnstileApi {
  render: (el: HTMLElement, opts: Record<string, unknown>) => string;
  remove: (widgetId?: string) => void;
}

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

let turnstileApiP: Promise<TurnstileApi> | null = null;

/** 页面级只加载一次 api.js；失败清空缓存让下次重试。render=explicit 走程序化渲染模式。 */
function loadTurnstileApi(): Promise<TurnstileApi> {
  if (window.turnstile) return Promise.resolve(window.turnstile);
  if (!turnstileApiP) {
    turnstileApiP = new Promise<TurnstileApi>((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      s.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("Turnstile API 未就绪")));
      s.onerror = () => {
        turnstileApiP = null;
        reject(new Error("Turnstile 脚本加载失败（challenges.cloudflare.com 不可达）"));
      };
      document.head.appendChild(s);
    });
  }
  return turnstileApiP;
}

export function TurnstileCheckinDialog({
  site,
  accounts,
  ts,
  total,
  onFallback,
  onClose,
}: {
  site: NewapiSite;
  /** 待签账号（已剔除今日已签） */
  accounts: SiteAccount[];
  ts: TurnstileStatus;
  total: number;
  onFallback: () => void;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [phase, setPhase] = useState<"running" | "done" | "fatal">("running");
  const [chips, setChips] = useState<CheckinChip[]>(() => accounts.map((a) => ({ name: a.name, status: "pending" as const, message: "等待验证" })));
  const chipsRef = useRef(chips);
  const [fatalMsg, setFatalMsg] = useState("");
  const summary = checkinSummary(chips);
  const [syncing, setSyncing] = useState(false);
  const confirmedRef = useRef<SiteCheckinConfirmation[]>([]);
  const boxRef = useRef<HTMLDivElement>(null);
  const widRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const cancelRunRef = useRef<(() => void) | null>(null);
  const userCancelRef = useRef(false);

  function updateChips(update: (previous: CheckinChip[]) => CheckinChip[]) {
    chipsRef.current = update(chipsRef.current);
    setChips(chipsRef.current);
  }

  async function doSync(quiet = false) {
    setSyncing(true);
    try {
      const { results } = await syncSiteCheckin(site.id, confirmedRef.current);
      updateChips((previous) => mergeCheckinResults(previous, accounts, results));
      if (chipsRef.current.every((chip) => chip.status === "signed" || chip.status === "already")) {
        setFatalMsg("");
        setPhase("done");
      }
      await queryClient.invalidateQueries({ queryKey: ["checkin"] });
      if (!quiet) toast.success("已同步签到状态");
    } catch {
      if (!quiet) toast.error("同步失败，稍后可再点「同步状态」");
    } finally {
      setSyncing(false);
    }
  }

  async function redeem(a: SiteAccount, token: string): Promise<{ ok: boolean; already: boolean; message: string }> {
    const controller = new AbortController();
    abortRef.current = controller;
    if (a.auth === "cookie") {
      // fetch 禁止设置 Cookie 头，只能让后端用已保存的 Cookie 提交。
      try {
        const { result } = await checkinSiteCookie(site.id, a.name, token, controller.signal);
        return { ok: result.success, already: Boolean(result.success && result.already_signed), message: result.message };
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    }
    try {
      const response = await fetch(checkinRequestUrl(site.domain, site.sign_in_path || "/api/user/checkin", token), {
        method: "POST",
        credentials: "omit",
        signal: controller.signal,
        headers: {
          Authorization: "Bearer " + a.access_token,
          [site.api_user_key || "new-api-user"]: String(a.user_id),
          Accept: "application/json",
        },
      });
      return await parseCheckinResponse(response);
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  }

  async function run(stop: () => boolean): Promise<void> {
    let tsApi: TurnstileApi;
    try {
      tsApi = await loadTurnstileApi();
    } catch (e) {
      setFatalMsg(e instanceof Error ? e.message : String(e));
      setPhase("fatal");
      return;
    }
    if (stop()) return;
    const box = boxRef.current;
    if (!box) {
      setFatalMsg("验证容器未挂载");
      setPhase("fatal");
      return;
    }

    let seq = 0;
    let waiter: { resolve: (t: string) => void; reject: (e: Error) => void } | null = null;
    let watchdog: ReturnType<typeof setTimeout> | null = null;
    const settle = (s: number, err: Error | null, token?: string) => {
      if (s !== seq || !waiter) return;
      const p = waiter;
      waiter = null;
      if (watchdog !== null) {
        clearTimeout(watchdog);
        watchdog = null;
      }
      if (err) p.reject(err);
      else p.resolve(token!);
    };
    let wid: string | null = null;
    cancelRunRef.current = () => {
      seq++;
      const p = waiter;
      waiter = null;
      if (watchdog !== null) {
        clearTimeout(watchdog);
        watchdog = null;
      }
      if (p) p.reject(new DOMException("签到流程已取消", "AbortError"));
      abortRef.current?.abort();
      abortRef.current = null;
      if (wid !== null) {
        try {
          tsApi.remove(wid);
        } catch {
          /* widget 可能已被卸载 */
        }
        wid = null;
        widRef.current = null;
      }
    };
    const getToken = () => {
      const s = ++seq;
      return new Promise<string>((resolve, reject) => {
        waiter = { resolve, reject };
        if (wid === null) {
          wid = tsApi.render(box, {
            sitekey: ts.site_key,
            callback: (t: string) => settle(s, null, t),
            "error-callback": (code: unknown) =>
              settle(s, new Error(`Turnstile 组件错误 ${String(code)}（常见于站点把 sitekey 限制在其自身域名，可改用浏览器脚本）`)),
            "timeout-callback": () => settle(s, new Error("Turnstile 验证超时，可重试或改用浏览器脚本")),
          });
          widRef.current = wid;
        } else {
          // 旧 widget 的回调没有携带 challenge 代际；移除后重渲染，才能可靠隔离迟到回调。
          tsApi.remove(wid);
          wid = tsApi.render(box, {
            sitekey: ts.site_key,
            callback: (t: string) => settle(s, null, t),
            "error-callback": (code: unknown) =>
              settle(s, new Error(`Turnstile 组件错误 ${String(code)}（常见于站点把 sitekey 限制在其自身域名，可改用浏览器脚本）`)),
            "timeout-callback": () => settle(s, new Error("Turnstile 验证超时，可重试或改用浏览器脚本")),
          });
          widRef.current = wid;
        }
        // 挂一个兜底看门狗；stale 定时器因序号不匹配自然失效
        watchdog = setTimeout(() => settle(s, new Error("Turnstile 60 秒未完成（可能需要手动点一下验证框）")), 60000);
      });
    };

    for (let i = 0; i < accounts.length; i++) {
      if (stop()) return;
      const a = accounts[i];
      if (["signed", "already"].includes(chipsRef.current[i].status)) continue;
      let submitted = false;
      try {
        const token = await getToken();
        if (stop()) return;
        const checkedAt = Date.now() / 1000;
        submitted = true;
        const r = await redeem(a, token);
        if (r.ok || r.already) {
          const confirmation: SiteCheckinConfirmation = {
            name: a.name,
            auth: a.auth ?? "token",
            user_id: String(a.auth === "cookie" ? a.api_user ?? "" : a.user_id ?? ""),
            status: r.already ? "already" : "signed",
            checked_at: checkedAt,
          };
          confirmedRef.current.push(confirmation);
          // 成功逐个落盘；关闭弹窗或下一账号验证失败不会丢掉前面收到的成功。
          // 不使用兑换请求的 AbortSignal，取消后也允许确认完成。
          void confirmSiteCheckin(site.id, [confirmation])
            .then(() => queryClient.invalidateQueries({ queryKey: ["checkin"] }))
            .catch(() => { /* 本轮结束的 sync 会携带所有成功确认重试。 */ });
        }
        if (stop()) return;
        updateChips((prev) => prev.map((c, idx) => (idx === i ? { name: a.name, status: r.already ? "already" : r.ok ? "signed" : "failed", message: r.message } : c)));
      } catch (e) {
        if (stop()) {
          // 中止浏览器 fetch 不代表上游撤销 POST；关闭后仍只读核对一次。
          if (submitted) void syncSiteCheckin(site.id, confirmedRef.current)
            .then(() => queryClient.invalidateQueries({ queryKey: ["checkin"] }))
            .catch(() => { /* 之后可从签到卡重新同步。 */ });
          return;
        }
        const msg =
          e instanceof TypeError
            ? "请求被浏览器拦截（CORS 或网络不通），建议改用浏览器脚本"
            : e instanceof Error
              ? e.message
              : String(e);
        updateChips((prev) => prev.map((c, idx) => (idx === i ? { name: a.name, status: submitted ? "pending" : "manual", message: submitted ? `请求结果待核对：${msg}` : msg } : c)));
        // CORS / 响应丢失时，POST 可能已经成功，先核对再决定是否结束。
        if (submitted) await doSync(true);
        if (stop()) return;
        if (!["signed", "already"].includes(chipsRef.current[i].status)) {
          setFatalMsg(msg);
          setPhase("fatal");
          return;
        }
      }
      // 账号之间稍作间隔，别像机器人连发
      await new Promise((r) => setTimeout(r, 400));
    }
    setPhase("done");
    void doSync();
  }

  useEffect(() => {
    // cancelled 是本 effect 闭包自己的取消标记：StrictMode 下 effect 会挂载两次，
    // 第一轮 cleanup 后其 run 停在最近的检查点，第二轮从头跑，widget 只渲染一份
    let cancelled = false;
    // 该数组只追加成功记录；cleanup 使用同一数组即可取得本轮最新确认。
    const confirmations = confirmedRef.current;
    const stop = () => cancelled || userCancelRef.current;
    void run(stop);
    return () => {
      cancelled = true;
      cancelRunRef.current?.();
      cancelRunRef.current = null;
      if (confirmations.length > 0) {
        // 部分完成就关闭时也重试一次确认；确认接口幂等且不再触发签到。
        void confirmSiteCheckin(site.id, confirmations)
          .then(() => queryClient.invalidateQueries({ queryKey: ["checkin"] }))
          .catch(() => { /* 后续可从签到卡只读同步。 */ });
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open) { userCancelRef.current = true; onClose(); } }}><Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
      <Dialog.Content className="fixed left-1/2 top-1/2 z-50 max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-3 overflow-y-auto rounded-lg border bg-card p-5 shadow-lg">
        <div className="flex items-center gap-2">
          <span className={siteDotClass(site.id)} aria-hidden="true" />
          <Dialog.Title className="truncate text-sm font-medium">{site.label} · 验证签到</Dialog.Title>
          <Badge variant="secondary" className="text-[11px]">Turnstile</Badge>
        </div>
        <Dialog.Description className="text-xs text-muted-foreground">
          共 {accounts.length} 个待签 / {total} 个账号。按提示完成验证后，会逐个尝试签到，结果显示在下方。
        </Dialog.Description>

        <div className="flex min-h-20 items-center justify-center rounded-md border bg-muted/30 p-3">
          <div ref={boxRef} />
        </div>

        {phase === "fatal" ? (
          <p className="rounded-md border border-amber-500/30 bg-amber-500/10 p-2 text-xs text-amber-600 dark:text-amber-400">
            验证没法在本页完成：{fatalMsg}
          </p>
        ) : null}
        {phase === "done" ? <p className="text-xs text-checkin-done">{summary}{syncing ? " · 正在同步…" : ""}</p> : null}

        <div className="flex flex-wrap gap-1.5">
          {chips.map((c, index) => (
            <StatusChip key={`${c.name}-${c.status}-${index}`} name={c.name} status={c.status} message={c.message} />
          ))}
        </div>

        <div className="flex flex-wrap justify-end gap-2">
          {phase === "running" ? (
            <Button variant="ghost" onClick={() => { userCancelRef.current = true; onClose(); }}>
              取消
            </Button>
          ) : (
            <>
              <Button variant="secondary" disabled={syncing} onClick={() => void doSync()}>
                <RefreshCw className="size-3.5" aria-hidden="true" />
                同步状态
              </Button>
              <Button
                variant="secondary"
                onClick={() => window.open(`${site.domain}/console`, "_blank", "noopener,noreferrer")}
              >
                打开站点签到页
              </Button>
              <Button variant="secondary" onClick={onFallback}>
                <Terminal className="size-3.5" aria-hidden="true" />
                改用浏览器脚本
              </Button>
              <Button variant="ghost" onClick={onClose}>关闭</Button>
            </>
          )}
        </div>
      </Dialog.Content>
    </Dialog.Portal></Dialog.Root>
  );
}
