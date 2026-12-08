export interface PriceValues {
  input: number | null; output: number | null; cache_read: number | null;
  cache_write: number | null; cache_write_1h: number | null;
  image_input: number | null; image_output: number | null;
  audio_input: number | null; audio_output: number | null; per_request: number | null;
}
export interface PriceRow { label: string; base: PriceValues; price: PriceValues; multiplier: number | null }
export interface PricingTier {
  min_tokens: number | null;
  max_tokens: number | null;
  base: PriceValues;
  input_multiplier?: number;
  output_multiplier?: number;
  cache_read_multiplier?: number;
  cache_write_multiplier?: number;
}
export interface PriceModel {
  name: string;
  unit: string;
  base: PriceValues;
  has_long_context: boolean;
  long_context_mode?: "" | "marginal" | "whole_tier" | "dynamic";
  tiers?: PricingTier[];
  notes: string[];
  rows: PriceRow[];
}
export interface PriceGroup {
  id: string;
  name: string;
  description: string;
  default_multiplier: number | null;
  user_multiplier: number | null;
  multiplier: number | null;
  peak_summary?: string;
  notes: string[];
  models: PriceModel[];
}
export interface SitePricing { groups: PriceGroup[]; source: string; scope: "public" | "account"; fetched_at: string; warnings: string[] }

export function formatPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 12 }).format(value);
}
export function formatMultiplier(value: number | null | undefined): string {
  return value == null ? "—" : `${formatPrice(value)}×`;
}
export const priceUnit = (unit: string) => ({ million_tokens: "USD / 百万 token", request: "USD / 次", image: "USD / 张", custom: "特殊计费" })[unit] ?? "未提供单位";
export function filterPriceRows(pricing: SitePricing | undefined, group: string, search: string) {
  const query = search.trim().toLowerCase();
  return (pricing?.groups ?? []).filter((item) => group === "all" || item.id === group).flatMap((group) => group.models
    .filter((model) => !query || `${model.name} ${group.name}`.toLowerCase().includes(query))
    .flatMap((model) => model.rows.map((row, index) => ({ group, model, row, key: `${group.id}:${model.name}:${index}` }))));
}
