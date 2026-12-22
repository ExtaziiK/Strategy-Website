"use client";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, Switch } from "@/components/ui/segmented";
import { botApi } from "@/lib/api";
import type { BotMode, BotRecord, WalletsResponse } from "@/lib/bot-types";
import { errorMessage, timeframeLabel } from "@/lib/format";
import { describeCovers, describeExits, describeRules, directionBadge, directionOf, leverageOf, riskBadges } from "@/lib/rules";
import { TEMPLATES } from "@/lib/templates";
import { MAX_LEVERAGE, type Strategy, type StrategyConfig } from "@/lib/types";

const MODE_OPTIONS = [
  { value: "paper" as const, label: "Paper (Simulated)" },
  { value: "testnet" as const, label: "HL Testnet" },
  { value: "mainnet" as const, label: "HL Mainnet" },
];

type SourceChoice =
  | { kind: "saved"; id: string; name: string; config: StrategyConfig }
  | { kind: "template"; key: string; name: string; config: StrategyConfig };

export function CreateBotPanel({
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
  const defaultSourceValue = useMemo(() => {
    if (initialStrategyId && strategies.some((s) => s.id === initialStrategyId)) {
      return `saved:${initialStrategyId}`;
    }
    if (strategies.length > 0) return `saved:${strategies[0].id}`;
    return `template:${TEMPLATES.find((t) => t.key === "ema-8h-drawdown-regime-ls")?.key ?? TEMPLATES[0].key}`;
  }, [initialStrategyId, strategies]);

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

  const name = nameOverride ?? (selected ? `${selected.name} Bot` : "");
  const leverage = leverageOverride ?? (selected ? leverageOf(selected.config) : 1);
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

  const submit = async (autoStart: boolean) => {
    if (!selected) return;
    setError(null);
    const botName = name.trim() || `${selected.name} Bot`;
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
      const created = await botApi.createBot(token, {
        name: botName,
        strategy_id: selected.kind === "saved" ? selected.id : null,
        strategy_config: selected.kind === "template" ? selected.config : null,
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
  const sideBadge = cfg ? directionBadge(cfg) : null;
  const risks = cfg ? riskBadges(cfg) : [];

  return (
    <Card>
      <CardHeader
        title={
          <span className="inline-flex items-center gap-2">
            <Icon name="bolt" size={15} className="text-brand-soft" />
            One-click trading bot builder
          </span>
        }
        meta="Pick a saved strategy, choose Paper / Testnet / Mainnet, and launch"
      />

      <div className="space-y-4 p-4">
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Strategy source" hint="Saved strategies come straight from your dashboard">
            <Select
              value={sourceValue}
              onChange={(e) => {
                setManualSource(e.target.value);
                setNameOverride(null);
                setLeverageOverride(null);
                setMaxPositionOverride(null);
                setDailyLossOverride(null);
              }}
            >
              {strategies.length > 0 && (
                <optgroup label="Saved strategies">
                  {strategies.map((s) => (
                    <option key={s.id} value={`saved:${s.id}`}>
                      {s.name} ({timeframeLabel(s.config.timeframe)})
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="Verified presets">
                {TEMPLATES.map((t) => (
                  <option key={t.key} value={`template:${t.key}`}>
                    {t.name} ({timeframeLabel(t.config.timeframe)})
                  </option>
                ))}
              </optgroup>
            </Select>
          </Field>

          <Field label="Bot name">
            <TextInput
              value={name}
              onChange={(e) => setNameOverride(e.target.value)}
              placeholder="e.g. BTC EMA Regime Bot"
            />
          </Field>
        </div>

        {cfg && (
          <div className="rounded-lg border border-line bg-canvas/50 px-3.5 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge>{timeframeLabel(cfg.timeframe)}</Badge>
              {sideBadge ? <Badge tone="short">{sideBadge}</Badge> : <Badge tone="buy">Long only</Badge>}
              {risks.map((label) => (
                <Badge key={label} tone="brand">
                  {label}
                </Badge>
              ))}
            </div>
            <dl className="mt-2 space-y-1 text-[11px]">
              {dir !== "short" && (
                <div className="flex gap-2">
                  <dt className="w-12 shrink-0 text-buy">Long</dt>
                  <dd className="min-w-0 truncate text-muted">
                    {describeRules(cfg.buy_rules, cfg.buy_logic)} → {describeExits(cfg) || "Opposite signal"}
                    {cfg.filters.length > 0 ? ` · Filter: ${describeRules(cfg.filters)}` : ""}
                  </dd>
                </div>
              )}
              {dir !== "long" && (
                <div className="flex gap-2">
                  <dt className="w-12 shrink-0 text-short">Short</dt>
                  <dd className="min-w-0 truncate text-muted">
                    {describeRules(cfg.short_rules ?? [], cfg.short_logic)} →{" "}
                    {describeCovers(cfg) || "Opposite signal"}
                    {(cfg.short_filters ?? []).length > 0
                      ? ` · Filter: ${describeRules(cfg.short_filters ?? [])}`
                      : ""}
                  </dd>
                </div>
              )}
            </dl>
          </div>
        )}

        <Field label="Execution venue">
          <Segmented
            label="Execution venue"
            value={mode}
            onChange={(m) => {
              setMode(m);
              setConfirmMainnet(false);
              setError(null);
            }}
            options={MODE_OPTIONS}
          />
        </Field>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Capital (USD)" hint="Isolated margin per position">
            <NumberInput
              value={capitalUsd}
              onChange={(v) => setCapitalUsd(v ?? 100)}
              min={10}
              step={100}
              prefix="$"
            />
          </Field>

          <Field label="Isolated leverage" hint={`1× to ${MAX_LEVERAGE}× (isolated only)`}>
            <NumberInput
              value={leverage}
              onChange={(v) => setLeverageOverride(Math.min(MAX_LEVERAGE, Math.max(1, v ?? 1)))}
              min={1}
              max={MAX_LEVERAGE}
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
          <div className="rounded-lg border border-line bg-canvas/50 p-3">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-xs font-medium text-fg">Daily loss circuit breaker</p>
                <p className="text-[11px] text-faint">Auto-close &amp; pause if daily loss hits cap</p>
              </div>
              <Switch label="Daily loss circuit breaker" checked={dailyLossEnabled} onChange={setDailyLossEnabled} />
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

          <div className="rounded-lg border border-line bg-canvas/50 p-3">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-xs font-medium text-fg">Exchange-native SL / TP</p>
                <p className="text-[11px] text-faint">
                  Place reduce-only trigger orders on Hyperliquid so stops fire even if server restarts
                </p>
              </div>
              <Switch label="Exchange-native SL / TP" checked={syncNativeSlTp} onChange={setSyncNativeSlTp} />
            </div>
          </div>
        </div>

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
            Set <code className="rounded bg-raised px-1 py-0.5 text-xs">BOT_API_SECRET</code> on the backend and unlock
            this session to deploy Testnet or Mainnet bots.
          </Alert>
        )}

        {!liveBlocked && missingWallet && (
          <Alert tone="warn" title={`No Hyperliquid ${mode} wallet configured`}>
            Configure a trade-only API Agent wallet above before starting a {mode} bot (you can still create it stopped
            first).
          </Alert>
        )}

        {mode === "mainnet" && (
          <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-down/35 bg-down/[0.06] px-3 py-2.5 text-xs text-fg">
            <input
              type="checkbox"
              checked={confirmMainnet}
              onChange={(e) => setConfirmMainnet(e.target.checked)}
              className="mt-0.5 accent-down"
            />
            <span>
              <strong>Real Money Confirmation:</strong> I understand this bot will place live BTC perpetual orders on{" "}
              <strong>Hyperliquid Mainnet</strong> with up to <strong>${maxPositionUsd.toLocaleString("en-US")}</strong>{" "}
              notional at <strong>{leverage}×</strong> isolated leverage.
            </span>
          </label>
        )}

        {error && <Alert tone="error">{error}</Alert>}

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button
            size="sm"
            variant="primary"
            icon="bolt"
            loading={submitting === "start"}
            disabled={submitting !== null || liveBlocked || missingWallet}
            onClick={() => submit(true)}
          >
            Create &amp; Start Bot
          </Button>
          <Button
            size="sm"
            variant="secondary"
            loading={submitting === "stopped"}
            disabled={submitting !== null || liveBlocked}
            onClick={() => submit(false)}
          >
            Create Stopped
          </Button>
        </div>
      </div>
    </Card>
  );
}
