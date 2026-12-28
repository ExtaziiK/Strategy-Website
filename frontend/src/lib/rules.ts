import { coinOf, type CoinSymbol } from "./coins";
import { formatNumber, splitTimeframe } from "./format";
import { detectPeriodMode, type PeriodMode } from "./period-windows";
import {
  DIRECTIONS,
  type Direction,
  type FundingMode,
  type SizingMode,
  type StrategyConfig,
  type StrategyRule,
} from "./types";

// Period windows live in their own module, but stay importable from here (where they started).
export * from "./period-windows";

export interface IndicatorOption {
  value: string;
  label: string;
}

export interface IndicatorGroup {
  label: string;
  options: IndicatorOption[];
}

/** Grouped for the rule editor's <optgroup>s; must stay in sync with models.INDICATORS. */
export const INDICATOR_GROUPS: IndicatorGroup[] = [
  {
    label: "Price & Trend",
    options: [
      { value: "price", label: "Price" },
      { value: "ema", label: "EMA" },
      { value: "sma", label: "SMA" },
      { value: "hma", label: "Hull MA (HMA)" },
      { value: "vwap", label: "VWAP (rolling)" },
      { value: "supertrend", label: "Supertrend" },
      { value: "bb_upper", label: "Bollinger Upper" },
      { value: "bb_middle", label: "Bollinger Middle" },
      { value: "bb_lower", label: "Bollinger Lower" },
      { value: "keltner_upper", label: "Keltner Upper" },
      { value: "keltner_lower", label: "Keltner Lower" },
      { value: "donchian_high", label: "Donchian High" },
      { value: "donchian_low", label: "Donchian Low" },
      { value: "ichimoku_tenkan", label: "Ichimoku Tenkan" },
      { value: "ichimoku_kijun", label: "Ichimoku Kijun" },
    ],
  },
  {
    label: "Momentum & Oscillators",
    options: [
      { value: "rsi", label: "RSI" },
      { value: "macd", label: "MACD" },
      { value: "macd_signal", label: "MACD signal" },
      { value: "macd_hist", label: "MACD hist" },
      { value: "stoch_k", label: "Stochastic %K" },
      { value: "stoch_d", label: "Stochastic %D" },
      { value: "cci", label: "CCI" },
      { value: "williams_r", label: "Williams %R" },
      { value: "mfi", label: "Money Flow Index (MFI)" },
      { value: "cmf", label: "Chaikin Money Flow" },
      { value: "roc", label: "Rate of Change %" },
      { value: "ema_slope", label: "EMA Slope (%/bar)" },
      { value: "zscore", label: "Z-Score" },
    ],
  },
  {
    label: "Volatility & Trend Strength",
    options: [
      { value: "supertrend_dir", label: "Supertrend Direction (+1/−1)" },
      { value: "atr", label: "ATR" },
      { value: "atr_pct", label: "ATR % of Price" },
      { value: "bb_width", label: "Bollinger Width %" },
      { value: "keltner_width", label: "Keltner Width %" },
      { value: "bb_pct_b", label: "Bollinger %B" },
      { value: "adx", label: "ADX" },
      { value: "drawdown", label: "Drawdown from High %" },
    ],
  },
  {
    label: "Volume",
    options: [
      { value: "volume_ratio", label: "Volume Ratio" },
      { value: "obv", label: "On-Balance Volume (OBV)" },
      { value: "obv_ema", label: "OBV EMA" },
    ],
  },
  {
    label: "Sentiment & News",
    options: [
      { value: "news_sentiment", label: "News Sentiment (−100..+100)" },
      { value: "news_shock", label: "News Shock (−100..+100)" },
      { value: "news_volume", label: "News Volume Spike (×)" },
      { value: "fear_greed", label: "Fear & Greed Index" },
      { value: "funding_rate", label: "Perp Funding Rate (%/8h)" },
    ],
  },
  {
    label: "Events & Cycles",
    options: [
      { value: "halving_days", label: "Days from BTC Halving" },
      { value: "days_since_halving", label: "Days since Halving" },
      { value: "days_to_halving", label: "Days to next Halving" },
      { value: "month_of_year", label: "Month of Year (1–12)" },
      { value: "day_of_week", label: "Day of Week (1–7)" },
      { value: "day_of_month", label: "Day of Month (1–31)" },
    ],
  },
];

/** The same indicators as a flat list. */
export const INDICATORS: readonly IndicatorOption[] = INDICATOR_GROUPS.flatMap((group) => group.options);

export const COMPARATORS = [
  { value: ">", label: "is above" },
  { value: "<", label: "is below" },
  { value: "crosses_above", label: "crosses above" },
  { value: "crosses_below", label: "crosses below" },
] as const;

/** indicator -> default period. Must stay in sync with models.PERIOD_INDICATORS. */
export const DEFAULT_PERIODS: Record<string, number> = {
  ema: 20,
  sma: 50,
  rsi: 14,
  atr: 14,
  bb_upper: 20,
  bb_middle: 20,
  bb_lower: 20,
  donchian_high: 20,
  donchian_low: 20,
  stoch_k: 14,
  stoch_d: 14,
  adx: 14,
  roc: 14,
  volume_ratio: 20,
  drawdown: 90,
  vwap: 20,
  supertrend: 10,
  supertrend_dir: 10,
  keltner_upper: 20,
  keltner_lower: 20,
  ichimoku_tenkan: 9,
  ichimoku_kijun: 26,
  cci: 20,
  williams_r: 14,
  mfi: 14,
  cmf: 20,
  atr_pct: 14,
  bb_width: 20,
  bb_pct_b: 20,
  zscore: 20,
  // Engine v7
  hma: 20,
  ema_slope: 20,
  keltner_width: 20,
  obv_ema: 20,
};

export const PERIOD_INDICATORS: ReadonlySet<string> = new Set(Object.keys(DEFAULT_PERIODS));
export const MAX_PERIOD = 1000;
export const MAX_CONFIRM_BARS = 20;
export const MAX_TIME_STOP_CANDLES = 2000;

