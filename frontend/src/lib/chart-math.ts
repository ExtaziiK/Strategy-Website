/**
 * Pure scale, tick and quantile helpers for the hand-built SVG charts. No DOM, no React, so the
 * maths can be unit tested on its own.
 */

/** Trim float noise from a tick (0.30000000000000004 -> 0.3). */
const clean = (value: number) => (value === 0 ? 0 : Number.parseFloat(value.toPrecision(12)));

/** A 1 / 2 / 5 x 10^k step that splits `span` into roughly `count` intervals. */
export function niceStep(span: number, count = 5): number {
  if (!Number.isFinite(span) || span <= 0) return 1;
  const raw = span / Math.max(1, count);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / magnitude;
  const factor = norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10;
  return factor * magnitude;
}

/** `[min, max]` widened outward to whole steps, plus the ticks on those steps. */
export function niceLinear(min: number, max: number, count = 5): { domain: [number, number]; ticks: number[] } {
  let lo = Number.isFinite(min) ? min : 0;
  let hi = Number.isFinite(max) ? max : 1;
  if (hi < lo) [lo, hi] = [hi, lo];
  if (hi === lo) {
    const pad = Math.abs(lo) * 0.05 || 1;
    lo -= pad;
    hi += pad;
  }
  const step = niceStep(hi - lo, count);
  const start = Math.floor(lo / step + 1e-9) * step;
  const end = Math.ceil(hi / step - 1e-9) * step;
  const ticks: number[] = [];
  for (let i = 0, v = start; v <= end + step * 1e-6 && i < 100; i++, v = start + i * step) ticks.push(clean(v));
  return { domain: [clean(start), clean(end)], ticks };
}

/**
 * Ticks for a log axis over `[min, max]` (both > 0): 1-2-5 per decade, thinned to whole decades
 * when that is too many, or plain linear ticks when the range is under a decade or so and 1-2-5
 * would leave fewer than three.
 */
export function logTicks(min: number, max: number): number[] {
  if (!(min > 0) || !(max > min)) return [min];
  const first = Math.floor(Math.log10(min));
  const last = Math.ceil(Math.log10(max));
  const inRange = (v: number) => v >= min * (1 - 1e-9) && v <= max * (1 + 1e-9);
  const candidates: number[] = [];
  for (let k = first; k <= last; k++) for (const m of [1, 2, 5]) candidates.push(clean(m * 10 ** k));
  let ticks = candidates.filter(inRange);
  if (ticks.length > 8) ticks = ticks.filter((v) => Math.abs(Math.log10(v) - Math.round(Math.log10(v))) < 1e-9);
  if (ticks.length < 3) {
    // Under a decade or two: evenly spaced round values read better than one or two 1-2-5 marks.
    ticks = niceLinear(min, max, 4).ticks.filter((v) => v > 0 && inRange(v));
  }
  return ticks;
}

/** Map `[d0, d1]` onto `[r0, r1]`. */
export function linearScale(d0: number, d1: number, r0: number, r1: number): (value: number) => number {
  const span = d1 - d0 || 1;
  return (value) => r0 + ((value - d0) / span) * (r1 - r0);
}

/**
 * Map `[d0, d1]` (both > 0) onto `[r0, r1]` logarithmically. Values at or below `d0`, including a
 * wiped-out account at 0, are pinned to `r0` rather than sent to minus infinity.
 */
export function logScale(d0: number, d1: number, r0: number, r1: number): (value: number) => number {
  const l0 = Math.log10(d0);
  const span = Math.log10(d1) - l0 || 1;
  return (value) => r0 + ((Math.log10(Math.max(value, d0)) - l0) / span) * (r1 - r0);
}

/** Linear-interpolated quantile of an ascending array (NumPy's default method); `q` in [0, 1]. */
export function quantileSorted(sorted: ArrayLike<number>, q: number): number {
  const n = sorted.length;
  if (n === 0) return Number.NaN;
  if (n === 1) return sorted[0];
  const pos = (n - 1) * Math.min(1, Math.max(0, q));
  const lo = Math.floor(pos);
  const hi = Math.min(n - 1, lo + 1);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

/** Index of the entry in an ascending array closest to `target`. */
export function nearestIndex(sorted: ArrayLike<number>, target: number): number {
  const n = sorted.length;
  if (n === 0) return -1;
  let lo = 0;
  let hi = n - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (sorted[mid] < target) lo = mid + 1;
    else hi = mid;
  }
  if (lo > 0 && Math.abs(sorted[lo - 1] - target) <= Math.abs(sorted[lo] - target)) return lo - 1;
  return lo;
}

/** SVG path for a bar whose data end (the top) has rounded corners and whose baseline is square. */
export function roundedTopBar(x: number, y: number, width: number, height: number, radius = 4): string {
  if (width <= 0 || height <= 0) return "";
  const r = Math.min(radius, width / 2, height);
  const right = x + width;
  const bottom = y + height;
  return `M${x},${bottom}V${y + r}A${r},${r} 0 0 1 ${x + r},${y}H${right - r}A${r},${r} 0 0 1 ${right},${y + r}V${bottom}Z`;
}

const usdFull = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const usdCompact = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  notation: "compact",
  maximumFractionDigits: 1,
});

/**
 * One style per axis: dollar ticks in full while they stay under 10,000, compact ($12K, $1.5M) on
 * an axis that reaches it.
 */
export function usdAxisFormatter(ticks: number[]): (value: number) => string {
  const compact = ticks.some((v) => Math.abs(v) >= 10_000);
  return (value) => (compact ? usdCompact : usdFull).format(value);
}
