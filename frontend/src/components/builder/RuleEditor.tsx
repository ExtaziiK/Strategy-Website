"use client";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { NumberInput } from "@/components/ui/number-input";
import { cn } from "@/lib/format";
import {
  COMPARATORS,
  DEFAULT_PERIODS,
  INDICATORS,
  MAX_PERIOD,
  PERIOD_INDICATORS,
  buildValue,
  changeIndicator,
  defaultValue,
  describeRule,
  parseValue,
  valueKindsFor,
  type DraftRule,
  type ValueKind,
} from "@/lib/rules";

const valueStep = (indicator: string) => (indicator === "rsi" ? 1 : indicator === "price" || indicator === "ema" ? 100 : indicator === "atr" ? 10 : 0.5);

export function RuleEditor({
  rule,
  onChange,
  onRemove,
  error,
}: {
  rule: DraftRule;
  onChange: (rule: DraftRule) => void;
  onRemove: () => void;
  error?: string;
}) {
  const value = parseValue(rule.value);
  const hasPeriod = PERIOD_INDICATORS.has(rule.indicator);
  const isSeries = value.kind !== "number";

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
          {INDICATORS.map((ind) => (
            <option key={ind.value} value={ind.value}>
              {ind.label}
            </option>
          ))}
        </Select>
        {hasPeriod && (
          <NumberInput
            size="sm"
            aria-label={`${rule.indicator.toUpperCase()} period`}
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
            step={valueStep(rule.indicator)}
            min={rule.indicator === "rsi" ? 0 : -Infinity}
            max={rule.indicator === "rsi" ? 100 : Infinity}
            onChange={(n) => onChange({ ...rule, value: n })}
            className="w-[5.5rem] shrink-0"
          />
        )}
        {PERIOD_INDICATORS.has(value.kind) && (
          <NumberInput
            size="sm"
            aria-label={`${value.kind.toUpperCase()} period to compare with`}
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
      {error && <p className="mt-1.5 text-xs text-down">{error}</p>}
    </div>
  );
}
