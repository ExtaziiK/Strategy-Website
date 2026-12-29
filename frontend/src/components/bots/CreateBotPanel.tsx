"use client";
import { memo, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, CoinBadge } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Switch } from "@/components/ui/segmented";
import { botApi } from "@/lib/api";
import type { BotMode, BotRecord, WalletsResponse } from "@/lib/bot-types";
import { COINS, coinMeta, coinOf, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatNumber, formatUsd, timeframeLabel } from "@/lib/format";
import { describeCovers, describeExits, describeRules, directionBadge, directionOf, leverageOf, riskBadges } from "@/lib/rules";
import { TEMPLATES } from "@/lib/templates";
import { MAX_LEVERAGE, type Strategy, type StrategyConfig } from "@/lib/types";

/** The two presets we actually stand behind, with the record that earns them the top slot. */
const FLAGSHIP_PRESETS: { key: string; tagline: string }[] = [
  { key: "ema-8h-drawdown-regime-ls", tagline: "Recommended flagship · 63% WR · 9/9 yrs" },
  { key: "ema-4h-regime-ls", tagline: "Low-loss 4H · 66% WR · 9/9 yrs" },
];

const CAPITAL_PRESETS = [20, 100, 500, 1000];

const MODE_OPTIONS: { value: BotMode; label: string }[] = [
  { value: "paper", label: "Paper (simulated)" },
  { value: "testnet", label: "HL Testnet" },
  { value: "mainnet", label: "HL Mainnet" },
];

type SourceChoice =
  | { kind: "saved"; id: string; name: string; config: StrategyConfig }
  | { kind: "template"; key: string; name: string; config: StrategyConfig };

/** One numbered section of the builder, so the whole form reads as three decisions. */
function Step({
  index,
  title,
  hint,
  children,
}: {
  index: number;
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-2.5">
      <div className="flex items-baseline gap-2">
        <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-brand/40 bg-brand/15 text-[11px] font-semibold text-brand-soft">
          {index}
        </span>
        <h3 className="text-[13px] font-semibold text-fg">{title}</h3>
        {hint && <span className="text-xs text-muted">{hint}</span>}
      </div>
      {children}
    </section>
  );
}

/** Collapsed by default, with a one-line preview of what it hides. */
function Disclosure({
  open,
  onToggle,
  label,
  summary,
  children,
}: {
  open: boolean;
  onToggle: () => void;
  label: string;
  summary?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-md border border-line bg-canvas/50">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex w-full cursor-pointer items-center gap-2 rounded-md px-3.5 py-2.5 text-left transition-colors hover:bg-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none"
      >
        <Icon
          name="chevronRight"
          size={13}
          className={cn(
            "shrink-0 text-muted transition-transform motion-reduce:transition-none",
            open && "rotate-90",
          )}
        />
        <span className="shrink-0 text-xs font-medium text-fg">{label}</span>
        {!open && summary && <span className="ml-auto min-w-0 truncate text-xs text-muted">{summary}</span>}
      </button>
      {open && <div className="border-t border-line px-3.5 py-3">{children}</div>}
    </div>
  );
}

/** A selectable strategy: everything needed to choose sits on the face of the card. */
function StrategyCard({
  selected,
  name,
  tagline,
  config,
  onSelect,
}: {
  selected: boolean;
  name: string;
  tagline: string;
  config: StrategyConfig;
  onSelect: () => void;
}) {
  const side = directionBadge(config);
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={cn(
        "flex w-full cursor-pointer flex-col gap-1.5 rounded-md border px-3 py-2.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none",
        selected
          ? "border-brand/55 bg-brand/[0.08]"
          : "border-line bg-canvas/50 hover:border-line-strong hover:bg-hover",
      )}
    >
      <div className="flex items-start gap-2">
        <Icon
          name={selected ? "check" : "chart"}
          size={13}
          className={cn("mt-0.5 shrink-0", selected ? "text-brand-soft" : "text-faint")}
        />
        <span className="min-w-0 flex-1 text-[13px] font-medium leading-5 text-fg">{name}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <CoinBadge coin={coinOf(config)} />
        <Badge>{timeframeLabel(config.timeframe)}</Badge>
        {side ? <Badge tone="short">{side}</Badge> : <Badge tone="buy">Long only</Badge>}
        <Badge tone="brand">{formatNumber(leverageOf(config))}× isolated</Badge>
      </div>
      <p className={cn("text-xs", selected ? "text-brand-soft" : "text-muted")}>{tagline}</p>
    </button>
  );
}