// ── Multi-timeframe rules (engine v5) ─────────────────────────────────────────

/** Must stay in sync with models.UNIT_MS. */
const TIMEFRAME_UNIT_MS: Record<string, number> = { h: 3_600_000, d: 86_400_000, w: 604_800_000 };
const TIMEFRAME_RE = /^(\d+)([hdw])$/;

/** `"4h"` -> 14_400_000. `0` for anything unparseable, so comparisons stay safe. */
export function timeframeToMs(tf: string): number {
  const match = TIMEFRAME_RE.exec(tf.trim().toLowerCase());
  if (!match) return 0;
  return Number(match[1]) * TIMEFRAME_UNIT_MS[match[2]];
}

/** The presets a rule may be lifted onto, so a rule can only ever look *up* from the strategy. */
const HIGHER_TIMEFRAMES = ["1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w"] as const;

/** Timeframe presets strictly higher than `baseTf`, as `<Select>` options. */
export function higherTimeframeOptions(baseTf: string): { value: string; label: string }[] {
  const baseMs = timeframeToMs(baseTf);
  return HIGHER_TIMEFRAMES.filter((tf) => timeframeToMs(tf) > baseMs).map((tf) => ({
    value: tf,
    label: tf.toUpperCase(),
  }));
}

/** Indicators whose natural range is 0–100, so number inputs can be clamped. */
export const BOUNDED_INDICATORS: ReadonlySet<string> = new Set([
  "rsi",
  "stoch_k",
  "stoch_d",
  "adx",
  "mfi",
  "fear_greed",
  "drawdown",
]);

export type ValueKind =
  | "number"
  | "price"
  | "ema"
  | "sma"
  | "hma"
  | "vwap"
  | "supertrend"
  | "supertrend_dir"
  | "bb_upper"
  | "bb_middle"
  | "bb_lower"
  | "keltner_upper"
  | "keltner_lower"
  | "donchian_high"
  | "donchian_low"
  | "ichimoku_tenkan"
  | "ichimoku_kijun"
  | "rsi"
  | "stoch_k"
  | "stoch_d"
  | "macd"
  | "macd_signal"
  | "macd_hist"
  | "cci"
  | "williams_r"
  | "mfi"
  | "cmf"
  | "atr"
  | "atr_pct"
  | "bb_width"
  | "bb_pct_b"
  | "adx"
  | "roc"
  | "ema_slope"
  | "zscore"
  | "keltner_width"
  | "volume_ratio"
  | "obv"
  | "obv_ema"
  | "drawdown"
  | "fear_greed"
  | "funding_rate"
  | "news_sentiment"
  | "news_volume"
  | "news_shock"
  | "halving_days"
  | "days_since_halving"
  | "days_to_halving"
  | "month_of_year"
  | "day_of_week"
  | "day_of_month";

const KIND_LABELS: Record<ValueKind, string> = {
  number: "Number",
  price: "Price",
  ema: "EMA",
  sma: "SMA",
  hma: "HMA",
  vwap: "VWAP",
  supertrend: "Supertrend",
  supertrend_dir: "Supertrend Dir",
  bb_upper: "Bollinger Upper",
  bb_middle: "Bollinger Middle",
  bb_lower: "Bollinger Lower",
  keltner_upper: "Keltner Upper",
  keltner_lower: "Keltner Lower",
  donchian_high: "Donchian High",
  donchian_low: "Donchian Low",
  ichimoku_tenkan: "Ichimoku Tenkan",
  ichimoku_kijun: "Ichimoku Kijun",
  rsi: "RSI",
  stoch_k: "Stochastic %K",
  stoch_d: "Stochastic %D",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
  cci: "CCI",
  williams_r: "Williams %R",
  mfi: "MFI",
  cmf: "CMF",
  atr: "ATR",
  atr_pct: "ATR %",
  bb_width: "Bollinger Width %",
  bb_pct_b: "Bollinger %B",
  adx: "ADX",
  roc: "Rate of Change %",
  ema_slope: "EMA Slope %",
  zscore: "Z-Score",
  keltner_width: "Keltner Width %",
  volume_ratio: "Volume Ratio",
  obv: "OBV",
  obv_ema: "OBV EMA",
  drawdown: "Drawdown from High %",
  fear_greed: "Fear & Greed Index",
  funding_rate: "Funding Rate %/8h",
  news_sentiment: "News Sentiment",
  news_volume: "News Volume",
  news_shock: "News Shock",
  halving_days: "Days from BTC Halving",
  days_since_halving: "Days since Halving",
  days_to_halving: "Days to next Halving",
  month_of_year: "Month of Year",
  day_of_week: "Day of Week",
  day_of_month: "Day of Month",
};

/** Indicators that share a unit, so a comparison (and a sensible sweep range) makes sense. */
export type Family =
  | "price"
  | "supertrend_dir"
  | "rsi"
  | "stoch"
  | "macd"
  | "cci"
  | "williams_r"
  | "mfi"
  | "cmf"
  | "atr"
  | "atr_pct"
  | "band_width"
  | "bb_pct_b"
  | "adx"
  | "roc"
  | "ema_slope"
  | "zscore"
  | "volume_ratio"
  | "obv"
  | "drawdown"
  | "fear_greed"
  | "funding_rate"
  | "news_sentiment"
  | "news_volume"
  | "news_shock"
  | "halving_days"
  | "halving_distance"
  | "month_of_year"
  | "day_of_week"
  | "day_of_month";

