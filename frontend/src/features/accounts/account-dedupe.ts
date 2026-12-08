import type { SiteAccount } from "@/types";
import { siteAccountIdentity } from "@/shared/lib/site-system";

import { sessionDaysLeft } from "@/features/accounts/account-format";

export function planDedupe(accounts: readonly SiteAccount[]): { removals: SiteAccount[]; next: SiteAccount[] } {
  const keep = new Map<string, number>();
  const removals = new Set<number>();
  for (const [index, account] of accounts.entries()) {
    const identity = siteAccountIdentity(account);
    if (!identity) continue;
    const auth = account.auth ?? "token";
    const key = `${auth}:${auth === "login" ? identity.toLowerCase() : identity}`;
    const previous = keep.get(key);
    if (previous === undefined) {
      keep.set(key, index);
    } else if (auth === "cookie" && (sessionDaysLeft(account.cookies?.session) ?? -1) > (sessionDaysLeft(accounts[previous].cookies?.session) ?? -1)) {
      keep.set(key, index);
      removals.add(previous);
    } else {
      removals.add(index);
    }
  }

  return {
    removals: accounts.filter((_, index) => removals.has(index)),
    next: accounts.filter((_, index) => !removals.has(index)),
  };
}
