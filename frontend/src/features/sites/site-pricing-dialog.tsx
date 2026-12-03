import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Loader2, RefreshCw, X } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { apiGet } from "@/shared/api/client";
import type { NewapiSite } from "@/types";
import { fetchSiteAccounts } from "@/features/accounts/accounts-api";
import { errorMessage } from "@/features/checkin/checkin-format";
import { filterPriceRows, formatPrice, priceUnit, type PriceValues, type SitePricing } from "./site-pricing";

const pageSize = 50;

export function SitePricingDialog({ site, onClose, initialAccountRef = "public" }: { site: NewapiSite; onClose: () => void; initialAccountRef?: string }) {
  const [accountRef, setAccountRef] = useState(initialAccountRef);
  const [group, setGroup] = useState("all");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const accounts = useQuery({ queryKey: ["accounts", "pricing-options", site.id], queryFn: () => fetchSiteAccounts(site.id), staleTime: 0, gcTime: 0 });
  const pricing = useQuery({
    queryKey: ["pricing", site.id, site.system, site.domain, site.use_proxy, accountRef],
    queryFn: ({ signal }) => apiGet<{ pricing: SitePricing }>(`/site/${encodeURIComponent(site.id)}/pricing${accountRef === "public" ? "" : `?ref=${encodeURIComponent(accountRef)}`}`, { signal, timeoutMs: 60_000 }),
    staleTime: 60_000, gcTime: 0, retry: false,
  });
  const data = pricing.data?.pricing;
  const rows = filterPriceRows(data, group, search);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const activePage = Math.min(page, pages - 1);
  const shown = rows.slice(activePage * pageSize, (activePage + 1) * pageSize);
  const originPage = `${site.domain.replace(/\/$/, "")}/${site.system === "sub2api" ? "model-plaza" : "pricing"}`;
  return <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}><Dialog.Portal>
    <Dialog.Overlay className="fixed inset-0 z-50 bg-foreground/30" />
    <Dialog.Content className="fixed inset-3 z-50 flex min-h-0 flex-col gap-4 overflow-hidden rounded-xl border bg-background p-4 shadow-lg sm:inset-6 sm:p-6 lg:inset-x-[5vw]">
      <div className="pr-8"><Dialog.Title className="text-lg font-semibold">{site.label} · 模型与分组价格</Dialog.Title><Dialog.Description className="mt-1 text-xs text-muted-foreground">每格上方为分组价，下方为模型基础价。价格单位按行标注；“—”表示上游未提供。</Dialog.Description></div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-0 flex-1 space-y-1 sm:max-w-64"><Label htmlFor="price-account" className="text-xs">报价身份</Label><Select value={accountRef} onValueChange={(value) => { setAccountRef(value); setGroup("all"); setPage(0); }}><SelectTrigger id="price-account" className="w-full"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="public">公开价格（不登录上游）</SelectItem>{(accounts.data ?? []).map((account, index) => !account.disabled ? <SelectItem key={index} value={`site:${site.id}:${index}`}>{account.name} · 账号价格</SelectItem> : null)}</SelectContent></Select></div>
        <div className="min-w-0 flex-1 space-y-1 sm:max-w-60"><Label htmlFor="price-group" className="text-xs">分组</Label><Select value={group} onValueChange={(value) => { setGroup(value); setPage(0); }}><SelectTrigger id="price-group" className="w-full"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">全部分组</SelectItem>{data?.groups.map((item) => <SelectItem key={item.id} value={item.id}>{item.name} · {formatPrice(item.multiplier)}×</SelectItem>)}</SelectContent></Select></div>
        <Input aria-label="搜索模型或分组" placeholder="搜索模型或分组" value={search} onChange={(event) => { setSearch(event.target.value); setPage(0); }} className="w-full sm:w-60" />
        <Button size="sm" variant="secondary" disabled={pricing.isFetching} onClick={() => void pricing.refetch()}><RefreshCw className={`size-3.5 ${pricing.isFetching ? "animate-spin" : ""}`} aria-hidden="true" />刷新价格</Button>
        <Button asChild size="sm" variant="ghost"><a href={originPage} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-3.5" aria-hidden="true" />原站价格页</a></Button>
      </div>
      {accounts.isError ? <p className="text-xs text-destructive">账号列表读取失败，可先查看公开价格。</p> : null}
      {pricing.isError ? <div className="rounded-md border border-destructive/30 p-4 text-sm" role="alert"><p>{errorMessage(pricing.error, "价格读取失败")}</p>{!accounts.data?.length ? <p className="mt-2 text-xs text-muted-foreground">该站还没有管理账号。<Link to={`/accounts?site=${encodeURIComponent(site.id)}`} onClick={onClose} className="ml-1 underline">添加账号后查看登录价格</Link></p> : <p className="mt-2 text-xs text-muted-foreground">可在“报价身份”选择本站账号后重试。</p>}</div> : null}
      {pricing.isPending ? <div className="flex flex-1 items-center justify-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" aria-hidden="true" />正在读取本站价格…</div> : data ? <>
        <div className="max-h-28 shrink-0 space-y-1 overflow-y-auto rounded-md bg-muted/40 p-3 text-xs text-muted-foreground">
          <p>{data.scope === "account" ? "所选账号可见报价" : "公开报价"} · {data.groups.length} 个分组 · {new Date(data.fetched_at).toLocaleString("zh-CN")}</p>
          {data.warnings.map((warning) => <p key={warning}>{warning}</p>)}
          {data.groups.filter((item) => group === "all" || item.id === group).map((item) => <p key={item.id}><strong className="font-medium text-foreground">{item.name}</strong> · {formatPrice(item.multiplier)}×{item.default_multiplier != null && item.default_multiplier !== item.multiplier ? `（默认 ${formatPrice(item.default_multiplier)}×）` : ""}{item.notes.length ? ` · ${item.notes.join("；")}` : ""}</p>)}
        </div>
        <div className="min-h-0 flex-1 overflow-auto rounded-md border">
          <table className="w-full min-w-[950px] border-collapse text-xs" aria-label="模型分组价格表">
            <thead className="sticky top-0 z-10 bg-muted text-left"><tr>{["模型 / 计价档位", "分组 / 倍率", "输入", "输出", "缓存读取", "缓存写入", "按次 / 图片"].map((label) => <th key={label} className="px-3 py-3 font-medium">{label}</th>)}</tr></thead>
            <tbody>{shown.map(({ group, model, row, key }) => <tr key={key} className="border-t align-top hover:bg-muted/20">
              <td className="max-w-72 px-3 py-3"><p className="break-words font-medium">{model.name}</p><p className="mt-1 text-muted-foreground">{row.label} · {priceUnit(model.unit)}</p>{model.notes.map((note) => <p key={note} className="mt-1 text-[10px] text-muted-foreground">{note}</p>)}<ExtraPrices values={row.price} /></td>
              <td className="max-w-52 px-3 py-3"><p className="break-words">{group.name}</p><p className="mt-1 font-data">{formatPrice(row.multiplier)}×</p></td>
              {(["input", "output", "cache_read", "cache_write", "per_request"] as const).map((field) => <td key={field} className="whitespace-nowrap px-3 py-3 font-data"><p className="font-semibold">{formatPrice(row.price[field])}</p><p className="mt-1 text-[10px] text-muted-foreground">基础 {formatPrice(row.base[field])}</p></td>)}
            </tr>)}</tbody>
          </table>
          {!rows.length ? <p className="p-10 text-center text-sm text-muted-foreground">{data.groups.length ? "没有匹配的模型" : "上游没有返回可见分组价格"}</p> : null}
        </div>
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground"><span>{rows.length} 条报价 · 第 {activePage + 1} / {pages} 页</span><div className="flex gap-2"><Button size="sm" variant="secondary" disabled={activePage === 0} onClick={() => setPage(activePage - 1)}>上一页</Button><Button size="sm" variant="secondary" disabled={activePage + 1 >= pages} onClick={() => setPage(activePage + 1)}>下一页</Button></div></div>
      </> : null}
      <Dialog.Close className="absolute right-4 top-4 rounded-sm p-1" aria-label="关闭价格面板"><X className="size-4" aria-hidden="true" /></Dialog.Close>
    </Dialog.Content>
  </Dialog.Portal></Dialog.Root>;
}

function ExtraPrices({ values }: { values: PriceValues }) {
  const fields = [["cache_write_1h", "缓存写入 1h"], ["image_input", "图像输入"], ["image_output", "图像输出"], ["audio_input", "音频输入"], ["audio_output", "音频输出"]] as const;
  return <>{fields.filter(([field]) => values[field] != null).map(([field, label]) => <p key={field} className="mt-1 text-[10px] text-muted-foreground">{label} {formatPrice(values[field])} USD / 百万 token</p>)}</>;
}
