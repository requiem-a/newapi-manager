import * as Dialog from "@radix-ui/react-dialog";
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Loader2, RefreshCw, X } from "lucide-react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { errorMessage } from "@/features/checkin/checkin-format";
import { accountQueries } from "@/shared/api/account-queries";
import { apiGet } from "@/shared/api/client";
import { siteRef } from "@/shared/lib/account-ref";
import { siteAccountIdentity } from "@/shared/lib/site-system";
import type { NewapiSite } from "@/types";
import type { SitePricing } from "./site-pricing";
import { SitePricingTable } from "./site-pricing-table";

export type PriceAccount = { ref: string; identity: string };

export function SitePricingDialog({ site, onClose, initialAccount }: { site: NewapiSite; onClose: () => void; initialAccount?: PriceAccount }) {
  const [account, setAccount] = useState<PriceAccount | undefined>(initialAccount);
  const [search, setSearch] = useState("");
  const accounts = useQuery(accountQueries.site(site.id));
  const options = (accounts.data ?? []).flatMap((entry, index) => entry.disabled ? [] : [
    { ref: siteRef(site.id, index), identity: siteAccountIdentity(entry), name: entry.name },
  ]);
  const selected = !account || options.some((entry) => entry.ref === account.ref && entry.identity === account.identity);
  const params = account ? "?" + new URLSearchParams({ ref: account.ref, expected_identity: account.identity }) : "";
  const pricing = useQuery({
    queryKey: ["pricing", site.id, site.system, site.domain, site.use_proxy, account?.ref, account?.identity],
    queryFn: ({ signal }) => apiGet<{ pricing: SitePricing }>("/site/" + encodeURIComponent(site.id) + "/pricing" + params, { signal, timeoutMs: 60_000 }),
    enabled: selected,
    staleTime: 60_000, gcTime: 0, retry: false,
  });
  const data = selected ? pricing.data?.pricing : undefined;
  const originPage = site.domain.replace(/\/$/, "") + (site.system === "sub2api" ? "/model-plaza" : "/pricing");

  return <PricingDialog label={site.label} onClose={onClose}>
    <SitePricingTable key={account?.ref ?? "public"} pricing={data} search={search} onSearch={setSearch}
      identityControl={
        <div className="min-w-0 flex-1 space-y-1 sm:max-w-64">
          <Label htmlFor="price-account" className="text-xs">报价身份</Label>
          <Select value={account ? selected ? account.ref : "" : "public"} onValueChange={(ref) => setAccount(options.find((entry) => entry.ref === ref))}>
            <SelectTrigger id="price-account" className="w-full"><SelectValue placeholder="请选择账号" /></SelectTrigger>
            <SelectContent>
              <SelectItem value="public">公开报价</SelectItem>
              {options.map((entry) => <SelectItem key={entry.ref} value={entry.ref}>{entry.name} · 账号报价</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
      }
      actions={<>
        <Button size="sm" variant="secondary" disabled={!selected || pricing.isFetching} onClick={() => void pricing.refetch()}>
          <RefreshCw className={"size-3.5 " + (pricing.isFetching ? "animate-spin" : "")} aria-hidden="true" />刷新价格
        </Button>
        <Button asChild size="sm" variant="ghost">
          <a href={originPage} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />原站价格页</a>
        </Button>
      </>}
    />
    {accounts.isError ? <p className="text-xs text-destructive">账号列表读取失败，可先查看公开价格。</p> : null}
    {pricing.isError ? <div className="rounded-md border border-destructive/30 p-4 text-sm" role="alert">
      <p>{errorMessage(pricing.error, "价格读取失败，请刷新价格")}</p>
      {!accounts.data?.length ? <p className="mt-2 text-xs text-muted-foreground">
        该站还没有管理账号。
        <Link to={"/sites?site=" + encodeURIComponent(site.id)} onClick={onClose} className="ml-1 underline">添加账号</Link>
      </p> : <p className="mt-2 text-xs text-muted-foreground">可在“报价身份”选择本站账号后重试。</p>}
    </div> : null}
    {!selected && !accounts.isPending ? <p role="status" className="text-sm text-muted-foreground">所选账号已变化，请重新选择报价身份。</p> : null}
    {pricing.isPending && (selected || accounts.isPending) ? <div className="flex flex-1 items-center justify-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="size-4 animate-spin" aria-hidden="true" />正在读取本站价格…
    </div> : null}
  </PricingDialog>;
}

export function SitePricingSnapshotDialog({ label, pricing, onClose }: { label: string; pricing: SitePricing; onClose: () => void }) {
  const [search, setSearch] = useState("");
  return <PricingDialog label={label} onClose={onClose}>
    <SitePricingTable pricing={pricing} search={search} onSearch={setSearch} />
  </PricingDialog>;
}

function PricingDialog({ label, children, onClose }: { label: string; children: ReactNode; onClose: () => void }) {
  return <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}><Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
    <Dialog.Content className="fixed inset-3 z-50 flex min-h-0 flex-col gap-4 overflow-hidden rounded-xl border bg-background p-4 shadow-lg sm:inset-6 sm:p-6 lg:inset-x-[5vw]">
      <div className="pr-8">
        <Dialog.Title className="text-lg font-semibold">{label} · 模型与分组价格</Dialog.Title>
        <Dialog.Description className="mt-1 text-xs text-muted-foreground">每格上方是分组价，下方是模型基础价。“—”表示上游未提供。</Dialog.Description>
      </div>
      {children}
      <Dialog.Close className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭价格面板"><X className="size-4" aria-hidden="true" /></Dialog.Close>
    </Dialog.Content>
  </Dialog.Portal></Dialog.Root>;
}