const FAMILIES: Record<string, Family> = {
  price: "price",
  ema: "price",
  sma: "price",
  hma: "price",
  vwap: "price",
  supertrend: "price",
  supertrend_dir: "supertrend_dir",
  bb_upper: "price",
  bb_middle: "price",
  bb_lower: "price",
  keltner_upper: "price",
  keltner_lower: "price",
  donchian_high: "price",
  donchian_low: "price",
  ichimoku_tenkan: "price",
  ichimoku_kijun: "price",
  rsi: "rsi",
  stoch_k: "stoch",
  stoch_d: "stoch",
  macd: "macd",
  macd_signal: "macd",
  macd_hist: "macd",
  cci: "cci",
  williams_r: "williams_r",
  mfi: "mfi",
  cmf: "cmf",
  atr: "atr",
  atr_pct: "atr_pct",
  // Both widths are % of their own midline, so a TTM-style squeeze (BB inside Keltner) compares them.
  bb_width: "band_width",
  keltner_width: "band_width",
  bb_pct_b: "bb_pct_b",
  adx: "adx",
  roc: "roc",
  ema_slope: "ema_slope",
  zscore: "zscore",
  volume_ratio: "volume_ratio",
  // OBV's level is relative to wherever the window starts, so it is compared with its own average.
  obv: "obv",
  obv_ema: "obv",
  drawdown: "drawdown",
  fear_greed: "fear_greed",
  funding_rate: "funding_rate",
  news_sentiment: "news_sentiment",
  news_volume: "news_volume",
  news_shock: "news_shock",
  halving_days: "halving_days",
  days_since_halving: "halving_distance",
  days_to_halving: "halving_distance",
  month_of_year: "month_of_year",
  day_of_week: "day_of_week",
  day_of_month: "day_of_month",
};

export function family(indicator: string): Family {
  return FAMILIES[indicator] ?? "price";
}

const FAMILY_KINDS: Record<Family, ValueKind[]> = {
  price: [
    "number",
    "price",
    "ema",
    "sma",
    "hma",
    "vwap",
    "supertrend",
    "bb_upper",
    "bb_middle",
    "bb_lower",
    "keltner_upper",
    "keltner_lower",
    "donchian_high",
    "donchian_low",
    "ichimoku_tenkan",
    "ichimoku_kijun",
  ],
  supertrend_dir: ["number"],
  rsi: ["number", "rsi"],
  stoch: ["number", "stoch_k", "stoch_d"],
  macd: ["number", "macd", "macd_signal", "macd_hist"],
  cci: ["number", "cci"],
  williams_r: ["number", "williams_r"],
  mfi: ["number", "mfi"],
  cmf: ["number", "cmf"],
  atr: ["number", "atr"],
  atr_pct: ["number", "atr_pct"],
  band_width: ["number", "bb_width", "keltner_width"],
  bb_pct_b: ["number", "bb_pct_b"],
  adx: ["number", "adx"],
  roc: ["number", "roc"],
  ema_slope: ["number", "ema_slope"],
  zscore: ["number", "zscore"],
  volume_ratio: ["number", "volume_ratio"],
  obv: ["number", "obv", "obv_ema"],
  drawdown: ["number", "drawdown"],
  fear_greed: ["number"],
  funding_rate: ["number"],
  news_sentiment: ["number"],
  news_volume: ["number"],
  news_shock: ["number"],
  halving_days: ["number"],
  halving_distance: ["number", "days_since_halving", "days_to_halving"],
  month_of_year: ["number"],
  day_of_week: ["number"],
  day_of_month: ["number"],
};

/** Comparison targets that make sense for an indicator (plus the current one, if unusual). */
export function valueKindsFor(indicator: string, current: ValueKind): { value: ValueKind; label: string }[] {
  const kinds = [...FAMILY_KINDS[family(indicator)]];
  if (!kinds.includes(current)) kinds.push(current);
  return kinds.map((k) => ({ value: k, label: KIND_LABELS[k] }));
}

// Longest alternative first, so "bb_upper_20" never matches a shorter prefix (same as the backend).
const PERIOD_PATTERN = [...PERIOD_INDICATORS].sort((a, b) => b.length - a.length || a.localeCompare(b)).join("|");
const PERIOD_RE = new RegExp(`^(${PERIOD_PATTERN})_(\\d+)$`);
const PLAIN_SERIES: ReadonlySet<string> = new Set([
  "price",
  "macd",
  "macd_signal",
  "macd_hist",
  "fear_greed",
  "funding_rate",
  "news_sentiment",
  "news_volume",
  "news_shock",
  "halving_days",
  "days_since_halving",
  "days_to_halving",
  "month_of_year",
  "day_of_week",
  "day_of_month",
  "obv",
]);

export interface ParsedValue {
  kind: ValueKind;
  period: number;
  number: number;
}

export function parseValue(value: number | string): ParsedValue {
  if (typeof value === "number") return { kind: "number", period: 0, number: value };
  const text = value.trim().toLowerCase();
  const asNumber = Number(text);
  if (text !== "" && Number.isFinite(asNumber)) return { kind: "number", period: 0, number: asNumber };
  const match = PERIOD_RE.exec(text);
  if (match) return { kind: match[1] as ValueKind, period: Number(match[2]), number: 0 };
  if (PLAIN_SERIES.has(text)) return { kind: text as ValueKind, period: 0, number: 0 };
  return { kind: "number", period: 0, number: 0 };
}

export function buildValue(kind: ValueKind, period: number, number: number): number | string {
  if (kind === "number") return number;
  if (PERIOD_INDICATORS.has(kind)) return `${kind}_${period}`;
  return kind;
}

/** A slower period reads better as a comparison target than the indicator's own default. */
const COMPARE_PERIODS: Record<string, number> = { ema: 50, sma: 200, hma: 50 };

const comparePeriod = (kind: string) => COMPARE_PERIODS[kind] ?? DEFAULT_PERIODS[kind] ?? 14;

