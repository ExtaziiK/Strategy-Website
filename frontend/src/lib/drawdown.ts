/**
 * Underwater (peak-to-trough) analysis of a mark-to-market equity curve. Pure functions, no DOM,
 * so the maths can be unit tested on its own.
 *
 * The high-water mark starts at the initial balance, so a curve that opens below it (an entry fee
 * on the first candle) is already underwater, exactly as the backend's `max_drawdown` counts it.
 */

/** Drawdown from the running peak, in % (<= 0). */
export function drawdownPct(equity: ArrayLike<number>, initial: number): number[] {
  const out = new Array<number>(equity.length);
  let peak = initial;
  for (let i = 0; i < equity.length; i++) {
    if (equity[i] > peak) peak = equity[i];
    out[i] = peak > 0 ? (equity[i] / peak - 1) * 100 : 0;
  }
  return out;
}

/** One stretch below a prior high, from the peak it fell from to the candle it got back there. */
export interface DrawdownPeriod {
  /** Candle of the high-water mark the curve fell from (0 when it fell from the initial balance). */
  peak: number;
  /** Candle of the deepest point. */
  trough: number;
  /** First candle back at or above the peak; `null` while still underwater at the end of the data. */
  recovery: number | null;
  /** Deepest drawdown of the stretch, in % (< 0). */
  depth: number;
}

/** Every drawdown period, in chronological order. */
export function drawdownPeriods(equity: ArrayLike<number>, initial: number): DrawdownPeriod[] {
  const out: DrawdownPeriod[] = [];
  let peakValue = initial;
  let peakIndex = 0;
  let open: DrawdownPeriod | null = null;
  for (let i = 0; i < equity.length; i++) {
    const value = equity[i];
    if (value >= peakValue) {
      if (open) {
        open.recovery = i;
        out.push(open);
        open = null;
      }
      peakValue = value;
      peakIndex = i;
      continue;
    }
    const depth = peakValue > 0 ? (value / peakValue - 1) * 100 : 0;
    if (!open) open = { peak: peakIndex, trough: i, recovery: null, depth };
    else if (depth < open.depth) {
      open.depth = depth;
      open.trough = i;
    }
  }
  if (open) out.push(open);
  return out;
}

/** The deepest `count` periods, deepest first (ties: the earlier one first). */
export function worstDrawdowns(periods: DrawdownPeriod[], count = 5): DrawdownPeriod[] {
  return [...periods].sort((a, b) => a.depth - b.depth || a.peak - b.peak).slice(0, count);
}

/** Length of a period in ms, from its peak to its recovery (or to the last candle). */
export function periodMs(period: DrawdownPeriod, times: ArrayLike<number>): number {
  const end = period.recovery ?? times.length - 1;
  return Math.max(0, (times[end] - times[period.peak]) * 1000);
}

export interface UnderwaterSummary {
  /** Drawdown at each candle, in % (<= 0). */
  series: number[];
  periods: DrawdownPeriod[];
  /** The deepest period; `null` for a curve that never dipped below a prior high. */
  deepest: DrawdownPeriod | null;
  /** The longest period by wall-clock time, and that time in ms. */
  longest: { period: DrawdownPeriod; ms: number } | null;
  /** Share of candles spent below a prior high, in %. */
  underwaterPct: number;
  /** Drawdown at the last candle, in % (<= 0). */
  current: number;
  /** Root-mean-square drawdown across every candle, in %: depth and duration in one number. */
  ulcerIndex: number;
}

/**
 * @param times Candle open times in unix **seconds**, aligned with `equity`.
 */
export function underwaterSummary(times: ArrayLike<number>, equity: ArrayLike<number>, initial: number): UnderwaterSummary {
  const series = drawdownPct(equity, initial);
  const periods = drawdownPeriods(equity, initial);
  const n = series.length;
  let below = 0;
  let squares = 0;
  for (const dd of series) {
    if (dd < 0) below += 1;
    squares += dd * dd;
  }
  let longest: UnderwaterSummary["longest"] = null;
  for (const period of periods) {
    const ms = periodMs(period, times);
    if (!longest || ms > longest.ms) longest = { period, ms };
  }
  return {
    series,
    periods,
    deepest: worstDrawdowns(periods, 1)[0] ?? null,
    longest,
    underwaterPct: n ? (below / n) * 100 : 0,
    current: n ? series[n - 1] : 0,
    ulcerIndex: n ? Math.sqrt(squares / n) : 0,
  };
}
