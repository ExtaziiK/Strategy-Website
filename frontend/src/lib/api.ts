import type {
  AccountSnapshot,
  BotChartResponse,
  BotCreatePayload,
  BotEvent,
  BotMonitorResponse,
  BotOrder,
  BotRecord,
  BotStatusProbe,
  BotSwitchModePayload,
  BotTickResponse,
  HyperliquidNetwork,
  KillAllResponse,
  WalletsResponse,
} from "./bot-types";
import type {
  AuthConfig,
  AuthSessionResponse,
  ClaimLegacyResponse,
  ProfileUpdatePayload,
  UserProfile,
  WalletNonceResponse,
} from "./auth-types";
import type {
  MonteCarloRequest,
  MonteCarloSummary,
  OptimizeRequest,
  OptimizeResponse,
  PortfolioRequest,
  PortfolioResponse,
  WalkForwardRequest,
  WalkForwardResponse,
} from "./research-types";
import type { BacktestResponse, CoinSymbol, LiveNewsResponse, Strategy, StrategyConfig } from "./types";

const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

/** Where the session JWT lives. `localStorage`, so a signed-in tab survives a reload. */
export const AUTH_TOKEN_STORAGE_KEY = "hyperbacktest.auth-token";

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(AUTH_TOKEN_STORAGE_KEY) || null;
  } catch {
    return null; // private mode / storage disabled
  }
}

export function setAuthToken(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
    else window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** FastAPI errors: `detail` is a string, or a list of validation errors. */
function detailMessage(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { loc?: unknown[]; msg?: string };
    const where = (first.loc ?? [])
      .filter((part) => part !== "body" && part !== "config")
      .map((part) => (typeof part === "number" ? `#${part + 1}` : String(part).replace(/_/g, " ")))
      .join(" › ");
    const message = (first.msg ?? "Invalid value").replace(/^Value error, /, "");
    return where ? `${where}: ${message}` : message;
  }
  return null;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
  botToken?: string | null;
  /** Public endpoints that must work while a stale token is still in storage. */
  skipAuth?: boolean;
}

