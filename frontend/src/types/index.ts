/**
 * 全项目类型的单一事实来源，逐项对照 balance_server.py 的真实响应整理，
 * 不是从 OpenAPI/pydantic 自动生成——后端多数端点直接返回字面量 dict，没有 schema。
 *
 * 字段名与后端 JSON 保持一致的 snake_case（不做驼峰转换），因为 shared/api/client.ts
 * 是不做字段映射的薄封装：TS 类型描述的就是网络上跑的原始形状。
 *
 * 所有类型都是「剥离 `{success:...}` 信封之后」的形状，即 apiGet/apiPost 的返回值类型。
 * 例外是 MonitorStatus——它对应的端点本来就不带 success 信封。
 */

// ─────────────────────────────────────────────────────────────────────────
// 账号：四种子类型，与 `_ref` 协议的 token/cookie/login/site 一一对应
// （寻址协议本身见 shared/lib/account-ref.ts）
// ─────────────────────────────────────────────────────────────────────────

/** AnyRouter session cookie 账号（GET/POST /api/config 的 accounts 字段） */
export interface CookieAccount {
  name: string;
  /** 实际只读写 `session` 一个键，但源结构是任意字典，原样保留 */
  cookies: Record<string, string>;
  api_user: string;
  /** 已删除站点的 JSON 账号保留来源，重新注册后可恢复归属。 */
  provider?: string;
  auth?: "cookie";
  disabled?: boolean;
}

/** AnyRouter access_token 账号（GET/POST /api/token/accounts） */
export interface TokenAccount {
  name: string;
  access_token: string;
  user_id: string;
  /**
   * 默认 'anyrouter'。可视化↔JSON 双模式里，若这个值命中某个已注册站点 id，
   * 该条目在 JSON 视图会被前端归入那个站点而非 AnyRouter 桶（见 frontend-contract.md 「关键交互行为」）。
   */
  provider: string;
  auth?: "token";
  disabled?: boolean;
}

/** AgentRouter 账号密码账号（GET/POST /api/login-accounts/accounts） */
export interface LoginAccount {
  name: string;
  username: string;
  password: string;
  disabled?: boolean;
}

/** 站点账号（GET/POST /api/site/{id}/accounts），凭据按上游系统与认证方式区分。 */
export interface SiteAccount {
  name: string;
  auth?: "token" | "cookie" | "session" | "password";
  access_token?: string;
  upstream_session_token?: string;
  upstream_refresh_token?: string;
  /** Upstream session expiry as Unix seconds, when known. */
  upstream_session_expires_at?: number;
  email?: string;
  password?: string;
  user_id?: string;
  cookies?: Record<string, string> | null;
  api_user?: string | null;
  /** 禁用：不参与余额查询、签到、健康检查与总览统计 */
  disabled?: boolean;
}

export type Account = CookieAccount | TokenAccount | LoginAccount | SiteAccount;

/** GET 账号列表类端点与其对应 POST 保存端点共享的 `{accounts:[...]}` 信封内容 */
export interface AccountsListPayload<T> {
  accounts: T[];
}

// ─────────────────────────────────────────────────────────────────────────
// 健康态：只在前端推导，后端没有任何对应字段
// ─────────────────────────────────────────────────────────────────────────

/**
 * 站点 / 账号存活状态，由一次余额查询的结果推导（见 shared/lib/site-health.ts）。
 * 刻意不放进 QueryResult：它是展示层的推导结论，不是网络上的形状。
 */
export type SiteHealth = "healthy" | "warning" | "error" | "unknown";

// ─────────────────────────────────────────────────────────────────────────
// 站点注册表：GET/POST /api/sites、POST /api/sites/probe
// ─────────────────────────────────────────────────────────────────────────

/**
 * 站点分区：`public` = 公益站（免费发额度），`paid` = 付费站（自己充钱）。
 * 后端 `NewapiSite.tier` 是 `Literal['public','paid']`，非法值在保存时就会被 pydantic 拒绝。
 */
