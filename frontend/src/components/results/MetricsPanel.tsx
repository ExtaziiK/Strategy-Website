import { memo, type ReactNode } from "react";
import { Alert, Badge } from "@/components/ui/misc";
import { cn, formatDateUTC, formatDuration, formatPct, formatSignedUsd, formatUsd } from "@/lib/format";
import type { BacktestResult } from "@/lib/types";

interface Stat {
  label: string;
  value: ReactNode;
  title?: string;
  tone?: "up" | "down";
}

/** "+8.40% / −3.10%": two signed percentages side by side, each coloured by its own sign. */
function pairPct(a: number | null | undefined, b: number | null | undefined): ReactNode {
  const cell = (v: number | null | undefined) =>
    v == null ? <span className="text-faint">—</span> : <span className={v < 0 ? "text-down" : "text-up"}>{formatPct(v)}</span>;
  return (
    <>
      {cell(a)}
      <span className="text-faint"> / </span>
      {cell(b)}
    </>
  );
}

interface Tile {
  label: string;
  value: string;
  tone?: "up" | "down";
  sub?: string;
  subTone?: "up" | "down";
  title?: string;
  /** Extra line under `sub`, only used by runs that traded both sides. */
  extra?: string;
  /** Warning pill beside `extra` (liquidated positions). */
  pill?: string;
}

export function profitFactorText(result: Pick<BacktestResult, "profit_factor" | "winning_trades" | "losing_trades">): string {
  if (result.profit_factor != null) return result.profit_factor.toFixed(2);
  return result.winning_trades > 0 && result.losing_trades === 0 ? "∞" : "—";
}

/** "27 long · 11 short" once a run actually traded the short side. */
function sideSplit(result: BacktestResult): string | null {
  const shorts = result.short_trades ?? 0;
  if (shorts <= 0) return null;
  return `${result.long_trades ?? Math.max(0, result.total_trades - shorts)} long · ${shorts} short`;
}

