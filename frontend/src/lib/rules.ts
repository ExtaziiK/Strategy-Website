import { formatNumber, splitTimeframe } from "./format";
import type { StrategyConfig, StrategyRule } from "./types";

export const INDICATORS = [
  { value: "price", label: "Price" },
  { value: "ema", label: "EMA" },
  { value: "rsi", label: "RSI" },
  { value: "atr", label: "ATR" },
  { value: "macd", label: "MACD" },
  { value: "macd_signal", label: "MACD signal" },
  { value: "macd_hist", label: "MACD hist" },
] as const;

export const COMPARATORS = [
  { value: ">", label: "is above" },
  { value: "<", label: "is below" },
  { value: "crosses_above", label: "crosses above" },
  { value: "crosses_below", label: "crosses below" },
] as const;

export const PERIOD_INDICATORS: ReadonlySet<string> = new Set(["ema", "rsi", "atr"]);
export const DEFAULT_PERIODS: Record<string, number> = { ema: 20, rsi: 14, atr: 14 };
export const MAX_PERIOD = 1000;

export type ValueKind = "number" | "price" | "ema" | "rsi" | "atr" | "macd" | "macd_signal" | "macd_hist";

const KIND_LABELS: Record<ValueKind, string> = {
  number: "Number",
  price: "Price",
  ema: "EMA",
  rsi: "RSI",
  atr: "ATR",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
};

type Family = "price" | "rsi" | "atr" | "macd";

function family(indicator: string): Family {
  if (indicator === "price" || indicator === "ema") return "price";
  if (indicator === "rsi") return "rsi";
  if (indicator === "atr") return "atr";
  return "macd";
}

const FAMILY_KINDS: Record<Family, ValueKind[]> = {
  price: ["number", "price", "ema"],
  rsi: ["number", "rsi"],
  atr: ["number", "atr"],
  macd: ["number", "macd", "macd_signal", "macd_hist"],
};

/** Comparison targets that make sense for an indicator (plus the current one, if unusual). */
export function valueKindsFor(indicator: string, current: ValueKind): { value: ValueKind; label: string }[] {
  const kinds = [...FAMILY_KINDS[family(indicator)]];
  if (!kinds.includes(current)) kinds.push(current);
  return kinds.map((k) => ({ value: k, label: KIND_LABELS[k] }));
}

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
  const match = /^(ema|rsi|atr)_(\d+)$/.exec(text);
  if (match) return { kind: match[1] as ValueKind, period: Number(match[2]), number: 0 };
  if (text === "price" || text === "macd" || text === "macd_signal" || text === "macd_hist") {
    return { kind: text, period: 0, number: 0 };
  }
  return { kind: "number", period: 0, number: 0 };
}

export function buildValue(kind: ValueKind, period: number, number: number): number | string {
  if (kind === "number") return number;
  if (PERIOD_INDICATORS.has(kind)) return `${kind}_${period}`;
  return kind;
}

/** A sensible comparison value when switching a rule to `kind`. */
export function defaultValue(indicator: string, kind: ValueKind): number | string {
  switch (kind) {
    case "number":
      if (indicator === "rsi") return 50;
      if (indicator === "atr") return 500;
      if (family(indicator) === "macd") return 0;
      return 50_000;
    case "ema":
      return "ema_50";
    case "rsi":
      return "rsi_14";
    case "atr":
      return "atr_14";
    default:
      return kind;
  }
}

export function defaultRule(indicator = "rsi"): StrategyRule {
  switch (indicator) {
    case "price":
      return { indicator, params: {}, comparator: "crosses_above", value: "ema_50", delta_pct: 0 };
    case "ema":
      return { indicator, params: { period: 20 }, comparator: "crosses_above", value: "ema_50", delta_pct: 0 };
    case "atr":
      return { indicator, params: { period: 14 }, comparator: ">", value: 500, delta_pct: 0 };
    case "macd":
      return { indicator, params: {}, comparator: "crosses_above", value: "macd_signal", delta_pct: 0 };
    case "macd_signal":
      return { indicator, params: {}, comparator: "crosses_below", value: "macd", delta_pct: 0 };
    case "macd_hist":
      return { indicator, params: {}, comparator: "crosses_above", value: 0, delta_pct: 0 };
    default:
      return { indicator: "rsi", params: { period: 14 }, comparator: "<", value: 30, delta_pct: 0 };
  }
}

