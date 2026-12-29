"use client";
import Link from "next/link";
import { memo, type ReactNode } from "react";
import { downloadStrategyJson } from "@/components/strategy-io/ExportStrategyMenu";
import { Button, ButtonLink } from "@/components/ui/button";
import { CoinBadge, Skeleton } from "@/components/ui/misc";
import { coinOf } from "@/lib/coins";
import { cn, formatPct, timeAgo, timeframeLabel } from "@/lib/format";
import { routes } from "@/lib/routes";
import { describeCovers, describeExits, describeRules, directionOf } from "@/lib/rules";
import type { Strategy } from "@/lib/types";
import { directionLabel, formatDrawdown, formatWinRate, roiTone, useStrategyDelete } from "./shared";

// Fixed layout: numeric and action columns have set widths; the name column (and, from `xl`, the
// rules column) absorbs the rest and truncates. Rules and Last run drop out on narrower screens so
// the numbers and actions never scroll away.
const RULES_COL = "hidden xl:table-cell";
const LAST_RUN_COL = "hidden lg:table-cell";
const NUM = "whitespace-nowrap px-3 text-right font-mono tabular-nums";

/** Entry on the first line, how it exits (or the second side, for long & short) on the second. */
function rulesSummary(strategy: Strategy): { label: string; tone: string; text: string }[] {
  const { config } = strategy;
  const dir = directionOf(config);
  const buy = { label: "Buy", tone: "text-buy", text: describeRules(config.buy_rules, config.buy_logic) || "—" };
  const short = { label: "Short", tone: "text-short", text: describeRules(config.short_rules ?? [], config.short_logic) || "—" };
  if (dir === "both") return [buy, short];
  if (dir === "short") return [short, { label: "Cover", tone: "text-short-exit", text: describeCovers(config) || "End of period" }];
  return [buy, { label: "Sell", tone: "text-sell", text: describeExits(config) || "End of period" }];
}

/** Memoised: a search keystroke re-filters the list, but a row whose strategy is unchanged skips rendering. */
const StrategyRow = memo(function StrategyRow({ strategy, onDelete }: { strategy: Strategy; onDelete: (id: string) => Promise<void> }) {
  const { id, name, config } = strategy;
  const r = strategy.last_result;
  const { confirming, setConfirming, deleting, error, remove } = useStrategyDelete(id, onDelete);
  const lines = rulesSummary(strategy);

  return (
    <tr className="border-t border-line transition-colors hover:bg-raised/60">
      <td className="py-2.5 pl-4 pr-3">
        <Link
          href={routes.results(id)}
          className="block truncate rounded-sm font-medium text-fg hover:text-brand-soft focus-visible:outline-2 focus-visible:outline-brand"
          title={name}
        >
          {name}
        </Link>
        <div className="mt-1 flex min-w-0 items-center gap-2 overflow-hidden whitespace-nowrap text-xs text-muted">
          <CoinBadge coin={coinOf(config)} />
          <span className="font-mono">{timeframeLabel(config.timeframe)}</span>
          <span className={cn(directionOf(config) !== "long" && "text-short")}>{directionLabel(config)}</span>
        </div>
      </td>
      <td className={cn(RULES_COL, "px-3 py-2.5 text-xs")}>
        {lines.map((line) => (
          <p key={line.label} className="flex min-w-0 gap-2 leading-5" title={line.text}>
            <span className={cn("w-10 shrink-0 font-medium", line.tone)}>{line.label}</span>
            <span className="min-w-0 truncate text-muted">{line.text}</span>
          </p>
        ))}
      </td>
      <td className={cn(NUM, "font-medium", roiTone(r?.roi_pct))}>{r?.roi_pct != null ? formatPct(r.roi_pct) : "—"}</td>
      <td className={cn(NUM, "text-fg")}>{formatWinRate(r?.win_rate)}</td>
      <td className={cn(NUM, "text-fg")}>{formatDrawdown(r?.max_drawdown)}</td>
      <td className={cn(NUM, "text-fg")}>{r?.total_trades != null ? r.total_trades : "—"}</td>
      <td className={cn(LAST_RUN_COL, "whitespace-nowrap px-3 text-xs text-muted")}>{r ? timeAgo(r.created_at) || "—" : "Not run"}</td>
      <td className="px-3 py-2.5">
        {confirming ? (
          <div className="flex items-center justify-end gap-1.5" role="group" aria-label={`Delete ${name}?`}>
            <span className="mr-1 whitespace-nowrap text-xs text-muted">Delete?</span>
            <Button size="xs" variant="ghost" onClick={() => setConfirming(false)} disabled={deleting}>
              Cancel
            </Button>
            <Button size="xs" variant="danger" loading={deleting} onClick={remove} autoFocus>
              Delete
            </Button>
          </div>
        ) : (
          <div className="flex items-center justify-end gap-0.5">
            <ButtonLink href={routes.results(id)} size="xs" variant="secondary" className="mr-1">
              {r ? "Results" : "Run"}
            </ButtonLink>
            <ButtonLink href={routes.edit(id)} size="xs" variant="ghost" icon="edit" aria-label={`Edit ${name}`} title="Edit" />
            <ButtonLink
              href={routes.bots(id)}
              size="xs"
              variant="ghost"
              icon="bolt"
              aria-label={`Deploy ${name} as a bot`}
              title="Deploy as a Hyperliquid bot"
            />
            <ButtonLink href={routes.duplicate(id)} size="xs" variant="ghost" icon="copy" aria-label={`Duplicate ${name}`} title="Duplicate" />
            <Button
              size="xs"
              variant="ghost"
              icon="download"
              aria-label={`Export ${name} as JSON`}
              title="Export JSON"
              onClick={() => downloadStrategyJson(name, config)}
            />
            <Button size="xs" variant="danger-ghost" icon="trash" aria-label={`Delete ${name}`} title="Delete" onClick={() => setConfirming(true)} />
          </div>
        )}
        {error && (
          <p role="alert" className="mt-1 text-right text-xs text-down">
            {error}
          </p>
        )}
      </td>
    </tr>
  );
});

