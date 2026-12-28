import { ColorType, CrosshairMode, type ChartOptions, type DeepPartial, type LineWidth } from "lightweight-charts";

export const CHART = {
  // Slate-graphite surfaces, matching the app's panel/line tokens.
  surface: "#111419",
  text: "#8b95a6",
  grid: "#1a1f28",
  border: "#232833",
  crosshair: "#4b5466",
  label: "#262c37",
  brand: "#3b82f6",
  up: "#22c55e",
  down: "#ef4444",
  upVolume: "rgba(34,197,94,0.24)",
  downVolume: "rgba(239,68,68,0.24)",
  buy: "#22c55e",
  sell: "#f97316",
  buyLine: "rgba(34,197,94,0.45)",
  sellLine: "rgba(249,115,22,0.45)",
  // Short side: violet reads clearly against both red candles and green/orange long markers.
  short: "#c084fc",
  cover: "#38bdf8",
  shortLine: "rgba(192,132,252,0.45)",
  coverLine: "rgba(56,189,248,0.45)",
  zoneWin: "rgba(34,197,94,0.06)",
  zoneLoss: "rgba(239,68,68,0.06)",
  stop: "#f97316",
  stopLoss: "#ef4444",
  takeProfit: "#22c55e",
  breakevenStop: "#38bdf8",
  // Partial take profit (engine v7): a softer green than the full take profit, so the two never
  // read as the same level; the stripe is the exit line drawn for a scaled-out slice.
  partialTp: "rgba(134,239,172,0.7)",
  partialTpMarker: "#86efac",
  partialTpLine: "rgba(134,239,172,0.35)",
  rsi: ["#a78bfa", "#2dd4bf", "#facc15"],
  macd: "#60a5fa",
  signal: "#fbbf24",
  histUp: "rgba(34,197,94,0.48)",
  histDown: "rgba(239,68,68,0.48)",
  atr: "#2dd4bf",
  // Price-pane overlays
  sma: ["#f0abfc", "#fbbf24", "#a3e635", "#22d3ee"],
  vwap: "#facc15",
  supertrend: "#22d3ee",
  keltner: "#fb7185",
  ichimokuTenkan: "#38bdf8",
  ichimokuKijun: "#f97316",
  bbUpper: "#5eead4",
  bbMiddle: "#64748b",
  bbLower: "#5eead4",
  donchianHigh: "#93c5fd",
  donchianLow: "#93c5fd",
  // Hull MA: its own warm/cool palette, so it never reads as an EMA or SMA of the same period.
  hma: ["#a5b4fc", "#fdba74", "#f9a8d4"],
  // Sub-pane series
  fearGreed: "#f59e0b",
  fundingRate: "#38bdf8",
  newsSentiment: "#38bdf8",
  newsVolume: "#a78bfa",
  newsShock: "#f43f5e",
  supertrendDir: "#22d3ee",
  stochK: "#38bdf8",
  stochD: "#fb923c",
  cci: "#a78bfa",
  williamsR: "#fb7185",
  mfi: "#34d399",
  cmf: "#2dd4bf",
  atrPct: "#fbbf24",
  bbWidth: "#c084fc",
  bbPctB: "#60a5fa",
  zscore: "#f472b6",
  adx: "#c084fc",
  roc: "#34d399",
  volumeRatio: "#818cf8",
  drawdown: "#f87171",
  // Engine v7 sub-panes. Keltner width reuses the Keltner overlay colour so the squeeze pane
  // (Bollinger width vs Keltner width) reads against the bands it came from.
  emaSlope: "#a3e635",
  keltnerWidth: "#fb7185",
  obv: "#38bdf8",
  obvEma: "#fbbf24",
  // Event & calendar cycle sub-panes.
  halving: "#f59e0b",
  halvingTo: "#38bdf8",
  calendar: "#a78bfa",
  level: "rgba(147,157,173,0.32)",
  benchmark: "#6b7587",
  seriesA: "#3b82f6",
  seriesB: "#f59e0b",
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

/** Hull MAs likewise, from a palette shared with neither EMAs nor SMAs. */
export function hmaColor(index: number): string {
  return CHART.hma[index % CHART.hma.length];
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
