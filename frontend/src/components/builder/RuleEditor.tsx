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
  MAX_CONFIRM_BARS,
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
  hma: 100,
  vwap: 100,
  supertrend: 100,
  bb_upper: 100,
  bb_middle: 100,
  bb_lower: 100,
  keltner_upper: 100,
  keltner_lower: 100,
  donchian_high: 100,
  donchian_low: 100,
  ichimoku_tenkan: 100,
  ichimoku_kijun: 100,
  atr: 10,
  atr_pct: 0.25,
  bb_width: 0.5,
  keltner_width: 0.5,
  ema_slope: 0.01,
  obv: 1000,
  obv_ema: 1000,
  bb_pct_b: 5,
  cci: 10,
  williams_r: 5,
  mfi: 5,
  cmf: 0.05,
  zscore: 0.25,
  supertrend_dir: 1,
  funding_rate: 0.005,
  news_sentiment: 5,
  news_shock: 5,
  news_volume: 0.25,
  volume_ratio: 0.1,
  roc: 0.5,
  macd: 0.5,
  macd_signal: 0.5,
  macd_hist: 0.5,
};

const SUFFIXES: Record<string, string> = {
  roc: "%",
  drawdown: "%",
  atr_pct: "%",
  bb_width: "%",
  keltner_width: "%",
  ema_slope: "%",
  bb_pct_b: "%",
  funding_rate: "%/8h",
  news_volume: "×",
  volume_ratio: "×",
  halving_days: "d",
  days_since_halving: "d",
  days_to_halving: "d",
};

/** Min/max numeric bounds for indicators whose valid range is not 0–100. */
const BOUNDS: Record<string, [number, number]> = {
  volume_ratio: [0, Infinity],
  williams_r: [-100, 0],
  cmf: [-1, 1],
  supertrend_dir: [-1, 1],
  atr_pct: [0, Infinity],
  bb_width: [0, Infinity],
  keltner_width: [0, Infinity],
  funding_rate: [-5, 5],
  news_sentiment: [-100, 100],
  news_shock: [-100, 100],
  news_volume: [0, 10],
  halving_days: [-365, 1100],
  days_since_halving: [0, 1500],
  days_to_halving: [0, 1500],
  month_of_year: [1, 12],
  day_of_week: [1, 7],
  day_of_month: [1, 31],
};

/** Whole-number event and calendar indicators. */
const INTEGER_INDICATORS: ReadonlySet<string> = new Set([
  "supertrend_dir",
  "halving_days",
  "days_since_halving",
  "days_to_halving",
  "month_of_year",
  "day_of_week",
  "day_of_month",
]);

/** A one-line reminder of how to read the less obvious indicators. */
const HINTS: Record<string, string> = {
  hma: "Hull MA: low-lag weighted average that hugs price; HMA(20) crossing HMA(50) flags trend turns early",
  ema_slope: "% change of EMA(N) per bar: > 0 rising · < 0 falling — trend velocity, not level",
  keltner_width: "Keltner Channel (2× ATR) width as % of its EMA; Keltner Width > BB Width = volatility squeeze",
  obv: "On-Balance Volume: signed cumulative volume from the window start — compare it with OBV EMA, not a fixed level",
  obv_ema: "EMA(N) of On-Balance Volume; OBV above its EMA = volume is accumulating",
  vwap: "Rolling N-bar Volume-Weighted Average Price (institutional fair value)",
  supertrend: "ATR-based dynamic trend line (3× ATR); price above = uptrend",
  supertrend_dir: "+1 = bullish Supertrend · −1 = bearish Supertrend",
  keltner_upper: "EMA(N) + 2× ATR(N); BB Upper < Keltner Upper signals a volatility squeeze",
  keltner_lower: "EMA(N) − 2× ATR(N); BB Lower > Keltner Lower signals a volatility squeeze",
  ichimoku_tenkan: "Ichimoku Conversion Line: midpoint of N-bar high/low",
  ichimoku_kijun: "Ichimoku Base Line: midpoint of N-bar high/low",
  cci: "Commodity Channel Index: > +100 strong momentum · < −100 oversold",
  williams_r: "−100 to 0 oscillator: < −80 oversold · > −20 overbought",
  mfi: "Volume-weighted RSI (0–100): < 20 oversold · > 80 overbought",
  cmf: "Chaikin Money Flow (−1 to +1): > 0 accumulation · < 0 distribution",
  atr_pct: "ATR as % of close price — volatility normalised across price regimes",
  bb_width: "(Upper − Lower) / Middle % — low values signal compression before a breakout",
  bb_pct_b: "Position inside Bollinger Bands: 0% = lower band · 100% = upper band",
  zscore: "Standard deviations from N-bar SMA: < −2 stretched down · > +2 stretched up",
  funding_rate: "Perpetual funding rate (%/8h): positive = longs pay · negative = shorts pay",
  news_sentiment: "24h exponential-decay crypto/macro news sentiment (−100 panic · 0 neutral · +100 euphoria)",
  news_shock: "Strongest high/critical breaking news catalyst in last 24h (−100 bearish shock · +100 bullish shock)",
  news_volume: "24h headline velocity relative to 7-day baseline (≥ 2× = breaking news spike)",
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
    <div className={cn("rounded-md border bg-canvas/50 p-2", error ? "border-down/60" : "border-line")}>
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
          onChange={(e) => {
            const comparator = e.target.value;
            const isCross = comparator === "crosses_above" || comparator === "crosses_below";
            onChange({ ...rule, comparator, confirm_bars: isCross ? 1 : (rule.confirm_bars ?? 1) });
          }}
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
        {(rule.comparator === ">" || rule.comparator === "<") && (
          <NumberInput
            size="sm"
            aria-label="Confirmation bars"
            title="Consecutive closed candles this condition must stay true before firing (1 = immediate)"
            integer
            min={1}
            max={MAX_CONFIRM_BARS}
            value={rule.confirm_bars ?? 1}
            onChange={(confirm_bars) => onChange({ ...rule, confirm_bars })}
            prefix="×"
            suffix="b"
            className="w-[4.25rem] shrink-0"
          />
        )}
      </div>
      {hint && !error && <p className="mt-1.5 truncate text-[11px] leading-4 text-faint" title={hint}>{hint}</p>}
      {error && <p className="mt-1.5 text-xs text-down">{error}</p>}
    </div>
  );
}