/** A sensible threshold when comparing `indicator` with a plain number. */
function defaultThreshold(indicator: string): number {
  switch (family(indicator)) {
    case "rsi":
      return 50;
    case "stoch":
      return 20;
    case "cci":
      return -100;
    case "williams_r":
      return -80;
    case "mfi":
      return 20;
    case "cmf":
      return 0;
    case "supertrend_dir":
      return 0;
    case "adx":
      return 25;
    case "roc":
      return 0;
    case "atr_pct":
      return 2;
    case "band_width":
      return 5;
    case "ema_slope":
      return 0;
    case "obv":
      return 0;
    case "bb_pct_b":
      return 20;
    case "zscore":
      return -2;
    case "volume_ratio":
      return 1.5;
    case "drawdown":
      return 20;
    case "fear_greed":
      return 25;
    case "funding_rate":
      return 0;
    case "news_sentiment":
      return 25;
    case "news_volume":
      return 2;
    case "news_shock":
      return -50;
    case "halving_days":
      return -180;
    case "halving_distance":
      return 365;
    case "month_of_year":
      return 10;
    case "day_of_week":
      return 5;
    case "day_of_month":
      return 15;
    case "atr":
      return 500;
    case "macd":
      return 0;
    default:
      return 50_000;
  }
}

/** A sensible comparison value when switching a rule to `kind`. */
export function defaultValue(indicator: string, kind: ValueKind): number | string {
  if (kind === "number") return defaultThreshold(indicator);
  if (PERIOD_INDICATORS.has(kind)) return `${kind}_${comparePeriod(kind)}`;
  return kind;
}

/**
 * The condition each indicator starts with: the way it is most often used.
 * Band rules read from the band's side ("Bollinger Lower > Price" = price under the lower band),
 * because the band is the left-hand side of the rule.
 */
const DEFAULT_RULES: Record<string, [comparator: string, value: number | string]> = {
  price: ["crosses_above", "ema_50"],
  ema: ["crosses_above", "ema_50"],
  sma: ["crosses_above", "sma_200"],
  hma: ["crosses_above", "hma_50"],
  vwap: ["<", "price"],
  supertrend: ["<", "price"],
  supertrend_dir: [">", 0],
  bb_upper: ["<", "price"],
  bb_middle: ["<", "price"],
  bb_lower: [">", "price"],
  keltner_upper: ["<", "price"],
  keltner_lower: [">", "price"],
  donchian_high: ["<", "price"],
  donchian_low: [">", "price"],
  ichimoku_tenkan: ["crosses_above", "ichimoku_kijun_26"],
  ichimoku_kijun: ["<", "price"],
  rsi: ["<", 30],
  macd: ["crosses_above", "macd_signal"],
  macd_signal: ["crosses_below", "macd"],
  macd_hist: ["crosses_above", 0],
  stoch_k: ["<", 20],
  stoch_d: ["<", 20],
  cci: ["<", -100],
  williams_r: ["<", -80],
  mfi: ["<", 20],
  cmf: [">", 0],
  roc: [">", 0],
  ema_slope: [">", 0],
  zscore: ["<", -2],
  atr: [">", 500],
  atr_pct: [">", 2],
  bb_width: ["<", 5],
  // Keltner wider than Bollinger = the bands sit inside the channel: a volatility squeeze.
  keltner_width: [">", "bb_width_20"],
  bb_pct_b: ["<", 10],
  adx: [">", 25],
  volume_ratio: [">", 1.5],
  obv: ["crosses_above", "obv_ema_20"],
  obv_ema: ["<", "obv"],
  drawdown: [">", 20],
  fear_greed: ["<", 25],
  funding_rate: ["<", 0],
  news_sentiment: [">", 25],
  news_volume: [">", 2],
  news_shock: ["<", -50],
  halving_days: [">", -180],
  days_since_halving: ["<", 365],
  days_to_halving: ["<", 180],
  month_of_year: [">", 9],
  day_of_week: ["<", 6],
  day_of_month: ["<", 15],
};

export function defaultRule(indicator = "rsi"): StrategyRule {
  const preset = DEFAULT_RULES[indicator];
  if (!preset) return { indicator: "rsi", params: { period: 14 }, comparator: "<", value: 30, delta_pct: 0 };
  const period = DEFAULT_PERIODS[indicator];
  const [comparator, value] = preset;
  return { indicator, params: period ? { period } : {}, comparator, value, delta_pct: 0 };
}

/** Switch the indicator, keeping the rest of the rule when it still makes sense. */
export function changeIndicator(rule: StrategyRule, indicator: string): StrategyRule {
  if (family(rule.indicator) !== family(indicator)) return defaultRule(indicator);
  const params: Record<string, number> = PERIOD_INDICATORS.has(indicator)
    ? { period: rule.params.period ?? DEFAULT_PERIODS[indicator] }
    : {};
  return { ...rule, indicator, params };
}

/** Compact names used in rule descriptions and chart legends. */
const SERIES_LABELS: Record<string, string> = {
  price: "Price",
  ema: "EMA",
  sma: "SMA",
  hma: "HMA",
  vwap: "VWAP",
  supertrend: "Supertrend",
  supertrend_dir: "Supertrend Dir",
  bb_upper: "Bollinger Upper",
  bb_middle: "Bollinger Middle",
  bb_lower: "Bollinger Lower",
  keltner_upper: "Keltner Upper",
  keltner_lower: "Keltner Lower",
  donchian_high: "Donchian High",
  donchian_low: "Donchian Low",
  ichimoku_tenkan: "Tenkan-sen",
  ichimoku_kijun: "Kijun-sen",
  rsi: "RSI",
  stoch_k: "Stoch %K",
  stoch_d: "Stoch %D",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
  cci: "CCI",
  williams_r: "Williams %R",
  mfi: "MFI",
  cmf: "CMF",
  atr: "ATR",
  atr_pct: "ATR %",
  bb_width: "BB Width",
  bb_pct_b: "BB %B",
  adx: "ADX",
  roc: "ROC",
  ema_slope: "EMA Slope",
  zscore: "Z-Score",
  keltner_width: "Keltner Width",
  volume_ratio: "Volume Ratio",
  obv: "OBV",
  obv_ema: "OBV EMA",
  drawdown: "Drawdown",
  fear_greed: "Fear & Greed",
  funding_rate: "Funding Rate",
  news_sentiment: "News Sentiment",
  news_volume: "News Volume",
  news_shock: "News Shock",
  halving_days: "Days from Halving",
  days_since_halving: "Days since Halving",
  days_to_halving: "Days to Halving",
  month_of_year: "Month",
  day_of_week: "Day of Week",
  day_of_month: "Day of Month",
};