function TableFrame({ children, busy }: { children: ReactNode; busy?: boolean }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line bg-panel" aria-busy={busy || undefined}>
      <table className="w-full min-w-[712px] table-fixed border-collapse text-[13px]">
        <thead>
          <tr className="text-left text-xs text-muted">
            <th scope="col" className="h-9 pl-4 pr-3 font-medium xl:w-[24%]">
              Strategy
            </th>
            <th scope="col" className={cn(RULES_COL, "px-3 font-medium")}>
              Rules
            </th>
            <th scope="col" className="w-22 px-3 text-right font-medium">
              Return
            </th>
            <th scope="col" className="w-20 px-3 text-right font-medium">
              Win rate
            </th>
            <th scope="col" className="w-20 px-3 text-right font-medium" title="Maximum drawdown">
              Max DD
            </th>
            <th scope="col" className="w-18 px-3 text-right font-medium">
              Trades
            </th>
            <th scope="col" className={cn(LAST_RUN_COL, "w-28 px-3 font-medium")}>
              Last run
            </th>
            <th scope="col" className="w-62 px-3 text-right font-medium">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

export function StrategyTable({ strategies, onDelete }: { strategies: Strategy[]; onDelete: (id: string) => Promise<void> }) {
  return (
    <TableFrame>
      {strategies.map((s) => (
        <StrategyRow key={s.id} strategy={s} onDelete={onDelete} />
      ))}
    </TableFrame>
  );
}

export function StrategyTableSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <TableFrame busy>
      {Array.from({ length: rows }, (_, i) => (
        <tr key={i} className="border-t border-line">
          <td className="py-3 pl-4 pr-3">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="mt-1.5 h-4 w-28" />
          </td>
          <td className={cn(RULES_COL, "px-3")}>
            <Skeleton className="h-3.5 w-64" />
            <Skeleton className="mt-1.5 h-3.5 w-48" />
          </td>
          {Array.from({ length: 4 }, (_, j) => (
            <td key={j} className="px-3">
              <Skeleton className="ml-auto h-4 w-12" />
            </td>
          ))}
          <td className={cn(LAST_RUN_COL, "px-3")}>
            <Skeleton className="h-3.5 w-16" />
          </td>
          <td className="px-3">
            <Skeleton className="ml-auto h-7 w-40" />
          </td>
        </tr>
      ))}
    </TableFrame>
  );
}
