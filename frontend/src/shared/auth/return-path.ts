export function loginReturnPath(state: unknown): string {
  const from = typeof state === "object" && state !== null && "from" in state ? state.from : null;
  if (typeof from !== "string" || !from.startsWith("/") || from.startsWith("//") || from.includes("\\") || [...from].some((char) => char.charCodeAt(0) <= 32)) return "/sites";
  const path = from.split(/[?#]/, 1)[0];
  return ["/sites", "/accounts", "/checkin", "/pricing", "/keys", "/usage", "/settings", "/dashboard"].includes(path) ? from : "/sites";
}
