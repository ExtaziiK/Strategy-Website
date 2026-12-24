"use client";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { NumberInput } from "@/components/ui/number-input";
import { cn } from "@/lib/format";
import {
  BOUNDED_INDICATORS,
  COMPARATORS,
  DEFAULT_PERIODS,
  INDICATOR_GROUPS,
  MAX_PERIOD,
  PERIOD_INDICATORS,
  buildValue,
  changeIndicator,
  defaultValue,
  describeRule,
  higherTimeframeOptions,
  parseValue,
  seriesLabel,
  valueKindsFor,
  type DraftRule,
  type ValueKind,
} from "@/lib/rules";

/** Price-like indicators move in hundreds of dollars; oscillators in points. */
const STEPS: Record<string, number> = {
  price: 100,
  ema: 100,
  sma: 100,
  bb_upper: 100,
  bb_middle: 100,
  bb_lower: 100,
  donchian_high: 100,
  donchian_low: 100,
  atr: 10,
  volume_ratio: 0.1,
  roc: 0.5,
  macd: 0.5,
  macd_signal: 0.5,
  macd_hist: 0.5,
};

const SUFFIXES: Record<string, string> = {
  roc: "%",
  drawdown: "%",
  volume_ratio: "×",
  halving_days: "d",
  days_since_halving: "d",
  days_to_halving: "d",
};

/** Min/max numeric bounds for indicators whose valid range is not 0–100. */
const BOUNDS: Record<string, [number, number]> = {
  volume_ratio: [0, Infinity],
  halving_days: [-365, 1100],
  days_since_halving: [0, 1500],
  days_to_halving: [0, 1500],
  month_of_year: [1, 12],
  day_of_week: [1, 7],
  day_of_month: [1, 31],
};

/** Whole-number event and calendar indicators. */
const INTEGER_INDICATORS: ReadonlySet<string> = new Set([
  "halving_days",
  "days_since_halving",
  "days_to_halving",
  "month_of_year",
  "day_of_week",
  "day_of_month",
]);

/** A one-line reminder of how to read the less obvious indicators. */
const HINTS: Record<string, string> = {
  fear_greed: "0–24 Extreme Fear · 25–44 Fear · 45–55 Neutral · 56–74 Greed · 75–100 Extreme Greed",
  drawdown: "% below the N-candle rolling high; 0 = at high",
  halving_days: "−180 = 6m pre · 0 = halving · 365 = +1y · 730 = +2y (UTC)",
  days_since_halving: "UTC days elapsed since the most recent BTC halving (0 on halving day)",
  days_to_halving: "UTC days remaining until the next BTC halving (0 on halving day)",
  month_of_year: "1 = Jan · 4 = Apr · 10 = Oct · 12 = Dec (UTC)",
  day_of_week: "1 = Mon · 5 = Fri · 6 = Sat · 7 = Sun (UTC)",
  day_of_month: "Calendar day of month: 1–31 (UTC)",
};