export type SiteTier = "public" | "paid";
export type SiteSystem = "newapi" | "sub2api";

/** 一个 new-api 同构站点的完整配置（model_dump() 总是补全全部字段） */
export interface NewapiSite {
  /** 决定接口路径 /api/site/{id}/... 与数据文件名，创建后不应再改 */
  id: string;
  system?: SiteSystem;
  checkin_provider?: string;
  checkin_mode?: "auto" | "server" | "browser";
  checkin_script_version?: string;
  checkin_url?: string;
  checkin_notes?: string;
  label: string;
  domain: string;
  /**
   * 遗留字段：旧前端用它取 Tailwind 主题色。本次重构改用哈希得来的
   * --site-N token（见 shared/lib/site-color.ts），仅为与后端往返一致而保留。
   */
  accent: string;
  /** 分区，决定额度算进公益还是付费那条曲线 */
  tier: SiteTier;
  user_info_path: string;
  sign_in_path: string;
  status_path: string;
  api_user_key: string;
  quota_per_unit: number;
  concurrency: number;
  auto_checkin: boolean;
  /** false = 直连；站点在 Cloudflare 后直连 403 时应保持 true（走 HTTPS_PROXY 指定的本地代理） */
  use_proxy: boolean;
  /** 禁用整站：其下账号随之全部跳过，与逐账号禁用等价 */
  disabled: boolean;
  accounts_file: string;
  state_file: string;
}

/** POST /api/sites 的写入体：只有 id/label/domain 是 pydantic 必填，其余字段有默认值 */
export type NewapiSiteInput = Pick<NewapiSite, "id" | "label" | "domain"> & Partial<Omit<NewapiSite, "id" | "label" | "domain">>;

export interface SitesResponse {
  sites: NewapiSite[];
}

/** POST /api/sites/probe 探测结果 */
export interface SiteProbeInfo {
  system?: SiteSystem;
  checkin_discovery?: {
    state: "found" | "not_found" | "unknown";
    provider: "newapi" | "manual" | "none";
    url?: string;
    source: "status" | "custom_menu_items";
    message: string;
  };
  version: string;
  system_name: string;
  checkin_enabled: boolean;
  turnstile_check: boolean;
  quota_per_unit: number;
}

export interface SiteProbeResponse {
  info: SiteProbeInfo;
}

/** GET /api/site/{id}/turnstile */
export interface TurnstileStatus {
  checkin_captcha_enabled?: boolean;
  enabled: boolean;
  site_key: string;
  probed: boolean;
}

export interface SiteTurnstileResponse {
  turnstile: TurnstileStatus;
}

// ─────────────────────────────────────────────────────────────────────────
// 保存的配置：GET/POST /api/config —— 后端不做 schema 校验，形状由前端约定
// ─────────────────────────────────────────────────────────────────────────

/** 不含密码，可安全落盘；SMTP 密码只在 /api/monitor/start 请求体里临时携带 */
export interface SavedEmailConfig {
  smtp_server: string;
  smtp_port: number;
  email_user: string;
  email_to: string;
}

export interface SavedMonitorPreferences {
  interval: number;
  threshold: number;
}

/** 前端固定读写这个形状；后端 POST /api/config 接受任意 dict，不做校验 */
export interface SavedConfig {
  accounts: CookieAccount[];
  email: SavedEmailConfig;
  monitor: SavedMonitorPreferences;
}

export interface SavedConfigResponse {
  data: SavedConfig | null;
}

// ─────────────────────────────────────────────────────────────────────────
// 余额查询：POST /api/query、/api/token/query、/api/site/{id}/query、
// GET /api/login-accounts/balances —— 四个端点响应形状完全一致
// ─────────────────────────────────────────────────────────────────────────