/** Switch the indicator, keeping the rest of the rule when it still makes sense. */
export function changeIndicator(rule: StrategyRule, indicator: string): StrategyRule {
  if (family(rule.indicator) !== family(indicator)) return defaultRule(indicator);
  const params: Record<string, number> = PERIOD_INDICATORS.has(indicator)
    ? { period: rule.params.period ?? DEFAULT_PERIODS[indicator] }
    : {};
  return { ...rule, indicator, params };
}

const SERIES_LABELS: Record<string, string> = {
  price: "Price",
  ema: "EMA",
  rsi: "RSI",
  atr: "ATR",
  macd: "MACD",
  macd_signal: "MACD signal",
  macd_hist: "MACD hist",
};

export function indicatorLabel(indicator: string, params?: Record<string, number>): string {
  const base = SERIES_LABELS[indicator] ?? indicator.toUpperCase();
  if (!PERIOD_INDICATORS.has(indicator)) return base;
  return `${base}(${params?.period ?? DEFAULT_PERIODS[indicator]})`;
}

/** "ema_50" -> "EMA 50", "macd_signal" -> "MACD signal". */
export function seriesLabel(key: string): string {
  const match = /^(ema|rsi|atr)_(\d+)$/.exec(key);
  if (match) return `${SERIES_LABELS[match[1]]} ${match[2]}`;
  return SERIES_LABELS[key] ?? key;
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
    text += ` ${below ? "\u2212" : "+"}${formatNumber(rule.delta_pct)}%`;
  }
  return text;
}

export function describeRules(rules: StrategyRule[]): string {
  return rules.map(describeRule).join(" and ");
}

// ── Drafts: editable copies of a config with stable ids for React keys ─────────

export type DraftRule = StrategyRule & { id: string };

export interface DraftConfig extends Omit<StrategyConfig, "buy_rules" | "sell_rules" | "filters"> {
  buy_rules: DraftRule[];
  sell_rules: DraftRule[];
  filters: DraftRule[];
}

export interface Draft {
  name: string;
  periodMode: "lookback" | "custom";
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

export function toDraft(name: string, config: StrategyConfig): Draft {
  return {
    name,
    periodMode: config.start_date ? "custom" : "lookback",
    config: {
      ...config,
      buy_rules: config.buy_rules.map(withId),
      sell_rules: config.sell_rules.map(withId),
      filters: (config.filters ?? []).map(withId),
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
  const custom = draft.periodMode === "custom";
  return {
    buy_rules: c.buy_rules.map(stripRule),
    sell_rules: c.sell_rules.map(stripRule),
    filters: c.filters.map(stripRule),
    timeframe: `${amount}${unit}`,
    initial_balance: c.initial_balance,
    exchange: c.exchange,
    position_size_pct: c.position_size_pct,
    lookback_days: c.lookback_days,
    start_date: custom ? c.start_date || null : null,
    end_date: custom ? c.end_date || null : null,
    trailing_stop_atr: c.trailing_stop_atr,
    trailing_stop_atr_period: c.trailing_stop_atr_period,
  };
}

/** Rules that reference ATR (so the chart shows an ATR pane). */
export function usesSeries(config: StrategyConfig, prefix: string): boolean {
  return [...config.buy_rules, ...config.sell_rules, ...config.filters].some(
    (r) => r.indicator === prefix || (typeof r.value === "string" && r.value.startsWith(`${prefix}_`)),
  );
}