export function RuleEditor({
  rule,
  onChange,
  onRemove,
  error,
  baseTimeframe,
}: {
  rule: DraftRule;
  onChange: (rule: DraftRule) => void;
  onRemove: () => void;
  error?: string;
  /** The strategy's own timeframe; a rule may only be lifted onto a higher one. */
  baseTimeframe: string;
}) {
  const value = parseValue(rule.value);
  const hasPeriod = PERIOD_INDICATORS.has(rule.indicator);
  const isSeries = value.kind !== "number";
  const bounded = BOUNDED_INDICATORS.has(rule.indicator);
  const [minBound, maxBound] = bounded ? [0, 100] : (BOUNDS[rule.indicator] ?? [-Infinity, Infinity]);
  const integerValue = INTEGER_INDICATORS.has(rule.indicator);
  const hint = HINTS[rule.indicator];
  // A 1w strategy has nothing higher to offer, so the picker is hidden entirely — unless the rule
  // already carries a timeframe, which must stay visible (and removable).
  const timeframeOptions = higherTimeframeOptions(baseTimeframe);
  const ruleTimeframe = rule.timeframe ?? "";
  const showTimeframe = timeframeOptions.length > 0 || ruleTimeframe !== "";

  const setKind = (kind: ValueKind) =>
    onChange({
      ...rule,
      value: kind === value.kind ? rule.value : defaultValue(rule.indicator, kind),
      delta_pct: kind === "number" ? 0 : rule.delta_pct,
    });

  return (
    <div className={cn("rounded-lg border bg-canvas/50 p-2", error ? "border-down/60" : "border-line")}>
      <div className="flex items-center gap-1.5">
        <Select
          size="sm"
          aria-label="Indicator"
          value={rule.indicator}
          onChange={(e) => onChange({ ...changeIndicator(rule, e.target.value), id: rule.id })}
          className="flex-[1.1]"
        >
          {INDICATOR_GROUPS.map((group) => (
            <optgroup key={group.label} label={group.label}>
              {group.options.map((ind) => (
                <option key={ind.value} value={ind.value}>
                  {ind.label}
                </option>
              ))}
            </optgroup>
          ))}
        </Select>
        {hasPeriod && (
          <NumberInput
            size="sm"
            aria-label={`${seriesLabel(rule.indicator)} period`}
            title="Period"
            integer
            min={1}
            max={MAX_PERIOD}
            value={rule.params.period ?? DEFAULT_PERIODS[rule.indicator]}
            onChange={(period) => onChange({ ...rule, params: { period } })}
            className="w-14 shrink-0"
          />
        )}
        <Select
          size="sm"
          aria-label="Condition"
          value={rule.comparator}
          onChange={(e) => onChange({ ...rule, comparator: e.target.value })}
          className="flex-[1.3]"
        >
          {COMPARATORS.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </Select>
        {showTimeframe && (
          <Select
            size="sm"
            aria-label="Rule timeframe"
            title="Evaluate this condition on a higher timeframe (zero lookahead: only closed bars)"
            value={ruleTimeframe}
            onChange={(e) => onChange({ ...rule, timeframe: e.target.value || null })}
            className="w-[5.25rem] shrink-0"
          >
            <option value="">Same TF</option>
            {/* A saved timeframe outside the presets stays selectable instead of silently resetting. */}
            {ruleTimeframe !== "" && !timeframeOptions.some((t) => t.value === ruleTimeframe) && (
              <option value={ruleTimeframe}>{ruleTimeframe.toUpperCase()}</option>
            )}
            {timeframeOptions.map((tf) => (
              <option key={tf.value} value={tf.value}>
                {tf.label}
              </option>
            ))}
          </Select>
        )}
        <Button size="xs" variant="danger-ghost" icon="x" aria-label={`Remove condition: ${describeRule(rule)}`} title="Remove" onClick={onRemove} />
      </div>
      <div className="mt-1.5 flex items-center gap-1.5">
        <Select size="sm" aria-label="Compare with" value={value.kind} onChange={(e) => setKind(e.target.value as ValueKind)} className="flex-1">
          {valueKindsFor(rule.indicator, value.kind).map((k) => (
            <option key={k.value} value={k.value}>
              {k.value === "number" ? "Number" : k.label}
            </option>
          ))}
        </Select>
        {value.kind === "number" && (
          <NumberInput
            size="sm"
            aria-label="Value"
            value={value.number}
            integer={integerValue}
            step={STEPS[rule.indicator] ?? 1}
            min={minBound}
            max={maxBound}
            suffix={SUFFIXES[rule.indicator]}
            onChange={(n) => onChange({ ...rule, value: n })}
            className="w-[5.5rem] shrink-0"
          />
        )}
        {PERIOD_INDICATORS.has(value.kind) && (
          <NumberInput
            size="sm"
            aria-label={`${seriesLabel(value.kind)} period to compare with`}
            title="Period"
            integer
            min={1}
            max={MAX_PERIOD}
            value={value.period}
            onChange={(period) => onChange({ ...rule, value: buildValue(value.kind, period, 0) })}
            className="w-14 shrink-0"
          />
        )}
        {isSeries && (
          <NumberInput
            size="sm"
            aria-label="Offset in percent"
            title="Offset: the condition must hold by at least this much"
            min={0}
            max={100}
            step={0.1}
            value={rule.delta_pct}
            onChange={(delta_pct) => onChange({ ...rule, delta_pct })}
            prefix={rule.comparator === "<" || rule.comparator === "crosses_below" ? "−" : "+"}
            suffix="%"
            className="w-[4.75rem] shrink-0"
          />
        )}
      </div>
      {hint && !error && <p className="mt-1.5 truncate text-[11px] leading-4 text-faint" title={hint}>{hint}</p>}
      {error && <p className="mt-1.5 text-xs text-down">{error}</p>}
    </div>
  );
}
