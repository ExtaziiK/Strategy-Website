"use client";
import { memo, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Select } from "@/components/ui/field";
import { Badge } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { cn, formatDateUTC, formatDuration, formatPct, formatPrice, formatSignedUsd } from "@/lib/format";
import type { TradeRecord } from "@/lib/types";

type SortKey = "index" | "entry" | "exit" | "side" | "duration" | "pnl" | "pnl_pct";
type Outcome = "all" | "wins" | "losses";
type SideFilter = "all" | "long" | "short";
/** Rows per page; `0` shows every matching trade at once. */
type PageSize = 25 | 50 | 100 | 250 | 0;

const DEFAULT_PAGE_SIZE: PageSize = 50;
const PAGE_SIZES: PageSize[] = [25, 50, 100, 250];
/** "Show all" stays instant up to here; past it the DOM cost is felt, so it is offered no further. */
export const SHOW_ALL_MAX = 500;
/** Columns sorted chronologically (or long-before-short) on the first click; the rest biggest-first. */
const ASCENDING_FIRST = new Set<SortKey>(["index", "entry", "exit", "side"]);

// Dense cells. The header sticks inside its own scroll frame and draws its bottom rule as an inset
// shadow, because a collapsed-table border scrolls away from a sticky cell.
const TH = "sticky top-0 z-10 bg-panel px-3 py-2 font-medium shadow-[inset_0_-1px_0_var(--color-line)]";
const TD = "px-3 py-1.5";
const NUM = "px-3 py-1.5 text-right font-mono tabular-nums";

interface Row extends TradeRecord {
  index: number;
  entryMs: number;
  exitMs: number;
  duration: number;
  /** 0 long, 1 short: sorts longs first. */
  sideRank: number;
}

function sortValue(row: Row, key: SortKey): number {
  switch (key) {
    case "index":
      return row.index;
    case "entry":
      return row.entryMs;
    case "exit":
      return row.exitMs;
    case "side":
      return row.sideRank;
    default:
      return row[key];
  }
}

/** Exit reason labels, shared with the trade diagnostics tooltips. */
export const REASONS: Record<string, { label: string; tone: "neutral" | "sell" | "warn" | "up" | "down" }> = {
  sell_rule: { label: "Exit rule", tone: "neutral" },
  cover_rule: { label: "Cover rule", tone: "neutral" },
  trailing_stop: { label: "Trailing stop", tone: "sell" },
  stop_loss: { label: "Stop loss", tone: "down" },
  take_profit: { label: "Take profit", tone: "up" },
  breakeven_stop: { label: "Profit lock", tone: "up" },
  time_stop: { label: "Time stop", tone: "warn" },
  news_shock: { label: "News shock", tone: "down" },
  max_drawdown: { label: "Max drawdown", tone: "warn" },
  liquidation: { label: "Liquidation", tone: "down" },
  // A scaled-out slice of a position that stayed open (engine v7); the runner is its own row.
  partial_tp: { label: "Partial TP", tone: "up" },
  end_of_data: { label: "End of data", tone: "warn" },
};

const PARTIAL_TITLE = "Partial take profit: a slice of this position was closed here and the rest stayed open as the next trade";

