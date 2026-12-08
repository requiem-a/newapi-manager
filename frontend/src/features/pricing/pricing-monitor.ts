import type { SitePricing } from "@/features/sites/site-pricing";

export const changeLabels = {
  multiplier_changed: "倍率",
  model_added: "模型上架",
  model_removed: "模型下架",
  long_context_changed: "长上下文",
  price_changed: "调价",
} as const;

export type PriceChangeKind = keyof typeof changeLabels;

export interface PriceChange {
  at: string;
  site_id: string;
  site_label: string;
  kind: PriceChangeKind;
  model?: string;
  groups?: string[];
  has_long_context?: boolean;
  before?: string;
  after?: string;
}

export interface MonitoredSite {
  id: string;
  label: string;
  scope?: "public" | "account";
  checked_at?: string;
  error?: string;
  pricing?: SitePricing;
}

export interface PriceMonitorSettings {
  interval_hours: number;
  keywords: string[];
}

export interface PriceMonitorStatus extends PriceMonitorSettings {
  running: boolean;
  last_at?: string;
  next_at?: string;
  error?: string;
  sites: MonitoredSite[];
  changes: PriceChange[];
}

export function priceModelCounts(pricing: SitePricing) {
  const models = new Set<string>();
  const longContext = new Set<string>();
  for (const group of pricing.groups) {
    for (const model of group.models) {
      models.add(model.name);
      if (model.has_long_context) longContext.add(model.name);
    }
  }
  return { modelCount: models.size, longContextCount: longContext.size };
}

export function filterPriceChanges(changes: PriceChange[], site: string, kind: string, model: string) {
  const search = model.trim().toLowerCase();
  return changes.filter((change) => (!site || change.site_id === site) && (!kind || change.kind === kind) &&
    (!search || change.model?.toLowerCase().includes(search)));
}

export function parsePriceKeywords(text: string): string[] {
  return text.split(/[,，\r\n]+/).map((keyword) => keyword.trim()).filter(Boolean);
}

export function pricingTime(date: string): string {
  return new Date(date).toLocaleString("zh-CN", { hour12: false });
}
