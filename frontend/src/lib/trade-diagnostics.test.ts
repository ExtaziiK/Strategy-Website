import assert from "node:assert/strict";
import test from "node:test";
import { logTicks, nearestIndex, niceLinear, niceStep, quantileSorted, roundedTopBar } from "./chart-math";
import {
  distributionStats,
  excursionPoints,
  excursionStats,
  sessionBuckets,
  sideStats,
  signAlignedHistogram,
  singleSession,
  weekdayBuckets,
} from "./trade-diagnostics";
import type { TradeRecord } from "./types";

function trade(partial: Partial<TradeRecord> & { pnl: number; pnl_pct: number }): TradeRecord {
  return {
    entry_date: "2024-01-01T00:00:00Z",
    exit_date: "2024-01-02T00:00:00Z",
    entry_price: 100,
    exit_price: 100,
    side: "long",
    ...partial,
  };
}

const close = (actual: number, expected: number, eps = 1e-9) =>
  assert.ok(Math.abs(actual - expected) <= eps, `${actual} is not within ${eps} of ${expected}`);

// ── chart-math ───────────────────────────────────────────────────────────────

test("niceStep picks 1-2-5 steps", () => {
  assert.equal(niceStep(10, 5), 2);
  assert.equal(niceStep(100, 4), 20);
  assert.equal(niceStep(1, 4), 0.2);
  assert.equal(niceStep(0, 5), 1);
});

test("niceLinear widens to whole steps and lists every tick", () => {
  const { domain, ticks } = niceLinear(3, 97, 5);
  assert.deepEqual(domain, [0, 100]);
  assert.deepEqual(ticks, [0, 20, 40, 60, 80, 100]);
  const flat = niceLinear(5, 5, 4);
  assert.ok(flat.domain[0] < 5 && flat.domain[1] > 5);
});

test("niceLinear ticks carry no float noise", () => {
  for (const v of niceLinear(0.1, 0.7, 6).ticks) assert.equal(v, Number.parseFloat(v.toPrecision(6)));
});

test("logTicks uses 1-2-5 per decade and falls back to linear inside a decade", () => {
  assert.deepEqual(logTicks(1000, 100000), [1000, 2000, 5000, 10000, 20000, 50000, 100000]);
  const decades = logTicks(1, 1e9);
  assert.ok(decades.every((v) => Number.isInteger(Math.log10(v))));
  const narrow = logTicks(9000, 13000);
  assert.ok(narrow.length >= 3 && narrow.every((v) => v >= 9000 && v <= 13000));
});

test("quantileSorted matches NumPy's linear interpolation", () => {
  const values = [1, 2, 3, 4];
  close(quantileSorted(values, 0.5), 2.5);
  close(quantileSorted(values, 0.9), 3.7);
  assert.equal(quantileSorted([7], 0.3), 7);
  assert.ok(Number.isNaN(quantileSorted([], 0.5)));
});

test("nearestIndex snaps to the closest entry", () => {
  const xs = [0, 10, 20, 30];
  assert.equal(nearestIndex(xs, 14), 1);
  assert.equal(nearestIndex(xs, 16), 2);
  assert.equal(nearestIndex(xs, -5), 0);
  assert.equal(nearestIndex(xs, 99), 3);
  assert.equal(nearestIndex([], 1), -1);
});

test("roundedTopBar draws nothing for an empty bar and clamps the radius", () => {
  assert.equal(roundedTopBar(0, 0, 10, 0), "");
  assert.match(roundedTopBar(0, 0, 4, 10, 4), /A2,2 /);
});

// ── trade diagnostics ────────────────────────────────────────────────────────

test("signAlignedHistogram never lets a bin straddle break-even", () => {
  const values = [-3.2, -1.1, -0.4, 0.2, 0.9, 2.5, 6.8];
  const bins = signAlignedHistogram(values);
  assert.equal(bins.reduce((acc, b) => acc + b.count, 0), values.length);
  for (const bin of bins) assert.ok(bin.max <= 0 || bin.min >= 0, `bin ${bin.min}..${bin.max} straddles 0`);
  assert.ok(bins[0].min <= -3.2 && bins[bins.length - 1].max >= 6.8);
});

test("signAlignedHistogram puts a value on the last edge in the last bin", () => {
  const bins = signAlignedHistogram([0, 1, 2, 3, 4], 4);
  assert.equal(bins.reduce((acc, b) => acc + b.count, 0), 5);
  assert.equal(bins[bins.length - 1].max, 4);
});

test("signAlignedHistogram handles a single repeated value", () => {
  const bins = signAlignedHistogram([2, 2, 2]);
  assert.equal(bins.length, 1);
  assert.equal(bins[0].count, 3);
  assert.deepEqual(signAlignedHistogram([]), []);
});

