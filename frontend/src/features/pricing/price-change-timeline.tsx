import { useState } from "react";
import { ArrowRight, ChevronLeft, ChevronRight } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/shared/components/data-state";
import { changeLabels, filterPriceChanges, pricingTime, type PriceChange } from "./pricing-monitor";

const pageSize = 25;

export function PriceChangeTimeline({ changes }: { changes: PriceChange[] }) {
  const [site, setSite] = useState("");
  const [kind, setKind] = useState("");
  const [model, setModel] = useState("");
  const [page, setPage] = useState(0);
  const sites = new Map(changes.map((change) => [change.site_id, change.site_label]));
  const filtered = filterPriceChanges(changes, site, kind, model);
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const activePage = Math.min(page, pages - 1);
  const shown = filtered.slice(activePage * pageSize, (activePage + 1) * pageSize);

  return <section className="rounded-lg border bg-card p-4 sm:p-5" aria-labelledby="price-changes-heading">
    <h2 id="price-changes-heading" className="font-medium">价格变动</h2>
    {changes.length ? <div className="mt-3 flex flex-wrap gap-2">
      <select aria-label="筛选变动站点" className="h-9 max-w-full rounded-md border bg-background px-2 text-sm" value={site}
        onChange={(event) => { setSite(event.target.value); setPage(0); }}>
        <option value="">全部站点</option>
        {Array.from(sites, ([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
      <select aria-label="筛选变动类型" className="h-9 max-w-full rounded-md border bg-background px-2 text-sm" value={kind}
        onChange={(event) => { setKind(event.target.value); setPage(0); }}>
        <option value="">全部变动</option>
        {Object.entries(changeLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
      <Input aria-label="搜索变动模型" placeholder="搜索模型名" className="w-full sm:w-56" value={model}
        onChange={(event) => { setModel(event.target.value); setPage(0); }} />
    </div> : null}
    {shown.length ? <ol className="mt-4 divide-y border-y">
      {shown.map((change, index) => (
        <li key={change.site_id + ":" + change.at + ":" + index} className="relative py-3.5 pl-5">
          <span aria-hidden="true" className="absolute left-1 top-5 size-1.5 rounded-full bg-primary" />
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <Badge variant="outline">{changeLabels[change.kind]}</Badge>
            <span className="text-sm font-medium">{change.site_label}</span>
            {change.model ? <span className="break-all font-data text-xs">{change.model}</span> : null}
            <time dateTime={change.at} className="font-data text-xs text-muted-foreground sm:ml-auto">{pricingTime(change.at)}</time>
          </div>
          <div className="mt-1.5 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm">
            {change.before ? <span className="break-words text-muted-foreground">{change.before}</span> : null}
            {change.before && change.after ? <ArrowRight className="size-3.5 self-center text-muted-foreground" aria-label="变为" /> : null}
            {change.after ? <span className="break-words">{change.after}</span> : null}
          </div>
          {change.groups?.length || change.has_long_context ? <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            {change.groups?.length ? <span>分组 {change.groups.join("、")}</span> : null}
            {change.has_long_context ? <Badge variant="secondary" className="text-primary">长上下文计费</Badge> : null}
          </div> : null}
        </li>
      ))}
    </ol> : <EmptyState message={changes.length ? "没有匹配的价格变动" : "暂无价格变动记录"} />}
    {pages > 1 ? <div className="mt-3 flex items-center justify-between gap-2">
      <span className="text-xs text-muted-foreground">{filtered.length} 条变动 · 第 {activePage + 1} / {pages} 页</span>
      <div className="flex gap-1">
        <Button size="icon" variant="ghost" aria-label="上一页变动" disabled={activePage === 0} onClick={() => setPage(activePage - 1)}><ChevronLeft /></Button>
        <Button size="icon" variant="ghost" aria-label="下一页变动" disabled={activePage + 1 >= pages} onClick={() => setPage(activePage + 1)}><ChevronRight /></Button>
      </div>
    </div> : null}
  </section>;
}
