import type { KeyAccountKeys, KeyMutationResponse } from "@/types";

export type KeyMutationOutcome = "confirmed" | "rejected" | "unknown";

export interface InterpretedKeyMutation {
  outcome: KeyMutationOutcome;
  refreshedAccount?: KeyAccountKeys;
  warning?: string;
}

export function interpretKeyMutation(result: KeyMutationResponse): InterpretedKeyMutation {
  const outcome = result.outcome ?? "confirmed";
  const refreshedAccount = outcome !== "rejected" && result.account.success ? result.account : undefined;
  const warning = result.warning ?? (
    outcome === "confirmed" && !result.account.success
      ? "已确认创建，但列表刷新失败。可刷新列表，暂不重复创建。"
      : undefined
  );

  return { outcome, refreshedAccount, warning };
}
