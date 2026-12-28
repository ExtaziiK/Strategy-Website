import {
  DEFAULT_PERIODS,
  PERIOD_INDICATORS,
  directionOf,
  family,
  indicatorLabel,
  parseValue,
} from "./rules";
import {
  ALLOWED_CONFIG_PARAMS,
  MAX_PARAM_VALUES,
  type ConfigParamField,
  type OptimizeParamSpec,
  type ParamKind,
  type RuleListName,
} from "./research-types";
import type { StrategyConfig, StrategyRule } from "./types";

/**
 * The catalogue of knobs a strategy exposes to the optimizer, and the mirror of the backend's
 * parameter patching.
 *
 * `applyCellToConfig` has to reproduce `optimizer.patch_config` exactly, because it is what makes
 * *any* cell of a heatmap applicable to the draft — not just the one the backend happened to
 * return as `best_config`.
 */

export interface TunableParam {
  /** Stable id, used as the `<select>` value and the React key. */
  id: string;
  kind: ParamKind;
  label: string;
  /** `<optgroup>` heading. */
  group: string;
  field?: ConfigParamField;
  rule_list?: RuleListName;
  rule_index?: number;
  /** Where the strategy sits right now; 0 when the setting is switched off. */
  current: number;
  /** `false` for a risk setting that is currently disabled — still perfectly sweepable. */
  enabled: boolean;
  /** Suggested sweep range. */
  min: number;
  max: number;
  step: number;
  integer: boolean;
  /** Hard bounds the backend will not accept values outside of. */
  hardMin: number;
  hardMax: number;
}

const RULE_LISTS: RuleListName[] = [
  "buy_rules",
  "sell_rules",
  "filters",
  "short_rules",
  "cover_rules",
  "short_filters",
];

/** Short names used in axis labels; matches `optimizer.RULE_LIST_LABELS`. */
const RULE_LIST_LABELS: Record<RuleListName, string> = {
  buy_rules: "Buy",
  sell_rules: "Sell",
  filters: "Filter",
  short_rules: "Short",
  cover_rules: "Cover",
  short_filters: "Short filter",
};

const RULE_GROUP_LABELS: Record<RuleListName, string> = {
  buy_rules: "Buy rules",
  sell_rules: "Sell rules",
  filters: "Long filters",
  short_rules: "Short rules",
  cover_rules: "Cover rules",
  short_filters: "Short filters",
};

const RISK_GROUP = "Risk & position";
const RISK_GROUP_OFF = "Risk & position (currently off)";
const round6 = (n: number) => Math.round(n * 1e6) / 1e6;

// ── Config parameters ─────────────────────────────────────────────────────────

interface ConfigMeta {
  label: string;
  hard: [number, number];
  step: number;
  integer: boolean;
  /** Range to suggest when the setting is currently off, so it can be swept into existence. */
  fallback: [number, number];
  isOn: (config: StrategyConfig) => boolean;
  /**
   * Whether sweeping the field can move the result at all. A sweep cannot switch `sizing_mode`,
   * so a sizing knob is only offered while its own mode is selected; everything else always is.
   */
  available?: (config: StrategyConfig) => boolean;
}

/** Fields the backend reads as "off" at 0 or below (`StrategyConfigInput._off_when_not_positive`). */
const OFF_WHEN_NOT_POSITIVE: ReadonlySet<string> = new Set([
  "trailing_stop_atr",
  "stop_loss_pct",
  "take_profit_pct",
  "stop_loss_atr",
  "take_profit_atr",
  "trailing_stop_pct",
  "max_drawdown_pct",
  "breakeven_trigger_pct",
  // Engine v7 (`StrategyConfigInput._v7_off_when_not_positive`)
  "partial_tp_pct",
  "target_vol_pct",
  "risk_per_trade_pct",
]);

/** Fields the backend rounds to a whole number (`optimizer.INTEGER_CONFIG_PARAMS`). */
const INTEGER_CONFIG_PARAMS: ReadonlySet<string> = new Set([
  "cooldown_candles",
  "trailing_stop_atr_period",
  "time_stop_candles",
  "loss_pause_candles",
  "max_consecutive_losses_pause",
  "vol_lookback_bars",
]);

