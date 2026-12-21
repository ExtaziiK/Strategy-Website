"use client";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, Switch } from "@/components/ui/segmented";
import { cn, splitTimeframe } from "@/lib/format";
import { defaultRule, newRuleId, type Draft, type DraftConfig, type DraftRule } from "@/lib/rules";
import { EXCHANGES, FIRST_CANDLE_DATE, LOOKBACK_OPTIONS, TIMEFRAME_UNITS } from "@/lib/types";
import type { FormErrors } from "@/lib/validate";
import { RuleEditor } from "./RuleEditor";

type RuleList = "buy_rules" | "sell_rules" | "filters";

const SECTIONS: { key: RuleList; title: string; hint: string; dot: string; first: string }[] = [
  { key: "buy_rules", title: "Entry conditions", hint: "Buy when all of these are true", dot: "bg-buy", first: "rsi" },
  { key: "sell_rules", title: "Exit conditions", hint: "Sell when all of these are true", dot: "bg-sell", first: "rsi" },
  { key: "filters", title: "Filters", hint: "Only enter while all of these are true", dot: "bg-faint", first: "price" },
];

function Section({ title, hint, action, children }: { title: ReactNode; hint?: string; action?: ReactNode; children?: ReactNode }) {
  return (
    <section className="border-t border-line pt-4 first:border-t-0 first:pt-0">
      <div className="mb-2.5 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-[13px] font-semibold text-fg">{title}</h3>
          {hint && <p className="mt-0.5 text-xs text-faint">{hint}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

export function StrategyForm({
  draft,
  onChange,
  errors,
}: {
  draft: Draft;
  onChange: (draft: Draft) => void;
  errors: FormErrors;
}) {
  const c = draft.config;
  const setConfig = (patch: Partial<DraftConfig>) => onChange({ ...draft, config: { ...c, ...patch } });
  const [amount, unit] = splitTimeframe(c.timeframe);
  const today = new Date().toISOString().slice(0, 10);
  const lookbackKnown = LOOKBACK_OPTIONS.some((o) => o.days === c.lookback_days);

  const setRules = (list: RuleList, rules: DraftRule[]) => onChange({ ...draft, config: { ...c, [list]: rules } });
  const updateRule = (list: RuleList, rule: DraftRule) => setRules(list, c[list].map((r) => (r.id === rule.id ? rule : r)));
  const removeRule = (list: RuleList, id: string) => setRules(list, c[list].filter((r) => r.id !== id));
  const addRule = (list: RuleList, indicator: string) => {
    // A new condition starts as a copy of the last one: usually a tweak of it.
    const previous = c[list][c[list].length - 1];
    const rule = previous ? { ...previous, params: { ...previous.params } } : defaultRule(indicator);
    setRules(list, [...c[list], { ...rule, id: newRuleId() }]);
  };

  return (
    <div className="space-y-4">
      <Field label="Strategy name" error={errors.name}>
        <TextInput
          value={draft.name}
          onChange={(e) => onChange({ ...draft, name: e.target.value })}
          placeholder="e.g. RSI dip buyer"
          maxLength={100}
          aria-invalid={errors.name ? true : undefined}
        />
      </Field>

      <Section title="Market & capital">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Candle timeframe">
            <div className="flex gap-1.5">
              <NumberInput
                aria-label="Timeframe amount"
                integer
                min={1}
                max={1000}
                value={amount}
                onChange={(n) => setConfig({ timeframe: `${n}${unit}` })}
                className="w-14 shrink-0"
              />
              <Select aria-label="Timeframe unit" value={unit} onChange={(e) => setConfig({ timeframe: `${amount}${e.target.value}` })}>
                {TIMEFRAME_UNITS.map((u) => (
                  <option key={u.value} value={u.value}>
                    {amount === 1 ? u.label.replace(/s$/, "") : u.label}
                  </option>
                ))}
              </Select>
            </div>
          </Field>
          <Field label="Exchange fees">
            <Select value={c.exchange} onChange={(e) => setConfig({ exchange: e.target.value })}>
              {EXCHANGES.map((ex) => (
                <option key={ex.value} value={ex.value}>
                  {ex.label} · {ex.fee}%
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Starting balance">
            <NumberInput
              aria-label="Starting balance in USDT"
              prefix="$"
              min={1}
              max={1e12}
              step={1000}
              value={c.initial_balance}
              onChange={(initial_balance) => setConfig({ initial_balance })}
            />
          </Field>
          <Field label="Position size">
            <NumberInput
              aria-label="Position size in percent of balance"
              suffix="%"
              min={1}
              max={100}
              step={5}
              value={c.position_size_pct}
              onChange={(position_size_pct) => setConfig({ position_size_pct })}
            />
          </Field>
        </div>
      </Section>

      <Section
        title="Backtest period"
        action={
          <Segmented
            label="Period type"
            value={draft.periodMode}
            onChange={(periodMode) => onChange({ ...draft, periodMode })}
            options={[
              { value: "lookback", label: "Recent" },
              { value: "custom", label: "Dates" },
            ]}
          />
        }
      >
        {draft.periodMode === "lookback" ? (
          <Select aria-label="Lookback period" value={c.lookback_days} onChange={(e) => setConfig({ lookback_days: Number(e.target.value) })}>
            {!lookbackKnown && <option value={c.lookback_days}>Last {c.lookback_days} days</option>}
            {LOOKBACK_OPTIONS.map((o) => (
              <option key={o.days} value={o.days}>
                {o.label}
              </option>
            ))}
          </Select>
        ) : (
          <div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Start">
                <TextInput
                  type="date"
                  min={FIRST_CANDLE_DATE}
                  max={today}
                  value={c.start_date ?? ""}
                  onChange={(e) => setConfig({ start_date: e.target.value || null })}
                  aria-invalid={errors.dates ? true : undefined}
                />
              </Field>
              <Field label="End (inclusive)">
                <TextInput
                  type="date"
                  min={c.start_date ?? FIRST_CANDLE_DATE}
                  max={today}
                  value={c.end_date ?? ""}
                  onChange={(e) => setConfig({ end_date: e.target.value || null })}
                />
              </Field>
            </div>
            <p className={cn("mt-1.5 text-xs", errors.dates ? "text-down" : "text-faint")}>
              {errors.dates ?? "Leave the end empty to run up to now. Data starts Aug 17, 2017."}
            </p>
          </div>
        )}
      </Section>

      {SECTIONS.map((section) => {
        const rules = c[section.key];
        return (
          <Section
            key={section.key}
            title={
              <>
                <span className={cn("h-2 w-2 rounded-full", section.dot)} />
                {section.title}
                {rules.length > 0 && <span className="font-normal text-faint">{rules.length}</span>}
              </>
            }
            hint={section.hint}
            action={
              rules.length > 0 && (
                <Button size="xs" variant="ghost" icon="plus" onClick={() => addRule(section.key, section.first)}>
                  Add
                </Button>
              )
            }
          >
            <div className="space-y-2">
              {rules.map((rule) => (
                <RuleEditor
                  key={rule.id}
                  rule={rule}
                  error={errors[`rule:${rule.id}`]}
                  onChange={(next) => updateRule(section.key, next)}
                  onRemove={() => removeRule(section.key, rule.id)}
                />
              ))}
              {rules.length === 0 && (
                <button
                  type="button"
                  onClick={() => addRule(section.key, section.first)}
                  className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-line py-2.5 text-xs text-faint transition-colors hover:border-line-strong hover:text-muted focus-visible:outline-2 focus-visible:outline-brand"
                >
                  + Add {section.key === "filters" ? "a filter" : "a condition"}
                </button>
              )}
              {errors[section.key] && <p className="text-xs text-down">{errors[section.key]}</p>}
            </div>
          </Section>
        );
      })}

      <Section
        title="Trailing stop"
        hint="Exit when price falls a multiple of ATR below its highest point since entry"
        action={
          <Switch
            label="Trailing stop"
            checked={c.trailing_stop_atr !== null}
            onChange={(on) => setConfig({ trailing_stop_atr: on ? 3 : null })}
          />
        }
      >
        {c.trailing_stop_atr !== null && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Distance">
              <NumberInput
                aria-label="Trailing stop distance in ATRs"
                suffix="× ATR"
                min={0.1}
                max={50}
                step={0.5}
                value={c.trailing_stop_atr}
                onChange={(trailing_stop_atr) => setConfig({ trailing_stop_atr })}
              />
            </Field>
            <Field label="ATR period">
              <NumberInput
                aria-label="ATR period"
                integer
                min={1}
                max={1000}
                value={c.trailing_stop_atr_period}
                onChange={(trailing_stop_atr_period) => setConfig({ trailing_stop_atr_period })}
              />
            </Field>
          </div>
        )}
      </Section>
    </div>
  );
}
