import type { NewapiSite, SiteTier } from "@/types";

/** 分组顺序：公益在前，付费在后（新增分区时同步改这里和 TIER_LABEL） */
export const SITE_TIERS: readonly SiteTier[] = ["public", "paid"] as const;

export const TIER_LABEL: Record<SiteTier, string> = {
  public: "公益",
  paid: "付费",
};

/** 站点卡片 / 分区标题用的完整名字 */
export const TIER_SITE_LABEL: Record<SiteTier, string> = {
  public: "公益站",
  paid: "付费站",
};

export const TIER_DESCRIPTION: Record<SiteTier, string> = {
  public: "免费发放额度的站点，额度归零不心疼，但签到断了就没了",
  paid: "自己充钱买的额度，按剩余天数盯紧一点",
};

export type TierOf = (provider: string) => SiteTier;

export function makeTierOf(sites: readonly NewapiSite[]): TierOf {
  const byId = new Map(sites.map((site) => [site.id, site.tier]));
  return (provider) => byId.get(provider) ?? "public";
}

/** 兜底解析器：还没拿到站点清单时用它，全按公益算，避免图表闪成两段 */
export const defaultTierOf: TierOf = () => "public";

/**
 * Tailwind v4 的类名扫描是纯文本匹配，运行时拼字符串（`text-tier-${tier}`）不会生成 CSS。
 * 所以下面两张表必须写成字面量，调用方只许按下标查表——同 shared/lib/site-color.ts 的约束。
 */
const TIER_TEXT_CLASSES: Record<SiteTier, string> = {
  public: "text-tier-public",
  paid: "text-tier-paid",
};

const TIER_DOT_CLASSES: Record<SiteTier, string> = {
  public: "inline-block size-2 rounded-full bg-tier-public",
  paid: "inline-block size-2 rounded-full bg-tier-paid",
};

export function tierTextClass(tier: SiteTier): string {
  return TIER_TEXT_CLASSES[tier];
}

export function tierDotClass(tier: SiteTier): string {
  return TIER_DOT_CLASSES[tier];
}