const positive = (value: number | null | undefined) => typeof value === "number" && value > 0;
const volTargeting = (c: StrategyConfig) => c.sizing_mode === "volatility_target";
const riskSizing = (c: StrategyConfig) => c.sizing_mode === "risk_per_trade";
const lossPauseOn = (c: StrategyConfig) => positive(c.max_consecutive_losses_pause) && positive(c.loss_pause_candles);

const CONFIG_META: Record<ConfigParamField, ConfigMeta> = {
  stop_loss_pct: {
    label: "Stop loss (%)",
    hard: [0, 99],
    step: 1,
    integer: false,
    fallback: [2, 10],
    isOn: (c) => positive(c.stop_loss_pct),
  },
  take_profit_pct: {
    label: "Take profit (%)",
    hard: [0, 10000],
    step: 2,
    integer: false,
    fallback: [4, 20],
    isOn: (c) => positive(c.take_profit_pct),
  },
  stop_loss_atr: {
    label: "ATR stop loss (× ATR)",
    hard: [0, 50],
    step: 0.5,
    integer: false,
    fallback: [1, 4],
    isOn: (c) => positive(c.stop_loss_atr),
  },
  take_profit_atr: {
    label: "ATR take profit (× ATR)",
    hard: [0, 100],
    step: 0.5,
    integer: false,
    fallback: [2, 8],
    isOn: (c) => positive(c.take_profit_atr),
  },
  time_stop_candles: {
    label: "Time stop (candles)",
    hard: [0, 2000],
    step: 6,
    integer: true,
    fallback: [12, 72],
    isOn: (c) => positive(c.time_stop_candles),
  },
  trailing_stop_atr: {
    label: "Trailing stop (× ATR)",
    hard: [0, 50],
    step: 0.5,
    integer: false,
    fallback: [1, 4],
    isOn: (c) => positive(c.trailing_stop_atr),
  },
  trailing_stop_atr_period: {
    label: "ATR period",
    hard: [1, 1000],
    step: 7,
    integer: true,
    fallback: [7, 35],
    isOn: (c) => positive(c.trailing_stop_atr) || positive(c.stop_loss_atr) || positive(c.take_profit_atr),
  },
  trailing_stop_pct: {
    label: "Trailing stop (%)",
    hard: [0, 99],
    step: 1,
    integer: false,
    fallback: [2, 10],
    isOn: (c) => positive(c.trailing_stop_pct),
  },
  breakeven_trigger_pct: {
    label: "Profit-lock trigger (%)",
    hard: [0, 1000],
    step: 1,
    integer: false,
    fallback: [2, 10],
    isOn: (c) => positive(c.breakeven_trigger_pct),
  },
  breakeven_offset_pct: {
    label: "Profit-lock offset (%)",
    hard: [0, 999],
    step: 0.5,
    integer: false,
    fallback: [0, 3],
    isOn: (c) => positive(c.breakeven_trigger_pct),
  },
  cooldown_candles: {
    label: "Cooldown (candles)",
    hard: [0, 500],
    step: 2,
    integer: true,
    fallback: [0, 12],
    isOn: (c) => positive(c.cooldown_candles),
  },
  leverage: {
    label: "Leverage (×)",
    hard: [1, 20],
    step: 1,
    integer: false,
    fallback: [1, 8],
    isOn: (c) => (c.leverage ?? 1) > 1,
  },
  max_drawdown_pct: {
    label: "Max drawdown (%)",
    hard: [0, 99],
    step: 5,
    integer: false,
    fallback: [15, 50],
    isOn: (c) => positive(c.max_drawdown_pct),
  },
  position_size_pct: {
    label: "Position size (%)",
    hard: [1, 100],
    step: 10,
    integer: false,
    fallback: [20, 100],
    isOn: (c) => (c.position_size_pct ?? 100) < 100,
  },
  partial_tp_pct: {
    label: "Partial take profit (%)",
    hard: [0, 10000],
    step: 1,
    integer: false,
    fallback: [2, 10],
    isOn: (c) => positive(c.partial_tp_pct),
  },
  partial_tp_size_pct: {
    label: "Partial take profit size (%)",
    hard: [5, 95],
    step: 10,
    integer: false,
    fallback: [25, 75],
    isOn: (c) => positive(c.partial_tp_pct),
  },
  target_vol_pct: {
    label: "Volatility target (% / yr)",
    hard: [0, 500],
    step: 10,
    integer: false,
    fallback: [20, 80],
    isOn: (c) => volTargeting(c) && positive(c.target_vol_pct),
    available: volTargeting,
  },
  vol_lookback_bars: {
    label: "Volatility lookback (candles)",
    hard: [2, 500],
    step: 5,
    integer: true,
    fallback: [10, 50],
    isOn: (c) => volTargeting(c) && positive(c.target_vol_pct),
    available: volTargeting,
  },
  risk_per_trade_pct: {
    label: "Risk per trade (%)",
    hard: [0, 50],
    step: 0.5,
    integer: false,
    fallback: [0.5, 3],
    isOn: (c) => riskSizing(c) && positive(c.risk_per_trade_pct),
    available: riskSizing,
  },
  max_consecutive_losses_pause: {
    label: "Losses before pause",
    hard: [0, 50],
    step: 1,
    integer: true,
    fallback: [2, 6],
    isOn: lossPauseOn,
  },
  loss_pause_candles: {
    label: "Loss pause (candles)",
    hard: [0, 500],
    step: 6,
    integer: true,
    fallback: [6, 48],
    isOn: lossPauseOn,
  },
};

