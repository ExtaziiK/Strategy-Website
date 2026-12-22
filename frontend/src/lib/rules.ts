import { formatNumber, splitTimeframe } from "./format";
import { DIRECTIONS, FIRST_CANDLE_DATE, type Direction, type StrategyConfig, type StrategyRule } from "./types";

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
      { value: "bb_upper", label: "Bollinger Upper" },
      { value: "bb_middle", label: "Bollinger Middle" },
      { value: "bb_lower", label: "Bollinger Lower" },
      { value: "donchian_high", label: "Donchian High" },
      { value: "donchian_low", label: "Donchian Low" },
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
      { value: "roc", label: "Rate of Change %" },
    ],
  },
  {
    label: "Volatility, Trend & Volume",
    options: [
      { value: "atr", label: "ATR" },
      { value: "adx", label: "ADX" },
      { value: "volume_ratio", label: "Volume Ratio" },
      { value: "drawdown", label: "Drawdown from High %" },
    ],
  },
  {
    label: "Sentiment",
    options: [{ value: "fear_greed", label: "Fear & Greed Index" }],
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
};

export const PERIOD_INDICATORS: ReadonlySet<string> = new Set(Object.keys(DEFAULT_PERIODS));
export const MAX_PERIOD = 1000;

/** Indicators whose natural range is 0–100, so number inputs can be clamped. */
export const BOUNDED_INDICATORS: ReadonlySet<string> = new Set([
  "rsi",
  "stoch_k",
  "stoch_d",
  "adx",
  "fear_greed",
  "drawdown",
]);

export type ValueKind =
  | "number"
  | "price"
  | "ema"
  | "sma"
  | "bb_upper"
  | "bb_middle"
  | "bb_lower"
  | "donchian_high"
  | "donchian_low"
  | "rsi"
  | "stoch_k"
  | "stoch_d"
  | "macd"
  | "macd_signal"
  | "macd_hist"
  | "atr"
  | "adx"
  | "roc"
  | "volume_ratio"
  | "drawdown"
  | "fear_greed"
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
  bb_upper: "Bollinger Upper",
  bb_middle: "Bollinger Middle",
  bb_lower: "Bollinger Lower",
  donchian_high: "Donchian High",
  donchian_low: "Donchian Low",
  rsi: "RSI",
  stoch_k: "Stochastic %K",
  stoch_d: "Stochastic %D",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
  atr: "ATR",
  adx: "ADX",
  roc: "Rate of Change %",
  volume_ratio: "Volume Ratio",
  drawdown: "Drawdown from High %",
  fear_greed: "Fear & Greed Index",
  halving_days: "Days from BTC Halving",
  days_since_halving: "Days since Halving",
  days_to_halving: "Days to next Halving",
  month_of_year: "Month of Year",
  day_of_week: "Day of Week",
  day_of_month: "Day of Month",
};

type Family =
  | "price"
  | "rsi"
  | "stoch"
  | "macd"
  | "atr"
  | "adx"
  | "roc"
  | "volume_ratio"
  | "drawdown"
  | "fear_greed"
  | "halving_days"
  | "halving_distance"
  | "month_of_year"
  | "day_of_week"
  | "day_of_month";

const FAMILIES: Record<string, Family> = {
  price: "price",
  ema: "price",
  sma: "price",
  bb_upper: "price",
  bb_middle: "price",
  bb_lower: "price",
  donchian_high: "price",
  donchian_low: "price",
  rsi: "rsi",
  stoch_k: "stoch",
  stoch_d: "stoch",
  macd: "macd",
  macd_signal: "macd",
  macd_hist: "macd",
  atr: "atr",
  adx: "adx",
  roc: "roc",
  volume_ratio: "volume_ratio",
  drawdown: "drawdown",
  fear_greed: "fear_greed",
  halving_days: "halving_days",
  days_since_halving: "halving_distance",
  days_to_halving: "halving_distance",
  month_of_year: "month_of_year",
  day_of_week: "day_of_week",
  day_of_month: "day_of_month",
};

function family(indicator: string): Family {
  return FAMILIES[indicator] ?? "price";
}