export function indicatorLabel(indicator: string, params?: Record<string, number>): string {
  const base = SERIES_LABELS[indicator] ?? indicator.toUpperCase();
  if (!PERIOD_INDICATORS.has(indicator)) return base;
  return `${base}(${params?.period ?? DEFAULT_PERIODS[indicator]})`;
}

/**
 * "ema_50" -> "EMA 50", "bb_upper_20" -> "Bollinger Upper 20", "macd_signal" -> "MACD signal".
 * A multi-timeframe column carries its timeframe: "ema_200@1d" -> "EMA 200 (1D)",
 * "close@1d" -> "Price (1D)".
 */
export function seriesLabel(key: string): string {
  const at = key.indexOf("@");
  if (at >= 0) {
    const suffix = ` (${key.slice(at + 1).toUpperCase()})`;
    return `${seriesLabel(key.slice(0, at))}${suffix}`;
  }
  if (key === "close") return SERIES_LABELS.price;
  const match = PERIOD_RE.exec(key);
  if (match) return `${SERIES_LABELS[match[1]]} ${match[2]}`;
  return SERIES_LABELS[key] ?? key;
}

/** The Fear & Greed Index band a reading falls in. */
export function fearGreedZone(value: number): string {
  if (value < 25) return "Extreme Fear";
  if (value < 45) return "Fear";
  if (value <= 55) return "Neutral";
  if (value <= 74) return "Greed";
  return "Extreme Greed";
}

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function monthName(value: number): string {
  return MONTH_NAMES[Math.round(value) - 1] ?? String(Math.round(value));
}

export function dayOfWeekName(value: number): string {
  return DAY_NAMES[Math.round(value) - 1] ?? String(Math.round(value));
}

export function valueLabel(value: number | string): string {
  const parsed = parseValue(value);
  if (parsed.kind === "number") return formatNumber(parsed.number);
  return indicatorLabel(parsed.kind, { period: parsed.period });
}

const COMPARATOR_TEXT: Record<string, string> = {
  ">": ">",
  "<": "<",
  crosses_above: "crosses above",
  crosses_below: "crosses below",
};

/** "RSI(14) < 30", "Price crosses above EMA(50) +0.5%", "[1D] EMA(50) > EMA(200) ×3 bars". */
export function describeRule(rule: StrategyRule): string {
  const lhs = indicatorLabel(rule.indicator, rule.params);
  const cmp = COMPARATOR_TEXT[rule.comparator] ?? rule.comparator;
  const prefix = rule.timeframe ? `[${rule.timeframe.toUpperCase()}] ` : "";
  let text = `${prefix}${lhs} ${cmp} ${valueLabel(rule.value)}`;
  if (rule.delta_pct && parseValue(rule.value).kind !== "number") {
    const below = rule.comparator === "<" || rule.comparator === "crosses_below";
    text += ` ${below ? "−" : "+"}${formatNumber(rule.delta_pct)}%`;
  }
  const confirm = Math.round(rule.confirm_bars ?? 1);
  if (confirm > 1 && (rule.comparator === ">" || rule.comparator === "<")) {
    text += ` ×${confirm} bars`;
  }
  return text;
}

/** "RSI(14) > 75 or Fear & Greed > 75". */
export function describeRules(rules: StrategyRule[], logic: "and" | "or" = "and"): string {
  return rules.map(describeRule).join(logic === "or" ? " or " : " and ");
}

/** The protective exits shared by both sides, as readable fragments. */
function protectiveExits(config: StrategyConfig): string[] {
  return [
    config.trailing_stop_atr ? `trailing stop ${formatNumber(config.trailing_stop_atr)}× ATR(${config.trailing_stop_atr_period})` : "",
    config.trailing_stop_pct ? `trailing stop ${formatNumber(config.trailing_stop_pct)}%` : "",
    config.stop_loss_pct ? `stop loss ${formatNumber(config.stop_loss_pct)}%` : "",
    config.stop_loss_atr ? `stop loss ${formatNumber(config.stop_loss_atr)}× ATR(${config.trailing_stop_atr_period})` : "",
    config.take_profit_pct ? `take profit ${formatNumber(config.take_profit_pct)}%` : "",
    config.take_profit_atr ? `take profit ${formatNumber(config.take_profit_atr)}× ATR(${config.trailing_stop_atr_period})` : "",
    config.time_stop_candles ? `time stop ${config.time_stop_candles} bars` : "",
    config.news_emergency_exit_score ? `news shock exit ±${formatNumber(config.news_emergency_exit_score)}` : "",
    config.breakeven_trigger_pct
      ? config.breakeven_offset_pct
        ? `profit-lock +${formatNumber(config.breakeven_trigger_pct)}% → +${formatNumber(config.breakeven_offset_pct)}%`
        : `breakeven at +${formatNumber(config.breakeven_trigger_pct)}%`
      : "",
    partialTpText(config),
  ].filter(Boolean);
}

/** "scale out 50% at +4%, runner stop to breakeven"; `""` while the partial take profit is off. */
function partialTpText(config: StrategyConfig): string {
  const trigger = positive(config.partial_tp_pct);
  if (trigger === null) return "";
  const size = partialSize(config.partial_tp_size_pct);
  let text = `scale out ${formatNumber(size)}% at +${formatNumber(trigger)}%`;
  if (config.partial_tp_move_sl_to_be) {
    const offset = nonNegative(config.breakeven_offset_pct, 0);
    text += offset > 0 ? `, runner stop to +${formatNumber(offset)}%` : ", runner stop to breakeven";
  }
  return text;
}

