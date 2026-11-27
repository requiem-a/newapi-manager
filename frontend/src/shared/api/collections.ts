export function responseCollection<T>(value: T[], fields: readonly string[]): T[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== "object" || item === null || fields.some((field) => typeof Reflect.get(item, field) !== "string"))) {
    throw new Error("服务器列表响应格式异常，请重试");
  }
  return value;
}
