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

/** Problems that would stop a backtest; keyed by field ("rule:<id>" for single rules). */
export function validateDraft(draft: Draft): FormErrors {
  const errors: FormErrors = {};
  const c = draft.config;
  if (c.buy_rules.length === 0) errors.buy_rules = "Add at least one entry condition.";
  if (c.sell_rules.length === 0 && !c.trailing_stop_atr) {
    errors.sell_rules = "Add an exit condition or turn on the trailing stop.";
  }
  for (const rule of [...c.buy_rules, ...c.sell_rules, ...c.filters]) {
    const message = ruleError(rule);
    if (message) errors[`rule:${rule.id}`] = message;
  }
  if (draft.periodMode === "custom") {
    if (!c.start_date) errors.dates = "Pick a start date.";
    else if (c.start_date > todayUTC()) errors.dates = "The start date is in the future.";
    else if (c.end_date && c.end_date < c.start_date) errors.dates = "The end date is before the start date.";
    else if ((c.end_date ?? todayUTC()) < FIRST_CANDLE_DATE) errors.dates = "Binance BTC/USDT data starts on Aug 17, 2017.";
  }
  return errors;
}

export const hasErrors = (errors: FormErrors) => Object.keys(errors).length > 0;
