import { Alert, Badge } from "@/components/ui/misc";
import { cn, formatDateUTC, formatPct, formatSignedUsd, formatUsd } from "@/lib/format";
import type { BacktestResult } from "@/lib/types";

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

export function MetricsPanel({ result, initialBalance }: { result: BacktestResult; initialBalance: number }) {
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
  const stats = [
    { label: "Profit factor", value: profitFactorText(result), title: "Gross profit divided by gross loss" },
    { label: "Sharpe ratio", value: result.sharpe_ratio?.toFixed(2) ?? "—", title: "Annualized, from candle-to-candle equity returns" },
    { label: "Time in market", value: `${result.exposure_pct.toFixed(1)}%`, title: "Share of candles spent in an open position" },
    { label: "Fees paid", value: formatUsd(result.total_fees), title: "Exchange fees on entries and exits" },
  ];

  return (
    <div className="@container space-y-3">
      <dl className="grid grid-cols-2 gap-3 @xl:grid-cols-3 @5xl:grid-cols-6">
        {tiles.map((tile) => (
          <div key={tile.label} title={tile.title} className="panel-highlight min-w-0 rounded-xl border border-line bg-panel px-4 py-3.5">
            <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-faint">{tile.label}</dt>
            <dd
              className={cn(
                "mt-1 truncate font-mono text-xl font-semibold tracking-tight tabular-nums",
                tile.tone === "up" ? "text-up" : tile.tone === "down" ? "text-down" : "text-fg",
              )}
            >
              {tile.value}
            </dd>
            {tile.sub && (
              <dd
                className={cn(
                  "mt-0.5 truncate text-xs",
                  tile.subTone === "up" ? "text-up/90" : tile.subTone === "down" ? "text-down/90" : "text-muted",
                )}
              >
                {tile.sub}
              </dd>
            )}
            {(tile.extra || tile.pill) && (
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-faint">
                {tile.extra}
                {tile.pill && <Badge tone="warn">{tile.pill}</Badge>}
              </dd>
            )}
          </div>
        ))}
      </dl>
      <dl className="panel-highlight flex flex-wrap gap-x-8 gap-y-2 rounded-xl border border-line bg-panel px-4 py-2.5 text-sm">
        {stats.map((stat) => (
          <div key={stat.label} title={stat.title} className="flex items-baseline gap-2">
            <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-faint">{stat.label}</dt>
            <dd className="font-mono font-medium tabular-nums text-fg">{stat.value}</dd>
          </div>
        ))}
      </dl>
      {result.halted_by_drawdown && (
        <Alert tone="warn" title="Max drawdown circuit breaker triggered">
          {result.drawdown_halt_date
            ? `Trading stopped on ${formatDateUTC(result.drawdown_halt_date)} UTC after equity fell past your max drawdown limit.`
            : "Trading stopped after equity fell past your max drawdown limit."}
        </Alert>
      )}
    </div>
  );
}