/** A range centred on `current`, four steps either way, clamped to the field's hard bounds. */
function around(current: number, step: number, [hardMin, hardMax]: [number, number]): [number, number] {
  const min = Math.max(hardMin, round6(current - 4 * step));
  const max = Math.min(hardMax, round6(Math.max(min + step, current + 4 * step)));
  return [min, max];
}

function configParam(config: StrategyConfig, field: ConfigParamField): TunableParam {
  const meta = CONFIG_META[field];
  const raw = config[field];
  const current = typeof raw === "number" && Number.isFinite(raw) ? raw : 0;
  const enabled = meta.isOn(config);
  const [min, max] = enabled && current > 0 ? around(current, meta.step, meta.hard) : meta.fallback;
  return {
    id: `config:${field}`,
    kind: "config",
    label: meta.label,
    group: enabled ? RISK_GROUP : RISK_GROUP_OFF,
    field,
    current,
    enabled,
    min: meta.integer ? Math.round(min) : min,
    max: meta.integer ? Math.round(max) : max,
    step: meta.step,
    integer: meta.integer,
    hardMin: meta.hard[0],
    hardMax: meta.hard[1],
  };
}

// ── Rule parameters ───────────────────────────────────────────────────────────

/**
 * Indicator periods sweep relatively: roughly eight values spanning half to 1.5x the current
 * period, which keeps an EMA 20 sweep and an EMA 200 sweep equally useful.
 */
function periodRange(period: number): { min: number; max: number; step: number } {
  const p = Math.max(2, Math.round(period || 14));
  const step = Math.max(1, Math.round(p / 7));
  return { min: Math.max(2, p - 3 * step), max: Math.min(1000, p + 4 * step), step };
}

/**
 * The indicator's bare name, without the `(period)` suffix `indicatorLabel` adds: an axis label
 * names the indicator, and pinning "(14)" into "Buy #1 RSI(14) period" reads as a contradiction
 * the moment the sweep moves that very period. Matches `optimizer.INDICATOR_LABELS`.
 */
function seriesName(indicator: string): string {
  return indicatorLabel(indicator).replace(/\(\d+\)$/, "");
}

