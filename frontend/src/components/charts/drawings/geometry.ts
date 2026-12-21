import type { IChartApiBase, ISeriesApi, Logical, Time } from "lightweight-charts";
import type { Candles } from "@/lib/types";
import { lowerBound } from "../theme";
import { FIB_LEVELS, type AnchorPoint, type Drawing } from "./types";

export interface ScreenPoint {
  x: number;
  y: number;
}

export interface Handle {
  id: string;
  x: number;
  y: number;
  cursor?: string;
}

export type ToPixel = (anchor: AnchorPoint) => ScreenPoint | null;

/** Median seconds between adjacent candles; falls back to 1h on single-candle datasets. */
export function medianStepSeconds(times: number[]): number {
  const n = times.length;
  if (n < 2) return 3600;
  const sample = Math.min(n - 1, 64);
  const diffs: number[] = [];
  for (let i = 1; i <= sample; i++) {
    const d = times[i] - times[i - 1];
    if (d > 0) diffs.push(d);
  }
  if (!diffs.length) return 3600;
  diffs.sort((a, b) => a - b);
  return diffs[diffs.length >> 1];
}

/** Map a unix-second timestamp to an interpolated logical index, including off-range whitespace. */
export function timeToLogical(timeSec: number, times: number[], step: number): number {
  const n = times.length;
  if (n === 0) return 0;
  if (n === 1) return (timeSec - times[0]) / step;
  if (timeSec <= times[0]) return (timeSec - times[0]) / step;
  if (timeSec >= times[n - 1]) return n - 1 + (timeSec - times[n - 1]) / step;
  const idx = lowerBound(times, timeSec);
  if (times[idx] === timeSec) return idx;
  const prev = Math.max(0, idx - 1);
  const span = times[idx] - times[prev];
  return span > 0 ? prev + (timeSec - times[prev]) / span : prev;
}

/** Inverse of `timeToLogical`: logical index -> unix seconds. */
export function logicalToTime(logical: number, times: number[], step: number): number {
  const n = times.length;
  if (n === 0) return 0;
  if (n === 1) return Math.round(times[0] + logical * step);
  if (logical <= 0) return Math.round(times[0] + logical * step);
  if (logical >= n - 1) return Math.round(times[n - 1] + (logical - (n - 1)) * step);
  const lo = Math.floor(logical);
  const frac = logical - lo;
  return Math.round(times[lo] + frac * (times[lo + 1] - times[lo]));
}

export function anchorToPixel(
  anchor: AnchorPoint,
  chart: IChartApiBase<Time>,
  series: ISeriesApi<"Candlestick">,
  times: number[],
  step: number,
): ScreenPoint | null {
  const logical = timeToLogical(anchor.time, times, step);
  const x = chart.timeScale().logicalToCoordinate(logical as Logical);
  const y = series.priceToCoordinate(anchor.price);
  if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) return null;
  return { x, y };
}

export function timeToX(timeSec: number, chart: IChartApiBase<Time>, times: number[], step: number): number | null {
  const logical = timeToLogical(timeSec, times, step);
  const x = chart.timeScale().logicalToCoordinate(logical as Logical);
  return x !== null && Number.isFinite(x) ? x : null;
}

/** Convert CSS pixel coordinates inside the chart container to a (time, price) anchor with optional OHLC magnet snap. */
export function pixelToAnchor(
  x: number,
  y: number,
  chart: IChartApiBase<Time>,
  series: ISeriesApi<"Candlestick">,
  candles: Candles,
  step: number,
  magnet: boolean,
): AnchorPoint | null {
  const logical = chart.timeScale().coordinateToLogical(x);
  const rawPrice = series.coordinateToPrice(y);
  if (logical === null || rawPrice === null || !Number.isFinite(rawPrice)) return null;

  let time = logicalToTime(logical, candles.time, step);
  let price = Number(rawPrice);

  if (magnet && candles.time.length > 0) {
    const idx = Math.round(logical);
    if (idx >= 0 && idx < candles.time.length) {
      const candidates = [candles.open[idx], candles.high[idx], candles.low[idx], candles.close[idx]];
      let bestPrice = price;
      let bestDist = 28; // TradingView-like snap radius in CSS px
      for (const candidate of candidates) {
        const cy = series.priceToCoordinate(candidate);
        if (cy === null) continue;
        const dist = Math.abs(cy - y);
        if (dist < bestDist) {
          bestDist = dist;
          bestPrice = candidate;
        }
      }
      if (bestDist < 28) {
        price = bestPrice;
        time = candles.time[idx];
      }
    }
  }

  return { time, price };
}

export function barCountBetween(t1: number, t2: number, times: number[], step: number): number {
  return Math.round(Math.abs(timeToLogical(t2, times, step) - timeToLogical(t1, times, step)));
}

/** Extend a ray starting at `a` through `b` to the edge of a `[0, width] x [0, height]` box. */
export function extendRayToBounds(a: ScreenPoint, b: ScreenPoint, width: number, height: number): ScreenPoint {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.hypot(dx, dy);
  if (len < 1e-3) return b;
  const span = Math.hypot(width, height) + Math.hypot(a.x, a.y) + 200;
  return { x: a.x + (dx / len) * span, y: a.y + (dy / len) * span };
}

