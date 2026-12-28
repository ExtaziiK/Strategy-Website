import type { LineData, Time, UTCTimestamp, WhitespaceData } from "lightweight-charts";
import type { TradeRecord } from "@/lib/types";
import { lowerBound } from "./theme";
import type { TradeSpans } from "./trade-lines";

/** Line points aligned with `times`; nulls become whitespace (gaps). */
export function lineData(times: number[], values: (number | null)[] | undefined): (LineData<Time> | WhitespaceData<Time>)[] {
  const n = times.length;
  const out = new Array<LineData<Time> | WhitespaceData<Time>>(n);
  for (let i = 0; i < n; i++) {
    const value = values?.[i];
    const time = times[i] as UTCTimestamp;
    out[i] = value == null ? { time } : { time, value };
  }
  return out;
}

/** Index of the candle that owns `timestamp` (the greatest open time <= timestamp). */
function owningCandle(times: number[], timestamp: number): number {
  const n = times.length;
  if (n === 0) return 0;
  const idx = lowerBound(times, timestamp);
  if (idx < n && times[idx] === timestamp) return idx;
  return Math.max(0, idx - 1);
}

/** Map trade dates onto owning candle indices (including intrabar sub-candle timestamps). */
export function tradeSpans(times: number[], trades: TradeRecord[]): TradeSpans {
  const entry = new Int32Array(trades.length);
  const exit = new Int32Array(trades.length);
  const win = new Uint8Array(trades.length);
  const short = new Uint8Array(trades.length);
  const partial = new Uint8Array(trades.length);
  trades.forEach((trade, i) => {
    entry[i] = owningCandle(times, Date.parse(trade.entry_date) / 1000);
    exit[i] = Math.max(entry[i], owningCandle(times, Date.parse(trade.exit_date) / 1000));
    win[i] = trade.pnl > 0 ? 1 : 0;
    short[i] = trade.side === "short" ? 1 : 0;
    partial[i] = trade.exit_reason === "partial_tp" ? 1 : 0;
  });
  return { entry, exit, win, short, partial };
}

/** Drawdown from the running peak, in % (<= 0). */
export function drawdownPct(equity: number[], initial: number): number[] {
  const out = new Array<number>(equity.length);
  let peak = initial;
  for (let i = 0; i < equity.length; i++) {
    if (equity[i] > peak) peak = equity[i];
    out[i] = peak > 0 ? (equity[i] / peak - 1) * 100 : 0;
  }
  return out;
}