/** 上游请求被拦截的三种归类，见 anyrouter_block_reason() / agentrouter_block_reason() */
export type BlockedReason = "ratelimit" | "http" | "challenge";

export interface QueryResultSuccess {
  name: string;
  success: true;
  quota: number;
  used: number;
  username: string;
}

export interface QueryResultFailure {
  name: string;
  success: false;
  error: string;
  blocked?: BlockedReason;
  /** 后端规范化失败原因：token 失效 / 被限流 / 站点不通 等，见 site-health.ts 的 reasonLabel */
  reason?: QueryFailureReason;
}

/** 后端 _classify_query_error 的分类，给用户看的一句人话而不是 HTTP 状态码 */
export type QueryFailureReason = "auth_rejected" | "rate_limited" | "site_down" | "api_error" | "unknown";

export type QueryResult = QueryResultSuccess | QueryResultFailure;

// ─────────────────────────────────────────────────────────────────────────
// 上次查询结论：GET /api/sites/health
// 后端只存事实（时间 / 出口 / 逐账号结果），健康颜色仍由 site-health.ts 推导。
// 刷新页面后站点页/账号页据此种子出「上次检查时间 + 上次结论」（BUG#1）。
// ─────────────────────────────────────────────────────────────────────────

/** 健康记录里逐账号的结果（字段子集，只有推导健康态需要的字段） */
export interface HealthRecordResult {
  name: string;
  success: boolean;
  error?: string | null;
  reason?: QueryFailureReason | null;
  quota?: number | null;
  used?: number | null;
}

export interface SiteHealthRecord {
  /** 本次查询完成时间（后端 'YYYY-MM-DD HH:MM:SS'） */
  time: string;
  /** 查询时的出口模式：与当前 use_proxy 不符时旧结论应作废 */
  use_proxy: boolean;
  /** 查询是否仍在进行中（前端据此显示进度） */
  running?: boolean;
  /** 本轮应查的账号总数（含被跳过的禁用账号之外的全部） */
  total?: number;
  results: HealthRecordResult[];
  /** 整站级失败原因（站点已禁用 / 无账号 / 重名被拒），与逐账号失败区分开 */
  error?: string | null;
}

/** GET /api/sites/health 的返回 */
export interface SitesHealthResponse {
  health: Record<string, SiteHealthRecord>;
}

export interface QuerySummary {
  total_quota: number;
  total_used: number;
  account_count: number;
  success_count: number;
}

export interface QueryResponse {
  results: QueryResult[];
  summary: QuerySummary;
}

// ─────────────────────────────────────────────────────────────────────────
// 签到：批量签到结果（/api/checkin、/api/token/checkin）
// ─────────────────────────────────────────────────────────────────────────

export interface CheckinResultSuccess {
  name: string;
  success: true;
  message: string;
  already_signed: boolean;
}

export interface CheckinResultFailure {
  status?: "failed" | "manual";
  name: string;
  success: false;
  message: string;
  blocked?: BlockedReason;
}

export type CheckinResult = CheckinResultSuccess | CheckinResultFailure;

export interface CheckinSummary {
  total: number;
  success: number;
  new_signed: number;
}

export interface CheckinResponse {
  results: CheckinResult[];
  summary: CheckinSummary;
}

// ─────────────────────────────────────────────────────────────────────────
// 签到调度状态：三条独立状态机（AnyRouter cookie / AgentRouter / 各 new-api 站点）
// 共用同一套 _checkin_status_payload 形状，字段并集见下，用可选字段区分差异来源
// ─────────────────────────────────────────────────────────────────────────

/** manual = 站点开了 Turnstile，服务器端无法代签，需到签到中心走浏览器验证。不是失败 */
export type CheckinAccountRunStatus = "pending" | "signed" | "already" | "failed" | "manual";

