"use client";
import { memo, useCallback, useState } from "react";
import { BacktestChart, type FocusRequest } from "@/components/charts";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Card } from "@/components/ui/misc";
import { cn, isIntraday } from "@/lib/format";
import { activeRules } from "@/lib/rules";
import type { BacktestResponse, StrategyConfig } from "@/lib/types";
import { EquityCard } from "./EquityCard";
import { MetricsPanel } from "./MetricsPanel";
import { MonthlyReturnsHeatmap } from "./MonthlyReturnsHeatmap";
import { NewsEventsPanel } from "./NewsEventsPanel";
import { TradeDiagnostics } from "./TradeDiagnostics";
import { TradeTable, downloadTradesCsv } from "./TradeTable";

interface Props {
  data: BacktestResponse;
  config: StrategyConfig;
  name: string;
  /** Key for persisting user chart drawings in localStorage. */
  storageKey?: string;
  /** Trade history starts collapsed on the builder pages. */
  tradesOpen?: boolean;
  showMetrics?: boolean;
}

function usesV2Settings(config: StrategyConfig): boolean {
  return Boolean(
    config.stop_loss_pct ||
      config.take_profit_pct ||
      config.trailing_stop_pct ||
      config.max_drawdown_pct ||
      (config.cooldown_candles && config.cooldown_candles > 0) ||
      config.buy_logic === "or" ||
      config.sell_logic === "or",
  );
}

function usesV3Settings(config: StrategyConfig): boolean {
  return Boolean((config.direction && config.direction !== "long") || (config.leverage ?? 1) > 1);
}

function usesV4Settings(config: StrategyConfig): boolean {
  return Boolean(config.breakeven_trigger_pct);
}

function usesV5Settings(config: StrategyConfig): boolean {
  return Boolean(
    (config.slippage_pct ?? 0) > 0 ||
      (config.funding_mode && config.funding_mode !== "off") ||
      activeRules(config).some((rule) => rule.timeframe),
  );
}

const V6_INDICATORS = new Set([
  "vwap",
  "supertrend",
  "supertrend_dir",
  "keltner_upper",
  "keltner_lower",
  "ichimoku_tenkan",
  "ichimoku_kijun",
  "cci",
  "williams_r",
  "mfi",
  "cmf",
  "atr_pct",
  "bb_width",
  "bb_pct_b",
  "zscore",
  "funding_rate",
  "news_sentiment",
  "news_volume",
  "news_shock",
]);

function usesV6Settings(config: StrategyConfig): boolean {
  return Boolean(
    config.stop_loss_atr ||
      config.take_profit_atr ||
      (config.time_stop_candles ?? 0) > 0 ||
      config.news_block_long_below != null ||
      config.news_block_short_above != null ||
      config.news_emergency_exit_score ||
      activeRules(config).some((rule) => (rule.confirm_bars ?? 1) > 1 || V6_INDICATORS.has(rule.indicator)),
  );
}

const V7_INDICATORS = new Set(["hma", "ema_slope", "keltner_width", "obv", "obv_ema"]);

/** A rule that reads an engine v7 series on either side of the comparison. */
function refersToV7(value: number | string): boolean {
  if (typeof value !== "string") return false;
  const ref = value.trim().toLowerCase();
  return ref === "obv" || /^(hma|ema_slope|keltner_width|obv_ema)_\d+$/.test(ref);
}

function usesV7Settings(config: StrategyConfig): boolean {
  return Boolean(
    (config.sizing_mode && config.sizing_mode !== "fixed_pct") ||
      config.partial_tp_pct ||
      ((config.max_consecutive_losses_pause ?? 0) > 0 && (config.loss_pause_candles ?? 0) > 0) ||
      activeRules(config).some((rule) => V7_INDICATORS.has(rule.indicator) || refersToV7(rule.value)),
  );
}

/**
 * One backtest's full results. Memoised: in the builder it sits beside the settings form, and every
 * keystroke there re-renders the page while these props (the last run's response) stay the same.
 */
