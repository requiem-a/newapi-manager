export interface AccountRef {
  siteId: string;
  index: number;
}

// The index locates an account in the current site list. It can change after an edit.
export function siteRef(siteId: string, index: number): string {
  return `site:${siteId}:${index}`;
}

export function parseAccountRef(ref: string): AccountRef | null {
  const [kind, siteId, rawIndex, extra] = ref.split(":");
  if (kind !== "site" || !siteId || !/^\d+$/.test(rawIndex ?? "") || extra !== undefined) return null;
  const index = Number(rawIndex);
  return Number.isSafeInteger(index) ? { siteId, index } : null;
}