/** Threshold ranges by unit: an RSI level moves in 5s between 0 and 100, a price does not. */
function thresholdRange(indicator: string, value: number): { min: number; max: number; step: number; integer: boolean } {
  const bounded = (step: number) => ({
    min: Math.max(0, round6(value - 4 * step)),
    max: Math.min(100, round6(value + 4 * step)),
    step,
    integer: false,
  });
  const relative = (fraction: number) => {
    const step = round6(Math.max(1e-6, Math.abs(value || 1) * fraction));
    return { min: round6(Math.max(0, value - 4 * step)), max: round6(value + 4 * step), step, integer: false };
  };
  switch (family(indicator)) {
    case "rsi":
    case "stoch":
    case "mfi":
    case "adx":
    case "fear_greed":
    case "drawdown":
      return bounded(5);
    case "williams_r":
      return { min: Math.max(-100, round6(value - 20)), max: Math.min(0, round6(value + 20)), step: 5, integer: false };
    case "cci":
      return { min: round6(value - 100), max: round6(value + 100), step: 25, integer: false };
    case "cmf":
      return { min: Math.max(-1, round6(value - 0.2)), max: Math.min(1, round6(value + 0.2)), step: 0.05, integer: false };
    case "zscore":
      return { min: round6(value - 1.5), max: round6(value + 1.5), step: 0.5, integer: false };
    case "supertrend_dir":
      return { min: -1, max: 1, step: 1, integer: true };
    case "atr_pct":
    case "band_width":
      return { min: Math.max(0, round6(value - 2)), max: round6(value + 2), step: 0.5, integer: false };
    case "ema_slope":
      // A one-bar slope is a fraction of a percent, signed either way.
      return { min: round6(value - 0.1), max: round6(value + 0.1), step: 0.025, integer: false };
    case "obv": {
      // OBV is cumulative volume, signed, and only meaningful relative to its own start.
      const step = round6(Math.max(1, Math.abs(value) * 0.1));
      return { min: round6(value - 4 * step), max: round6(value + 4 * step), step, integer: false };
    }
    case "bb_pct_b":
      return { min: round6(value - 20), max: round6(value + 20), step: 10, integer: false };
    case "funding_rate":
      return { min: round6(value - 0.02), max: round6(value + 0.02), step: 0.005, integer: false };
    case "news_sentiment":
    case "news_shock":
      return { min: Math.max(-100, round6(value - 40)), max: Math.min(100, round6(value + 40)), step: 10, integer: false };
    case "news_volume":
      return { min: Math.max(0, round6(value - 1.5)), max: Math.min(10, round6(value + 1.5)), step: 0.5, integer: false };
    case "volume_ratio":
      return { min: Math.max(0, round6(value - 1)), max: round6(value + 1), step: 0.25, integer: false };
    case "roc":
    case "macd":
      return { min: round6(value - 4), max: round6(value + 4), step: 1, integer: false };
    case "month_of_year":
      return { min: 1, max: 12, step: 1, integer: true };
    case "day_of_week":
      return { min: 1, max: 7, step: 1, integer: true };
    case "day_of_month":
      return { min: 1, max: 31, step: 3, integer: true };
    case "halving_days":
    case "halving_distance":
      return { min: round6(value - 120), max: round6(value + 120), step: 30, integer: true };
    case "atr":
      return relative(0.1);
    default:
      // Price levels: ±20% of where the rule sits today.
      return relative(0.05);
  }
}