/** Everything that can close a long position, as one readable line. */
export function describeExits(config: StrategyConfig): string {
  const rules = config.sell_rules.length ? describeRules(config.sell_rules, config.sell_logic ?? "and") : "";
  return [rules, ...protectiveExits(config)].filter(Boolean).join(" or ");
}

/** Everything that can close a short position, as one readable line. */
export function describeCovers(config: StrategyConfig): string {
  const cover = config.cover_rules ?? [];
  const rules = cover.length ? describeRules(cover, config.cover_logic ?? "and") : "";
  return [rules, ...protectiveExits(config)].filter(Boolean).join(" or ");
}

export const directionOf = (config: StrategyConfig): Direction => config.direction ?? "long";

export const leverageOf = (config: StrategyConfig): number =>
  typeof config.leverage === "number" && Number.isFinite(config.leverage) && config.leverage > 1 ? config.leverage : 1;

/** "Short only" / "Long & Short"; `null` for a plain long-only strategy. */
export function directionBadge(config: StrategyConfig): string | null {
  const dir = directionOf(config);
  if (dir === "long") return null;
  return DIRECTIONS.find((d) => d.value === dir)?.label ?? dir;
}

/** Short risk-management labels for the badge rows on cards and results. */
export function riskBadges(config: StrategyConfig): string[] {
  const badges: string[] = [];
  const leverage = leverageOf(config);
  if (leverage > 1) badges.push(`${formatNumber(leverage)}× leverage`);
  if (config.stop_loss_pct) badges.push(`SL ${formatNumber(config.stop_loss_pct)}%`);
  if (config.stop_loss_atr) badges.push(`SL ${formatNumber(config.stop_loss_atr)}× ATR`);
  if (config.take_profit_pct) badges.push(`TP ${formatNumber(config.take_profit_pct)}%`);
  if (config.take_profit_atr) badges.push(`TP ${formatNumber(config.take_profit_atr)}× ATR`);
  if (config.trailing_stop_atr) badges.push(`Trail ${formatNumber(config.trailing_stop_atr)}× ATR`);
  if (config.trailing_stop_pct) badges.push(`Trail ${formatNumber(config.trailing_stop_pct)}%`);
  if (config.time_stop_candles) badges.push(`Time stop ${config.time_stop_candles}`);
  if (config.news_block_long_below != null || config.news_block_short_above != null) {
    badges.push("News guard");
  }
  if (config.news_emergency_exit_score) {
    badges.push(`News exit ±${formatNumber(config.news_emergency_exit_score)}`);
  }
  if (config.breakeven_trigger_pct) {
    badges.push(
      config.breakeven_offset_pct
        ? `Lock +${formatNumber(config.breakeven_trigger_pct)}%→+${formatNumber(config.breakeven_offset_pct)}%`
        : `BE +${formatNumber(config.breakeven_trigger_pct)}%`,
    );
  }
  const partialTp = positive(config.partial_tp_pct);
  if (partialTp !== null) {
    const size = formatNumber(partialSize(config.partial_tp_size_pct));
    badges.push(`Scale-out ${size}% at +${formatNumber(partialTp)}%${config.partial_tp_move_sl_to_be ? " → BE" : ""}`);
  }
  const sizing = asSizingMode(config.sizing_mode);
  if (sizing === "volatility_target" && positive(config.target_vol_pct) !== null) {
    badges.push(`Vol target ${formatNumber(config.target_vol_pct as number)}%`);
  } else if (sizing === "risk_per_trade" && positive(config.risk_per_trade_pct) !== null) {
    badges.push(`Risk ${formatNumber(config.risk_per_trade_pct as number)}%/trade`);
  }
  if (config.max_drawdown_pct) badges.push(`Max DD ${formatNumber(config.max_drawdown_pct)}%`);
  const pauseAfter = count(config.max_consecutive_losses_pause);
  const pauseFor = count(config.loss_pause_candles);
  if (pauseAfter > 0 && pauseFor > 0) badges.push(`Pause ${pauseFor} after ${pauseAfter} losses`);
  if (config.cooldown_candles) badges.push(`Cooldown ${config.cooldown_candles}`);
  if (config.slippage_pct) badges.push(`Slip ${formatNumber(config.slippage_pct)}%`);
  if (config.funding_mode === "historical") badges.push("Funding Hist");
  else if (config.funding_mode === "fixed" && config.funding_rate_8h) {
    const rate = config.funding_rate_8h;
    badges.push(`Funding ${rate > 0 ? "+" : "−"}${formatNumber(Math.abs(rate))}%/8h`);
  }
  return badges;
}

// ── Drafts: editable copies of a config with stable ids for React keys ─────────

export type DraftRule = StrategyRule & { id: string };

type DraftOnly =
  | "buy_rules"
  | "sell_rules"
  | "filters"
  | "short_rules"
  | "cover_rules"
  | "short_filters"
  | "direction"
  | "buy_logic"
  | "sell_logic"
  | "short_logic"
  | "cover_logic"
  | "leverage"
  | "coin"
  | "stop_loss_pct"
  | "take_profit_pct"
  | "trailing_stop_pct"
  | "max_drawdown_pct"
  | "cooldown_candles"
  | "breakeven_trigger_pct"
  | "breakeven_offset_pct"
  | "slippage_pct"
  | "funding_mode"
  | "funding_rate_8h"
  | "stop_loss_atr"
  | "take_profit_atr"
  | "time_stop_candles"
  | "news_block_long_below"
  | "news_block_short_above"
  | "news_emergency_exit_score"
  | "sizing_mode"
  | "target_vol_pct"
  | "vol_lookback_bars"
  | "risk_per_trade_pct"
  | "partial_tp_pct"
  | "partial_tp_size_pct"
  | "partial_tp_move_sl_to_be"
  | "max_consecutive_losses_pause"
  | "loss_pause_candles";

