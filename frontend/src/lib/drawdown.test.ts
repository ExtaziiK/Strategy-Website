import assert from "node:assert/strict";
import test from "node:test";
import { drawdownPct, drawdownPeriods, periodMs, underwaterSummary, worstDrawdowns } from "./drawdown";

const close = (actual: number, expected: number, eps = 1e-9) =>
  assert.ok(Math.abs(actual - expected) <= eps, `${actual} is not within ${eps} of ${expected}`);

const HOUR = 3600;
const hourly = (n: number) => Array.from({ length: n }, (_, i) => i * HOUR);

test("drawdownPct measures from the running peak, starting at the initial balance", () => {
  const dd = drawdownPct([100, 90, 120, 60, 120, 130], 100);
  assert.deepEqual(
    dd.map((v) => Math.round(v * 100) / 100),
    [0, -10, 0, -50, 0, 0],
  );
  // Opening below the initial balance is already a drawdown.
  close(drawdownPct([95], 100)[0], -5);
  assert.deepEqual(drawdownPct([], 100), []);
});

test("drawdownPeriods finds each stretch with its peak, trough and recovery", () => {
  const periods = drawdownPeriods([100, 90, 95, 100, 110, 99, 88, 105, 112, 100], 100);
  assert.equal(periods.length, 3);
  assert.deepEqual({ ...periods[0], depth: Math.round(periods[0].depth * 1e6) / 1e6 }, { peak: 0, trough: 1, recovery: 3, depth: -10 });
  assert.equal(periods[1].peak, 4);
  assert.equal(periods[1].trough, 6);
  assert.equal(periods[1].recovery, 8);
  close(periods[1].depth, (88 / 110 - 1) * 100);
  // Still underwater at the end of the data.
  assert.equal(periods[2].peak, 8);
  assert.equal(periods[2].recovery, null);
});

test("drawdownPeriods returns nothing for a curve that only rises", () => {
  assert.deepEqual(drawdownPeriods([100, 101, 101, 105], 100), []);
  assert.deepEqual(drawdownPeriods([], 100), []);
});

test("a curve that opens below the initial balance falls from candle 0", () => {
  const [first] = drawdownPeriods([98, 97, 101], 100);
  assert.equal(first.peak, 0);
  assert.equal(first.trough, 1);
  assert.equal(first.recovery, 2);
  close(first.depth, -3);
});

test("worstDrawdowns ranks by depth, earlier first on a tie", () => {
  const periods = drawdownPeriods([100, 90, 100, 95, 100, 90, 100], 100);
  const worst = worstDrawdowns(periods, 2);
  assert.deepEqual(worst.map((p) => p.peak), [0, 4]);
  assert.equal(worstDrawdowns([], 3).length, 0);
});

test("periodMs runs from the peak to the recovery, or to the last candle", () => {
  const times = hourly(6);
  const [recovered, open] = drawdownPeriods([100, 90, 100, 95, 94, 93], 100);
  assert.equal(periodMs(recovered, times), 2 * HOUR * 1000);
  assert.equal(periodMs(open, times), 3 * HOUR * 1000);
});

test("underwaterSummary: depth, duration, time underwater and ulcer index", () => {
  const equity = [100, 80, 100, 100, 90, 90, 90, 100];
  const summary = underwaterSummary(hourly(equity.length), equity, 100);
  close(summary.deepest?.depth ?? NaN, -20);
  assert.equal(summary.deepest?.trough, 1);
  // The second stretch is shallower but lasts longer (4h vs 2h).
  assert.equal(summary.longest?.period.peak, 3);
  assert.equal(summary.longest?.ms, 4 * HOUR * 1000);
  close(summary.underwaterPct, (4 / 8) * 100);
  close(summary.current, 0);
  close(summary.ulcerIndex, Math.sqrt((400 + 3 * 100) / 8));
});

test("underwaterSummary of an empty or rising curve is all zeros", () => {
  const empty = underwaterSummary([], [], 100);
  assert.equal(empty.deepest, null);
  assert.equal(empty.longest, null);
  assert.equal(empty.underwaterPct, 0);
  assert.equal(empty.ulcerIndex, 0);
  const rising = underwaterSummary(hourly(3), [100, 110, 120], 100);
  assert.equal(rising.deepest, null);
  assert.equal(rising.current, 0);
});