function distToSegment(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq < 1e-6) return Math.hypot(px - ax, py - ay);
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq));
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

function distToRay(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq < 1e-6) return Math.hypot(px - ax, py - ay);
  const t = Math.max(0, ((px - ax) * dx + (py - ay) * dy) / lenSq);
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

/** Return interactive control handles (in CSS pixels) for any drawing. */
export function handlesOf(
  drawing: Drawing,
  toPx: ToPixel,
  priceToY: (p: number) => number | null,
  timeToXFn: (t: number) => number | null,
  paneWidth: number,
  paneHeight: number,
): Handle[] {
  switch (drawing.type) {
    case "trendline":
    case "ray":
    case "rect":
    case "fib":
    case "measure": {
      const p1 = toPx(drawing.p1);
      const p2 = toPx(drawing.p2);
      const out: Handle[] = [];
      if (p1) out.push({ id: "p1", x: p1.x, y: p1.y, cursor: "move" });
      if (p2) out.push({ id: "p2", x: p2.x, y: p2.y, cursor: "move" });
      return out;
    }
    case "hline": {
      const y = priceToY(drawing.price);
      return y === null ? [] : [{ id: "price", x: paneWidth * 0.5, y, cursor: "ns-resize" }];
    }
    case "vline": {
      const x = timeToXFn(drawing.time);
      return x === null ? [] : [{ id: "time", x, y: paneHeight * 0.5, cursor: "ew-resize" }];
    }
    case "position": {
      const entry = toPx(drawing.entry);
      const endX = timeToXFn(drawing.endTime);
      const stopY = priceToY(drawing.stopPrice);
      const targetY = priceToY(drawing.targetPrice);
      if (!entry || endX === null || stopY === null || targetY === null) return [];
      const midX = (entry.x + endX) / 2;
      return [
        { id: "entry", x: entry.x, y: entry.y, cursor: "move" },
        { id: "end", x: endX, y: entry.y, cursor: "ew-resize" },
        { id: "target", x: midX, y: targetY, cursor: "ns-resize" },
        { id: "stop", x: midX, y: stopY, cursor: "ns-resize" },
      ];
    }
    case "text": {
      const p = toPx(drawing.point);
      return p ? [{ id: "point", x: p.x, y: p.y, cursor: "move" }] : [];
    }
    case "brush": {
      if (!drawing.points.length) return [];
      const first = toPx(drawing.points[0]);
      const last = toPx(drawing.points[drawing.points.length - 1]);
      const out: Handle[] = [];
      if (first) out.push({ id: "start", x: first.x, y: first.y, cursor: "grab" });
      if (last && drawing.points.length > 1) out.push({ id: "end", x: last.x, y: last.y, cursor: "grab" });
      return out;
    }
  }
}

export function hitTestHandle(
  x: number,
  y: number,
  drawing: Drawing,
  toPx: ToPixel,
  priceToY: (p: number) => number | null,
  timeToXFn: (t: number) => number | null,
  paneWidth: number,
  paneHeight: number,
  radius = 9,
): Handle | null {
  const handles = handlesOf(drawing, toPx, priceToY, timeToXFn, paneWidth, paneHeight);
  for (const h of handles) {
    if (Math.hypot(x - h.x, y - h.y) <= radius) return h;
  }
  return null;
}

