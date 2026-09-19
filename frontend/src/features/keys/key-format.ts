import type { KeyAccountKeys } from "@/types";

export type CopyFormat = "key" | "named" | "json";

/** 不完整的密钥不能用于请求，复制时跳过并计数。JSON 必须能被直接解析。 */
export function buildKeyText(accounts: KeyAccountKeys[], format: CopyFormat): { text: string; count: number; skipped: number } {
  const rows: { account: string; name: string; key: string }[] = [];
  let skipped = 0;
  for (const account of accounts) {
    if (!account.success) continue;
    for (const key of account.keys) {
      if (key.masked || !key.key) {
        skipped += 1;
        continue;
      }
      rows.push({ account: account.name, name: key.name, key: key.key });
    }
  }
  const text = format === "json"
    ? JSON.stringify(rows, null, 2)
    : rows.map((row) => format === "named" ? `${row.account}｜${row.name}：${row.key}` : row.key).join("\n");
  return { text, count: rows.length, skipped };
}
