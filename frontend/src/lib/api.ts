import type { BacktestResponse, Strategy, StrategyConfig } from "./types";

const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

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
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
}

async function request<T>(path: string, { method = "GET", body, signal, timeoutMs = 20_000 }: RequestOptions = {}): Promise<T> {
  const controller = new AbortController();
  const forwardAbort = () => controller.abort(signal?.reason);
  if (signal?.aborted) forwardAbort();
  signal?.addEventListener("abort", forwardAbort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    let res: Response;
    try {
      res = await fetch(`${API_URL}${path}`, {
        method,
        // No Content-Type on GET/DELETE: keeps them "simple" requests without a CORS preflight.
        headers: body === undefined ? undefined : { "Content-Type": "application/json" },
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
};
