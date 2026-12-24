import { coinMeta } from "./coins";
import {
  MAX_CONFIRM_BARS,
  MAX_PERIOD,
  MAX_TIME_STOP_CANDLES,
  PERIOD_INDICATORS,
  parseValue,
  timeframeToMs,
  type Draft,
  type DraftRule,
} from "./rules";
import { MAX_LEVERAGE } from "./types";

export type FormErrors = Partial<Record<string, string>>;

const isPeriod = (n: unknown) => typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= MAX_PERIOD;

function ruleError(rule: DraftRule, baseTimeframe: string): string | null {
  if (PERIOD_INDICATORS.has(rule.indicator) && !isPeriod(rule.params.period)) {
    return `Period must be a whole number from 1 to ${MAX_PERIOD}.`;
  }
  const value = parseValue(rule.value);
  if (value.kind === "number" && !Number.isFinite(value.number)) return "Enter a number to compare with.";
  if (PERIOD_INDICATORS.has(value.kind) && !isPeriod(value.period)) {
    return `Period must be a whole number from 1 to ${MAX_PERIOD}.`;
  }
  if (!(rule.delta_pct >= 0 && rule.delta_pct <= 100)) return "Offset must be between 0% and 100%.";
  if (rule.timeframe) {
    // A rule may only look *up*: aggregating a finer timeframe back down cannot be done without
    // reading inside a candle the strategy never sees.
    const ruleMs = timeframeToMs(rule.timeframe);
    if (!ruleMs) return "Rule timeframe must be a number followed by h, d or w (e.g. 4h, 1d, 1w).";
    if (ruleMs < timeframeToMs(baseTimeframe)) {
      return `Rule timeframe cannot be shorter than the strategy timeframe (${baseTimeframe}).`;
    }
  }
  if (rule.confirm_bars !== undefined) {
    if (!Number.isInteger(rule.confirm_bars) || rule.confirm_bars < 1 || rule.confirm_bars > MAX_CONFIRM_BARS) {
      return `Confirmation bars must be a whole number from 1 to ${MAX_CONFIRM_BARS}.`;
    }
  }
  return null;
}

const todayUTC = () => new Date().toISOString().slice(0, 10);

/** `null` means "off", so only a value that is set has to be in range. */
function rangeError(value: number | null, max: number, unit = "%"): string | null {
  if (value === null) return null;
  if (!(Number.isFinite(value) && value > 0 && value <= max)) return `Enter a value between 0 and ${max}${unit}.`;
  return null;
}

