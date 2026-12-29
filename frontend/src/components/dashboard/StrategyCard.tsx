"use client";
import Link from "next/link";
import { memo } from "react";
import { downloadStrategyJson } from "@/components/strategy-io/ExportStrategyMenu";
import { Button, ButtonLink } from "@/components/ui/button";
import { Badge, CoinBadge } from "@/components/ui/misc";
import { coinOf } from "@/lib/coins";
import { cn, formatPct, formatUsd, periodLabel, timeAgo, timeframeLabel } from "@/lib/format";
import { routes } from "@/lib/routes";
import { describeCovers, describeExits, describeRules, directionBadge, directionOf, riskBadges } from "@/lib/rules";
import { EXCHANGES, type Strategy } from "@/lib/types";
import { formatDrawdown, formatWinRate, roiTone, useStrategyDelete } from "./shared";

function RuleLine({ label, dot, text }: { label: string; dot: string; text: string }) {
  return (
    <div className="flex min-w-0 items-baseline gap-2">
      <dt className="flex w-14 shrink-0 items-center gap-1.5 text-faint">
        <span aria-hidden="true" className={cn("h-1.5 w-1.5 shrink-0 rounded-full", dot)} />
        {label}
      </dt>
      <dd className="min-w-0 truncate text-muted" title={text}>
        {text}
      </dd>
    </div>
  );
}

/** Memoised: a search keystroke re-filters the grid, but a card whose strategy is unchanged skips rendering. */
export const StrategyCard = memo(function StrategyCard({ strategy, onDelete }: { strategy: Strategy; onDelete: (id: string) => Promise<void> }) {
  const { id, name, config } = strategy;
  const r = strategy.last_result;
  const { confirming, setConfirming, deleting, error, remove } = useStrategyDelete(id, onDelete);
  const exchange = EXCHANGES.find((e) => e.value === config.exchange)?.label ?? config.exchange;
  const exits = describeExits(config);
  const covers = describeCovers(config);
  const risks = riskBadges(config);
  const dir = directionOf(config);
  const side = directionBadge(config);
  const shortFilters = config.short_filters ?? [];

  const stats = r
    ? [
        { label: "Win rate", value: formatWinRate(r.win_rate) },
        { label: "Trades", value: r.total_trades != null ? String(r.total_trades) : "—" },
        { label: "Max drawdown", value: formatDrawdown(r.max_drawdown) },
        { label: "Final balance", value: r.final_balance != null ? formatUsd(r.final_balance, 0) : "—" },
        { label: "Fees", value: r.total_fees != null ? formatUsd(r.total_fees, r.total_fees >= 1000 ? 0 : 2) : "—" },
        { label: "Last run", value: timeAgo(r.created_at) || "—" },
      ]
    : [];

  return (
    <article className="flex flex-col overflow-hidden rounded-lg border border-line bg-panel transition-colors hover:border-line-strong">
      <header className="flex items-start gap-3 px-4 pb-3 pt-4">
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[15px] font-semibold text-fg">
            <Link href={routes.results(id)} className="rounded-sm hover:text-brand-soft focus-visible:outline-2 focus-visible:outline-brand">
              {name}
            </Link>
          </h2>
          <div className="mt-2 flex flex-wrap gap-1.5">
            <CoinBadge coin={coinOf(config)} />
            <Badge className="font-mono">{timeframeLabel(config.timeframe)}</Badge>
            <Badge>{periodLabel(config)}</Badge>
            <Badge>{exchange}</Badge>
            {side && <Badge tone="short">{side}</Badge>}
            {config.position_size_pct < 100 && <Badge>{config.position_size_pct}% size</Badge>}
          </div>
        </div>
        {r?.roi_pct != null && (
          <div className="shrink-0 text-right">
            <p className={cn("font-mono text-lg font-semibold leading-6 tabular-nums", roiTone(r.roi_pct))}>{formatPct(r.roi_pct)}</p>
            <p className="text-[11px] text-faint">Return</p>
          </div>
        )}
      </header>

      <dl className="flex-1 space-y-1 border-t border-line px-4 py-3 text-xs">
        {dir !== "short" && (
          <>
            <RuleLine label="Buy" dot="bg-buy" text={describeRules(config.buy_rules, config.buy_logic) || "—"} />
            <RuleLine label="Sell" dot="bg-sell" text={exits || "End of period"} />
            {config.filters.length > 0 && <RuleLine label="Only if" dot="bg-faint" text={describeRules(config.filters)} />}
          </>
        )}
        {dir !== "long" && (
          <>
            <RuleLine label="Short" dot="bg-short" text={describeRules(config.short_rules ?? [], config.short_logic) || "—"} />
            <RuleLine label="Cover" dot="bg-short-exit" text={covers || "End of period"} />
            {shortFilters.length > 0 && <RuleLine label="Only if" dot="bg-faint" text={describeRules(shortFilters)} />}
          </>
        )}
        {risks.length > 0 && (
          <div className="flex min-w-0 items-baseline gap-2 pt-1">
            <dt className="w-14 shrink-0 text-faint">Risk</dt>
            <dd className="min-w-0 text-muted">{risks.join(", ")}</dd>
          </div>
        )}
      </dl>

      {r ? (
        <dl className="grid grid-cols-3 gap-px border-t border-line bg-line">
          {stats.map((s) => (
            <div key={s.label} className="min-w-0 bg-panel px-4 py-2">
              <dt className="truncate text-[11px] text-faint">{s.label}</dt>
              <dd className="mt-0.5 truncate font-mono text-[13px] tabular-nums text-fg">{s.value}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="border-t border-line px-4 py-3 text-xs text-faint">Not backtested yet</p>
      )}

      <footer className="border-t border-line px-3 py-2.5">
        {confirming ? (
          <div className="flex items-center gap-2" role="group" aria-label={`Delete ${name}?`}>
            <span className="mr-auto pl-1 text-[13px] text-muted">Delete this strategy?</span>
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={deleting}>
              Cancel
            </Button>
            <Button size="sm" variant="danger" icon="trash" loading={deleting} onClick={remove} autoFocus>
              Delete
            </Button>
          </div>
        ) : (
          <div className="flex items-center gap-1.5">
            <ButtonLink href={routes.results(id)} size="sm" variant="secondary" icon="play">
              {r ? "Results" : "Run backtest"}
            </ButtonLink>
            <ButtonLink href={routes.edit(id)} size="sm" variant="ghost" icon="edit">
              Edit
            </ButtonLink>
            <ButtonLink href={routes.bots(id)} size="sm" variant="ghost" icon="bolt" title="Launch a Hyperliquid trading bot from this strategy">
              Deploy
            </ButtonLink>
            <div className="ml-auto flex items-center gap-0.5">
              <ButtonLink href={routes.duplicate(id)} size="sm" variant="ghost" icon="copy" aria-label={`Duplicate ${name}`} title="Duplicate" />
              <Button
                size="sm"
                variant="ghost"
                icon="download"
                aria-label={`Export ${name} as JSON`}
                title="Export JSON"
                onClick={() => downloadStrategyJson(name, config)}
              />
              <Button size="sm" variant="danger-ghost" icon="trash" aria-label={`Delete ${name}`} title="Delete" onClick={() => setConfirming(true)} />
            </div>
          </div>
        )}
        {error && (
          <p role="alert" className="mt-2 px-1 text-xs text-down">
            {error}
          </p>
        )}
      </footer>
    </article>
  );
});