export interface CheckinAccountStatus {
  name: string;
  status: CheckinAccountRunStatus;
  message: string;
  time: string | null;
  /** 仅 AgentRouter（login-accounts）的状态携带，登录响应顺带取到的余额 */
  quota?: number | null;
  used?: number | null;
}

export interface CheckinLogEntry {
  time: string;
  message: string;
}

export type CheckinTrigger = "manual" | "auto" | "fast" | "browser" | null;

export interface CheckinState {
  /** 仅通用 new-api 站点的状态携带 */
  site_id?: string;
  running: boolean;
  date: string | null;
  trigger: CheckinTrigger;
  /** 仅 AgentRouter（login-accounts）携带：一键全签 fast / 缓慢模式 slow，默认 slow */
  mode?: "fast" | "slow";
  started_at: string | null;
  finished_at: string | null;
  total: number;
  done: number;
  signed: number;
  failed: number;
  /** 仅开了 Turnstile 的 new-api 站点携带：需浏览器验证的账号数 */
  manual?: number;
  /** 仅 AgentRouter 缓慢模式携带：当前正在签到的账号名 */
  current?: string | null;
  /** 仅 AgentRouter 缓慢模式携带：下一个账号预计签到时间 */
  next_at?: string | null;
  accounts: CheckinAccountStatus[];
  logs: CheckinLogEntry[];
}

export interface CheckinStatusResponse {
  status: CheckinState;
}

export interface CheckinStartResponse {
  message: string;
  status: CheckinState;
}

/** POST /api/login-accounts/checkin/fast */
export interface CheckinFastSummary {
  total: number;
  new_signed: number;
  already: number;
  failed: number;
  aborted: boolean;
}

export interface CheckinFastResponse {
  summary: CheckinFastSummary;
  status: CheckinState;
}

/** GET /api/site/{id}/checkin/info —— 只读签到状态与奖励区间，不触发签到 */
export interface CheckinInfoAccountSuccess {
  name: string;
  success: true;
  enabled: boolean | null;
  min_reward: number;
  max_reward: number;
  checked_in_today: boolean | null;
  total_checkins: number | null;
  total_reward: number;
}

export interface CheckinInfoAccountFailure {
  name: string;
  success: false;
  error: string;
}

export type CheckinInfoAccount = CheckinInfoAccountSuccess | CheckinInfoAccountFailure;

export interface SiteCheckinInfoResponse {
  accounts: CheckinInfoAccount[];
}

/** POST /api/site/{id}/checkin/sync —— 浏览器脚本跑完后核对真实签到状态 */
export interface SiteSyncResult {
  name: string;
  auth?: "token" | "cookie";
  /** 稳定账号身份；name 只是展示字段，允许旧响应缺省以兼容已有服务端。 */
  user_id?: string;
  /**
   * true = 当天同一身份已确认成功（POST 成功或 GET 已签）。
   * false = 未签到或核对失败；verified 表示本次 GET 是否返回明确状态。
   */
  success: boolean;
  verified?: boolean;
  status?: CheckinAccountRunStatus;
  message: string;
  already_signed?: boolean;
  total_checkins?: number;
  quota?: number | null;
  used?: number | null;
}

export interface SiteSyncResponse {
  results: SiteSyncResult[];
  checked_in: number;
  total: number;
  status: CheckinState;
}

// ─────────────────────────────────────────────────────────────────────────
// 自动签到开关：GET/POST /api/checkin/settings
// ─────────────────────────────────────────────────────────────────────────

export interface CheckinSettings {
  anyrouter_auto: boolean;
  agentrouter_auto: boolean;
  /** 缓慢签到模式：账号间隔下限/上限（分钟） */
  agentrouter_gap_min: number;
  agentrouter_gap_max: number;
  /** 每个 new-api 站点会合成一个 `<site_id>_auto` 开关，键名动态 */
  [siteAutoKey: string]: boolean | number;
}

export interface CheckinSettingsResponse {
  settings: CheckinSettings;
}