/** Like `StrategyConfig`, but every field the form edits is present (never undefined). */
export interface DraftConfig extends Omit<StrategyConfig, DraftOnly> {
  buy_rules: DraftRule[];
  sell_rules: DraftRule[];
  filters: DraftRule[];
  short_rules: DraftRule[];
  cover_rules: DraftRule[];
  short_filters: DraftRule[];
  direction: Direction;
  buy_logic: "and" | "or";
  sell_logic: "and" | "or";
  short_logic: "and" | "or";
  cover_logic: "and" | "or";
  leverage: number;
  coin: CoinSymbol;
  stop_loss_pct: number | null;
  take_profit_pct: number | null;
  stop_loss_atr: number | null;
  take_profit_atr: number | null;
  time_stop_candles: number;
  news_block_long_below: number | null;
  news_block_short_above: number | null;
  news_emergency_exit_score: number | null;
  trailing_stop_pct: number | null;
  max_drawdown_pct: number | null;
  cooldown_candles: number;
  breakeven_trigger_pct: number | null;
  breakeven_offset_pct: number;
  slippage_pct: number;
  funding_mode: FundingMode;
  funding_rate_8h: number;
  sizing_mode: SizingMode;
  /** Kept while another sizing mode is selected, so switching back restores it. */
  target_vol_pct: number | null;
  vol_lookback_bars: number;
  risk_per_trade_pct: number | null;
  partial_tp_pct: number | null;
  partial_tp_size_pct: number;
  partial_tp_move_sl_to_be: boolean;
  max_consecutive_losses_pause: number;
  loss_pause_candles: number;
}

export interface Draft {
  name: string;
  periodMode: PeriodMode;
  config: DraftConfig;
}

let nextRuleId = 0;
export const newRuleId = () => `rule-${++nextRuleId}`;

const withId = (rule: StrategyRule): DraftRule => ({
  indicator: rule.indicator,
  params: { ...rule.params },
  comparator: rule.comparator,
  value: rule.value,
  delta_pct: rule.delta_pct ?? 0,
  timeframe: rule.timeframe || null,
  confirm_bars: Math.max(1, Math.round(rule.confirm_bars ?? 1)),
  id: newRuleId(),
});

/** 0, negatives and junk all mean "off" (older configs and the editor's empty state). */
const positive = (value: number | null | undefined): number | null =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;

/** Signed thresholds (like -30 or 0) are valid; only null/undefined/NaN mean "off". */
const finiteOrNull = (value: number | null | undefined): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

const logic = (value: string | null | undefined): "and" | "or" => (value === "or" ? "or" : "and");

const count = (value: number | null | undefined): number =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.round(value) : 0;

const asDirection = (value: string | null | undefined): Direction =>
  value === "short" || value === "both" ? value : "long";

const asFundingMode = (value: string | null | undefined): FundingMode =>
  value === "fixed" || value === "historical" ? value : "off";

/** 0 is a valid setting here (perfect fills / zero funding), so `positive` is the wrong filter. */
const nonNegative = (value: number | null | undefined, fallback: number): number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : fallback;

const asSizingMode = (value: string | null | undefined): SizingMode =>
  value === "volatility_target" || value === "risk_per_trade" ? value : "fixed_pct";

/** Size of the partial take profit as the engine reads it: 50% by default, clamped to 5–95%. */
const partialSize = (value: number | null | undefined): number =>
  typeof value === "number" && Number.isFinite(value) ? Math.min(95, Math.max(5, value)) : 50;

/** Kept as saved (even if out of range) so validation can point at it; only junk falls back. */
const finiteOr = (value: number | null | undefined, fallback: number): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

export function toDraft(name: string, config: StrategyConfig): Draft {
  return {
    name,
    periodMode: detectPeriodMode(config.start_date, config.end_date),
    config: {
      ...config,
      buy_rules: config.buy_rules.map(withId),
      sell_rules: config.sell_rules.map(withId),
      filters: (config.filters ?? []).map(withId),
      short_rules: (config.short_rules ?? []).map(withId),
      cover_rules: (config.cover_rules ?? []).map(withId),
      short_filters: (config.short_filters ?? []).map(withId),
      direction: asDirection(config.direction),
      buy_logic: logic(config.buy_logic),
      sell_logic: logic(config.sell_logic),
      short_logic: logic(config.short_logic),
      cover_logic: logic(config.cover_logic),
      // Kept as saved (even if out of range) so validation can point at it instead of hiding it.
      leverage: typeof config.leverage === "number" && Number.isFinite(config.leverage) ? config.leverage : 1,
      coin: coinOf(config),
      stop_loss_pct: positive(config.stop_loss_pct),
      take_profit_pct: positive(config.take_profit_pct),
      stop_loss_atr: positive(config.stop_loss_atr),
      take_profit_atr: positive(config.take_profit_atr),
      time_stop_candles: count(config.time_stop_candles),
      news_block_long_below: finiteOrNull(config.news_block_long_below),
      news_block_short_above: finiteOrNull(config.news_block_short_above),
      news_emergency_exit_score: positive(config.news_emergency_exit_score),
      trailing_stop_pct: positive(config.trailing_stop_pct),
      max_drawdown_pct: positive(config.max_drawdown_pct),
      cooldown_candles: count(config.cooldown_candles),
      breakeven_trigger_pct: positive(config.breakeven_trigger_pct),
      // 0 is a valid lock level (a plain breakeven stop), so `positive` is the wrong filter here.
      breakeven_offset_pct:
        typeof config.breakeven_offset_pct === "number" &&
        Number.isFinite(config.breakeven_offset_pct) &&
        config.breakeven_offset_pct >= 0
          ? config.breakeven_offset_pct
          : 0,
      slippage_pct: nonNegative(config.slippage_pct, 0),
      funding_mode: asFundingMode(config.funding_mode),
      // A negative 8h rate is meaningful (longs are paid to hold), so only junk falls back.
      funding_rate_8h:
        typeof config.funding_rate_8h === "number" && Number.isFinite(config.funding_rate_8h)
          ? config.funding_rate_8h
          : 0.01,
      sizing_mode: asSizingMode(config.sizing_mode),
      target_vol_pct: positive(config.target_vol_pct),
      vol_lookback_bars: Math.round(finiteOr(config.vol_lookback_bars, 20)),
      risk_per_trade_pct: positive(config.risk_per_trade_pct),
      partial_tp_pct: positive(config.partial_tp_pct),
      partial_tp_size_pct: finiteOr(config.partial_tp_size_pct, 50),
      partial_tp_move_sl_to_be: config.partial_tp_move_sl_to_be === true,
      max_consecutive_losses_pause: count(config.max_consecutive_losses_pause),
      loss_pause_candles: count(config.loss_pause_candles),
    },
  };
}

