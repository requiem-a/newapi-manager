import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { NewapiSite, SiteAccount } from "@/types";
import { beginSiteCaptcha, completeSiteCaptcha, checkinKeys } from "./checkin-api";
import { captchaSuggestion, captchaOCRMessage } from "./captcha-ocr";
import { errorMessage } from "./checkin-format";

export function CaptchaCheckinDialog({ site, accounts, onClose }: {
  site: NewapiSite; accounts: SiteAccount[]; onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [accountName, setAccountName] = useState(accounts[0]?.name ?? "");
  const [completed, setCompleted] = useState<string[]>([]);
  const [input, setInput] = useState<{ challenge: string; value: string } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [attemptedIDs, setAttemptedIDs] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  const [failed, setFailed] = useState(false);
  const account = accounts.find((item) => item.name === accountName)!;
  const done = completed.includes(accountName);
  const challenge = useQuery({
    queryKey: ["checkin-captcha", site.id, accountName, account.user_id],
    queryFn: () => beginSiteCaptcha(site.id, account.name, account.user_id!),
    retry: false, gcTime: 0, staleTime: Infinity, refetchOnWindowFocus: false,
    enabled: !done,
  });

  const challengeID = challenge.data?.challenge_id ?? "";
  const attempted = attemptedIDs.includes(challengeID);
  const code = input?.challenge === challengeID ? input.value : captchaSuggestion(challenge.data?.ocr);
  const ocrMessage = captchaOCRMessage(challenge.data?.ocr);

  async function refresh() {
    setInput(null); setMessage("");
    await challenge.refetch();
  }

  async function submit() {
    if (!challenge.data || !code.trim() || submitting || attempted || done) return;
    setSubmitting(true); setAttemptedIDs((current) => [...current, challengeID]); setMessage("");
    try {
      const response = await completeSiteCaptcha(site.id, account.name, account.user_id!, challenge.data.challenge_id, code.trim());
      queryClient.setQueryData(checkinKeys.siteStatus(site.id), { status: response.status });
      const success = response.result.success === true;
      setFailed(!success); setMessage(response.result.message || (success ? "签到成功" : "签到未成功，请核对后获取新验证码"));
      if (success) setCompleted((current) => [...current, accountName]);
    } catch (error) {
      setFailed(true); setMessage(errorMessage(error, "提交失败，请先同步核对状态"));
    } finally {
      setInput({ challenge: challengeID, value: "" }); setSubmitting(false);
      void queryClient.invalidateQueries({ queryKey: checkinKeys.siteStatus(site.id) });
    }
  }

  return <Dialog.Root open onOpenChange={(open) => { if (!open && !submitting) onClose(); }}><Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
    <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-4 rounded-lg border bg-background p-5 shadow-lg" onEscapeKeyDown={(event) => { if (submitting) event.preventDefault(); }} onPointerDownOutside={(event) => { if (submitting) event.preventDefault(); }}>
      <Dialog.Title className="text-base font-semibold">{site.label} · 图形验证码签到</Dialog.Title>
      <Dialog.Description className="text-xs text-muted-foreground">选择一个待签 PAT 账号，验证码将自动识别并填入，可核对或修改后提交。每次提交前会先核对今日状态。</Dialog.Description>
      <div className="space-y-2"><Label htmlFor="captcha-account">签到账号</Label><select id="captcha-account" className="w-full rounded-md border bg-background p-2 text-sm" value={accountName} disabled={submitting} onChange={(event) => { setAccountName(event.target.value); setInput(null); setMessage(""); }}>
        {accounts.map((item) => <option key={item.name} value={item.name}>{item.name}{completed.includes(item.name) ? " · 已完成" : ""}</option>)}
      </select><p className="text-xs text-muted-foreground">用户 ID {account.user_id}</p></div>
      {done ? <p role="status" className="text-sm text-checkin-done">{accountName} 今日签到已完成</p> : <>
        <div className="flex min-h-12 items-center gap-3">
          {challenge.isFetching ? <span role="status" className="text-sm">正在获取验证码…</span> : challenge.isError ? <span role="alert" className="text-xs text-destructive">{errorMessage(challenge.error, "验证码读取失败")}</span> : challenge.data && !attempted ? <img src={challenge.data.image} alt={`${accountName} 的图形验证码`} className="max-w-48 rounded border bg-white" /> : <span className="text-xs text-muted-foreground">本次验证码已使用，请获取新验证码后重试。</span>}
          <Button variant="secondary" disabled={submitting || challenge.isFetching} onClick={() => void refresh()}>换一张</Button>
        </div>
        {!challenge.isFetching && !challenge.isError && !attempted ? <p role="status" className="text-xs text-muted-foreground">{ocrMessage}</p> : null}
        <div className="space-y-2"><Label htmlFor="checkin-captcha-code">图形验证码</Label><Input id="checkin-captcha-code" autoComplete="off" maxLength={32} value={code} disabled={submitting || attempted || challenge.isFetching || challenge.isError} onChange={(event) => setInput({ challenge: challengeID, value: event.target.value })} onKeyDown={(event) => { if (event.key === "Enter") void submit(); }} /></div>
      </>}
      {message ? <p role={failed ? "alert" : "status"} className={`text-sm ${failed ? "text-destructive" : "text-checkin-done"}`}>{message}</p> : null}
      <div className="flex justify-end gap-2"><Button variant="secondary" disabled={submitting} onClick={onClose}>关闭</Button>{!done ? <Button disabled={!code.trim() || !challenge.data || challenge.isFetching || challenge.isError || submitting || attempted} onClick={() => void submit()}>{submitting ? "提交并核对中…" : "提交签到"}</Button> : null}</div>
    </Dialog.Content>
  </Dialog.Portal></Dialog.Root>;
}