// ─────────────────────────────────────────────────────────────────────────
// AnyRouter cookie 续期与状态：POST /api/anyrouter/renew、GET .../cookie-status
// ─────────────────────────────────────────────────────────────────────────

export interface RenewResultSuccess {
  name: string;
  success: true;
  message: string;
  expires_at: string | null;
  days_left: number | null;
}

export interface RenewResultFailure {
  name: string;
  success: false;
  message: string;
  blocked?: BlockedReason;
  /** 站点限流触发后，本轮中止时批量跳过的账号会带这个标记 */
  skipped?: true;
}

export type RenewResult = RenewResultSuccess | RenewResultFailure;

export interface RenewSummary {
  total: number;
  renewed: number;
  failed: number;
  skipped: number;
}

export interface RenewResponse {
  results: RenewResult[];
  summary: RenewSummary;
  /** 仅撞上站点限流中止时出现 */
  notice?: string;
}

/** GET /api/anyrouter/cookie-status（⛔ 现状缺口：前端目前改本地解码算剩余天数，未接这个端点） */
export interface CookieStatusAccount {
  name: string;
  api_user: string;
  expires_at: string | null;
  days_left: number | null;
}

export interface CookieStatusResponse {
  accounts: CookieStatusAccount[];
}

// ─────────────────────────────────────────────────────────────────────────
// 密钥管理：POST /api/keys/list、/api/keys/create、/api/keys/delete
// ─────────────────────────────────────────────────────────────────────────

/** 一个 new-api token 的展示字段（额度已按站点 quota_per_unit 换算成美元） */
export interface ApiKey {
  id: number;
  name: string;
  key: string;
  /** true 表示 key 仍是脱敏值（形如 `sk-xxx***xxx`），需要看 warning 了解取全量失败的原因 */
  masked: boolean;
  /** new-api 的 token 状态码（1 启用等，具体枚举以站点自身前端为准，这里不强行编码） */
  status: number;
  unlimited_quota: boolean;
  remain_quota: number;
  used_quota: number;
  expired_time: number | null;
  created_time: number | null;
  accessed_time: number | null;
  group: string;
  group_key?: string;
  group_id?: number | null;
  group_name?: string;
  model_limits_enabled: boolean;
  model_limits: string;
  allow_ips: string;
}

interface KeyAccountKeysBase {
  ref: string;
  name: string;
  /** 展示用标签：'AnyRouter' / 'AgentRouter' / 站点的 label，不是机器可比较的 id */
  provider: string;
}

export interface KeyAccountKeysSuccess extends KeyAccountKeysBase {
  success: true;
  keys: ApiKey[];
  total: number;
  total_known?: boolean;
  truncated: boolean;
  /** 取全量密钥时限流等原因导致部分仍脱敏，会带这条提示；键可能整个不存在（见类型注释） */
  warning?: string | null;
  cached?: boolean;
  /** 命中缓存时的写入时刻（`time.time()` 秒级时间戳） */
  cached_at?: number;
}

export interface KeyAccountKeysFailure extends KeyAccountKeysBase {
  success: false;
  error: string;
}

export type KeyAccountKeys = KeyAccountKeysSuccess | KeyAccountKeysFailure;

export interface KeysListRequest {
  /** `_ref` 协议字符串数组，见 shared/lib/account-ref.ts */
  refs: string[];
  /** 绕过列表缓存强制重查；密钥很少变，默认走缓存 */
  refresh?: boolean;
}

export interface KeysListResponse {
  accounts: KeyAccountKeys[];
}

export type KeySystem = SiteSystem;

export type KeyGroupOption =
  | {
      system: "newapi";
      value: string;
      name: string;
      description?: string;
      ratio?: number | "auto";
      selectable: boolean;
      disabled_reason?: string;
    }
  | {
      system: "sub2api";
      value: string;
      group_id: number;
      name: string;
      description?: string;
      platform?: string;
      rate_multiplier?: number;
      subscription_type?: string;
      selectable: boolean;
      disabled_reason?: string;
    };

