"use client";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { Badge } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, Switch } from "@/components/ui/segmented";
import { cn, formatLongDate, splitTimeframe } from "@/lib/format";
import {
  FIRST_YEAR,
  YEAR_SPANS,
  currentYearUTC,
  defaultRule,
  defaultYearStart,
  newRuleId,
  parseYearWindow,
  yearWindowDates,
  type Draft,
  type DraftConfig,
  type DraftRule,
  type YearSpan,
} from "@/lib/rules";
import {
  DIRECTIONS,
  EXCHANGES,
  FIRST_CANDLE_DATE,
  LOOKBACK_OPTIONS,
  MAX_LEVERAGE,
  TIMEFRAME_UNITS,
  type Direction,
} from "@/lib/types";
import type { FormErrors } from "@/lib/validate";
import { RuleEditor } from "./RuleEditor";

type RuleList = "buy_rules" | "sell_rules" | "filters" | "short_rules" | "cover_rules" | "short_filters";
type LogicKey = "buy_logic" | "sell_logic" | "short_logic" | "cover_logic";

interface RuleSection {
  key: RuleList;
  title: string;
  /** `all`/`any` is filled in from the section's logic mode. */
  hint: (quantifier: string) => string;
  dot: string;
  first: string;
  logic?: LogicKey;
  /** Small label introducing a side's block when both sides are shown. */
  group?: string;
  /** Extra one-liner under the hint. */
  note?: string;
}

/** The rule sections a direction actually uses, in the order they are edited. */
function sectionsFor(direction: Direction): RuleSection[] {
  const both = direction === "both";
  // In "both" mode an empty exit list is not an error: the opposite entry reverses the position.
  const flipNote = both ? "Leave empty to flip on opposite entry" : undefined;
  const long: RuleSection[] = [
    {
      key: "buy_rules",
      title: both ? "Long entry" : "Entry conditions",
      hint: (q) => `Buy when ${q} of these are true`,
      dot: "bg-buy",
      first: "rsi",
      logic: "buy_logic",
      group: both ? "Long side" : undefined,
    },
    {
      key: "sell_rules",
      title: both ? "Long exit" : "Exit conditions",
      hint: (q) => `Sell when ${q} of these are true`,
      dot: "bg-sell",
      first: "rsi",
      logic: "sell_logic",
      note: flipNote,
    },
    {
      key: "filters",
      title: both ? "Long filters" : "Filters",
      hint: () => "Only enter while all of these are true",
      dot: "bg-faint",
      first: "price",
    },
  ];
  const short: RuleSection[] = [
    {
      key: "short_rules",
      title: "Short entry",
      hint: (q) => `Short when ${q} of these are true`,
      dot: "bg-short",
      first: "price",
      logic: "short_logic",
      group: both ? "Short side" : undefined,
    },
    {
      key: "cover_rules",
      title: "Short exit (cover)",
      hint: (q) => `Cover when ${q} of these are true`,
      dot: "bg-short-exit",
      first: "price",
      logic: "cover_logic",
      note: flipNote,
    },
    {
      key: "short_filters",
      title: "Short filters",
      hint: () => "Only short while all of these are true",
      dot: "bg-faint",
      first: "price",
    },
  ];
  if (direction === "long") return long;
  if (direction === "short") return short;
  return [...long, ...short];
}

const LOGIC_OPTIONS = [
  { value: "and" as const, label: "All (AND)" },
  { value: "or" as const, label: "Any (OR)" },
];

const LEVERAGE_PRESETS = [1, 2, 3, 5, 10];

/**
 * How far price has to move against an isolated position before the margin is gone.
 * Mirrors backtester._liquidation_price: (1 − maintenance margin) / leverage.
 */
function liquidationDistance(leverage: number): string {
  const pct = 99.5 / leverage;
  return `${pct.toFixed(pct >= 10 ? 0 : 1)}%`;
}

/** Price crossing the 50 EMA: the condition a new side starts with. */
const seedRule = (comparator: ">" | "<"): DraftRule => ({
  indicator: "price",
  params: {},
  comparator,
  value: "ema_50",
  delta_pct: 0,
  id: newRuleId(),
});

