/**
 * In-memory cache of strategies for the current tab, so pages render instantly from what is
 * already known (dashboard -> results -> edit) while fresh data loads in the background.
 */
import type { BacktestResult, Strategy } from "./types";

let list: Strategy[] | null = null;
const byId = new Map<string, Strategy>();

export function cachedStrategies(): Strategy[] | null {
  return list;
}

export function cachedStrategy(id: string): Strategy | null {
  return byId.get(id) ?? null;
}

export function rememberStrategies(items: Strategy[]): void {
  list = items;
  for (const s of items) byId.set(s.id, s);
}

export function rememberStrategy(strategy: Strategy): void {
  const previous = byId.get(strategy.id);
  const merged = { ...strategy, last_result: strategy.last_result ?? previous?.last_result ?? null };
  byId.set(strategy.id, merged);
  if (list) {
    list = list.some((s) => s.id === strategy.id)
      ? list.map((s) => (s.id === strategy.id ? merged : s))
      : [merged, ...list];
  }
}

export function forgetStrategy(id: string): void {
  byId.delete(id);
  if (list) list = list.filter((s) => s.id !== id);
}

/**
 * Drop everything, because *whose* strategies these are has changed. Signing in, signing out or
 * claiming legacy strategies all change the server-side scope, so the cache must not survive it —
 * otherwise the next page render shows the previous user's private list from memory.
 */
export function clearStrategyCache(): void {
  list = null;
  byId.clear();
}

/** Record a fresh backtest so the dashboard shows it without waiting for a refetch. */
export function rememberResult(id: string, result: BacktestResult): void {
  const strategy = byId.get(id);
  if (!strategy) return;
  rememberStrategy({
    ...strategy,
    last_result: {
      final_balance: result.final_balance,
      roi_pct: result.roi_pct,
      win_rate: result.win_rate,
      total_trades: result.total_trades,
      max_drawdown: result.max_drawdown,
      total_fees: result.total_fees,
      created_at: new Date().toISOString(),
    },
  });
}
