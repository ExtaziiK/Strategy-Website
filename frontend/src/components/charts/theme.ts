import { ColorType, CrosshairMode, type ChartOptions, type DeepPartial, type LineWidth } from "lightweight-charts";

export const CHART = {
  surface: "#10141b",
  text: "#8b95a6",
  grid: "#171c24",
  border: "#222935",
  crosshair: "#566174",
  label: "#2a3240",
  up: "#22c55e",
  down: "#ef4444",
  upVolume: "rgba(34,197,94,0.28)",
  downVolume: "rgba(239,68,68,0.28)",
  buy: "#06b6d4",
  sell: "#f97316",
  buyLine: "rgba(6,182,212,0.42)",
  sellLine: "rgba(249,115,22,0.42)",
  zoneWin: "rgba(34,197,94,0.055)",
  zoneLoss: "rgba(239,68,68,0.055)",
  stop: "#fb923c",
  rsi: ["#a78bfa", "#2dd4bf", "#facc15"],
  macd: "#60a5fa",
  signal: "#fbbf24",
  histUp: "rgba(34,197,94,0.5)",
  histDown: "rgba(239,68,68,0.5)",
  atr: "#2dd4bf",
  level: "rgba(148,163,184,0.42)",
  benchmark: "#7c8698",
  seriesA: "#338ced",
  seriesB: "#e76624",
} as const;

/** EMA colours (kept from the original design); unknown periods fall back to a fixed list. */
export const EMA_COLORS: Record<string, string> = {
  ema_10: "#f59e0b",
  ema_20: "#3b82f6",
  ema_50: "#8b5cf6",
  ema_100: "#ec4899",
  ema_200: "#ef4444",
};
const EMA_FALLBACK = ["#14b8a6", "#eab308", "#84cc16", "#f472b6", "#38bdf8", "#c084fc"];

export function emaColor(key: string, index: number): string {
  return EMA_COLORS[key] ?? EMA_FALLBACK[index % EMA_FALLBACK.length];
}

export const THIN: LineWidth = 1;
export const MEDIUM: LineWidth = 2;

export function baseOptions(fontFamily: string): DeepPartial<ChartOptions> {
  return {
    autoSize: true,
    layout: {
      background: { type: ColorType.Solid, color: CHART.surface },
      textColor: CHART.text,
      fontFamily,
      fontSize: 11,
      panes: { separatorColor: CHART.border, separatorHoverColor: "rgba(148,163,184,0.12)", enableResize: true },
    },
    grid: { vertLines: { color: CHART.grid }, horzLines: { color: CHART.grid } },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: { color: CHART.crosshair, labelBackgroundColor: CHART.label },
      horzLine: { color: CHART.crosshair, labelBackgroundColor: CHART.label },
    },
    rightPriceScale: { borderColor: CHART.border },
    timeScale: { borderColor: CHART.border, secondsVisible: false, enableConflation: true, minBarSpacing: 0.02 },
    handleScale: { axisPressedMouseMove: { time: true, price: true } },
  };
}

/** Lower-bound binary search on a sorted numeric array. */
export function lowerBound(arr: ArrayLike<number>, target: number): number {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (arr[mid] < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