/** Memoised: the bots page re-renders every second for live prices; the deploy form does not depend on them. */
export const CreateBotPanel = memo(function CreateBotPanel({
  token,
  strategies,
  initialStrategyId,
  wallets,
  canUseLive,
  onCreated,
}: {
  token: string | null;
  strategies: Strategy[];
  initialStrategyId: string | null;
  wallets: WalletsResponse | null;
  canUseLive: boolean;
  onCreated: (bot: BotRecord) => void;
}) {
  // Newest first, so the two strategies that get their own card are the two just worked on.
  const recentSaved = useMemo(
    () =>
      [...strategies]
        .sort((a, b) => Date.parse(b.created_at ?? "") - Date.parse(a.created_at ?? "") || 0)
        .slice(0, 2),
    [strategies],
  );

  const defaultSourceValue = useMemo(() => {
    if (initialStrategyId && strategies.some((s) => s.id === initialStrategyId)) {
      return `saved:${initialStrategyId}`;
    }
    const newest = recentSaved[0] ?? strategies[0];
    if (newest) return `saved:${newest.id}`;
    return `template:${TEMPLATES.find((t) => t.key === FLAGSHIP_PRESETS[0].key)?.key ?? TEMPLATES[0].key}`;
  }, [initialStrategyId, strategies, recentSaved]);

  const [manualSource, setManualSource] = useState<string | null>(null);
  const sourceValue = manualSource ?? defaultSourceValue;

  const selected: SourceChoice | null = useMemo(() => {
    if (sourceValue.startsWith("saved:")) {
      const id = sourceValue.slice(6);
      const found = strategies.find((s) => s.id === id);
      if (found) return { kind: "saved", id: found.id, name: found.name, config: found.config };
    }
    if (sourceValue.startsWith("template:")) {
      const key = sourceValue.slice(9);
      const found = TEMPLATES.find((t) => t.key === key);
      if (found) return { kind: "template", key: found.key, name: found.name, config: found.config };
    }
    const fallback = TEMPLATES[0];
    return fallback ? { kind: "template", key: fallback.key, name: fallback.name, config: fallback.config } : null;
  }, [sourceValue, strategies]);

  const [nameOverride, setNameOverride] = useState<string | null>(null);
  const [coinOverride, setCoinOverride] = useState<CoinSymbol | null>(null);
  const [mode, setMode] = useState<BotMode>("paper");
  const [capitalUsd, setCapitalUsd] = useState<number>(1000);
  const [leverageOverride, setLeverageOverride] = useState<number | null>(null);
  const [maxPositionOverride, setMaxPositionOverride] = useState<number | null>(null);
  const [dailyLossEnabled, setDailyLossEnabled] = useState(true);
  const [dailyLossOverride, setDailyLossOverride] = useState<number | null>(null);
  const [slippagePct, setSlippagePct] = useState<number>(0.5);
  const [syncNativeSlTp, setSyncNativeSlTp] = useState(true);
  const [confirmMainnet, setConfirmMainnet] = useState(false);
  const [submitting, setSubmitting] = useState<"start" | "stopped" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const strategyCoin = coinOf(selected?.config);
  const activeCoin: CoinSymbol = coinOverride ?? strategyCoin;
  const activeCoinMeta = coinMeta(activeCoin);
  const coinChanged = activeCoin !== strategyCoin;
  const effectiveMaxLev = Math.min(MAX_LEVERAGE, activeCoinMeta.hlMaxLeverage);

  const name = nameOverride ?? (selected ? `${activeCoin} · ${selected.name} Bot` : "");
  const leverage = Math.min(effectiveMaxLev, leverageOverride ?? (selected ? leverageOf(selected.config) : 1));
  const maxPositionUsd = maxPositionOverride ?? Math.max(10, Math.round(capitalUsd * leverage));

  const cfg = selected?.config;
  // Leverage multiplies what a stop costs the isolated margin: a 3% stop at 2× is 6% of margin.
  // The daily cap has to sit clear of that, or it closes and pauses the bot before the strategy's
  // own stop ever gets to do its job — so it defaults to twice one stop, clamped to 5-25%.
  // A strategy with no stop loss of its own exits on candle closes, so the cap only has to clear
  // the swing a position takes between them — which scales with leverage: 6% at 1×, 12% at 2×.
  const stopLossMarginPct = cfg?.stop_loss_pct ? Number((cfg.stop_loss_pct * leverage).toFixed(2)) : 0;
  const defaultDailyLossPct =
    stopLossMarginPct > 0
      ? Math.min(25, Math.max(5, Math.ceil(stopLossMarginPct * 2)))
      : Math.min(25, Math.max(5, Math.ceil(leverage * 6)));
  const dailyLossPct = dailyLossOverride ?? defaultDailyLossPct;

  // A cap under one stop only bites when the stop itself fits under the 25% ceiling. At or past it
  // the stop is a catastrophic floor the trend exits are meant to beat — and the cap can never clear
  // it anyway — so the cap is judged on whether it leaves room for a normal swing instead.
  const tightStopConflict =
    dailyLossEnabled && stopLossMarginPct > 0 && stopLossMarginPct < 25 && dailyLossPct <= stopLossMarginPct;
  const wideStopTooTight = dailyLossEnabled && stopLossMarginPct >= 25 && dailyLossPct < 20;

  const missingWallet =
    (mode === "testnet" && !wallets?.testnet.configured) || (mode === "mainnet" && !wallets?.mainnet.configured);
  const liveBlocked = mode !== "paper" && !canUseLive;

  const pickSource = (value: string) => {
    setManualSource(value);
    setNameOverride(null);
    setCoinOverride(null);
    setLeverageOverride(null);
    setMaxPositionOverride(null);
    setDailyLossOverride(null);
  };

  const submit = async (autoStart: boolean) => {
    if (!selected) return;
    setError(null);
    const botName = name.trim() || `${activeCoin} · ${selected.name} Bot`;
    if (mode === "mainnet" && !confirmMainnet) {
      setError("Check the Mainnet confirmation box before deploying a live real-money bot.");
      return;
    }
    if (capitalUsd < 10 || maxPositionUsd < 10) {
      setError("Capital and max position cap must each be at least $10 (Hyperliquid minimum order notional).");
      return;
    }
    setSubmitting(autoStart ? "start" : "stopped");
    try {
      const useInlineConfig = selected.kind === "template" || coinChanged;
      const created = await botApi.createBot(token, {
        name: botName,
        strategy_id: useInlineConfig ? null : selected.id,
        strategy_config: useInlineConfig ? { ...selected.config, coin: activeCoin } : null,
        mode,
        capital_usd: capitalUsd,
        leverage,
        max_position_usd: maxPositionUsd,
        max_daily_loss_pct: dailyLossEnabled ? dailyLossPct : null,
        slippage_pct: slippagePct,
        sync_native_sl_tp: syncNativeSlTp,
        confirm_mainnet: mode === "mainnet" ? confirmMainnet : false,
        auto_start: autoStart,
      });
      onCreated(created);
      setNameOverride(null);
      setConfirmMainnet(false);
    } catch (err) {
      setError(errorMessage(err, "Could not create the trading bot."));
    } finally {
      setSubmitting(null);
    }
  };

  const dir = cfg ? directionOf(cfg) : "long";
  const risks = cfg ? riskBadges(cfg) : [];

  // -- Step 1: the handful of choices worth a card, and the long tail behind a <select> ------
  const cards = useMemo(() => {
    const out: { value: string; name: string; tagline: string; config: StrategyConfig }[] = [];
    for (const strategy of recentSaved) {
      out.push({
        value: `saved:${strategy.id}`,
        name: strategy.name,
        tagline: "Your saved strategy",
        config: strategy.config,
      });
    }
    for (const preset of FLAGSHIP_PRESETS) {
      const template = TEMPLATES.find((t) => t.key === preset.key);
      if (template) {
        out.push({
          value: `template:${template.key}`,
          name: template.name,
          tagline: preset.tagline,
          config: template.config,
        });
      }
    }
    return out;
  }, [recentSaved]);

  const cardValues = useMemo(() => new Set(cards.map((c) => c.value)), [cards]);
  const otherStrategies = strategies.filter((s) => !cardValues.has(`saved:${s.id}`));
  const otherTemplates = TEMPLATES.filter((t) => !cardValues.has(`template:${t.key}`));
  const selectValue = cardValues.has(sourceValue) ? "" : sourceValue;

  // -- Step 2: the sizing maths, spelled out in the words a beginner would use ---------------
  const notionalUsd = Math.min(Math.round(capitalUsd * leverage), maxPositionUsd);
  const capBinds = maxPositionUsd < Math.round(capitalUsd * leverage);
  const stopLine = [
    cfg?.stop_loss_pct ? `Emergency SL ${formatNumber(cfg.stop_loss_pct)}%` : null,
    cfg?.breakeven_trigger_pct
      ? `Profit lock +${formatNumber(cfg.breakeven_trigger_pct)}% → +${formatNumber(cfg.breakeven_offset_pct ?? 0)}%`
      : null,
    cfg?.take_profit_pct ? `Take profit ${formatNumber(cfg.take_profit_pct)}%` : null,
  ].filter(Boolean);

  const walletReady = (target: BotMode) =>
    target === "paper"
      ? true
      : target === "testnet"
        ? Boolean(wallets?.testnet.configured)
        : Boolean(wallets?.mainnet.configured);

  const venueHint = (target: BotMode) =>
    target === "paper" ? "No wallet needed" : walletReady(target) ? "Wallet ready ✓" : "Connect wallet";

  const advancedSummary = [
    name.trim() || "Unnamed bot",
    `${formatNumber(leverage)}× leverage`,
    `${formatUsd(maxPositionUsd, 0)} cap`,
    `${formatNumber(slippagePct)}% slippage`,
    dailyLossEnabled ? `Daily −${formatNumber(dailyLossPct)}%` : "No daily cap",
    syncNativeSlTp ? "Native SL on" : "Native SL off",
  ].join(" · ");

  const startLabel =
    mode === "mainnet"
      ? "Create & start on Mainnet"
      : mode === "testnet"
        ? "Create & start on Testnet"
        : "Create & start paper bot";

  return (
    <Card>
      <CardHeader
        title={
          <span className="inline-flex items-center gap-2">
            <Icon name="bolt" size={15} className="text-brand-soft" />
            Guided trading bot builder
          </span>
        }
        meta="Three steps: pick a strategy, choose a venue and size, then launch"
      />

      <div className="space-y-5 p-4">
        <Step index={1} title="Choose strategy">
          <div role="radiogroup" aria-label="Strategy" className="grid gap-2.5 sm:grid-cols-2">
            {cards.map((card) => (
              <StrategyCard
                key={card.value}
                selected={sourceValue === card.value}
                name={card.name}
                tagline={card.tagline}
                config={card.config}
                onSelect={() => pickSource(card.value)}
              />
            ))}
          </div>

          {(otherStrategies.length > 0 || otherTemplates.length > 0) && (
            <Field label="Or choose another saved strategy / preset">
              <Select size="sm" value={selectValue} onChange={(e) => pickSource(e.target.value)}>
                <option value="" disabled>
                  Browse all strategies &amp; presets…
                </option>
                {otherStrategies.length > 0 && (
                  <optgroup label="Saved strategies">
                    {otherStrategies.map((s) => (
                      <option key={s.id} value={`saved:${s.id}`}>
                        {s.name} ({timeframeLabel(s.config.timeframe)})
                      </option>
                    ))}
                  </optgroup>
                )}
                {otherTemplates.length > 0 && (
                  <optgroup label="Verified presets">
                    {otherTemplates.map((t) => (
                      <option key={t.key} value={`template:${t.key}`}>
                        {t.name} ({timeframeLabel(t.config.timeframe)})
                      </option>
                    ))}
                  </optgroup>
                )}
              </Select>
            </Field>
          )}

          {cfg && (
            <Disclosure
              open={rulesOpen}
              onToggle={() => setRulesOpen((v) => !v)}
              label="View strategy rules & stops"
              summary={risks.length > 0 ? risks.join(" · ") : timeframeLabel(cfg.timeframe)}
            >
              <dl className="space-y-2 text-xs">
                {dir !== "short" && (
                  <div className="flex gap-2.5">
                    <dt className="w-12 shrink-0 font-medium text-buy">Long</dt>
                    <dd className="min-w-0 leading-5 text-muted">
                      {describeRules(cfg.buy_rules, cfg.buy_logic)} → {describeExits(cfg) || "Opposite signal"}
                      {cfg.filters.length > 0 ? ` · Filter: ${describeRules(cfg.filters)}` : ""}
                    </dd>
                  </div>
                )}
                {dir !== "long" && (
                  <div className="flex gap-2.5">
                    <dt className="w-12 shrink-0 font-medium text-short">Short</dt>
                    <dd className="min-w-0 leading-5 text-muted">
                      {describeRules(cfg.short_rules ?? [], cfg.short_logic)} →{" "}
                      {describeCovers(cfg) || "Opposite signal"}
                      {(cfg.short_filters ?? []).length > 0
                        ? ` · Filter: ${describeRules(cfg.short_filters ?? [])}`
                        : ""}
                    </dd>
                  </div>
                )}
              </dl>
              {risks.length > 0 && (
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-line pt-2.5">
                  {risks.map((label) => (
                    <Badge key={label} tone="brand">
                      {label}
                    </Badge>
                  ))}
                </div>
              )}
            </Disclosure>
          )}
        </Step>

        <Step index={2} title="Market, venue & capital">
          <div>
            <p className="mb-1.5 text-xs font-medium text-muted">
              Perpetual asset{" "}
              <span className="font-mono text-[11px] text-faint">
                (Hyperliquid max {activeCoinMeta.hlMaxLeverage}× for {activeCoin})
              </span>
            </p>
            <div role="radiogroup" aria-label="Perpetual asset" className="grid grid-cols-3 gap-1.5 sm:grid-cols-6">
              {COINS.map((c) => {
                const active = activeCoin === c.symbol;
                return (
                  <button
                    key={c.symbol}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => {
                      setCoinOverride(c.symbol);
                      setNameOverride(null);
                    }}
                    className={cn(
                      "flex cursor-pointer items-center justify-center gap-1.5 rounded-md border px-2.5 py-2 font-mono text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                      active
                        ? "border-brand/50 bg-brand/[0.11] text-brand-soft"
                        : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
                    )}
                  >
                    <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
                    {c.symbol}
                  </button>
                );
              })}
            </div>
          </div>

          <div role="radiogroup" aria-label="Execution venue" className="grid gap-2 sm:grid-cols-3">
            {MODE_OPTIONS.map((option) => {
              const active = mode === option.value;
              const ready = walletReady(option.value);
              return (
                <button
                  key={option.value}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => {
                    setMode(option.value);
                    setConfirmMainnet(false);
                    setError(null);
                  }}
                  className={cn(
                    "cursor-pointer rounded-md border px-3 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none",
                    active
                      ? option.value === "mainnet"
                        ? "border-warn/55 bg-warn/[0.09]"
                        : "border-brand/55 bg-brand/[0.08]"
                      : "border-line bg-canvas/50 hover:border-line-strong hover:bg-hover",
                  )}
                >
                  <span className="block text-[13px] font-medium text-fg">{option.label}</span>
                  <span className={cn("mt-0.5 block text-xs", ready ? "text-up" : "text-warn")}>
                    {venueHint(option.value)}
                  </span>
                </button>
              );
            })}
          </div>

          <div className="grid gap-2.5 md:grid-cols-2">
            <div>
              <Field label="Capital (margin, USD)" hint="Isolated margin committed per position">
                <NumberInput
                  value={capitalUsd}
                  onChange={(v) => setCapitalUsd(v ?? 100)}
                  min={10}
                  step={100}
                  prefix="$"
                />
              </Field>
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                {CAPITAL_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    aria-pressed={capitalUsd === preset}
                    onClick={() => setCapitalUsd(preset)}
                    className={cn(
                      "inline-flex h-7 cursor-pointer items-center rounded-md border px-2.5 text-xs font-medium tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none",
                      capitalUsd === preset
                        ? "border-brand/50 bg-brand/15 text-brand-soft"
                        : "border-line bg-raised text-muted hover:border-line-strong hover:text-fg",
                    )}
                  >
                    {formatUsd(preset, 0)}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-md border border-line bg-canvas/50 px-3.5 py-3">
              <p className="text-xs font-medium text-muted">Order sizing</p>
              <p className="mt-1.5 text-[13px] leading-5 text-fg">
                <strong className="font-semibold tabular-nums">{formatUsd(capitalUsd, 0)} margin</strong> ×{" "}
                <strong className="font-semibold tabular-nums">{formatNumber(leverage)}× isolated</strong> ={" "}
                <strong className="font-semibold tabular-nums text-brand-soft">{formatUsd(notionalUsd, 0)}</strong> max{" "}
                {activeCoin} position
              </p>
              {capBinds && (
                <p className="mt-1 text-xs text-warn">
                  Capped by the {formatUsd(maxPositionUsd, 0)} max position ceiling set in advanced settings.
                </p>
              )}
              <p className="mt-1.5 text-xs leading-5 text-muted">
                {stopLine.length > 0 ? stopLine.join(" · ") : "No protective stops — exits run on candle closes"}
              </p>
            </div>
          </div>
        </Step>

        <Step index={3} title="Launch">
          <Disclosure
            open={advancedOpen}
            onToggle={() => setAdvancedOpen((v) => !v)}
            label="Advanced risk & execution settings"
            summary={advancedSummary}
          >
            <div className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Field label="Bot name">
                  <TextInput
                    value={name}
                    onChange={(e) => setNameOverride(e.target.value)}
                    placeholder="e.g. BTC EMA Regime Bot"
                  />
                </Field>

                <Field label="Isolated leverage" hint={`1× to ${effectiveMaxLev}× (${activeCoin} isolated cap)`}>
                  <NumberInput
                    value={leverage}
                    onChange={(v) => setLeverageOverride(Math.min(effectiveMaxLev, Math.max(1, v ?? 1)))}
                    min={1}
                    max={effectiveMaxLev}
                    step={0.5}
                    suffix="×"
                  />
                </Field>

                <Field label="Max position cap" hint="Hard notional ceiling">
                  <NumberInput
                    value={maxPositionUsd}
                    onChange={(v) => setMaxPositionOverride(v ?? 100)}
                    min={10}
                    step={100}
                    prefix="$"
                  />
                </Field>

                <Field label="IOC slippage" hint="Max market-order slippage">
                  <NumberInput
                    value={slippagePct}
                    onChange={(v) => setSlippagePct(v ?? 0.5)}
                    min={0.05}
                    max={10}
                    step={0.1}
                    suffix="%"
                  />
                </Field>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="rounded-md border border-line bg-panel p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="text-xs font-medium text-fg">Daily loss circuit breaker</p>
                      <p className="text-xs text-muted">Auto-close &amp; pause if daily loss hits cap</p>
                    </div>
                    <Switch
                      label="Daily loss circuit breaker"
                      checked={dailyLossEnabled}
                      onChange={setDailyLossEnabled}
                    />
                  </div>
                  {dailyLossEnabled && (
                    <div className="mt-2 max-w-[140px]">
                      <NumberInput
                        value={dailyLossPct}
                        onChange={(v) => setDailyLossOverride(v ?? defaultDailyLossPct)}
                        min={0.5}
                        max={100}
                        step={0.5}
                        suffix="%"
                      />
                    </div>
                  )}
                </div>

                <div className="rounded-md border border-line bg-panel p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="text-xs font-medium text-fg">Exchange-native SL / TP</p>
                      <p className="text-xs text-muted">
                        Place reduce-only trigger orders on Hyperliquid so stops fire even if the server restarts
                      </p>
                    </div>
                    <Switch label="Exchange-native SL / TP" checked={syncNativeSlTp} onChange={setSyncNativeSlTp} />
                  </div>
                </div>
              </div>
            </div>
          </Disclosure>

          {/* Safety warnings live outside the accordion: they must never be one click away. */}
          {tightStopConflict && (
            <Alert tone="warn" title="Daily loss cap is tighter than one stop loss">
              At {leverage}× leverage this strategy&apos;s {cfg?.stop_loss_pct}% stop loss costs{" "}
              <strong>{stopLossMarginPct}% of margin</strong>, so a {dailyLossPct}% daily loss limit closes the position
              and pauses the bot before the stop ever triggers. Raise the cap above {stopLossMarginPct}% to let the
              strategy manage its own risk.
            </Alert>
          )}

          {wideStopTooTight && (
            <Alert tone="warn" title="Daily loss cap may interrupt normal trend swings">
              At {leverage}× leverage with a wide {cfg?.stop_loss_pct}% emergency stop, a {dailyLossPct}% daily cap can
              pause the bot during routine BTC intraday moves before its candle-close exits get to run. Leave the cap at{" "}
              <strong>20–25%</strong> so only a genuinely abnormal day halts trading.
            </Alert>
          )}

          {liveBlocked && (
            <Alert tone="warn" title="Live trading is locked">
              Set <code className="rounded bg-raised px-1 py-0.5 text-xs">BOT_API_SECRET</code> on the backend and
              unlock this session to deploy Testnet or Mainnet bots.
            </Alert>
          )}

          {!liveBlocked && missingWallet && (
            <Alert tone="warn" title={`No Hyperliquid ${mode} wallet configured`}>
              Configure a trade-only API Agent wallet above before starting a {mode} bot (you can still create it
              stopped first).
            </Alert>
          )}

          {mode === "mainnet" && (
            <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-down/35 bg-down/[0.06] px-3 py-2.5 text-xs text-fg">
              <input
                type="checkbox"
                checked={confirmMainnet}
                onChange={(e) => setConfirmMainnet(e.target.checked)}
                className="mt-0.5 cursor-pointer accent-down"
              />
              <span className="leading-5">
                <strong>Real-money confirmation:</strong> I understand this bot will place live {activeCoin} perpetual
                orders on <strong>Hyperliquid Mainnet</strong> with up to{" "}
                <strong>${maxPositionUsd.toLocaleString("en-US")}</strong> notional at <strong>{leverage}×</strong>{" "}
                isolated leverage.
              </span>
            </label>
          )}

          {error && <Alert tone="error">{error}</Alert>}

          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            <Button
              size="sm"
              variant="primary"
              icon="bolt"
              loading={submitting === "start"}
              disabled={submitting !== null || liveBlocked || missingWallet}
              onClick={() => submit(true)}
            >
              {startLabel}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              loading={submitting === "stopped"}
              disabled={submitting !== null || liveBlocked}
              onClick={() => submit(false)}
            >
              Create stopped
            </Button>
          </div>
        </Step>
      </div>
    </Card>
  );
});
