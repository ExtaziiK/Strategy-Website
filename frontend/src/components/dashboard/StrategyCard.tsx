"use client";
import Link from "next/link";
import { useState } from "react";
import { Button, ButtonLink } from "@/components/ui/button";
import { Badge, CoinBadge } from "@/components/ui/misc";
import { coinOf } from "@/lib/coins";
import { cn, errorMessage, formatPct, formatUsd, periodLabel, timeAgo, timeframeLabel } from "@/lib/format";
import { routes } from "@/lib/routes";
import { describeCovers, describeExits, describeRules, directionBadge, directionOf, riskBadges } from "@/lib/rules";
import { EXCHANGES, type Strategy } from "@/lib/types";

function RuleLine({ label, dot, text }: { label: string; dot: string; text: string }) {
  return (
    <div className="flex min-w-0 items-baseline gap-2">
      <dt className="flex w-12 shrink-0 items-center gap-1.5 text-faint">
        <span className={cn("h-1.5 w-1.5 rounded-full", dot)} />
        {label}
      </dt>
      <dd className="min-w-0 truncate text-muted" title={text}>
        {text}
      </dd>
    </div>
  );
}

export function StrategyCard({ strategy, onDelete }: { strategy: Strategy; onDelete: (id: string) => Promise<void> }) {
  const { id, name, config } = strategy;
  const r = strategy.last_result;
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const exchange = EXCHANGES.find((e) => e.value === config.exchange)?.label ?? config.exchange;
  const exits = describeExits(config);
  const covers = describeCovers(config);
  const risks = riskBadges(config);
  const dir = directionOf(config);
  const side = directionBadge(config);
  const shortFilters = config.short_filters ?? [];

  const remove = async () => {
    setDeleting(true);
    setError(null);
    try {
      await onDelete(id);
    } catch (err) {
      setError(errorMessage(err, "Could not delete the strategy."));
      setDeleting(false);
      setConfirming(false);
    }
  };

  const stats = r
    ? [
        { label: "Final balance", value: r.final_balance != null ? formatUsd(r.final_balance, 0) : "—" },
        { label: "Win rate", value: r.win_rate != null ? `${r.win_rate.toFixed(1)}%` : "—" },
        { label: "Trades", value: r.total_trades != null ? String(r.total_trades) : "—" },
        { label: "Max drawdown", value: r.max_drawdown != null ? (r.max_drawdown > 0 ? `\u2212${r.max_drawdown.toFixed(1)}%` : "0%") : "—" },
        { label: "Fees", value: r.total_fees != null ? formatUsd(r.total_fees, r.total_fees >= 1000 ? 0 : 2) : "—" },
        { label: "Last run", value: timeAgo(r.created_at) || "—" },
      ]
    : [];

  return (
    <article className="panel-highlight flex flex-col rounded-xl border border-line bg-panel p-5 transition-all hover:border-line-strong">
      <header className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[15px] font-semibold text-fg">
            <Link href={routes.results(id)} className="rounded hover:text-brand-soft focus-visible:outline-2 focus-visible:outline-brand">
              {name}
            </Link>
          </h2>
          <div className="mt-2 flex flex-wrap gap-1.5">
            <CoinBadge coin={coinOf(config)} />
            <Badge>{timeframeLabel(config.timeframe)}</Badge>
            <Badge>{periodLabel(config)}</Badge>
            <Badge>{exchange}</Badge>
            {side && <Badge tone="short">{side}</Badge>}
            {config.position_size_pct < 100 && <Badge>{config.position_size_pct}% size</Badge>}
            {risks.map((label) => (
              <Badge key={label} tone="brand">
                {label}
              </Badge>
            ))}
          </div>
        </div>
        {r?.roi_pct != null && (
          <div className="text-right">
            <p className={cn("font-mono text-lg font-semibold leading-6 tabular-nums", r.roi_pct > 0 ? "text-up" : r.roi_pct < 0 ? "text-down" : "text-fg")}>
              {formatPct(r.roi_pct)}
            </p>
            <p className="font-mono text-[10px] uppercase tracking-wider text-faint">return</p>
          </div>
        )}
      </header>

      <dl className="mt-4 space-y-1 text-xs">
        {dir !== "short" && (
          <>
            <RuleLine label="Buy" dot="bg-buy" text={describeRules(config.buy_rules, config.buy_logic) || "—"} />
            <RuleLine label="Sell" dot="bg-sell" text={exits || "End of period"} />
            {config.filters.length > 0 && <RuleLine label="Only if" dot="bg-faint" text={describeRules(config.filters)} />}
          </>
        )}
        {dir !== "long" && (
          <>
            <RuleLine
              label="Short"
              dot="bg-short"
              text={describeRules(config.short_rules ?? [], config.short_logic) || "—"}
            />
            <RuleLine label="Cover" dot="bg-short-exit" text={covers || "End of period"} />
            {shortFilters.length > 0 && <RuleLine label="Only if" dot="bg-faint" text={describeRules(shortFilters)} />}
          </>
        )}
      </dl>

      {r ? (
        <dl className="mt-4 grid grid-cols-3 gap-px overflow-hidden rounded-lg border border-line bg-line">
          {stats.map((s) => (
            <div key={s.label} className="bg-canvas/75 px-3 py-2">
              <dt className="truncate font-mono text-[10px] uppercase tracking-wider text-faint">{s.label}</dt>
              <dd className="mt-0.5 truncate font-mono text-[13px] font-medium tabular-nums text-fg">{s.value}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="mt-4 rounded-lg border border-dashed border-line px-3 py-4 text-center text-xs text-faint">Not backtested yet</p>
      )}

      <footer className="mt-auto flex flex-wrap items-center gap-2 pt-4">
        {confirming ? (
          <div className="flex w-full items-center gap-2" role="group" aria-label={`Delete ${name}?`}>
            <span className="mr-auto text-[13px] text-muted">Delete this strategy?</span>
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={deleting}>
              Cancel
            </Button>
            <Button size="sm" variant="danger" icon="trash" loading={deleting} onClick={remove} autoFocus>
              Delete
            </Button>
          </div>
        ) : (
          <>
            <ButtonLink href={routes.results(id)} size="sm" variant="primary" icon="play">
              {r ? "Results" : "Run backtest"}
            </ButtonLink>
            <ButtonLink href={routes.edit(id)} size="sm" variant="secondary" icon="edit">
              Edit
            </ButtonLink>
            <ButtonLink href={routes.bots(id)} size="sm" variant="secondary" icon="bolt" title="Launch a Hyperliquid trading bot from this strategy">
              Deploy Bot
            </ButtonLink>
            <div className="ml-auto flex items-center gap-0.5">
              <ButtonLink href={routes.duplicate(id)} size="sm" variant="ghost" icon="copy" aria-label={`Duplicate ${name}`} title="Duplicate" />
              <Button size="sm" variant="danger-ghost" icon="trash" aria-label={`Delete ${name}`} title="Delete" onClick={() => setConfirming(true)} />
            </div>
          </>
        )}
      </footer>
      {error && <p className="mt-2 text-xs text-down">{error}</p>}
    </article>
  );
}
