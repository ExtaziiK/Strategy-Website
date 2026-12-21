import { MAX_PERIOD, PERIOD_INDICATORS, parseValue, type Draft, type DraftRule } from "./rules";
import { FIRST_CANDLE_DATE } from "./types";

export type FormErrors = Partial<Record<string, string>>;

const isPeriod = (n: unknown) => typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= MAX_PERIOD;

function ruleError(rule: DraftRule): string | null {
  if (PERIOD_INDICATORS.has(rule.indicator) && !isPeriod(rule.params.period)) {
    return `Period must be a whole number from 1 to ${MAX_PERIOD}.`;
  }
  const value = parseValue(rule.value);
  if (value.kind === "number" && !Number.isFinite(value.number)) return "Enter a number to compare with.";
  if (PERIOD_INDICATORS.has(value.kind) && !isPeriod(value.period)) {
    return `Period must be a whole number from 1 to ${MAX_PERIOD}.`;
  }
  if (!(rule.delta_pct >= 0 && rule.delta_pct <= 100)) return "Offset must be between 0% and 100%.";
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
  if (c.buy_rules.length === 0) errors.buy_rules = "Add at least one entry condition.";
  if (c.sell_rules.length === 0 && !c.trailing_stop_atr && !c.trailing_stop_pct && !c.stop_loss_pct && !c.take_profit_pct) {
    errors.sell_rules = "Add an exit condition or enable a stop loss, take profit, or trailing stop.";
  }
  for (const rule of [...c.buy_rules, ...c.sell_rules, ...c.filters]) {
    const message = ruleError(rule);
    if (message) errors[`rule:${rule.id}`] = message;
  }

  const bounds: [keyof typeof c, number][] = [
    ["stop_loss_pct", 99],
    ["take_profit_pct", 10_000],
    ["trailing_stop_pct", 99],
    ["max_drawdown_pct", 99],
  ];
  for (const [key, max] of bounds) {
    const message = rangeError(c[key] as number | null, max);
    if (message) errors[key] = message;
  }
  if (!(Number.isInteger(c.cooldown_candles) && c.cooldown_candles >= 0 && c.cooldown_candles <= 500)) {
    errors.cooldown_candles = "Cooldown must be a whole number of candles from 0 to 500.";
  }

  if (draft.periodMode === "custom" || draft.periodMode === "years") {
    if (!c.start_date) errors.dates = "Pick a start date.";
    else if (c.start_date > todayUTC()) errors.dates = "The start date is in the future.";
    else if (c.end_date && c.end_date < c.start_date) errors.dates = "The end date is before the start date.";
    else if ((c.end_date ?? todayUTC()) < FIRST_CANDLE_DATE) errors.dates = "Binance BTC/USDT data starts on Aug 17, 2017.";
  }
  return errors;
}

export const hasErrors = (errors: FormErrors) => Object.keys(errors).length > 0;