function Section({
  title,
  hint,
  note,
  group,
  action,
  children,
}: {
  title: ReactNode;
  hint?: string;
  note?: string;
  group?: string;
  action?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="border-t border-line pt-4 first:border-t-0 first:pt-0">
      {group && <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-faint">{group}</p>}
      <div className="mb-2.5 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-[13px] font-semibold text-fg">{title}</h3>
          {hint && <p className="mt-0.5 text-xs text-faint">{hint}</p>}
          {note && <p className="mt-0.5 text-[11px] leading-4 text-faint">{note}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** One risk control: a label, an on/off switch and the inputs it reveals. */
function RiskRow({
  label,
  hint,
  checked,
  onToggle,
  error,
  children,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onToggle: (on: boolean) => void;
  error?: string;
  children?: ReactNode;
}) {
  return (
    <div className="rounded-lg border border-line bg-canvas/50 p-2.5">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-xs font-medium text-fg">{label}</p>
          {hint && <p className="mt-0.5 text-[11px] leading-4 text-faint">{hint}</p>}
        </div>
        <Switch label={label} checked={checked} onChange={onToggle} />
      </div>
      {checked && children && <div className="mt-2">{children}</div>}
      {checked && error && <p className="mt-1.5 text-xs text-down">{error}</p>}
    </div>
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
  const maxYear = currentYearUTC();
  const years = Array.from({ length: maxYear - FIRST_YEAR + 1 }, (_, i) => FIRST_YEAR + i);
  const yearWin = parseYearWindow(c.start_date, c.end_date, maxYear) ?? {
    startYear: defaultYearStart(1),
    span: 1 as YearSpan,
  };
  const lookbackKnown = LOOKBACK_OPTIONS.some((o) => o.days === c.lookback_days);

  const setYearWindow = (startYear: number, span: YearSpan) => {
    const maxStart = Math.max(FIRST_YEAR, maxYear - span + 1);
    const clamped = Math.min(maxStart, Math.max(FIRST_YEAR, startYear));
    onChange({
      ...draft,
      periodMode: "years",
      config: { ...c, ...yearWindowDates(clamped, span) },
    });
  };

  const changePeriodMode = (periodMode: Draft["periodMode"]) => {
    if (periodMode === "years") {
      const existing = parseYearWindow(c.start_date, c.end_date, maxYear);
      if (existing) {
        onChange({ ...draft, periodMode });
      } else {
        const parsedStart = c.start_date ? Number(c.start_date.slice(0, 4)) : NaN;
        const startYear =
          Number.isInteger(parsedStart) && parsedStart >= FIRST_YEAR && parsedStart <= maxYear
            ? parsedStart
            : defaultYearStart(1);
        setYearWindow(startYear, 1);
      }
      return;
    }
    onChange({ ...draft, periodMode });
  };

  // Switching sides seeds the newly visible entry list, so the user lands on an editable rule
  // instead of an empty section with a validation error.
  const changeDirection = (direction: Direction) => {
    const patch: Partial<DraftConfig> = { direction };
    if (direction !== "long" && c.short_rules.length === 0) patch.short_rules = [seedRule("<")];
    if (direction !== "short" && c.buy_rules.length === 0) patch.buy_rules = [seedRule(">")];
    setConfig(patch);
  };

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
            onChange={changePeriodMode}
            options={[
              { value: "lookback", label: "Recent" },
              { value: "years", label: "Years" },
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
        ) : draft.periodMode === "years" ? (
          <div className="space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <Segmented
                label="Window size in years"
                value={String(yearWin.span)}
                onChange={(v) => setYearWindow(yearWin.startYear, Number(v) as YearSpan)}
                options={YEAR_SPANS.map((span) => ({ value: String(span), label: `${span}Y` }))}
              />
              <div className="flex items-center gap-1">
                <Button
                  size="xs"
                  variant="secondary"
                  icon="arrowLeft"
                  aria-label="Slide window 1 year earlier"
                  title="Previous year"
                  disabled={yearWin.startYear <= FIRST_YEAR}
                  onClick={() => setYearWindow(yearWin.startYear - 1, yearWin.span)}
                />
                <span className="min-w-[4.5rem] text-center text-xs font-semibold tabular-nums text-fg">
                  {yearWin.span === 1 ? yearWin.startYear : `${yearWin.startYear}–${yearWin.startYear + yearWin.span - 1}`}
                </span>
                <Button
                  size="xs"
                  variant="secondary"
                  icon="arrowRight"
                  aria-label="Slide window 1 year later"
                  title="Next year"
                  disabled={yearWin.startYear + yearWin.span - 1 >= maxYear}
                  onClick={() => setYearWindow(yearWin.startYear + 1, yearWin.span)}
                />
              </div>
            </div>
            <div className="grid grid-cols-5 gap-1" role="group" aria-label="Select starting year">
              {years.map((year) => {
                const endYear = yearWin.startYear + yearWin.span - 1;
                const inWindow = year >= yearWin.startYear && year <= endYear;
                const isStart = year === yearWin.startYear;
                return (
                  <button
                    key={year}
                    type="button"
                    aria-pressed={inWindow}
                    onClick={() => setYearWindow(year, yearWin.span)}
                    className={cn(
                      "h-7 rounded-md border text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                      inWindow
                        ? isStart
                          ? "border-brand bg-brand/25 font-semibold text-fg"
                          : "border-brand/50 bg-brand/15 font-medium text-fg"
                        : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
                    )}
                  >
                    {year}
                  </button>
                );
              })}
            </div>
            <p className={cn("text-xs", errors.dates ? "text-down" : "text-faint")}>
              {errors.dates ??
                `${formatLongDate(c.start_date ?? yearWindowDates(yearWin.startYear, yearWin.span).start_date)} – ${formatLongDate(c.end_date ?? yearWindowDates(yearWin.startYear, yearWin.span).end_date)}${
                  yearWin.startYear + yearWin.span - 1 >= maxYear ? " (up to today)" : ""
                }`}
            </p>
          </div>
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

      <Section
        title="Direction"
        hint={
          c.direction === "both"
            ? "Trades both sides: a short entry can reverse an open long, and the other way round"
            : c.direction === "short"
              ? "Sells short only; profits when price falls"
              : "Buys long only; sits in cash between trades"
        }
      >
        <Segmented
          label="Trade direction"
          value={c.direction}
          onChange={changeDirection}
          options={DIRECTIONS.map((d) => ({ value: d.value, label: d.label }))}
          className="w-full [&>button]:flex-1"
        />
      </Section>

      {sectionsFor(c.direction).map((section) => {
        const rules = c[section.key];
        const mode = section.logic ? c[section.logic] : "and";
        return (
          <Section
            key={section.key}
            group={section.group}
            title={
              <>
                <span className={cn("h-2 w-2 rounded-full", section.dot)} />
                {section.title}
                {rules.length > 0 && <span className="font-normal text-faint">{rules.length}</span>}
              </>
            }
            hint={section.hint(mode === "or" ? "any" : "all")}
            note={section.note}
            action={
              <div className="flex items-center gap-1.5">
                {section.logic && rules.length >= 2 && (
                  <Segmented
                    label={`${section.title}: match all or any`}
                    value={mode}
                    onChange={(value) => setConfig({ [section.logic as LogicKey]: value })}
                    options={LOGIC_OPTIONS}
                  />
                )}
                {rules.length > 0 && (
                  <Button size="xs" variant="ghost" icon="plus" onClick={() => addRule(section.key, section.first)}>
                    Add
                  </Button>
                )}
              </div>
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
                  + Add {section.key === "filters" || section.key === "short_filters" ? "a filter" : "a condition"}
                </button>
              )}
              {errors[section.key] && <p className="text-xs text-down">{errors[section.key]}</p>}
            </div>
          </Section>
        );
      })}

      <Section title="Risk management" hint="Protective exits, applied on top of your exit conditions">
        <div className="space-y-2">
          <div className="rounded-lg border border-line bg-canvas/50 p-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-medium text-fg">Leverage (isolated)</p>
                <p className="mt-0.5 text-[11px] leading-4 text-faint">
                  Position notional as a multiple of the margin committed; a liquidation only loses that margin
                </p>
              </div>
              <NumberInput
                size="sm"
                aria-label="Leverage multiplier"
                suffix="×"
                min={1}
                max={MAX_LEVERAGE}
                step={0.5}
                value={c.leverage}
                onChange={(leverage) => setConfig({ leverage })}
                className="w-24 shrink-0"
              />
            </div>
            <div className="mt-2 flex flex-wrap gap-1" role="group" aria-label="Leverage presets">
              {LEVERAGE_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  aria-pressed={c.leverage === preset}
                  onClick={() => setConfig({ leverage: preset })}
                  className={cn(
                    "h-6 min-w-9 rounded-md border px-1.5 text-[11px] tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    c.leverage === preset
                      ? "border-brand bg-brand/25 font-semibold text-fg"
                      : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  {preset}×
                </button>
              ))}
            </div>
            {c.leverage > 1 && Number.isFinite(c.leverage) && (
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <p className="text-[11px] leading-4 text-faint">
                  ~{liquidationDistance(c.leverage)} adverse move liquidates the margin at {c.leverage}×
                </p>
                {c.leverage >= 5 && <Badge tone="warn">High liquidation risk</Badge>}
              </div>
            )}
            {errors.leverage && <p className="mt-1.5 text-xs text-down">{errors.leverage}</p>}
          </div>

          <RiskRow
            label="Stop loss (%)"
            hint="Exit when price falls this far below the entry price"
            checked={c.stop_loss_pct !== null}
            onToggle={(on) => setConfig({ stop_loss_pct: on ? 5 : null })}
            error={errors.stop_loss_pct}
          >
            {c.stop_loss_pct !== null && (
              <NumberInput
                aria-label="Stop loss in percent below the entry price"
                prefix="−"
                suffix="%"
                min={0.1}
                max={99}
                step={0.5}
                value={c.stop_loss_pct}
                onChange={(stop_loss_pct) => setConfig({ stop_loss_pct })}
              />
            )}
          </RiskRow>

          <RiskRow
            label="Take profit (%)"
            hint="Exit when price rises this far above the entry price"
            checked={c.take_profit_pct !== null}
            onToggle={(on) => setConfig({ take_profit_pct: on ? 15 : null })}
            error={errors.take_profit_pct}
          >
            {c.take_profit_pct !== null && (
              <NumberInput
                aria-label="Take profit in percent above the entry price"
                prefix="+"
                suffix="%"
                min={0.1}
                max={10000}
                step={1}
                value={c.take_profit_pct}
                onChange={(take_profit_pct) => setConfig({ take_profit_pct })}
              />
            )}
          </RiskRow>

          <RiskRow
            label="Trailing stop (ATR)"
            hint="Exit when price falls a multiple of ATR below its highest point since entry"
            checked={c.trailing_stop_atr !== null}
            onToggle={(on) => setConfig({ trailing_stop_atr: on ? 3 : null })}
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
          </RiskRow>

          <RiskRow
            label="Trailing stop (%)"
            hint="Exit when price falls this far below its highest point since entry"
            checked={c.trailing_stop_pct !== null}
            onToggle={(on) => setConfig({ trailing_stop_pct: on ? 8 : null })}
            error={errors.trailing_stop_pct}
          >
            {c.trailing_stop_pct !== null && (
              <NumberInput
                aria-label="Trailing stop in percent below the high since entry"
                prefix="−"
                suffix="%"
                min={0.1}
                max={99}
                step={0.5}
                value={c.trailing_stop_pct}
                onChange={(trailing_stop_pct) => setConfig({ trailing_stop_pct })}
              />
            )}
          </RiskRow>

          <RiskRow
            label="Max drawdown limit (%)"
            hint="Liquidate intrabar and pause all further trades if equity drops this far from peak"
            checked={c.max_drawdown_pct !== null}
            onToggle={(on) => setConfig({ max_drawdown_pct: on ? 20 : null })}
            error={errors.max_drawdown_pct}
          >
            {c.max_drawdown_pct !== null && (
              <NumberInput
                aria-label="Maximum drawdown in percent from peak equity"
                prefix="−"
                suffix="%"
                min={0.1}
                max={99}
                step={1}
                value={c.max_drawdown_pct}
                onChange={(max_drawdown_pct) => setConfig({ max_drawdown_pct })}
              />
            )}
          </RiskRow>

          <div className="rounded-lg border border-line bg-canvas/50 p-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-medium text-fg">Re-entry cooldown</p>
                <p className="mt-0.5 text-[11px] leading-4 text-faint">Candles to wait after closing a trade before re-entering</p>
              </div>
              <NumberInput
                size="sm"
                aria-label="Re-entry cooldown in candles"
                integer
                min={0}
                max={500}
                value={c.cooldown_candles}
                onChange={(cooldown_candles) => setConfig({ cooldown_candles })}
                className="w-20 shrink-0"
              />
            </div>
            {errors.cooldown_candles && <p className="mt-1.5 text-xs text-down">{errors.cooldown_candles}</p>}
          </div>
        </div>
      </Section>
    </div>
  );
}
