import type { QueryResult } from "@/types";

export interface BalanceTarget {
  ref: string;
  providerId: string;
  keyPrefix: string;
  name: string;
  disabled?: boolean;
}

export async function queryBalanceTargets(
  rows: readonly BalanceTarget[],
  selected: ReadonlySet<string> | undefined,
  request: (targets: BalanceTarget[]) => Promise<QueryResult[]>,
): Promise<Record<string, QueryResult>> {
  const groups = new Map<string, BalanceTarget[]>();
  for (const row of rows) {
    if (row.disabled || (selected && !selected.has(row.ref))) continue;
    const group = groups.get(row.providerId) ?? [];
    group.push(row);
    groups.set(row.providerId, group);
  }
  const out: Record<string, QueryResult> = {};
  await Promise.all([...groups.values()].map(async (targets) => {
    let results: QueryResult[];
    let error = "上游没有返回该账号的查询结果";
    try {
      results = await request(targets);
      if (!Array.isArray(results)) throw new Error("余额响应格式异常");
    } catch (cause) {
      results = [];
      error = cause instanceof Error ? cause.message : "余额查询失败";
    }
    for (const row of targets) {
      const result = results.find((item) => item?.name === row.name);
      out[`${row.keyPrefix}:${row.name}`] = result ?? { name: row.name, success: false, error };
    }
  }));
  return out;
}