export function cloneDraft(draft: Draft, name = draft.name): Draft {
  return { ...toDraft(name, fromDraft(draft)), periodMode: draft.periodMode };
}

const stripRule = ({ indicator, params, comparator, value, delta_pct, timeframe, confirm_bars }: DraftRule): StrategyRule => {
  const isCross = comparator === "crosses_above" || comparator === "crosses_below";
  const bars = isCross ? 1 : Math.max(1, Math.round(confirm_bars ?? 1));
  return {
    indicator,
    params: PERIOD_INDICATORS.has(indicator) ? { period: params.period ?? DEFAULT_PERIODS[indicator] } : {},
    comparator,
    value,
    delta_pct: parseValue(value).kind === "number" ? 0 : delta_pct,
    // The backend normalises a rule timeframe equal to the strategy's back to null itself.
    timeframe: timeframe || null,
    confirm_bars: bars,
  };
};

/** The config to send to the API. */
export function fromDraft(draft: Draft): StrategyConfig {
  const c = draft.config;
  const [amount, unit] = splitTimeframe(c.timeframe);
  const useDates = draft.periodMode !== "lookback";
  // "Move stop to breakeven" belongs to the partial take profit; with it off the flag is noise.
  const moveRunnerToBe = c.partial_tp_pct !== null && c.partial_tp_move_sl_to_be;
  const pauseOn = c.max_consecutive_losses_pause > 0 && c.loss_pause_candles > 0;
  return {
    buy_rules: c.buy_rules.map(stripRule),
    sell_rules: c.sell_rules.map(stripRule),
    filters: c.filters.map(stripRule),
    direction: c.direction,
    short_rules: c.short_rules.map(stripRule),
    cover_rules: c.cover_rules.map(stripRule),
    short_filters: c.short_filters.map(stripRule),
    short_logic: c.short_logic,
    cover_logic: c.cover_logic,
    leverage: c.leverage,
    coin: c.coin,
    timeframe: `${amount}${unit}`,
    initial_balance: c.initial_balance,
    exchange: c.exchange,
    position_size_pct: c.position_size_pct,
    lookback_days: c.lookback_days,
    start_date: useDates ? c.start_date || null : null,
    end_date: useDates ? c.end_date || null : null,
    trailing_stop_atr: c.trailing_stop_atr,
    trailing_stop_atr_period: c.trailing_stop_atr_period,
    buy_logic: c.buy_logic,
    sell_logic: c.sell_logic,
    stop_loss_pct: c.stop_loss_pct,
    take_profit_pct: c.take_profit_pct,
    stop_loss_atr: c.stop_loss_atr,
    take_profit_atr: c.take_profit_atr,
    time_stop_candles: c.time_stop_candles,
    news_block_long_below: c.news_block_long_below,
    news_block_short_above: c.news_block_short_above,
    news_emergency_exit_score: c.news_emergency_exit_score,
    trailing_stop_pct: c.trailing_stop_pct,
    max_drawdown_pct: c.max_drawdown_pct,
    cooldown_candles: c.cooldown_candles,
    breakeven_trigger_pct: c.breakeven_trigger_pct,
    // The backend rejects an offset >= the trigger, so a disabled trigger sends 0 — unless the
    // partial take profit arms the breakeven stop on its runner, which sits at this same offset.
    breakeven_offset_pct: c.breakeven_trigger_pct !== null || moveRunnerToBe ? c.breakeven_offset_pct : 0,
    slippage_pct: c.slippage_pct,
    funding_mode: c.funding_mode,
    funding_rate_8h: c.funding_rate_8h,
    sizing_mode: c.sizing_mode,
    // A sizing knob only means something under its own mode; the other one goes out as "off".
    target_vol_pct: c.sizing_mode === "volatility_target" ? c.target_vol_pct : null,
    vol_lookback_bars: c.vol_lookback_bars,
    risk_per_trade_pct: c.sizing_mode === "risk_per_trade" ? c.risk_per_trade_pct : null,
    partial_tp_pct: c.partial_tp_pct,
    partial_tp_size_pct: c.partial_tp_size_pct,
    partial_tp_move_sl_to_be: moveRunnerToBe,
    // The pause needs both halves; one on its own is "off" to the engine, so send it as off.
    max_consecutive_losses_pause: pauseOn ? c.max_consecutive_losses_pause : 0,
    loss_pause_candles: pauseOn ? c.loss_pause_candles : 0,
  };
}

/** Every rule the engine actually evaluates for a config's direction. */
export function activeRules(config: StrategyConfig): StrategyRule[] {
  const dir = directionOf(config);
  const rules: StrategyRule[] = [];
  if (dir !== "short") rules.push(...config.buy_rules, ...config.sell_rules, ...(config.filters ?? []));
  if (dir !== "long") {
    rules.push(...(config.short_rules ?? []), ...(config.cover_rules ?? []), ...(config.short_filters ?? []));
  }
  return rules;
}

/** Rules that reference ATR (so the chart shows an ATR pane). */
export function usesSeries(config: StrategyConfig, prefix: string): boolean {
  return activeRules(config).some(
    (r) => r.indicator === prefix || (typeof r.value === "string" && r.value.startsWith(`${prefix}_`)),
  );
}