/** Memoised: pure in its props, which only change when a new backtest lands. */
export const MetricsPanel = memo(function MetricsPanel({ result, initialBalance }: { result: BacktestResult; initialBalance: number }) {
  const profit = result.final_balance - initialBalance;
  const edge = result.roi_pct - result.buy_hold_roi_pct;
  const split = sideSplit(result);
  const liquidations = result.liquidations ?? 0;
  const tiles: Tile[] = [
    {
      label: "Net profit",
      value: formatSignedUsd(profit),
      tone: profit > 0 ? "up" : profit < 0 ? "down" : undefined,
      sub: `${formatPct(result.roi_pct)} return`,
    },
    { label: "Final balance", value: formatUsd(result.final_balance), sub: `from ${formatUsd(initialBalance, 0)}` },
    {
      label: "Buy & hold",
      value: formatPct(result.buy_hold_roi_pct),
      sub: `${edge >= 0 ? "Ahead by" : "Behind by"} ${Math.abs(edge).toFixed(1)} pts`,
      subTone: edge >= 0 ? "up" : "down",
      title: "Return from buying at the first candle and holding to the last",
    },
    {
      label: "Max drawdown",
      value: result.max_drawdown > 0 ? `\u2212${result.max_drawdown.toFixed(2)}%` : "0.00%",
      tone: result.max_drawdown > 0 ? "down" : undefined,
      sub: "Peak to trough",
    },
    {
      label: "Win rate",
      value: `${result.win_rate.toFixed(1)}%`,
      sub: `${result.winning_trades} won · ${result.losing_trades} lost`,
    },
    {
      label: "Trades",
      value: String(result.total_trades),
      sub: result.total_trades ? `Avg ${formatPct(result.avg_trade_pct)} per trade` : "No trades triggered",
      extra: split ?? undefined,
      pill: liquidations > 0 ? `${liquidations} liquidated` : undefined,
    },
  ];
  const funding = result.total_funding ?? 0;
  const slippage = result.total_slippage ?? 0;
  const traded = result.total_trades > 0;
  const stats: Stat[] = [
    { label: "Profit factor", value: profitFactorText(result), title: "Gross profit divided by gross loss" },
    { label: "Sharpe ratio", value: result.sharpe_ratio?.toFixed(2) ?? "—", title: "Annualized, from candle-to-candle equity returns" },
    { label: "Sortino ratio", value: result.sortino_ratio?.toFixed(2) ?? "—", title: "Like Sharpe, but only losing candles count towards the risk" },
    { label: "Calmar ratio", value: result.calmar_ratio?.toFixed(2) ?? "—", title: "Annualized return divided by max drawdown" },
  ];
  if (result.cagr_pct != null) {
    stats.push({
      label: "CAGR",
      value: formatPct(result.cagr_pct),
      tone: result.cagr_pct >= 0 ? "up" : "down",
      title: "Compound annual growth rate over the tested period",
    });
  }
  stats.push(
    {
      label: "Expectancy",
      value: traded && result.expectancy_pct != null ? formatPct(result.expectancy_pct) : "—",
      title: "Average return per trade, as a share of the margin it committed",
    },
    {
      label: "Avg win / loss",
      value: traded ? pairPct(result.avg_win_pct, result.avg_loss_pct) : "—",
      title: "Mean return of the winning trades and of the losing ones",
    },
    {
      label: "Max streak",
      value: traded ? `${result.max_consecutive_wins ?? 0}W / ${result.max_consecutive_losses ?? 0}L` : "—",
      title: "Longest run of consecutive winning and losing trades",
    },
    { label: "Time in market", value: `${result.exposure_pct.toFixed(1)}%`, title: "Share of candles spent in an open position" },
    {
      label: "Avg hold",
      value:
        result.avg_trade_duration_hours != null && traded
          ? formatDuration(result.avg_trade_duration_hours * 3_600_000)
          : "—",
      title: "Mean time a position stayed open",
    },
  );
  if (result.avg_mae_pct != null || result.avg_mfe_pct != null) {
    stats.push({
      label: "Avg MAE / MFE",
      value: pairPct(result.avg_mae_pct, result.avg_mfe_pct),
      title: "How far the average trade ran against you, and how far in your favour, before it closed",
    });
  }
  // Engine v7 counters: only worth a row once the feature actually fired in this run.
  const partialExits = result.partial_exits ?? 0;
  const lossPauses = result.loss_pauses ?? 0;
  if (partialExits > 0) {
    stats.push({
      label: "Partial exits",
      value: String(partialExits),
      title: "Times the partial take profit scaled out of a position; each slice is listed as a trade of its own",
    });
  }
  if (lossPauses > 0) {
    stats.push({
      label: "Loss pauses",
      value: String(lossPauses),
      title: "Times a losing streak triggered the pause on new entries",
    });
  }
  stats.push({ label: "Fees paid", value: formatUsd(result.total_fees), title: "Exchange fees on entries and exits" });
  if (funding !== 0) {
    stats.push({
      label: "Net funding",
      value: formatSignedUsd(funding),
      tone: funding > 0 ? "up" : "down",
      title: "Perpetual funding earned (+) or paid (−) across the run",
    });
  }
  if (slippage > 0) {
    stats.push({
      label: "Slippage drag",
      value: formatUsd(slippage),
      tone: "down",
      title: "Estimated cost of filling every order away from the printed price",
    });
  }

  return (
    <div className="@container space-y-3">
      {/* Headline KPIs: one hairline-divided strip, so the six numbers read as a single row of facts. */}
      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line @xl:grid-cols-3 @5xl:grid-cols-6">
        {tiles.map((tile) => (
          <div key={tile.label} title={tile.title} className="min-w-0 bg-panel px-4 py-3">
            <dt className="truncate text-xs text-muted">{tile.label}</dt>
            <dd
              className={cn(
                "mt-1 truncate font-mono text-xl font-semibold leading-7 tabular-nums",
                tile.tone === "up" ? "text-up" : tile.tone === "down" ? "text-down" : "text-fg",
              )}
            >
              {tile.value}
            </dd>
            {tile.sub && (
              <dd
                className={cn(
                  "mt-0.5 truncate text-xs tabular-nums",
                  tile.subTone === "up" ? "text-up" : tile.subTone === "down" ? "text-down" : "text-muted",
                )}
              >
                {tile.sub}
              </dd>
            )}
            {(tile.extra || tile.pill) && (
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 text-xs tabular-nums text-faint">
                {tile.extra}
                {tile.pill && <Badge tone="warn">{tile.pill}</Badge>}
              </dd>
            )}
          </div>
        ))}
      </dl>

      {/* Secondary statistics: label left, figure right, a hairline between rows. The -mt-px hides the
          first row's top rule under the frame's own border, however many columns the width allows. */}
      <div className="overflow-hidden rounded-lg border border-line bg-panel px-4">
        <dl className="-mt-px grid grid-cols-1 gap-x-8 @md:grid-cols-2 @3xl:grid-cols-3 @5xl:grid-cols-4">
          {stats.map((stat) => (
            <div
              key={stat.label}
              title={stat.title}
              className="flex min-w-0 items-baseline justify-between gap-3 border-t border-line py-2"
            >
              <dt className="min-w-0 truncate text-xs text-muted">{stat.label}</dt>
              <dd
                className={cn(
                  "shrink-0 font-mono text-[13px] font-medium tabular-nums",
                  stat.tone === "up" ? "text-up" : stat.tone === "down" ? "text-down" : "text-fg",
                )}
              >
                {stat.value}
              </dd>
            </div>
          ))}
        </dl>
      </div>
      {result.halted_by_drawdown && (
        <Alert tone="warn" title="Max drawdown circuit breaker triggered">
          {result.drawdown_halt_date
            ? `Trading stopped on ${formatDateUTC(result.drawdown_halt_date)} UTC after equity fell past your max drawdown limit.`
            : "Trading stopped after equity fell past your max drawdown limit."}
        </Alert>
      )}
    </div>
  );
});
