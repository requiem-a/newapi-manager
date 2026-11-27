/** Hubway's extension is an explicit selection, never inferred for other Sub2API sites. */
export const hubwayPreset = {
  id: "hubway", label: "Hubway", domain: "https://hubway.cc", system: "sub2api" as const,
  checkin_provider: "hubway", checkin_url: "https://hubway.cc/daily-benefits", checkin_mode: "auto" as const,
  auto_checkin: false, use_proxy: false, concurrency: 1,
};
