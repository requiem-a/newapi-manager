import { apiGet, apiPost } from "@/shared/api/client";
import type { PriceMonitorSettings, PriceMonitorStatus } from "./pricing-monitor";

export const pricingMonitorKey = ["pricing-monitor"] as const;

export async function fetchPricingMonitor(signal?: AbortSignal) {
  const { data } = await apiGet<{ data: PriceMonitorStatus }>("/pricing/monitor", { signal });
  return data;
}

export function savePricingMonitorSettings(settings: PriceMonitorSettings) {
  return apiPost("/pricing/monitor/settings", settings);
}

export function runPricingMonitor() {
  return apiPost("/pricing/monitor/run", {});
}

export function setSitePriceMonitor(site_id: string, enabled: boolean) {
  return apiPost("/pricing/monitor/site", { site_id, enabled });
}