async function request<T>(
  path: string,
  { method = "GET", body, signal, timeoutMs = 20_000, botToken, skipAuth }: RequestOptions = {},
): Promise<T> {
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  if (signal?.aborted) forwardAbort();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  // Two independent credentials: the session identifies *who* you are, X-Bot-Token proves you hold
  // the server's BOT_API_SECRET. They answer different questions, so neither may overwrite the
  // other — an admin can be signed in and present the secret at the same time.
  if (botToken && botToken.trim()) headers["X-Bot-Token"] = botToken.trim();
  if (!skipAuth) {
    const session = getAuthToken();
    if (session) headers.Authorization = `Bearer ${session}`;
  }

  try {
    let res: Response;
    try {
      res = await fetch(`${API_URL}${path}`, {
        method,
        // Avoid setting headers on simple GET/DELETE when none are needed (keeps CORS preflights minimal).
        headers: Object.keys(headers).length ? headers : undefined,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
      });
    } catch (err) {
      if (signal?.aborted) throw err;
      if (timedOut) throw new ApiError("The server took too long to respond. Try again in a moment.", 0);
      throw new ApiError("Can't reach the backtest server. Check that the backend is running.", 0);
    }
    if (!res.ok) {
      let message = `Request failed (HTTP ${res.status})`;
      try {
        message = detailMessage((await res.json())?.detail) ?? message;
      } catch {
        // not JSON
      }
      throw new ApiError(message, res.status);
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", forwardAbort);
  }
}

const path = (id: string) => `/strategies/${encodeURIComponent(id)}`;

export const api = {
  listStrategies: (signal?: AbortSignal) => request<Strategy[]>("/strategies/", { signal }),
  getStrategy: (id: string, signal?: AbortSignal) => request<Strategy>(path(id), { signal }),
  createStrategy: (name: string, config: StrategyConfig) =>
    request<Strategy>("/strategies/", { method: "POST", body: { name, config } }),
  updateStrategy: (id: string, name: string, config: StrategyConfig) =>
    request<Strategy>(path(id), { method: "PUT", body: { name, config } }),
  deleteStrategy: (id: string) => request<{ detail: string }>(path(id), { method: "DELETE" }),
  /** Long histories on a cold cache take a few seconds to download from Binance. */
  runBacktest: (params: { strategy_id: string } | { config: StrategyConfig }, signal?: AbortSignal) =>
    request<BacktestResponse>("/backtest/", { method: "POST", body: params, signal, timeoutMs: 180_000 }),
  /** Up to 100 backtests over one history; the candles are downloaded once, but it still takes a while. */
  optimize: (payload: OptimizeRequest, signal?: AbortSignal) =>
    request<OptimizeResponse>("/backtest/optimize", { method: "POST", body: payload, signal, timeoutMs: 180_000 }),
  /** Up to 250 backtests across the folds, plus one out-of-sample run each. */
  walkForward: (payload: WalkForwardRequest, signal?: AbortSignal) =>
    request<WalkForwardResponse>("/backtest/walk-forward", { method: "POST", body: payload, signal, timeoutMs: 180_000 }),
  /** One backtest per coin, run in parallel on the server, combined into one portfolio curve. */
  portfolio: (payload: PortfolioRequest, signal?: AbortSignal) =>
    request<PortfolioResponse>("/backtest/portfolio", { method: "POST", body: payload, signal, timeoutMs: 180_000 }),
  /** One backtest, then up to 2,000 re-sequencings of its trades in a single vectorised pass. */
  monteCarlo: (payload: MonteCarloRequest, signal?: AbortSignal) =>
    request<MonteCarloSummary>("/backtest/monte-carlo", { method: "POST", body: payload, signal, timeoutMs: 180_000 }),
  /** Live 24h crypto news sentiment pulse and scored breaking headlines. */
  getLiveNews: (coin?: string | null, limit = 25, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    if (coin && coin !== "ALL") params.set("coin", coin);
    params.set("limit", String(limit));
    return request<LiveNewsResponse>(`/news/?${params.toString()}`, { signal, skipAuth: true, timeoutMs: 25_000 });
  },
};

/**
 * Sign-in, profile and account linking.
 *
 * Everything that *establishes* a session is `skipAuth: true`: those routes are public, and sending
 * a stale `Authorization` header with them would only invite a confusing 401.
 */
export const authApi = {
  config: (signal?: AbortSignal) => request<AuthConfig>("/auth/config", { signal, skipAuth: true }),

  walletNonce: (address: string, origin?: string) =>
    request<WalletNonceResponse>("/auth/wallet/nonce", {
      method: "POST",
      body: { address, origin },
      skipAuth: true,
    }),
  walletVerify: (payload: { address: string; signature: string; nonce: string; wallet_label?: string | null }) =>
    request<AuthSessionResponse>("/auth/wallet/verify", { method: "POST", body: payload, skipAuth: true }),
  googleSignIn: (credential: string) =>
    request<AuthSessionResponse>("/auth/google", { method: "POST", body: { credential }, skipAuth: true }),

  me: (signal?: AbortSignal) => request<UserProfile>("/auth/me", { signal }),
  updateProfile: (patch: ProfileUpdatePayload) =>
    request<UserProfile>("/auth/profile", { method: "PATCH", body: patch }),

  linkWallet: (payload: { address: string; signature: string; nonce: string; wallet_label?: string | null }) =>
    request<UserProfile>("/auth/link/wallet", { method: "POST", body: payload }),
  linkGoogle: (credential: string) =>
    request<UserProfile>("/auth/link/google", { method: "POST", body: { credential } }),
  unlinkIdentity: (identityId: string) =>
    request<UserProfile>(`/auth/unlink/${encodeURIComponent(identityId)}`, { method: "DELETE" }),

  /** Takes ownership of every unowned strategy; BOT_API_SECRET is the operator's escape hatch. */
  claimLegacy: (botToken?: string | null) =>
    request<ClaimLegacyResponse>("/auth/claim-legacy", { method: "POST", botToken }),

  logout: () => request<{ detail: string }>("/auth/logout", { method: "POST" }),
  logoutAll: () => request<{ detail: string }>("/auth/logout-all", { method: "POST" }),
};

const botPath = (id: string, suffix = "") => `/bots/${encodeURIComponent(id)}${suffix}`;

export const botApi = {
  status: (botToken?: string | null, signal?: AbortSignal) =>
    request<BotStatusProbe>("/bots/status", { botToken, signal }),
  getWallets: (botToken: string | null, signal?: AbortSignal) =>
    request<WalletsResponse>("/bots/wallet", { botToken, signal }),
  saveWallet: (
    botToken: string | null,
    payload: { network: HyperliquidNetwork; account_address: string; api_private_key: string; confirm_mainnet: boolean },
  ) => request<WalletsResponse>("/bots/wallet", { method: "PUT", body: payload, botToken }),
  deleteWallet: (botToken: string | null, network: HyperliquidNetwork) =>
    request<WalletsResponse>(`/bots/wallet/${network}`, { method: "DELETE", botToken }),
  testWallet: (botToken: string | null, network: HyperliquidNetwork, coin: CoinSymbol = "BTC") =>
    request<AccountSnapshot>("/bots/wallet/test", { method: "POST", body: { network, coin }, botToken, timeoutMs: 25_000 }),

  listBots: (botToken: string | null, signal?: AbortSignal) =>
    request<BotRecord[]>("/bots/", { botToken, signal }),
  createBot: (botToken: string | null, payload: BotCreatePayload) =>
    request<BotRecord>("/bots/", { method: "POST", body: payload, botToken }),
  startBot: (botToken: string | null, id: string, confirmMainnet = false) =>
    request<BotRecord>(botPath(id, "/start"), { method: "POST", body: { confirm_mainnet: confirmMainnet }, botToken }),
  stopBot: (botToken: string | null, id: string, closePosition = false) =>
    request<BotRecord>(botPath(id, "/stop"), { method: "POST", body: { close_position: closePosition }, botToken }),
  updateBot: (botToken: string | null, id: string, patch: Record<string, unknown>) =>
    request<BotRecord>(botPath(id), { method: "PATCH", body: patch, botToken }),
  tickBot: (botToken: string | null, id: string) =>
    request<BotTickResponse>(botPath(id, "/tick"), { method: "POST", botToken, timeoutMs: 60_000 }),
  /** One click testnet <-> mainnet: flattens, switches, resets daily stats, restarts and syncs. */
  switchBotMode: (botToken: string | null, id: string, payload: BotSwitchModePayload) =>
    request<BotTickResponse>(botPath(id, "/switch-mode"), { method: "POST", body: payload, botToken, timeoutMs: 60_000 }),
  /** Read-only health/parity/progress snapshot — safe to poll from the dashboard. */
  getBotMonitor: (botToken: string | null, id: string, signal?: AbortSignal) =>
    request<BotMonitorResponse>(botPath(id, "/monitor"), { botToken, signal, timeoutMs: 45_000 }),
  /** Cached recent OHLCV + strategy overlays + protection levels + fills for the live bot card chart. */
  getBotChart: (
    botToken: string | null,
    id: string,
    options: { bars?: number; timeframe?: string; signal?: AbortSignal } = {},
  ) => {
    const params = new URLSearchParams();
    if (options.bars) params.set("bars", String(options.bars));
    if (options.timeframe) params.set("timeframe", options.timeframe);
    const qs = params.toString();
    return request<BotChartResponse>(botPath(id, `/chart${qs ? `?${qs}` : ""}`), {
      botToken,
      signal: options.signal,
      timeoutMs: 30_000,
    });
  },
  flattenBot: (botToken: string | null, id: string) =>
    request<BotTickResponse>(botPath(id, "/flatten"), { method: "POST", botToken, timeoutMs: 30_000 }),
  deleteBot: (botToken: string | null, id: string, force = false) =>
    request<{ detail: string }>(botPath(id, force ? "?force=true" : ""), { method: "DELETE", botToken }),
  killAll: (botToken: string | null) =>
    request<KillAllResponse>("/bots/kill-all", { method: "POST", botToken, timeoutMs: 45_000 }),
  listOrders: (botToken: string | null, id: string) =>
    request<BotOrder[]>(botPath(id, "/orders"), { botToken }),
  listEvents: (botToken: string | null, id: string) =>
    request<BotEvent[]>(botPath(id, "/events"), { botToken }),
};