export interface KeyGroupsRequest {
  expected_name?: string;
  expected_identity?: string;
  ref: string;
  refresh?: boolean;
}

/** Successful response after the local success envelope has been unwrapped. */
export interface KeyGroupsResult {
  account_binding: string;
  ref: string;
  system: KeySystem;
  state: "available" | "empty" | "unsupported";
  groups: KeyGroupOption[];
  cached?: boolean;
  fetched_at?: number;
  warning?: string;
}

export interface CreateKeyRequest {
  account_binding?: string;
  ref: string;
  name: string;
  /** 默认 true（不限额度）；为 false 时 remain_quota 才生效 */
  unlimited_quota?: boolean;
  /** 美元；后端会按账号所属站点的 quota_per_unit 换算成上游原始额度 */
  remain_quota?: number;
  /** unix 秒；-1 表示永不过期 */
  expired_time?: number;
  group?: string;
  group_id?: number | null;
  operation_id?: string;
}

export interface DeleteKeyRequest {
  ref: string;
  id: number;
}

/** `outcome` reports the mutation result; `account.success` reports list-refresh status. */
export interface KeyMutationResponse {
  account: KeyAccountKeys;
  operation_id?: string;
  outcome?: "confirmed" | "rejected" | "unknown";
  warning?: string;
}

// ─────────────────────────────────────────────────────────────────────────
// 监控：POST /api/monitor/start、/stop，GET /api/monitor/status
// ⚠️ MonitorStatus 对应的端点是全项目唯一不带 `{success:...}` 外层包装的响应
// ─────────────────────────────────────────────────────────────────────────

export interface MonitorEmailConfig extends SavedEmailConfig {
  /** SMTP 密码，只在这个请求体里临时携带，不会被 /api/config 持久化 */
  email_pass: string;
}

export interface MonitorStartRequest {
  accounts: CookieAccount[];
  email: MonitorEmailConfig;
  /** 默认 6 */
  interval_hours?: number;
  /** 默认 10（美元） */
  threshold?: number;
}

export interface MonitorConfig {
  interval_hours: number;
  threshold: number;
  account_count: number;
  email_to: string;
}

export interface MonitorLogEntry {
  time: string;
  message: string;
}

/** GET /api/monitor/status 的原始响应——没有 success 信封，apiGet 会原样透传整个 payload */
export interface MonitorStatus {
  running: boolean;
  config: MonitorConfig | null;
  last_check: string | null;
  next_check: string | null;
  alerted_accounts: string[];
  logs: MonitorLogEntry[];
}

// ─────────────────────────────────────────────────────────────────────────
// 用量统计：GET /api/usage/today、/api/usage/history
// ─────────────────────────────────────────────────────────────────────────

export interface UsageEntry {
  /** 当前已用量（美元） */
  used: number;
  /** 当前总额度（美元） */
  quota: number;
  /** 当天第一次记录到的已用量，即今日用量的基线，写入后当天不再变动 */
  /** 老快照可能缺失该字段；前端应回退到 used。 */
  used0?: number;
  /** 快照写入时的站点分区；老快照缺失时回退到当前站点配置。 */
  tier?: SiteTier;
}

/** 一天的用量快照：key 是 `usage_key(provider, name)` 拼出的 "provider:账号名" */
export type UsageDayMap = Record<string, UsageEntry>;

/** GET /api/usage/today —— 今日用量 = 前端拿到的实时 quota/used 减去这里的基线 */
export interface UsageBaseline {
  date: string;
  /** key 同 UsageDayMap，value 是当天基线 used0 */
  baseline: Record<string, number>;
}

/** GET /api/usage/history —— 最近 90 天，key 是 YYYY-MM-DD */
export interface UsageHistory {
  history: Record<string, UsageDayMap>;
}
