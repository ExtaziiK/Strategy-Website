/**
 * Client-side trade diagnostics: everything here is derived from `BacktestResult.trades` alone, so
 * the panel costs no extra round trip. Pure functions only, so they can be unit tested.
 *
 * Conventions shared with the rest of the app:
 * - A trade is a winner when its `pnl` (USD, net of fees, slippage and funding) is above 0.
 * - `pnl_pct`, `mae_pct` and `mfe_pct` are all leveraged returns on the position's margin, so they
 *   live on the same axis.
 * - A partial take profit (engine v7) is a record of its own and is counted like any other trade,
 *   exactly as the backend's own win rate and trade count do.
 */
import { niceStep, quantileSorted } from "./chart-math";
import type { TradeRecord } from "./types";

export interface ValueBin {
  /** Inclusive lower edge. */
  min: number;
  /** Exclusive upper edge (inclusive for the last bin). */
  max: number;
  count: number;
}

const ascending = (a: number, b: number) => a - b;
const clean = (value: number) => (value === 0 ? 0 : Number.parseFloat(value.toPrecision(12)));

function extent(values: number[]): [number, number] {
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  return [lo, hi];
}

/**
 * Histogram on a grid of whole `niceStep` multiples. Because every edge is a multiple of the bin
 * width, 0 is always an edge when the data crosses it: no bin ever mixes winners with losers.
 */
export function signAlignedHistogram(values: number[], targetBins = 18): ValueBin[] {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return [];
  const [lo, hi] = extent(finite);
  const width = hi > lo ? niceStep(hi - lo, targetBins) : niceStep(Math.max(Math.abs(lo), 1), 4);
  const start = Math.floor(lo / width + 1e-9) * width;
  // A value sitting exactly on the last edge belongs to the last bin, not a new empty one.
  const count = Math.max(1, Math.ceil((hi - start) / width - 1e-9));
  const bins: ValueBin[] = Array.from({ length: count }, (_, i) => ({
    min: clean(start + i * width),
    max: clean(start + (i + 1) * width),
    count: 0,
  }));
  for (const v of finite) {
    const index = Math.min(count - 1, Math.max(0, Math.floor((v - start) / width + 1e-9)));
    bins[index].count += 1;
  }
  return bins;
}

// ── P&L distribution ─────────────────────────────────────────────────────────

export interface DistributionStats {
  count: number;
  wins: number;
  losses: number;
  /** Share of trades with `pnl > 0`, in percent. */
  winRate: number;
  mean: number;
  median: number;
  stdev: number;
  /** Adjusted Fisher–Pearson skewness of `pnl_pct`; `null` below 3 trades or with zero spread. */
  skewness: number | null;
  /** 95th-percentile return over the magnitude of the 5th; `null` when there is no losing tail. */
  tailRatio: number | null;
  p5: number;
  p95: number;
  best: number;
  worst: number;
}

export function distributionStats(trades: TradeRecord[]): DistributionStats | null {
  const returns = trades.map((t) => t.pnl_pct).filter(Number.isFinite);
  const n = returns.length;
  if (!n) return null;
  const sorted = [...returns].sort(ascending);
  const wins = trades.filter((t) => t.pnl > 0).length;
  const losses = trades.filter((t) => t.pnl < 0).length;
  const mean = returns.reduce((acc, v) => acc + v, 0) / n;
  let m2 = 0;
  let m3 = 0;
  for (const v of returns) {
    const d = v - mean;
    m2 += d * d;
    m3 += d * d * d;
  }
  m2 /= n;
  m3 /= n;
  const stdev = n > 1 ? Math.sqrt((m2 * n) / (n - 1)) : 0;
  let skewness: number | null = null;
  if (n >= 3 && m2 > 1e-12) {
    const g1 = m3 / m2 ** 1.5;
    skewness = (Math.sqrt(n * (n - 1)) / (n - 2)) * g1;
  }
  const p5 = quantileSorted(sorted, 0.05);
  const p95 = quantileSorted(sorted, 0.95);
  return {
    count: trades.length,
    wins,
    losses,
    winRate: trades.length ? (wins / trades.length) * 100 : 0,
    mean,
    median: quantileSorted(sorted, 0.5),
    stdev,
    skewness,
    tailRatio: p5 < 0 ? p95 / Math.abs(p5) : null,
    p5,
    p95,
    best: sorted[n - 1],
    worst: sorted[0],
  };
}

// ── Excursions (MAE / MFE) ───────────────────────────────────────────────────

export interface ExcursionPoint {
  /** Position in `trades`, so a click can focus the trade on the price chart. */
  index: number;
  trade: TradeRecord;
  /** Maximum adverse excursion, `<= 0`. */
  mae: number;
  /** Maximum favourable excursion, `>= 0`. */
  mfe: number;
  win: boolean;
}

/** Trades that carry both excursions (results stored before they existed carry neither). */
export function excursionPoints(trades: TradeRecord[]): ExcursionPoint[] {
  const out: ExcursionPoint[] = [];
  trades.forEach((trade, index) => {
    const mae = trade.mae_pct;
    const mfe = trade.mfe_pct;
    if (mae == null || mfe == null || !Number.isFinite(mae) || !Number.isFinite(mfe)) return;
    out.push({ index, trade, mae: Math.min(0, mae), mfe: Math.max(0, mfe), win: trade.pnl > 0 });
  });
  return out;
}