/** Problems that would stop a backtest; keyed by field ("rule:<id>" for single rules). */
export function validateDraft(draft: Draft): FormErrors {
  const errors: FormErrors = {};
  const c = draft.config;
  const dir = c.direction ?? "long";
  // A profit-lock stop is conditional on first reaching its trigger, so it is deliberately not
  // counted here: on its own it is not an unconditional way out of a position.
  const hasProt = Boolean(
    c.trailing_stop_atr ||
      c.trailing_stop_pct ||
      c.stop_loss_pct ||
      c.take_profit_pct ||
      c.stop_loss_atr ||
      c.take_profit_atr ||
      c.time_stop_candles > 0,
  );
  const rules: DraftRule[] = [];

  if (dir === "long" || dir === "both") {
    if (c.buy_rules.length === 0) errors.buy_rules = "Add at least one entry condition.";
    // In "both" mode an empty exit list is fine: a short entry reverses the position.
    if (dir === "long" && c.sell_rules.length === 0 && !hasProt) {
      errors.sell_rules = "Add an exit condition or enable a stop loss, take profit, or trailing stop.";
    }
  }
  if (dir === "short" || dir === "both") {
    if (c.short_rules.length === 0) errors.short_rules = "Add at least one short entry condition.";
    if (dir === "short" && c.cover_rules.length === 0 && !hasProt) {
      errors.cover_rules = "Add a cover condition or enable a stop loss, take profit, or trailing stop.";
    }
  }
  if (dir !== "short") rules.push(...c.buy_rules, ...c.sell_rules, ...c.filters);
  if (dir !== "long") rules.push(...c.short_rules, ...c.cover_rules, ...c.short_filters);
  for (const rule of rules) {
    const message = ruleError(rule, c.timeframe);
    if (message) errors[`rule:${rule.id}`] = message;
  }

  if (!(Number.isFinite(c.leverage) && c.leverage >= 1 && c.leverage <= MAX_LEVERAGE)) {
    errors.leverage = `Leverage must be between 1× and ${MAX_LEVERAGE}×.`;
  }

  const bounds: [keyof typeof c, number, string][] = [
    ["stop_loss_pct", 99, "%"],
    ["take_profit_pct", 10_000, "%"],
    ["stop_loss_atr", 50, "× ATR"],
    ["take_profit_atr", 100, "× ATR"],
    ["trailing_stop_pct", 99, "%"],
    ["max_drawdown_pct", 99, "%"],
    ["breakeven_trigger_pct", 1000, "%"],
    ["news_emergency_exit_score", 100, ""],
  ];
  for (const [key, max, unit] of bounds) {
    const message = rangeError(c[key] as number | null, max, unit);
    if (message) errors[key] = message;
  }
  if (c.news_block_long_below !== null && !(Number.isFinite(c.news_block_long_below) && c.news_block_long_below >= -100 && c.news_block_long_below <= 100)) {
    errors.news_block_long_below = "Enter a sentiment score between −100 and +100.";
  }
  if (c.news_block_short_above !== null && !(Number.isFinite(c.news_block_short_above) && c.news_block_short_above >= -100 && c.news_block_short_above <= 100)) {
    errors.news_block_short_above = "Enter a sentiment score between −100 and +100.";
  }
  if (
    !(
      Number.isInteger(c.time_stop_candles) &&
      c.time_stop_candles >= 0 &&
      c.time_stop_candles <= MAX_TIME_STOP_CANDLES
    )
  ) {
    errors.time_stop_candles = `Time stop must be a whole number of candles from 0 to ${MAX_TIME_STOP_CANDLES}.`;
  }
  // The armed stop has to sit behind the price that arms it, or it would fire on that very tick.
  if (c.breakeven_trigger_pct !== null) {
    const lock = c.breakeven_offset_pct;
    if (!(Number.isFinite(lock) && lock >= 0 && lock < c.breakeven_trigger_pct)) {
      errors.breakeven_offset_pct = "Lock level must be at least 0% and strictly less than the trigger gain.";
    }
  }
  if (!(Number.isInteger(c.cooldown_candles) && c.cooldown_candles >= 0 && c.cooldown_candles <= 500)) {
    errors.cooldown_candles = "Cooldown must be a whole number of candles from 0 to 500.";
  }

  // 0 is valid for both: perfect fills, and a flat funding rate.
  if (!(Number.isFinite(c.slippage_pct) && c.slippage_pct >= 0 && c.slippage_pct <= 5)) {
    errors.slippage_pct = "Slippage must be between 0% and 5%.";
  }
  if (c.funding_mode === "fixed") {
    if (!(Number.isFinite(c.funding_rate_8h) && c.funding_rate_8h >= -1 && c.funding_rate_8h <= 1)) {
      errors.funding_rate_8h = "Funding rate must be between −1% and +1% per 8 hours.";
    }
  }

  if (draft.periodMode !== "lookback") {
    const meta = coinMeta(c.coin);
    if (!c.start_date) errors.dates = "Pick a start date.";
    else if (c.start_date > todayUTC()) errors.dates = "The start date is in the future.";
    else if (c.end_date && c.end_date < c.start_date) errors.dates = "The end date is before the start date.";
    else if ((c.end_date ?? todayUTC()) < meta.listingDate) {
      errors.dates = `${meta.pair} history starts on ${meta.listingDate}.`;
    }
  }
  return errors;
}

export const hasErrors = (errors: FormErrors) => Object.keys(errors).length > 0;