const FAMILY_KINDS: Record<Family, ValueKind[]> = {
  price: ["number", "price", "ema", "sma", "bb_upper", "bb_middle", "bb_lower", "donchian_high", "donchian_low"],
  rsi: ["number", "rsi"],
  stoch: ["number", "stoch_k", "stoch_d"],
  macd: ["number", "macd", "macd_signal", "macd_hist"],
  atr: ["number", "atr"],
  adx: ["number", "adx"],
  roc: ["number", "roc"],
  volume_ratio: ["number", "volume_ratio"],
  drawdown: ["number", "drawdown"],
  fear_greed: ["number"],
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
  "halving_days",
  "days_since_halving",
  "days_to_halving",
  "month_of_year",
  "day_of_week",
  "day_of_month",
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
const COMPARE_PERIODS: Record<string, number> = { ema: 50, sma: 200 };

const comparePeriod = (kind: string) => COMPARE_PERIODS[kind] ?? DEFAULT_PERIODS[kind] ?? 14;

/** A sensible threshold when comparing `indicator` with a plain number. */
function defaultThreshold(indicator: string): number {
  switch (family(indicator)) {
    case "rsi":
      return 50;
    case "stoch":
      return 20;
    case "adx":
      return 25;
    case "roc":
      return 0;
    case "volume_ratio":
      return 1.5;
    case "drawdown":
      return 20;
    case "fear_greed":
      return 25;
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
  bb_upper: ["<", "price"],
  bb_middle: ["<", "price"],
  bb_lower: [">", "price"],
  donchian_high: ["<", "price"],
  donchian_low: [">", "price"],
  rsi: ["<", 30],
  macd: ["crosses_above", "macd_signal"],
  macd_signal: ["crosses_below", "macd"],
  macd_hist: ["crosses_above", 0],
  stoch_k: ["<", 20],
  stoch_d: ["<", 20],
  roc: [">", 0],
  atr: [">", 500],
  adx: [">", 25],
  volume_ratio: [">", 1.5],
  drawdown: [">", 20],
  fear_greed: ["<", 25],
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
  bb_upper: "Bollinger Upper",
  bb_middle: "Bollinger Middle",
  bb_lower: "Bollinger Lower",
  donchian_high: "Donchian High",
  donchian_low: "Donchian Low",
  rsi: "RSI",
  stoch_k: "Stoch %K",
  stoch_d: "Stoch %D",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
  atr: "ATR",
  adx: "ADX",
  roc: "ROC",
  volume_ratio: "Volume Ratio",
  drawdown: "Drawdown",
  fear_greed: "Fear & Greed",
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

/** "ema_50" -> "EMA 50", "bb_upper_20" -> "Bollinger Upper 20", "macd_signal" -> "MACD signal". */
export function seriesLabel(key: string): string {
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

/** "RSI(14) < 30", "Price crosses above EMA(50) +0.5%". */
export function describeRule(rule: StrategyRule): string {
  const lhs = indicatorLabel(rule.indicator, rule.params);
  const cmp = COMPARATOR_TEXT[rule.comparator] ?? rule.comparator;
  let text = `${lhs} ${cmp} ${valueLabel(rule.value)}`;
  if (rule.delta_pct && parseValue(rule.value).kind !== "number") {
    const below = rule.comparator === "<" || rule.comparator === "crosses_below";
    text += ` ${below ? "−" : "+"}${formatNumber(rule.delta_pct)}%`;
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
    config.take_profit_pct ? `take profit ${formatNumber(config.take_profit_pct)}%` : "",
  ].filter(Boolean);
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
  if (config.take_profit_pct) badges.push(`TP ${formatNumber(config.take_profit_pct)}%`);
  if (config.trailing_stop_atr) badges.push(`Trail ${formatNumber(config.trailing_stop_atr)}× ATR`);
  if (config.trailing_stop_pct) badges.push(`Trail ${formatNumber(config.trailing_stop_pct)}%`);
  if (config.max_drawdown_pct) badges.push(`Max DD ${formatNumber(config.max_drawdown_pct)}%`);
  if (config.cooldown_candles) badges.push(`Cooldown ${config.cooldown_candles}`);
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
  | "stop_loss_pct"
  | "take_profit_pct"
  | "trailing_stop_pct"
  | "max_drawdown_pct"
  | "cooldown_candles";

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
  stop_loss_pct: number | null;
  take_profit_pct: number | null;
  trailing_stop_pct: number | null;
  max_drawdown_pct: number | null;
  cooldown_candles: number;
}

export const FIRST_YEAR = 2017;
export const YEAR_SPANS = [1, 2, 3, 4] as const;
export type YearSpan = (typeof YEAR_SPANS)[number];

export function currentYearUTC(now = new Date()): number {
  return now.getUTCFullYear();
}

/** Date range for a calendar-year window (e.g. 2024, 1Y -> 2024-01-01..2024-12-31). */
export function yearWindowDates(startYear: number, span: number): { start_date: string; end_date: string } {
  const endYear = startYear + span - 1;
  return {
    start_date: startYear <= FIRST_YEAR ? FIRST_CANDLE_DATE : `${startYear}-01-01`,
    end_date: `${endYear}-12-31`,
  };
}

/** Recognize a saved calendar-year window (1–4 full years) so the editor opens in Years mode. */
export function parseYearWindow(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  maxYear = currentYearUTC(),
): { startYear: number; span: YearSpan } | null {
  if (!startDate || !endDate) return null;
  const startMatch = /^(\d{4})-01-01$/.exec(startDate);
  const startYear = startDate === FIRST_CANDLE_DATE ? FIRST_YEAR : startMatch ? Number(startMatch[1]) : NaN;
  const endMatch = /^(\d{4})-12-31$/.exec(endDate);
  const endYear = endMatch ? Number(endMatch[1]) : NaN;
  if (!Number.isInteger(startYear) || !Number.isInteger(endYear)) return null;
  if (startYear < FIRST_YEAR || endYear > maxYear) return null;
  const span = endYear - startYear + 1;
  if (!(YEAR_SPANS as readonly number[]).includes(span)) return null;
  return { startYear, span: span as YearSpan };
}

/** Default start year for a span: latest year (or previous year during the first two weeks of Jan). */
export function defaultYearStart(span: YearSpan, now = new Date()): number {
  const yr = now.getUTCFullYear();
  const latestEnd = now.getUTCMonth() === 0 && now.getUTCDate() < 15 ? Math.max(FIRST_YEAR, yr - 1) : yr;
  return Math.max(FIRST_YEAR, latestEnd - span + 1);
}

export interface Draft {
  name: string;
  periodMode: "lookback" | "years" | "custom";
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
  id: newRuleId(),
});

/** 0, negatives and junk all mean "off" (older configs and the editor's empty state). */
const positive = (value: number | null | undefined): number | null =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;

const logic = (value: string | null | undefined): "and" | "or" => (value === "or" ? "or" : "and");

const count = (value: number | null | undefined): number =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.round(value) : 0;

const asDirection = (value: string | null | undefined): Direction =>
  value === "short" || value === "both" ? value : "long";

export function toDraft(name: string, config: StrategyConfig): Draft {
  const periodMode: Draft["periodMode"] = parseYearWindow(config.start_date, config.end_date)
    ? "years"
    : config.start_date
      ? "custom"
      : "lookback";
  return {
    name,
    periodMode,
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
      stop_loss_pct: positive(config.stop_loss_pct),
      take_profit_pct: positive(config.take_profit_pct),
      trailing_stop_pct: positive(config.trailing_stop_pct),
      max_drawdown_pct: positive(config.max_drawdown_pct),
      cooldown_candles: count(config.cooldown_candles),
    },
  };
}

export function cloneDraft(draft: Draft, name = draft.name): Draft {
  return { ...toDraft(name, fromDraft(draft)), periodMode: draft.periodMode };
}

const stripRule = ({ indicator, params, comparator, value, delta_pct }: DraftRule): StrategyRule => ({
  indicator,
  params: PERIOD_INDICATORS.has(indicator) ? { period: params.period ?? DEFAULT_PERIODS[indicator] } : {},
  comparator,
  value,
  delta_pct: parseValue(value).kind === "number" ? 0 : delta_pct,
});

/** The config to send to the API. */
export function fromDraft(draft: Draft): StrategyConfig {
  const c = draft.config;
  const [amount, unit] = splitTimeframe(c.timeframe);
  const useDates = draft.periodMode === "custom" || draft.periodMode === "years";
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
    trailing_stop_pct: c.trailing_stop_pct,
    max_drawdown_pct: c.max_drawdown_pct,
    cooldown_candles: c.cooldown_candles,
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
