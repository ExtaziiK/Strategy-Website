"use client";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Badge } from "@/components/ui/misc";
import { cn, formatDateUTC, formatDuration, formatPct, formatPrice, formatSignedUsd } from "@/lib/format";
import type { TradeRecord } from "@/lib/types";

type SortKey = "index" | "duration" | "pnl" | "pnl_pct";
const PAGE_SIZE = 25;

// Dense cells. The header sticks inside its own scroll frame and draws its bottom rule as an inset
// shadow, because a collapsed-table border scrolls away from a sticky cell.
const TH = "sticky top-0 z-10 bg-panel px-3 py-2 font-medium shadow-[inset_0_-1px_0_var(--color-line)]";
const TD = "px-3 py-1.5";
const NUM = "px-3 py-1.5 text-right font-mono tabular-nums";

interface Row extends TradeRecord {
  index: number;
  duration: number;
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

export function TradeTable({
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
  const [source, setSource] = useState(trades);
  if (source !== trades) {
    setSource(trades);
    setPage(0);
  }

  const rows = useMemo<Row[]>(
    () => trades.map((t, index) => ({ ...t, index, duration: Date.parse(t.exit_date) - Date.parse(t.entry_date) })),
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
  const sorted = useMemo(() => {
    const value = (r: Row) => (sort.key === "index" ? r.index : r[sort.key]);
    return [...rows].sort((a, b) => (value(a) - value(b)) * sort.dir);
  }, [rows, sort]);

  if (!trades.length) {
    return <p className="px-4 pb-5 pt-1 text-sm text-faint">No trades were triggered in this period. Try looser conditions or a longer period.</p>;
  }

  const pages = Math.ceil(sorted.length / PAGE_SIZE);
  const current = Math.min(page, pages - 1);
  const visible = sorted.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);

  const header = (key: SortKey, label: string, align: "left" | "right" = "right") => {
    const active = sort.key === key;
    return (
      <th scope="col" className={cn(TH, align === "right" ? "text-right" : "text-left")} aria-sort={active ? (sort.dir === 1 ? "ascending" : "descending") : undefined}>
        <button
          type="button"
          onClick={() => {
            setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : key === "index" ? 1 : -1 }));
            setPage(0);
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

  return (
    <div>
      <div className="max-h-[min(70vh,880px)] overflow-auto">
        <table
          className="w-full text-[13px] tabular-nums"
          style={{ minWidth: `${860 + (showSide ? 80 : 0) + (showFunding ? 90 : 0) + (showExcursion ? 130 : 0)}px` }}
        >
          <thead className="text-xs text-muted">
            <tr>
              {header("index", "#", "left")}
              {showSide && <th scope="col" className={cn(TH, "text-left")}>Side</th>}
              <th scope="col" className={cn(TH, "text-left")}>Entry (UTC)</th>
              <th scope="col" className={cn(TH, "text-left")}>Exit (UTC)</th>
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
            {visible.map((t) => {
              const reason = REASONS[t.exit_reason ?? ""];
              const partial = t.exit_reason === "partial_tp";
              const tone = t.pnl > 0 ? "text-up" : t.pnl < 0 ? "text-down" : "text-muted";
              return (
                <tr
                  key={t.index}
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
                      {t.index === best && <Badge tone="up">Best</Badge>}
                      {t.index === worst && <Badge tone="down">Worst</Badge>}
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
                    <td
                      className={cn(
                        NUM,
                        (t.funding_pnl ?? 0) > 0 ? "text-up" : (t.funding_pnl ?? 0) < 0 ? "text-down" : "text-faint",
                      )}
                    >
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
            })}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-2.5 text-xs text-muted">
          <span>
            {current * PAGE_SIZE + 1}–{Math.min(sorted.length, (current + 1) * PAGE_SIZE)} of {sorted.length} trades
          </span>
          <div className="flex items-center gap-1">
            <Button size="xs" variant="ghost" icon="arrowLeft" aria-label="Previous page" disabled={current === 0} onClick={() => setPage(current - 1)} />
            <span className="px-1 font-mono tabular-nums">
              {current + 1} / {pages}
            </span>
            <Button size="xs" variant="ghost" icon="arrowRight" aria-label="Next page" disabled={current >= pages - 1} onClick={() => setPage(current + 1)} />
          </div>
        </div>
      )}
    </div>
  );
}
