import type { ApiKey, KeyGroupOption, KeySystem } from "@/types";

const GROUP_OPTION_PREFIX = "group:";

export function groupOptionValue(group: KeyGroupOption): string {
  const value = group.system === "newapi" ? group.value : String(group.group_id);
  return `${GROUP_OPTION_PREFIX}${encodeURIComponent(value)}`;
}

export function groupOptionLabel(group: KeyGroupOption): string {
  if (group.system === "newapi") {
    const details = [group.name, group.value === group.name ? "" : group.value];
    if (group.ratio !== undefined) details.push(`倍率 ${group.ratio === "auto" ? "自动" : group.ratio}`);
    return details.filter(Boolean).join(" · ");
  }

  const details = [group.name, `ID ${group.group_id}`, group.platform ?? ""];
  return details.filter(Boolean).join(" · ");
}

export function noGroupValue(system: KeySystem): string {
  return system === "newapi" ? "__inherit_account_group__" : "__unbound_group__";
}

export function createGroupFields(system: KeySystem, selection: string): { group?: string; group_id?: number } {
  if (selection === noGroupValue(system)) {
    return system === "newapi" ? { group: "" } : {};
  }
  if (!selection.startsWith(GROUP_OPTION_PREFIX)) return {};

  let value: string;
  try {
    value = decodeURIComponent(selection.slice(GROUP_OPTION_PREFIX.length));
  } catch {
    return {};
  }

  if (system === "newapi") return { group: value };
  const groupId = Number(value);
  return Number.isSafeInteger(groupId) && groupId > 0 ? { group_id: groupId } : {};
}

type KeyGroupFields = Pick<ApiKey, "group" | "group_key" | "group_id" | "group_name">;

export function keyGroupLabel(key: KeyGroupFields, system?: KeySystem): string | undefined {
  if (key.group_id === null) {
    return "不绑定分组";
  }
  if (key.group_key === "") {
    return "继承账号分组";
  }

  const identifier = key.group_id !== undefined && key.group_id !== null
    ? `ID ${key.group_id}`
    : key.group_key || key.group;
  const name = key.group_name || (system === "sub2api" ? key.group : "");
  if (name && identifier && name !== identifier) return `${name} · ${identifier}`;
  if (name) return name;
  if (identifier) return `分组 ${identifier}`;
  return undefined;
}