test("distributionStats: symmetric returns have zero skew, a fat right tail skews positive", () => {
  const symmetric = distributionStats([-2, -1, 0, 1, 2].map((v) => trade({ pnl: v, pnl_pct: v })));
  assert.ok(symmetric);
  close(symmetric.mean, 0);
  close(symmetric.median, 0);
  close(symmetric.skewness ?? NaN, 0);
  assert.equal(symmetric.wins, 2);
  assert.equal(symmetric.losses, 2);
  close(symmetric.winRate, 40);

  const rightTail = distributionStats([-1, -1, -1, -1, 12].map((v) => trade({ pnl: v, pnl_pct: v })));
  assert.ok(rightTail && (rightTail.skewness ?? 0) > 1);
  assert.equal(rightTail.best, 12);
  assert.equal(rightTail.worst, -1);
});

test("distributionStats: skewness is null for tiny or flat samples, tail ratio null with no losers", () => {
  const two = distributionStats([1, 2].map((v) => trade({ pnl: v, pnl_pct: v })));
  assert.equal(two?.skewness, null);
  assert.equal(two?.tailRatio, null);
  const flat = distributionStats([1, 1, 1].map((v) => trade({ pnl: v, pnl_pct: v })));
  assert.equal(flat?.skewness, null);
  assert.equal(distributionStats([]), null);
});

test("excursionPoints skips trades without MAE/MFE", () => {
  const trades = [
    trade({ pnl: 5, pnl_pct: 5, mae_pct: -1, mfe_pct: 6 }),
    trade({ pnl: -2, pnl_pct: -2 }),
    trade({ pnl: -3, pnl_pct: -3, mae_pct: -4, mfe_pct: 1.5 }),
  ];
  const points = excursionPoints(trades);
  assert.deepEqual(points.map((p) => p.index), [0, 2]);
  assert.deepEqual(points.map((p) => p.win), [true, false]);
});

test("excursionStats summarises the stop and target picture", () => {
  const points = excursionPoints([
    trade({ pnl: 4, pnl_pct: 4, mae_pct: -1, mfe_pct: 8 }),
    trade({ pnl: 6, pnl_pct: 6, mae_pct: -2, mfe_pct: 6 }),
    trade({ pnl: -3, pnl_pct: -3, mae_pct: -3, mfe_pct: 2 }),
  ]);
  const stats = excursionStats(points);
  close(stats.edgeRatio ?? NaN, (8 + 6 + 2) / 3 / ((1 + 2 + 3) / 3));
  close(stats.winnerMae90 ?? NaN, -1.9);
  close(stats.loserMedianMfe ?? NaN, 2);
  close(stats.winnerCapture ?? NaN, 75); // median of 50% and 100%
  assert.equal(stats.winners, 2);
  assert.equal(stats.losers, 1);
});

test("weekdayBuckets is Monday-first in UTC", () => {
  const trades = [
    trade({ pnl: 10, pnl_pct: 1, entry_date: "2024-01-01T10:00:00Z" }), // Monday
    trade({ pnl: -4, pnl_pct: -2, entry_date: "2024-01-01T23:30:00Z" }), // still Monday in UTC
    trade({ pnl: 3, pnl_pct: 3, entry_date: "2024-01-07T02:00:00Z" }), // Sunday
  ];
  const days = weekdayBuckets(trades);
  assert.equal(days[0].label, "Mon");
  assert.equal(days[0].count, 2);
  close(days[0].winRate, 50);
  close(days[0].netPnl, 6);
  close(days[0].avgReturn, -0.5);
  assert.equal(days[6].label, "Sun");
  assert.equal(days[6].count, 1);
  assert.equal(days.reduce((acc, d) => acc + d.count, 0), 3);
});

test("sessionBuckets groups entries into 4-hour UTC blocks", () => {
  const trades = ["00:00", "03:59", "04:00", "13:15", "23:59"].map((hm) =>
    trade({ pnl: 1, pnl_pct: 1, entry_date: `2024-03-05T${hm}:00Z` }),
  );
  assert.deepEqual(sessionBuckets(trades).map((b) => b.count), [2, 1, 0, 1, 0, 1]);
  assert.equal(singleSession(trades), false);
  assert.equal(singleSession(trades.slice(0, 2)), true);
});

test("sideStats attributes P&L and profit factor per side", () => {
  const trades = [
    trade({ pnl: 30, pnl_pct: 3 }),
    trade({ pnl: -10, pnl_pct: -1 }),
    trade({ pnl: 5, pnl_pct: 0.5, side: "short" }),
    // Results from before engine v3 carry no side: they were long-only.
    trade({ pnl: 10, pnl_pct: 1, side: undefined }),
  ];
  const [long, short] = sideStats(trades);
  assert.equal(long.count, 3);
  close(long.netPnl, 30);
  close(long.profitFactor ?? NaN, 4);
  close(long.winRate, (2 / 3) * 100);
  assert.equal(short.count, 1);
  assert.equal(short.profitFactor, Infinity);
  assert.equal(sideStats([])[0].profitFactor, null);
});