export function hitTestDrawing(
  x: number,
  y: number,
  drawings: readonly Drawing[],
  toPx: ToPixel,
  priceToY: (p: number) => number | null,
  timeToXFn: (t: number) => number | null,
  paneWidth: number,
  paneHeight: number,
  tolerance = 8,
): Drawing | null {
  // Top-most (last drawn) wins.
  for (let i = drawings.length - 1; i >= 0; i--) {
    const d = drawings[i];
    switch (d.type) {
      case "trendline": {
        const a = toPx(d.p1);
        const b = toPx(d.p2);
        if (a && b && distToSegment(x, y, a.x, a.y, b.x, b.y) <= tolerance) return d;
        break;
      }
      case "ray": {
        const a = toPx(d.p1);
        const b = toPx(d.p2);
        if (a && b && distToRay(x, y, a.x, a.y, b.x, b.y) <= tolerance) return d;
        break;
      }
      case "hline": {
        const ly = priceToY(d.price);
        if (ly !== null && Math.abs(y - ly) <= tolerance && x >= 0 && x <= paneWidth) return d;
        break;
      }
      case "vline": {
        const lx = timeToXFn(d.time);
        if (lx !== null && Math.abs(x - lx) <= tolerance && y >= 0 && y <= paneHeight) return d;
        break;
      }
      case "rect":
      case "measure": {
        const a = toPx(d.p1);
        const b = toPx(d.p2);
        if (!a || !b) break;
        const minX = Math.min(a.x, b.x) - tolerance;
        const maxX = Math.max(a.x, b.x) + tolerance;
        const minY = Math.min(a.y, b.y) - tolerance;
        const maxY = Math.max(a.y, b.y) + tolerance;
        if (x >= minX && x <= maxX && y >= minY && y <= maxY) return d;
        break;
      }
      case "fib": {
        const a = toPx(d.p1);
        const b = toPx(d.p2);
        if (!a || !b) break;
        const left = Math.min(a.x, b.x) - tolerance;
        const right = Math.max(a.x, b.x) + tolerance;
        if (x >= left && x <= right) {
          const span = d.p2.price - d.p1.price;
          for (const lvl of FIB_LEVELS) {
            const ly = priceToY(d.p2.price - span * lvl.ratio);
            if (ly !== null && Math.abs(y - ly) <= tolerance) return d;
          }
        }
        if (distToSegment(x, y, a.x, a.y, b.x, b.y) <= tolerance) return d;
        break;
      }
      case "position": {
        const entry = toPx(d.entry);
        const endX = timeToXFn(d.endTime);
        const stopY = priceToY(d.stopPrice);
        const targetY = priceToY(d.targetPrice);
        if (!entry || endX === null || stopY === null || targetY === null) break;
        const minX = Math.min(entry.x, endX) - tolerance;
        const maxX = Math.max(entry.x, endX) + tolerance;
        const minY = Math.min(entry.y, stopY, targetY) - tolerance;
        const maxY = Math.max(entry.y, stopY, targetY) + tolerance;
        if (x >= minX && x <= maxX && y >= minY && y <= maxY) return d;
        break;
      }
      case "brush": {
        for (let k = 1; k < d.points.length; k++) {
          const a = toPx(d.points[k - 1]);
          const b = toPx(d.points[k]);
          if (a && b && distToSegment(x, y, a.x, a.y, b.x, b.y) <= tolerance) return d;
        }
        break;
      }
      case "text": {
        const p = toPx(d.point);
        if (!p) break;
        const w = Math.max(48, d.text.length * 7.2 + 18);
        const h = 24;
        if (x >= p.x - 4 && x <= p.x + w + 4 && y >= p.y - h / 2 - 4 && y <= p.y + h / 2 + 4) return d;
        break;
      }
    }
  }
  return null;
}

function shiftPrice(price: number, from: number, to: number, logScale: boolean): number {
  if (logScale && from > 0 && to > 0 && price > 0) {
    return price * (to / from);
  }
  return price + (to - from);
}

/** Update a single control handle of `drawing` to `anchor`. */
export function moveDrawingHandle(drawing: Drawing, handleId: string, anchor: AnchorPoint): Drawing {
  switch (drawing.type) {
    case "trendline":
    case "ray":
    case "rect":
    case "fib":
    case "measure":
      if (handleId === "p1") return { ...drawing, p1: anchor };
      if (handleId === "p2") return { ...drawing, p2: anchor };
      return drawing;
    case "hline":
      return { ...drawing, price: anchor.price };
    case "vline":
      return { ...drawing, time: anchor.time };
    case "position": {
      if (handleId === "entry") {
        const dt = anchor.time - drawing.entry.time;
        const dp = anchor.price - drawing.entry.price;
        return {
          ...drawing,
          entry: anchor,
          endTime: drawing.endTime + dt,
          stopPrice: Math.max(0.01, drawing.stopPrice + dp),
          targetPrice: Math.max(0.01, drawing.targetPrice + dp),
        };
      }
      if (handleId === "end") return { ...drawing, endTime: anchor.time };
      if (handleId === "target") return { ...drawing, targetPrice: Math.max(0.01, anchor.price) };
      if (handleId === "stop") return { ...drawing, stopPrice: Math.max(0.01, anchor.price) };
      return drawing;
    }
    case "text":
      return { ...drawing, point: anchor };
    case "brush":
      return drawing;
  }
}

/** Translate an entire drawing from `start` to `current`, preserving visual height on log scales. */
export function translateDrawing(
  original: Drawing,
  start: AnchorPoint,
  current: AnchorPoint,
  logScale: boolean,
): Drawing {
  const dt = current.time - start.time;
  const shift = (p: AnchorPoint): AnchorPoint => ({
    time: p.time + dt,
    price: Math.max(0.01, shiftPrice(p.price, start.price, current.price, logScale)),
  });
  switch (original.type) {
    case "trendline":
    case "ray":
    case "rect":
    case "fib":
    case "measure":
      return { ...original, p1: shift(original.p1), p2: shift(original.p2) };
    case "hline":
      return { ...original, price: Math.max(0.01, shiftPrice(original.price, start.price, current.price, logScale)) };
    case "vline":
      return { ...original, time: original.time + dt };
    case "position":
      return {
        ...original,
        entry: shift(original.entry),
        endTime: original.endTime + dt,
        stopPrice: Math.max(0.01, shiftPrice(original.stopPrice, start.price, current.price, logScale)),
        targetPrice: Math.max(0.01, shiftPrice(original.targetPrice, start.price, current.price, logScale)),
      };
    case "brush":
      return { ...original, points: original.points.map(shift) };
    case "text":
      return { ...original, point: shift(original.point) };
  }
}