export const BacktestView = memo(function BacktestView({ data, config, name, storageKey, tradesOpen = true, showMetrics = true }: Props) {
  const [focus, setFocus] = useState<FocusRequest | null>(null);
  const [open, setOpen] = useState(tradesOpen);
  // Stable, so focusing a trade re-renders the chart but not the memoised table and diagnostics.
  const focusTrade = useCallback((trade: number) => setFocus({ trade, nonce: Date.now() }), []);
  const intraday = isIntraday(config.timeframe);
  const trades = data.result.trades;
  const engine = data.engine_version ?? 1;
  const staleV7 = usesV7Settings(config) && engine < 7;
  const staleV6 = usesV6Settings(config) && engine < 6;
  const staleV5 = usesV5Settings(config) && engine < 5;
  const staleV4 = usesV4Settings(config) && engine < 4;
  const staleV3 = usesV3Settings(config) && engine < 3;
  const staleBackend = staleV7 || staleV6 || staleV5 || staleV4 || staleV3 || (usesV2Settings(config) && engine < 2);

  return (
    <div className="space-y-4">
      {staleBackend && (
        <Alert tone="error" title="Backend API is running an older version">
          {staleV7
            ? "This backtest ignored your Engine v7 settings (HMA, EMA slope, Keltner width or OBV rules, volatility-target or risk-per-trade sizing, partial take profit, or the loss-streak pause) because the API server hasn't been updated yet. Pull and rebuild the backend on your VPS to enable them."
            : staleV6
            ? "This backtest ignored your Engine v6 settings (pro indicators, confirmation bars, ATR stop/target, time stop, or news reactor) because the API server hasn't been updated yet. Pull and rebuild the backend on your VPS to enable them."
            : staleV5
            ? "This backtest ignored your Slippage, Funding rate and multi-timeframe rule settings because the API server hasn't been updated yet — it ran with perfect fills, no funding, and every rule on the strategy's own timeframe. Pull and rebuild the backend on your VPS to enable them."
            : staleV4
            ? "This backtest ignored your Profit-lock / breakeven stop because the API server hasn't been updated yet — the position was held without it. Pull and rebuild the backend on your VPS to enable it."
            : staleV3
              ? "This backtest ignored your Long/Short direction and Leverage settings because the API server hasn't been updated yet — it ran as an unleveraged long-only strategy. Pull and rebuild the backend on your VPS to enable them."
              : "This backtest ignored the newer risk/logic settings (Stop Loss, Take Profit, Trailing Stop %, Max Drawdown, Cooldown, or OR logic) because the API server hasn't been updated yet. Pull and rebuild the backend on your VPS to enable them."}
        </Alert>
      )}
      {showMetrics && <MetricsPanel result={data.result} initialBalance={config.initial_balance} />}

      <BacktestChart data={data} config={config} focus={focus} storageKey={storageKey ?? name} />

      <EquityCard data={data} initialBalance={config.initial_balance} intraday={intraday} />

      {(data.result.monthly_returns?.length ?? 0) >= 2 && (
        <MonthlyReturnsHeatmap returns={data.result.monthly_returns ?? []} />
      )}

      {(data.news_events?.length ?? 0) > 0 && <NewsEventsPanel events={data.news_events ?? []} />}

      {trades.length >= 2 && (
        <TradeDiagnostics trades={trades} intraday={intraday} onSelectTrade={focusTrade} />
      )}

      <Card>
        <div className={cn("flex min-h-11 items-center gap-3 px-4 py-2", open && trades.length > 0 && "border-b border-line")}>
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className="inline-flex cursor-pointer items-center gap-2 rounded text-sm font-semibold text-fg focus-visible:outline-2 focus-visible:outline-brand"
          >
            <Icon
              name="chevronRight"
              size={14}
              className={cn("text-muted transition-transform motion-reduce:transition-none", open && "rotate-90")}
            />
            Trade history
            <span className="font-mono text-xs font-normal tabular-nums text-faint">{trades.length}</span>
          </button>
          {open && trades.length > 0 && (
            <span className="hidden text-xs text-faint sm:inline">Click a trade to show it on the chart</span>
          )}
          {trades.length > 0 && (
            <Button
              size="xs"
              variant="ghost"
              icon="download"
              className="ml-auto"
              title={`Download all ${trades.length} trades as CSV (table filters don't apply)`}
              onClick={() => downloadTradesCsv(trades, `${name.trim().replace(/[^\w-]+/g, "-").toLowerCase() || "backtest"}-trades.csv`)}
            >
              All trades CSV
            </Button>
          )}
        </div>
        {open && <TradeTable trades={trades} intraday={intraday} onSelect={focusTrade} />}
      </Card>
    </div>
  );
});