function csvCell(value: unknown): string {
  const s = String(value ?? "").replace(/\r?\n/g, " | ");
  return /[",]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function downloadTradesCsv(trades: TradeRecord[], filename: string): void {
  const header = [
    "trade",
    "side",
    "entry_time_utc",
    "exit_time_utc",
    "entry_price",
    "exit_price",
    "pnl_usd",
    "pnl_pct",
    "funding_pnl_usd",
    "mae_pct",
    "mfe_pct",
    "duration_hours",
    "exit_reason",
    "entry_detail",
    "exit_detail",
  ];
  const lines = trades.map((t, i) =>
    [
      i + 1,
      t.side ?? "long",
      t.entry_date,
      t.exit_date,
      t.entry_price,
      t.exit_price,
      t.pnl,
      t.pnl_pct,
      t.funding_pnl ?? 0,
      t.mae_pct ?? "",
      t.mfe_pct ?? "",
      t.duration_hours ?? "",
      t.exit_reason ?? "",
      t.entry_detail ?? "",
      t.exit_detail ?? "",
    ]
      .map(csvCell)
      .join(","),
  );
  const blob = new Blob([[header.join(","), ...lines].join("\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * The trade log: filter by outcome, side and exit reason, sort by any numeric column, and page
 * through the rows. A multi-year intraday run can produce thousands of trades; only one page of
 * them is ever in the DOM.
 *
 * Memoised: the builder re-renders on every keystroke in the settings form, and the results pane
 * re-renders when a trade is focused on the chart. Neither changes these props.
 */
export const TradeTable = memo(function TradeTable({
  trades,
  intraday,
  onSelect,
}: {
  trades: TradeRecord[];
  intraday: boolean;
  onSelect?: (index: number) => void;
}) {
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "index", dir: 1 });
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState<PageSize>(DEFAULT_PAGE_SIZE);
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [side, setSide] = useState<SideFilter>("all");
  const [reason, setReason] = useState("all");
  const [source, setSource] = useState(trades);
  const frame = useRef<HTMLDivElement | null>(null);
  if (source !== trades) {
    setSource(trades);
    setPage(0);
  }

  const rows = useMemo<Row[]>(
    () =>
      trades.map((t, index) => {
        const entryMs = Date.parse(t.entry_date);
        const exitMs = Date.parse(t.exit_date);
        return { ...t, index, entryMs, exitMs, duration: exitMs - entryMs, sideRank: t.side === "short" ? 1 : 0 };
      }),
    [trades],
  );
  // Long-only runs keep the original columns; the Side column only appears once shorts exist.
  const showSide = useMemo(() => trades.some((t) => t.side === "short"), [trades]);
  // Excursions and funding only exist on results produced by a backend that reports them.
  const showExcursion = useMemo(() => trades.some((t) => t.mae_pct != null), [trades]);
  const showFunding = useMemo(() => trades.some((t) => (t.funding_pnl ?? 0) !== 0), [trades]);
  // Show HH:MM even on daily/weekly charts when intrabar stops executed mid-candle.
  const showTime = useMemo(
    () => intraday || trades.some((t) => !t.entry_date.endsWith("T00:00:00Z") || !t.exit_date.endsWith("T00:00:00Z")),
    [intraday, trades],
  );
  const { best, worst } = useMemo(() => {
    let b = -1;
    let w = -1;
    rows.forEach((r, i) => {
      if (b < 0 || r.pnl_pct > rows[b].pnl_pct) b = i;
      if (w < 0 || r.pnl_pct < rows[w].pnl_pct) w = i;
    });
    return { best: rows.length > 1 && rows[b]?.pnl_pct > 0 ? b : -1, worst: rows.length > 1 && rows[w]?.pnl_pct < 0 ? w : -1 };
  }, [rows]);

  // One pass for every count the filter controls show.
  const tally = useMemo(() => {
    let wins = 0;
    let losses = 0;
    let longs = 0;
    let shorts = 0;
    const reasons = new Map<string, number>();
    for (const r of rows) {
      if (r.pnl > 0) wins += 1;
      else if (r.pnl < 0) losses += 1;
      if (r.sideRank === 1) shorts += 1;
      else longs += 1;
      const key = r.exit_reason ?? "";
      if (key) reasons.set(key, (reasons.get(key) ?? 0) + 1);
    }
    return { wins, losses, longs, shorts, reasons };
  }, [rows]);
  const sideFilterable = tally.longs > 0 && tally.shorts > 0;
  const reasonFilterable = tally.reasons.size > 1;
  // A filter whose control has disappeared (a re-run with no shorts, or without that exit) must not
  // keep hiding rows, so only filters that are still on screen apply.
  const activeSide: SideFilter = sideFilterable ? side : "all";
  const activeReason = reasonFilterable && tally.reasons.has(reason) ? reason : "all";
  const filtering = outcome !== "all" || activeSide !== "all" || activeReason !== "all";

  const filtered = useMemo(() => {
    if (outcome === "all" && activeSide === "all" && activeReason === "all") return rows;
    return rows.filter(
      (r) =>
        (outcome === "all" || (outcome === "wins" ? r.pnl > 0 : r.pnl < 0)) &&
        (activeSide === "all" || (activeSide === "short") === (r.sideRank === 1)) &&
        (activeReason === "all" || r.exit_reason === activeReason),
    );
  }, [rows, outcome, activeSide, activeReason]);

  const sorted = useMemo(() => {
    const { key, dir } = sort;
    if (key === "index" && dir === 1) return filtered;
    // Ties fall back to chronological order, so equal values never shuffle between renders.
    return [...filtered].sort((a, b) => (sortValue(a, key) - sortValue(b, key)) * dir || a.index - b.index);
  }, [filtered, sort]);

  const netPnl = useMemo(() => filtered.reduce((sum, r) => sum + r.pnl, 0), [filtered]);

  if (!trades.length) {
    return <p className="px-4 pb-5 pt-1 text-sm text-faint">No trades were triggered in this period. Try looser conditions or a longer period.</p>;
  }

  const showAllAllowed = sorted.length <= SHOW_ALL_MAX;
  const size = pageSize === 0 ? (showAllAllowed ? Math.max(sorted.length, 1) : DEFAULT_PAGE_SIZE) : pageSize;
  const pages = Math.max(1, Math.ceil(sorted.length / size));
  const current = Math.min(page, pages - 1);
  const visible = sorted.slice(current * size, (current + 1) * size);
  const from = sorted.length ? current * size + 1 : 0;
  const to = Math.min(sorted.length, (current + 1) * size);

  const goTo = (next: number) => {
    setPage(next);
    frame.current?.scrollTo({ top: 0 });
  };
  const resetPage = () => goTo(0);
  const clearFilters = () => {
    setOutcome("all");
    setSide("all");
    setReason("all");
    resetPage();
  };

  const header = (key: SortKey, label: string, align: "left" | "right" = "right", title?: string) => {
    const active = sort.key === key;
    return (
      <th
        scope="col"
        className={cn(TH, align === "right" ? "text-right" : "text-left")}
        aria-sort={active ? (sort.dir === 1 ? "ascending" : "descending") : undefined}
        title={title}
      >
        <button
          type="button"
          onClick={() => {
            setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : ASCENDING_FIRST.has(key) ? 1 : -1 }));
            resetPage();
          }}
          className={cn("inline-flex cursor-pointer items-center gap-1 rounded hover:text-fg focus-visible:outline-2 focus-visible:outline-brand", active && "text-fg")}
        >
          {label}
          <Icon
            name="chevronDown"
            size={12}
            className={cn("transition-transform motion-reduce:transition-none", !active && "opacity-0", active && sort.dir === 1 && "rotate-180")}
          />
        </button>
      </th>
    );
  };

  const count = (n: number) => <span className="font-mono tabular-nums text-faint">{n.toLocaleString("en-US")}</span>;

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5">
        <Segmented<Outcome>
          label="Filter trades by outcome"
          value={outcome}
          onChange={(next) => {
            setOutcome(next);
            resetPage();
          }}
          options={[
            { value: "all", label: <>All {count(rows.length)}</> },
            { value: "wins", label: <>Wins {count(tally.wins)}</> },
            { value: "losses", label: <>Losses {count(tally.losses)}</> },
          ]}
        />
        {sideFilterable && (
          <Segmented<SideFilter>
            label="Filter trades by side"
            value={activeSide}
            onChange={(next) => {
              setSide(next);
              resetPage();
            }}
            options={[
              { value: "all", label: "Both sides" },
              { value: "long", label: <>Long {count(tally.longs)}</> },
              { value: "short", label: <>Short {count(tally.shorts)}</> },
            ]}
          />
        )}
        {reasonFilterable && (
          <Select
            size="sm"
            aria-label="Filter trades by exit reason"
            value={activeReason}
            onChange={(e) => {
              setReason(e.target.value);
              resetPage();
            }}
            className="w-auto"
          >
            <option value="all">All exits</option>
            {[...tally.reasons].map(([key, n]) => (
              <option key={key} value={key}>
                {REASONS[key]?.label ?? key} ({n})
              </option>
            ))}
          </Select>
        )}
        <p className="ml-auto text-xs tabular-nums text-muted" aria-live="polite">
          {filtering && (
            <>
              <span className="font-mono text-fg">{filtered.length.toLocaleString("en-US")}</span> of{" "}
              {rows.length.toLocaleString("en-US")} trades ·{" "}
            </>
          )}
          Net{" "}
          <span className={cn("font-mono font-medium", netPnl > 0 ? "text-up" : netPnl < 0 ? "text-down" : "text-fg")}>
            {formatSignedUsd(netPnl)}
          </span>
        </p>
      </div>

      {sorted.length === 0 ? (
        <div className="px-4 py-8 text-center">
          <p className="text-sm text-muted">No trades match these filters.</p>
          <Button size="xs" variant="secondary" className="mt-3" onClick={clearFilters}>
            Clear filters
          </Button>
        </div>
      ) : (
        <div ref={frame} className="max-h-[min(70vh,880px)] overflow-auto">
          <table
            className="w-full text-[13px] tabular-nums"
            style={{ minWidth: `${860 + (showSide ? 80 : 0) + (showFunding ? 90 : 0) + (showExcursion ? 130 : 0)}px` }}
          >
            <thead className="text-xs text-muted">
              <tr>
                {header("index", "#", "left")}
                {showSide && header("side", "Side", "left")}
                {header("entry", "Entry (UTC)", "left")}
                {header("exit", "Exit (UTC)", "left")}
                {header("duration", "Held")}
                <th scope="col" className={cn(TH, "text-right")}>Entry price</th>
                <th scope="col" className={cn(TH, "text-right")}>Exit price</th>
                {header("pnl", "P&L")}
                {header("pnl_pct", "Return")}
                {showFunding && (
                  <th scope="col" className={cn(TH, "text-right")} title="Perpetual funding earned (+) or paid (−) while this position was open">
                    Funding
                  </th>
                )}
                {showExcursion && (
                  <th scope="col" className={cn(TH, "text-right")} title="How far this trade ran against you, and how far in your favour, before it closed">
                    MAE / MFE
                  </th>
                )}
                <th scope="col" className={cn(TH, "text-left")}>Exit</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((t) => (
                <TradeRow
                  key={t.index}
                  t={t}
                  best={t.index === best}
                  worst={t.index === worst}
                  showSide={showSide}
                  showTime={showTime}
                  showFunding={showFunding}
                  showExcursion={showExcursion}
                  onSelect={onSelect}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {sorted.length > 0 && (sorted.length > PAGE_SIZES[0] || pages > 1) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-2.5 text-xs text-muted">
          <span className="tabular-nums">
            Showing <span className="font-mono text-fg">{from.toLocaleString("en-US")}–{to.toLocaleString("en-US")}</span> of{" "}
            <span className="font-mono text-fg">{sorted.length.toLocaleString("en-US")}</span> {filtering ? "matching trades" : "trades"}
          </span>
          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1.5">
              <span>Rows</span>
              <Select
                size="sm"
                value={String(pageSize === 0 && !showAllAllowed ? DEFAULT_PAGE_SIZE : pageSize)}
                onChange={(e) => {
                  setPageSize(Number(e.target.value) as PageSize);
                  resetPage();
                }}
                className="w-auto"
              >
                {PAGE_SIZES.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
                {showAllAllowed && <option value={0}>All</option>}
              </Select>
            </label>
            {pages > 1 && (
              <div className="flex items-center gap-1">
                <Button size="xs" variant="ghost" icon="arrowLeft" aria-label="Previous page" disabled={current === 0} onClick={() => goTo(current - 1)} />
                <span className="px-1 font-mono tabular-nums" aria-label={`Page ${current + 1} of ${pages}`}>
                  {current + 1} / {pages}
                </span>
                <Button size="xs" variant="ghost" icon="arrowRight" aria-label="Next page" disabled={current >= pages - 1} onClick={() => goTo(current + 1)} />
              </div>
            )}
            {pages > 1 && showAllAllowed && (
              <Button
                size="xs"
                variant="ghost"
                onClick={() => {
                  setPageSize(0);
                  resetPage();
                }}
              >
                Show all
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  );
});

/** One trade; split out so a page of rows reads as plain data rather than one giant map body. */
function TradeRow({
  t,
  best,
  worst,
  showSide,
  showTime,
  showFunding,
  showExcursion,
  onSelect,
}: {
  t: Row;
  best: boolean;
  worst: boolean;
  showSide: boolean;
  showTime: boolean;
  showFunding: boolean;
  showExcursion: boolean;
  onSelect?: (index: number) => void;
}) {
  const reason = REASONS[t.exit_reason ?? ""];
  const partial = t.exit_reason === "partial_tp";
  const tone = t.pnl > 0 ? "text-up" : t.pnl < 0 ? "text-down" : "text-muted";
  return (
    <tr
      onClick={onSelect ? () => onSelect(t.index) : undefined}
      className={cn("border-b border-line transition-colors last:border-0 hover:bg-raised/60", onSelect && "cursor-pointer")}
    >
      <td className={TD}>
        <span className="inline-flex items-center gap-1.5">
          {onSelect ? (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onSelect(t.index);
              }}
              title="Show this trade on the chart"
              className="cursor-pointer rounded font-mono font-medium text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
            >
              {t.index + 1}
            </button>
          ) : (
            <span className="font-mono text-muted">{t.index + 1}</span>
          )}
          {best && <Badge tone="up">Best</Badge>}
          {worst && <Badge tone="down">Worst</Badge>}
        </span>
      </td>
      {showSide && (
        <td className={TD}>
          {t.side === "short" ? <Badge tone="short">Short</Badge> : <Badge tone="buy">Long</Badge>}
        </td>
      )}
      <td className={cn(TD, "whitespace-nowrap text-fg/90")} title={t.entry_detail ? `Entry trigger: ${t.entry_detail.replace(/\n/g, " · ")}` : undefined}>
        {formatDateUTC(t.entry_date, showTime)}
      </td>
      <td className={cn(TD, "whitespace-nowrap text-fg/90")} title={t.exit_detail ? `Exit trigger: ${t.exit_detail.replace(/\n/g, " · ")}` : undefined}>
        {formatDateUTC(t.exit_date, showTime)}
      </td>
      <td className={cn(NUM, "text-muted")}>{formatDuration(t.duration)}</td>
      <td className={cn(NUM, "text-fg/90")}>${formatPrice(t.entry_price)}</td>
      <td className={cn(NUM, "text-fg/90")}>${formatPrice(t.exit_price)}</td>
      <td className={cn(NUM, "font-medium", tone)}>{formatSignedUsd(t.pnl)}</td>
      <td className={cn(NUM, "font-medium", tone)}>{formatPct(t.pnl_pct)}</td>
      {showFunding && (
        <td className={cn(NUM, (t.funding_pnl ?? 0) > 0 ? "text-up" : (t.funding_pnl ?? 0) < 0 ? "text-down" : "text-faint")}>
          {t.funding_pnl ? formatSignedUsd(t.funding_pnl) : "—"}
        </td>
      )}
      {showExcursion && (
        <td className={cn(NUM, "whitespace-nowrap")}>
          {t.mae_pct == null && t.mfe_pct == null ? (
            <span className="text-faint">—</span>
          ) : (
            <>
              <span className="text-down">{t.mae_pct != null ? formatPct(t.mae_pct) : "—"}</span>
              <span className="text-faint"> / </span>
              <span className="text-up">{t.mfe_pct != null ? formatPct(t.mfe_pct) : "—"}</span>
            </>
          )}
        </td>
      )}
      <td className={TD} title={t.exit_detail ? t.exit_detail.replace(/\n/g, " · ") : partial ? PARTIAL_TITLE : undefined}>
        {reason ? (
          // Dashed: a partial fill, never mistaken for the solid full-exit badges beside it.
          <Badge tone={reason.tone} className={partial ? "border-dashed" : undefined}>
            {reason.label}
          </Badge>
        ) : (
          <span className="text-faint">—</span>
        )}
      </td>
    </tr>
  );
}