export interface ExcursionStats {
  /** Mean MFE over mean |MAE|: above 1, trades ran further in your favour than against you. */
  edgeRatio: number | null;
  /** 90% of winners never sat deeper than this (<= 0); a tighter stop would have cut some of them. */
  winnerMae90: number | null;
  /** How far the typical loser was up at its best (>= 0). */
  loserMedianMfe: number | null;
  /** Median share of their best open profit that winners kept at the exit, in percent. */
  winnerCapture: number | null;
  winners: number;
  losers: number;
}

export function excursionStats(points: ExcursionPoint[]): ExcursionStats {
  const winners = points.filter((p) => p.win);
  const losers = points.filter((p) => !p.win && p.trade.pnl < 0);
  const meanAdverse = points.length ? points.reduce((acc, p) => acc + Math.abs(p.mae), 0) / points.length : 0;
  const meanFavourable = points.length ? points.reduce((acc, p) => acc + p.mfe, 0) / points.length : 0;
  const winnerMae = winners.map((p) => Math.abs(p.mae)).sort(ascending);
  const loserMfe = losers.map((p) => p.mfe).sort(ascending);
  const capture = winners
    .filter((p) => p.mfe > 0)
    .map((p) => Math.min(100, (p.trade.pnl_pct / p.mfe) * 100))
    .sort(ascending);
  return {
    edgeRatio: points.length && meanAdverse > 1e-9 ? meanFavourable / meanAdverse : null,
    winnerMae90: winnerMae.length ? -quantileSorted(winnerMae, 0.9) : null,
    loserMedianMfe: loserMfe.length ? quantileSorted(loserMfe, 0.5) : null,
    winnerCapture: capture.length ? quantileSorted(capture, 0.5) : null,
    winners: winners.length,
    losers: losers.length,
  };
}

// ── Timing and side ──────────────────────────────────────────────────────────

export interface BucketStats {
  label: string;
  count: number;
  wins: number;
  /** Percent; 0 when the bucket is empty. */
  winRate: number;
  /** Sum of `pnl`, USD. */
  netPnl: number;
  /** Mean `pnl_pct`; 0 when the bucket is empty. */
  avgReturn: number;
}

export const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] as const;
export const SESSION_LABELS = ["00–04", "04–08", "08–12", "12–16", "16–20", "20–24"] as const;

function bucketize(trades: TradeRecord[], labels: readonly string[], keyOf: (date: Date) => number): BucketStats[] {
  const sums = labels.map(() => ({ count: 0, wins: 0, net: 0, ret: 0 }));
  for (const trade of trades) {
    const date = new Date(trade.entry_date);
    if (Number.isNaN(date.getTime())) continue;
    const slot = sums[keyOf(date)];
    if (!slot) continue;
    slot.count += 1;
    if (trade.pnl > 0) slot.wins += 1;
    slot.net += trade.pnl;
    slot.ret += trade.pnl_pct;
  }
  return labels.map((label, i) => {
    const s = sums[i];
    return {
      label,
      count: s.count,
      wins: s.wins,
      winRate: s.count ? (s.wins / s.count) * 100 : 0,
      netPnl: s.net,
      avgReturn: s.count ? s.ret / s.count : 0,
    };
  });
}

/** Monday-first day of the week each trade was *entered* on, in UTC. */
export function weekdayBuckets(trades: TradeRecord[]): BucketStats[] {
  return bucketize(trades, WEEKDAY_LABELS, (d) => (d.getUTCDay() + 6) % 7);
}

/** Four-hour UTC block each trade was entered in. */
export function sessionBuckets(trades: TradeRecord[]): BucketStats[] {
  return bucketize(trades, SESSION_LABELS, (d) => Math.floor(d.getUTCHours() / 4));
}

export interface SideStats extends BucketStats {
  side: "long" | "short";
  grossProfit: number;
  grossLoss: number;
  /** Gross profit over gross loss; `Infinity` with profits and no losses, `null` with neither. */
  profitFactor: number | null;
}

export function sideStats(trades: TradeRecord[]): SideStats[] {
  return (["long", "short"] as const).map((side) => {
    let count = 0;
    let wins = 0;
    let net = 0;
    let ret = 0;
    let grossProfit = 0;
    let grossLoss = 0;
    for (const t of trades) {
      if ((t.side ?? "long") !== side) continue;
      count += 1;
      net += t.pnl;
      ret += t.pnl_pct;
      if (t.pnl > 0) {
        wins += 1;
        grossProfit += t.pnl;
      } else {
        grossLoss -= t.pnl;
      }
    }
    return {
      side,
      label: side === "long" ? "Long" : "Short",
      count,
      wins,
      winRate: count ? (wins / count) * 100 : 0,
      netPnl: net,
      avgReturn: count ? ret / count : 0,
      grossProfit,
      grossLoss,
      profitFactor: grossLoss > 1e-9 ? grossProfit / grossLoss : grossProfit > 0 ? Infinity : null,
    };
  });
}

/** True when every entry opens on the same 4-hour block (daily and weekly candles): the session view says nothing. */
export function singleSession(trades: TradeRecord[]): boolean {
  return sessionBuckets(trades).filter((b) => b.count > 0).length <= 1;
}