function ruleParams(
  list: RuleListName,
  rule: StrategyRule,
  index: number,
): TunableParam[] {
  const out: TunableParam[] = [];
  const prefix = `${RULE_LIST_LABELS[list]} #${index + 1}`;
  const group = RULE_GROUP_LABELS[list];
  const base = { group, rule_list: list, rule_index: index, enabled: true };

  if (PERIOD_INDICATORS.has(rule.indicator)) {
    const period = rule.params?.period ?? DEFAULT_PERIODS[rule.indicator] ?? 14;
    const range = periodRange(period);
    out.push({
      ...base,
      id: `${list}:${index}:period`,
      kind: "rule_period",
      label: `${prefix} ${seriesName(rule.indicator)} period`,
      current: period,
      ...range,
      integer: true,
      hardMin: 1,
      hardMax: 1000,
    });
  }

  const parsed = parseValue(rule.value);
  if (parsed.kind === "number") {
    const range = thresholdRange(rule.indicator, parsed.number);
    out.push({
      ...base,
      id: `${list}:${index}:value`,
      kind: "rule_value",
      label: `${prefix} ${seriesName(rule.indicator)} threshold`,
      current: parsed.number,
      ...range,
      hardMin: -1e9,
      hardMax: 1e9,
    });
  } else {
    if (PERIOD_INDICATORS.has(parsed.kind)) {
      const range = periodRange(parsed.period);
      out.push({
        ...base,
        id: `${list}:${index}:rhs`,
        kind: "rule_rhs_period",
        label: `${prefix} vs ${seriesName(parsed.kind)} period`,
        current: parsed.period,
        ...range,
        integer: true,
        hardMin: 1,
        hardMax: 1000,
      });
    }
    // A buffer only means something against another series; against a number it is ignored.
    const delta = rule.delta_pct ?? 0;
    out.push({
      ...base,
      id: `${list}:${index}:delta`,
      kind: "rule_delta_pct",
      label: `${prefix} buffer (%)`,
      current: delta,
      min: 0,
      max: delta > 0 ? round6(delta * 2 + 1) : 3,
      step: 0.5,
      integer: false,
      hardMin: 0,
      hardMax: 100,
    });
  }
  return out;
}

/**
 * Everything this strategy can be swept on: the rules the engine actually evaluates, then every
 * risk setting (the ones already in use first, then the ones that are off — sweeping Stop Loss
 * 2–10% on a strategy that has no stop is one of the most useful things this screen does).
 */
export function discoverTunableParams(config: StrategyConfig): TunableParam[] {
  const direction = directionOf(config);
  const lists: RuleListName[] = RULE_LISTS.filter((list) => {
    const isShortSide = list === "short_rules" || list === "cover_rules" || list === "short_filters";
    return isShortSide ? direction !== "long" : direction !== "short";
  });

  const out: TunableParam[] = [];
  for (const list of lists) {
    const rules = (config[list] ?? []) as StrategyRule[];
    rules.forEach((rule, index) => out.push(...ruleParams(list, rule, index)));
  }
  const risk = ALLOWED_CONFIG_PARAMS.filter((field) => CONFIG_META[field].available?.(config) ?? true).map((field) =>
    configParam(config, field),
  );
  out.push(...risk.filter((p) => p.enabled), ...risk.filter((p) => !p.enabled));
  return out;
}

export function paramToSpec(param: TunableParam, values: number[], syncMatching: boolean): OptimizeParamSpec {
  return {
    kind: param.kind,
    field: param.kind === "config" ? param.field : null,
    rule_list: param.kind === "config" ? null : param.rule_list,
    rule_index: param.kind === "config" ? null : param.rule_index,
    sync_matching: syncMatching,
    label: param.label,
    values,
  };
}

// ── Grid values ───────────────────────────────────────────────────────────────

/** `min`, `min + step`, … up to `max`, de-duplicated, capped at the server's 50-value limit. */
export function buildGridValues(min: number, max: number, step: number, integer: boolean): number[] {
  if (![min, max, step].every(Number.isFinite) || step <= 0 || max < min) return [];
  const count = Math.floor((max - min) / step + 1e-9) + 1;
  const out: number[] = [];
  for (let i = 0; i < count && out.length < MAX_PARAM_VALUES; i++) {
    const value = integer ? Math.round(min + i * step) : round6(min + i * step);
    if (!out.includes(value)) out.push(value);
  }
  return out;
}

// ── Applying a cell back to the strategy ──────────────────────────────────────

const cloneRule = (rule: StrategyRule): StrategyRule => ({ ...rule, params: { ...rule.params } });

function cloneConfig(config: StrategyConfig): StrategyConfig {
  const next: StrategyConfig = { ...config };
  for (const list of RULE_LISTS) {
    const rules = config[list];
    if (rules) next[list] = rules.map(cloneRule);
  }
  return next;
}

const sameTimeframe = (rule: StrategyRule, timeframe: string | null | undefined) =>
  (rule.timeframe || null) === (timeframe || null);

/**
 * Repoint every other reference to `indicator(oldPeriod)` at `newPeriod`, on both sides of a
 * comparison and across all six rule lists. Mirrors `optimizer._sync_series_period`: a strategy
 * that uses one EMA on four sides has to keep using *one* EMA.
 */
