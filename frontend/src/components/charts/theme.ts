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
  // Short side (milestone 2B): fuchsia reads clearly against both the red candles and the
  // cyan/orange long markers; the cover tint is a teal that no long marker uses.
  short: "#e879f9",
  cover: "#2dd4bf",
  shortLine: "rgba(232,121,249,0.42)",
  coverLine: "rgba(45,212,191,0.42)",
  zoneWin: "rgba(34,197,94,0.055)",
  zoneLoss: "rgba(239,68,68,0.055)",
  stop: "#fb923c",
  stopLoss: "#f0525a",
  takeProfit: "#22c55e",
  breakevenStop: "#38bdf8",
  rsi: ["#a78bfa", "#2dd4bf", "#facc15"],
  macd: "#60a5fa",
  signal: "#fbbf24",
  histUp: "rgba(34,197,94,0.5)",
  histDown: "rgba(239,68,68,0.5)",
  atr: "#2dd4bf",
  // Price-pane overlays added in milestone 2.
  sma: ["#f0abfc", "#fbbf24", "#a3e635", "#22d3ee"],
  bbUpper: "#5eead4",
  bbMiddle: "#64748b",
  bbLower: "#5eead4",
  donchianHigh: "#93c5fd",
  donchianLow: "#93c5fd",
  // Sub-pane series added in milestone 2.
  fearGreed: "#f59e0b",
  stochK: "#38bdf8",
  stochD: "#fb923c",
  adx: "#c084fc",
  roc: "#34d399",
  volumeRatio: "#818cf8",
  drawdown: "#f87171",
  // Event & calendar cycle sub-panes.
  halving: "#f59e0b",
  halvingTo: "#38bdf8",
  calendar: "#a78bfa",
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

/** SMAs use their own palette so they never read as an EMA of the same period. */
export function smaColor(index: number): string {
  return CHART.sma[index % CHART.sma.length];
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
