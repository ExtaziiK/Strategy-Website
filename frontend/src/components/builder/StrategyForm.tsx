"use client";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Badge } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, Switch } from "@/components/ui/segmented";
import { COINS, coinMeta } from "@/lib/coins";
import { cn, splitTimeframe } from "@/lib/format";
import {
  MAX_TIME_STOP_CANDLES,
  defaultRule,
  newRuleId,
  type Draft,
  type DraftConfig,
  type DraftRule,
} from "@/lib/rules";
import {
  DIRECTIONS,
  EXCHANGES,
  MAX_LEVERAGE,
  TIMEFRAME_UNITS,
  type Direction,
  type FundingMode,
} from "@/lib/types";
import type { FormErrors } from "@/lib/validate";
import { PeriodPicker, type PeriodPatch } from "./PeriodPicker";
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

const SLIPPAGE_PRESETS = [0, 0.05, 0.1];

const FUNDING_OPTIONS = [
  { value: "off" as const, label: "Off" },
  { value: "fixed" as const, label: "Fixed" },
  { value: "historical" as const, label: "Historical" },
];

/** A funding rate per 8h interval compounds three times a day, 1095 times a year. */
function fundingApr(rate8h: number): string {
  const apr = rate8h * 3 * 365;
  return `${apr >= 0 ? "+" : "−"}${Math.abs(apr).toFixed(1)}% APR`;
}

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
      {group && (
        <p className="mb-3 flex items-center gap-2 text-xs font-medium text-muted after:h-px after:flex-1 after:bg-line after:content-['']">
          {group}
        </p>
      )}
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
    <div className="rounded-md border border-line bg-canvas/50 p-2.5">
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

  const setPeriod = ({ periodMode, ...configPatch }: PeriodPatch) =>
    onChange({ ...draft, periodMode: periodMode ?? draft.periodMode, config: { ...c, ...configPatch } });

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

      <Section title="Asset & market">
        <div className="mb-3">
          <span className="mb-1.5 block text-xs font-medium text-muted">Crypto asset</span>
          <div role="radiogroup" aria-label="Crypto asset" className="grid grid-cols-3 gap-1.5">
            {COINS.map((coin) => {
              const active = c.coin === coin.symbol;
              return (
                <button
                  key={coin.symbol}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setConfig({ coin: coin.symbol })}
                  title={`${coin.name} (${coin.pair} · ${coin.sourceLabel} · since ${coin.listingDate})`}
                  className={cn(
                    "flex cursor-pointer flex-col items-start gap-0.5 rounded-md border px-2.5 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    active
                      ? "border-brand/50 bg-brand/[0.1] text-brand-soft"
                      : "border-line bg-canvas/60 text-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  <span className="flex items-center gap-1.5 font-mono text-xs font-semibold">
                    <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: coin.color }} />
                    {coin.symbol}
                  </span>
                  <span className="w-full truncate text-[10px] leading-tight text-faint">{coin.name}</span>
                </button>
              );
            })}
          </div>
          <p className="mt-1.5 font-mono text-[11px] text-faint">
            {coinMeta(c.coin).pair} · {coinMeta(c.coin).sourceLabel} · History since {coinMeta(c.coin).listingDate}
          </p>
        </div>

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
        title="Execution & funding"
        hint="Model what a perpetual actually costs: book slippage on every fill and funding on every position"
      >
        <div className="space-y-2">
          <div className="rounded-md border border-line bg-canvas/50 p-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-medium text-fg">Slippage (%)</p>
                <p className="mt-0.5 text-[11px] leading-4 text-faint">
                  Every market order fills this far against you — buys higher, sells lower
                </p>
              </div>
              <NumberInput
                size="sm"
                aria-label="Slippage in percent per fill"
                suffix="%"
                min={0}
                max={5}
                step={0.01}
                value={c.slippage_pct}
                onChange={(slippage_pct) => setConfig({ slippage_pct })}
                className="w-24 shrink-0"
              />
            </div>
            <div className="mt-2 flex flex-wrap gap-1" role="group" aria-label="Slippage presets">
              {SLIPPAGE_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  aria-pressed={c.slippage_pct === preset}
                  onClick={() => setConfig({ slippage_pct: preset })}
                  className={cn(
                    "h-6 min-w-9 cursor-pointer rounded border px-1.5 font-mono text-[11px] tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    c.slippage_pct === preset
                      ? "border-brand/50 bg-brand/15 font-semibold text-brand-soft"
                      : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  {preset}%
                </button>
              ))}
            </div>
            {errors.slippage_pct && <p className="mt-1.5 text-xs text-down">{errors.slippage_pct}</p>}
          </div>

          <div className="rounded-md border border-line bg-canvas/50 p-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-medium text-fg">Funding rate</p>
                <p className="mt-0.5 text-[11px] leading-4 text-faint">
                  Charged every 8 hours while a position is open; longs pay a positive rate, shorts earn it
                </p>
              </div>
              <Segmented
                label="Funding rate model"
                value={c.funding_mode}
                onChange={(funding_mode: FundingMode) => setConfig({ funding_mode })}
                options={FUNDING_OPTIONS}
              />
            </div>
            {c.funding_mode === "fixed" && (
              <div className="mt-2">
                <Field label="Rate per 8 hours">
                  <NumberInput
                    aria-label="Funding rate in percent per 8 hours"
                    suffix="%"
                    min={-1}
                    max={1}
                    step={0.005}
                    value={c.funding_rate_8h}
                    onChange={(funding_rate_8h) => setConfig({ funding_rate_8h })}
                  />
                </Field>
                {Number.isFinite(c.funding_rate_8h) && (
                  <p className="mt-1.5 text-[11px] leading-4 text-faint">
                    ≈ {fundingApr(c.funding_rate_8h)} for a long held continuously
                  </p>
                )}
              </div>
            )}
            {c.funding_mode === "historical" && (
              <p className="mt-2 text-[11px] leading-4 text-faint">
                Uses historical Hyperliquid / Binance Futures funding rates
              </p>
            )}
            {errors.funding_rate_8h && <p className="mt-1.5 text-xs text-down">{errors.funding_rate_8h}</p>}
          </div>
        </div>
      </Section>

      <Section title="Backtest period">
        <PeriodPicker
          periodMode={draft.periodMode}
          lookbackDays={c.lookback_days}
          startDate={c.start_date}
          endDate={c.end_date}
          error={errors.dates}
          onChange={setPeriod}
        />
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
                {rules.length > 0 && <span className="font-mono text-xs font-normal tabular-nums text-faint">{rules.length}</span>}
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
                  baseTimeframe={c.timeframe}
                  error={errors[`rule:${rule.id}`]}
                  onChange={(next) => updateRule(section.key, next)}
                  onRemove={() => removeRule(section.key, rule.id)}
                />
              ))}
              {rules.length === 0 && (
                <button
                  type="button"
                  onClick={() => addRule(section.key, section.first)}
                  className="flex w-full cursor-pointer items-center justify-center gap-1.5 rounded-md border border-dashed border-line py-2.5 text-xs text-faint transition-colors hover:border-line-strong hover:text-muted focus-visible:outline-2 focus-visible:outline-brand"
                >
                  + Add {section.key === "filters" || section.key === "short_filters" ? "a filter" : "a condition"}
                </button>
              )}
              {errors[section.key] && <p className="text-xs text-down">{errors[section.key]}</p>}
            </div>
          </Section>
        );
      })}

      <Section
        title={
          <>
            <Icon name="shield" size={13} className="text-muted" />
            Risk management
          </>
        }
        hint="Protective exits, applied on top of your exit conditions"
      >
        <div className="space-y-2">
          <div className="rounded-md border border-line bg-canvas/50 p-2.5">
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
                    "h-6 min-w-9 cursor-pointer rounded border px-1.5 font-mono text-[11px] tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    c.leverage === preset
                      ? "border-brand/50 bg-brand/15 font-semibold text-brand-soft"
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
            label="Stop loss (ATR)"
            hint="Volatility-adjusted stop loss anchored to ATR at entry (combines with % SL; tighter wins)"
            checked={c.stop_loss_atr !== null}
            onToggle={(on) => setConfig({ stop_loss_atr: on ? 2 : null })}
            error={errors.stop_loss_atr}
          >
            {c.stop_loss_atr !== null && (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Distance">
                  <NumberInput
                    aria-label="Stop loss distance in ATRs"
                    suffix="× ATR"
                    min={0.1}
                    max={50}
                    step={0.25}
                    value={c.stop_loss_atr}
                    onChange={(stop_loss_atr) => setConfig({ stop_loss_atr })}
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
            label="Take profit (ATR)"
            hint="Volatility-adjusted profit target anchored to ATR at entry (combines with % TP; nearer wins)"
            checked={c.take_profit_atr !== null}
            onToggle={(on) => setConfig({ take_profit_atr: on ? 4 : null })}
            error={errors.take_profit_atr}
          >
            {c.take_profit_atr !== null && (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Target">
                  <NumberInput
                    aria-label="Take profit distance in ATRs"
                    suffix="× ATR"
                    min={0.1}
                    max={100}
                    step={0.5}
                    value={c.take_profit_atr}
                    onChange={(take_profit_atr) => setConfig({ take_profit_atr })}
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
            label="Profit-lock / breakeven stop (%)"
            hint="Once price moves this far in your favour, lock the stop at or above entry"
            checked={c.breakeven_trigger_pct !== null}
            onToggle={(on) =>
              setConfig(
                on
                  ? { breakeven_trigger_pct: 5, breakeven_offset_pct: 1 }
                  : { breakeven_trigger_pct: null, breakeven_offset_pct: 0 },
              )
            }
            error={errors.breakeven_trigger_pct ?? errors.breakeven_offset_pct}
          >
            {c.breakeven_trigger_pct !== null && (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Arm after gain">
                  <NumberInput
                    aria-label="Gain in percent that arms the profit-lock stop"
                    prefix="+"
                    suffix="%"
                    min={0.1}
                    max={1000}
                    step={0.5}
                    value={c.breakeven_trigger_pct}
                    onChange={(breakeven_trigger_pct) => setConfig({ breakeven_trigger_pct })}
                  />
                </Field>
                <Field label="Lock stop at">
                  <NumberInput
                    aria-label="Profit in percent from entry where the armed stop sits"
                    prefix="+"
                    suffix="%"
                    min={0}
                    max={999}
                    step={0.5}
                    value={c.breakeven_offset_pct}
                    onChange={(breakeven_offset_pct) => setConfig({ breakeven_offset_pct })}
                  />
                </Field>
              </div>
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

          <div className="rounded-md border border-line bg-canvas/50 p-2.5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-medium text-fg">Time stop (candles)</p>
                <p className="mt-0.5 text-[11px] leading-4 text-faint">
                  Force-exit open positions at candle close after holding this many bars (0 = off)
                </p>
              </div>
              <NumberInput
                size="sm"
                aria-label="Maximum holding time in candles"
                integer
                min={0}
                max={MAX_TIME_STOP_CANDLES}
                value={c.time_stop_candles}
                onChange={(time_stop_candles) => setConfig({ time_stop_candles })}
                className="w-20 shrink-0"
              />
            </div>
            {errors.time_stop_candles && <p className="mt-1.5 text-xs text-down">{errors.time_stop_candles}</p>}
          </div>

          <div className="rounded-md border border-line bg-canvas/50 p-2.5">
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

      <Section
        title={
          <>
            <Icon name="news" size={13} className="text-muted" />
            News reactor
          </>
        }
        hint="Automatically react to breaking crypto & macro headlines in both backtests and live bots (zero lookahead)"
      >
        <div className="space-y-2">
          <RiskRow
            label="Block longs on bearish news"
            hint="Pause new long entries while 24h news sentiment sits below this score (−100..+100)"
            checked={c.news_block_long_below !== null}
            onToggle={(on) => setConfig({ news_block_long_below: on ? -30 : null })}
            error={errors.news_block_long_below}
          >
            {c.news_block_long_below !== null && (
              <NumberInput
                aria-label="Minimum news sentiment to allow long entries"
                min={-100}
                max={100}
                step={5}
                value={c.news_block_long_below}
                onChange={(news_block_long_below) => setConfig({ news_block_long_below })}
              />
            )}
          </RiskRow>

          <RiskRow
            label="Block shorts on bullish news"
            hint="Pause new short entries while 24h news sentiment sits above this score (−100..+100)"
            checked={c.news_block_short_above !== null}
            onToggle={(on) => setConfig({ news_block_short_above: on ? 30 : null })}
            error={errors.news_block_short_above}
          >
            {c.news_block_short_above !== null && (
              <NumberInput
                aria-label="Maximum news sentiment to allow short entries"
                min={-100}
                max={100}
                step={5}
                value={c.news_block_short_above}
                onChange={(news_block_short_above) => setConfig({ news_block_short_above })}
              />
            )}
          </RiskRow>

          <RiskRow
            label="Emergency exit on news shock"
            hint="Close longs on bearish shock (≤ −N) or shorts on bullish shock (≥ +N) — reacts live within 15s"
            checked={c.news_emergency_exit_score !== null}
            onToggle={(on) => setConfig({ news_emergency_exit_score: on ? 65 : null })}
            error={errors.news_emergency_exit_score}
          >
            {c.news_emergency_exit_score !== null && (
              <NumberInput
                aria-label="Adverse news shock magnitude triggering emergency exit"
                prefix="±"
                min={10}
                max={100}
                step={5}
                value={c.news_emergency_exit_score}
                onChange={(news_emergency_exit_score) => setConfig({ news_emergency_exit_score })}
              />
            )}
          </RiskRow>
        </div>
      </Section>
    </div>
  );
}