function syncSeriesPeriod(
  config: StrategyConfig,
  indicator: string,
  oldPeriod: number,
  newPeriod: number,
  timeframe: string | null | undefined,
): void {
  if (oldPeriod === newPeriod) return;
  const oldRef = `${indicator}_${oldPeriod}`;
  const newRef = `${indicator}_${newPeriod}`;
  for (const list of RULE_LISTS) {
    for (const rule of config[list] ?? []) {
      if (!sameTimeframe(rule, timeframe)) continue;
      if (rule.indicator === indicator && rule.params?.period === oldPeriod) {
        rule.params = { ...rule.params, period: newPeriod };
      }
      if (typeof rule.value === "string" && rule.value.trim().toLowerCase() === oldRef) {
        rule.value = newRef;
      }
    }
  }
}

function applySpec(
  next: StrategyConfig,
  base: StrategyConfig,
  spec: OptimizeParamSpec,
  value: number,
): void {
  if (spec.kind === "config") {
    const field = spec.field as ConfigParamField | undefined;
    if (!field) return;
    if (INTEGER_CONFIG_PARAMS.has(field)) {
      (next[field] as number) = Math.round(value);
    } else if (OFF_WHEN_NOT_POSITIVE.has(field)) {
      // The backend reads 0 or less as "off", so the draft has to say `null` or the editor would
      // show a disabled control with a stale number in it.
      (next[field] as number | null) = value > 0 ? value : null;
      if (field === "breakeven_trigger_pct" && !(value > 0)) next.breakeven_offset_pct = 0;
    } else {
      (next[field] as number) = value;
    }
    return;
  }

  const list = spec.rule_list;
  const index = spec.rule_index;
  if (!list || index == null) return;
  const target = next[list]?.[index];
  // Read the original from the *unpatched* config, exactly as the backend does, so two axes on the
  // same rule do not read each other's work.
  const original = base[list]?.[index];
  if (!target || !original) return;
  const timeframe = original.timeframe;
  const sync = spec.sync_matching !== false;

  if (spec.kind === "rule_period") {
    const oldPeriod = original.params?.period ?? DEFAULT_PERIODS[original.indicator] ?? 0;
    const newPeriod = Math.round(value);
    target.params = { ...target.params, period: newPeriod };
    if (sync) syncSeriesPeriod(next, original.indicator, oldPeriod, newPeriod, timeframe);
    return;
  }

  if (spec.kind === "rule_rhs_period") {
    const parsed = parseValue(original.value);
    if (parsed.kind === "number" || !PERIOD_INDICATORS.has(parsed.kind)) return;
    const newPeriod = Math.round(value);
    target.value = `${parsed.kind}_${newPeriod}`;
    if (sync) syncSeriesPeriod(next, parsed.kind, parsed.period, newPeriod, timeframe);
    return;
  }

  if (spec.kind === "rule_value") {
    target.value = value;
    return;
  }

  const oldDelta = original.delta_pct ?? 0;
  target.delta_pct = value;
  // Only a buffer that was actually set can be mirrored; every rule sits at 0% by default.
  if (sync && oldDelta > 0) {
    for (const otherList of RULE_LISTS) {
      for (const rule of next[otherList] ?? []) {
        if (sameTimeframe(rule, timeframe) && (rule.delta_pct ?? 0) === oldDelta) rule.delta_pct = value;
      }
    }
  }
}

/**
 * `base` with each spec set to the cell's coordinates — the frontend mirror of
 * `optimizer.patch_config`, so clicking any cell of a heatmap applies that exact combination.
 */
export function applyCellToConfig(
  base: StrategyConfig,
  specs: OptimizeParamSpec[],
  x: number,
  y?: number | null,
): StrategyConfig {
  const next = cloneConfig(base);
  const values = [x, ...(specs.length > 1 && y != null ? [y] : [])];
  specs.forEach((spec, index) => {
    if (index < values.length) applySpec(next, base, spec, values[index]);
  });
  return next;
}
