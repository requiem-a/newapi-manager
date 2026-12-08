import { useState, type ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { filterPriceRows, formatMultiplier, formatPrice, priceUnit, type PriceGroup, type PriceValues, type SitePricing } from "./site-pricing";

const pageSize = 50;
const priceColumns = ["模型 / 计价档位", "分组 / 倍率", "输入", "输出", "缓存读取", "缓存写入", "按次 / 图片"];

export function SitePricingTable({ pricing, search, onSearch, identityControl, actions }: {
  pricing?: SitePricing;
  search: string;
  onSearch: (search: string) => void;
  identityControl?: ReactNode;
  actions?: ReactNode;
}) {
  const [group, setGroup] = useState("all");
  const [page, setPage] = useState(0);
  const rows = filterPriceRows(pricing, group, search);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const activePage = Math.min(page, pages - 1);
  const shown = rows.slice(activePage * pageSize, (activePage + 1) * pageSize);

  return <>
    <div className="flex flex-wrap items-end gap-3">
      {identityControl}
      <div className="min-w-0 flex-1 space-y-1 sm:max-w-60">
        <Label htmlFor="price-group" className="text-xs">分组</Label>
        <Select value={group} onValueChange={(value) => { setGroup(value); setPage(0); }}>
          <SelectTrigger id="price-group" className="w-full"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">全部分组</SelectItem>
            {pricing?.groups.map((item) => <SelectItem key={item.id} value={item.id}>{item.name} · {formatMultiplier(item.multiplier)}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      <Input aria-label="搜索模型或分组" placeholder="搜索模型或分组" value={search}
        onChange={(event) => { onSearch(event.target.value); setPage(0); }} className="w-full sm:w-60" />
      {actions}
    </div>
    {pricing ? <>
      <div className="max-h-28 shrink-0 space-y-1 overflow-y-auto rounded-md bg-muted/40 p-3 text-xs text-muted-foreground">
        <p>{pricing.scope === "account" ? "账号可见报价" : "公开报价"} · {pricing.groups.length} 个分组 · {new Date(pricing.fetched_at).toLocaleString("zh-CN")}</p>
        {pricing.warnings.map((warning) => <p key={warning}>{warning}</p>)}
        {pricing.groups.filter((item) => group === "all" || item.id === group).map((item) => (
          <div key={item.id} className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <strong className="font-medium text-foreground">{item.name}</strong>
            <PriceGroupRates group={item} />
            {item.notes.length ? <span>{item.notes.join(" · ")}</span> : null}
          </div>
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-auto rounded-md border">
        <table className="w-full min-w-[950px] border-collapse text-xs" aria-label="模型分组价格表">
          <thead className="sticky top-0 z-10 bg-muted text-left">
            <tr>{priceColumns.map((label) => <th key={label} scope="col" className="px-3 py-3 font-medium">{label}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map(({ group, model, row, key }) => (
              <tr key={key} className="border-t align-top hover:bg-muted/20">
                <td className="max-w-72 px-3 py-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="break-words font-medium">{model.name}</span>
                    {model.has_long_context ? <Badge variant="secondary" className="text-primary">长上下文计费</Badge> : null}
                  </div>
                  <p className="mt-1 text-muted-foreground">{row.label} · {priceUnit(model.unit)}</p>
                  {model.notes.map((note) => <p key={note} className="mt-1 text-[10px] text-muted-foreground">{note}</p>)}
                  <ExtraPrices values={row.price} />
                </td>
                <td className="max-w-52 px-3 py-3">
                  <p className="break-words">{group.name}</p>
                  <p className="mt-1 font-data">{formatMultiplier(row.multiplier)}</p>
                  {group.user_multiplier != null ? <Badge variant="secondary" className="mt-1 text-primary">专属倍率</Badge> : null}
                </td>
                {(["input", "output", "cache_read", "cache_write", "per_request"] as const).map((field) => (
                  <td key={field} className="whitespace-nowrap px-3 py-3 font-data">
                    <p className="font-semibold">{formatPrice(row.price[field])}</p>
                    <p className="mt-1 text-[10px] text-muted-foreground">基础 {formatPrice(row.base[field])}</p>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length ? <p className="p-10 text-center text-sm text-muted-foreground">{pricing.groups.length ? "没有匹配的模型" : "上游没有返回可见分组价格"}</p> : null}
      </div>
      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>{rows.length} 条报价 · 第 {activePage + 1} / {pages} 页</span>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" disabled={activePage === 0} onClick={() => setPage(activePage - 1)}>上一页</Button>
          <Button size="sm" variant="secondary" disabled={activePage + 1 >= pages} onClick={() => setPage(activePage + 1)}>下一页</Button>
        </div>
      </div>
    </> : null}
  </>;
}

export function PriceGroupRates({ group }: { group: PriceGroup }) {
  const hasDefault = group.default_multiplier != null;
  return <>
    {hasDefault || group.user_multiplier == null ? <span className="whitespace-nowrap">
      {hasDefault ? "默认" : "当前"} <span className="font-data">{formatMultiplier(group.default_multiplier ?? group.multiplier)}</span>
    </span> : null}
    {group.user_multiplier != null ? <Badge variant="secondary" className="whitespace-nowrap text-primary">专属倍率 {formatMultiplier(group.user_multiplier)}</Badge> : null}
  </>;
}

function ExtraPrices({ values }: { values: PriceValues }) {
  const fields = [["cache_write_1h", "缓存写入 1h"], ["image_input", "图像输入"], ["image_output", "图像输出"], ["audio_input", "音频输入"], ["audio_output", "音频输出"]] as const;
  return <>{fields.filter(([field]) => values[field] != null).map(([field, label]) => (
    <p key={field} className="mt-1 text-[10px] text-muted-foreground">{label} {formatPrice(values[field])} USD / 百万 token</p>
  ))}</>;
}
