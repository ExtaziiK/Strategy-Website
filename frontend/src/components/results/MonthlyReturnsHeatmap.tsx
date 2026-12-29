"use client";
import { memo, useMemo, useState } from "react";
import { Icon } from "@/components/ui/icons";
import { Badge, Card } from "@/components/ui/misc";
import { cn, formatPct } from "@/lib/format";
import type { MonthlyReturn } from "@/lib/types";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;

interface YearRow {
  year: number;
  /** Twelve slots; `null` where the backtest window had no candles at all. */
  months: (number | null)[];
  /** Compounded return of the months this year actually covers. */
  total: number;
}

function buildRows(returns: MonthlyReturn[]): YearRow[] {
  const byYear = new Map<number, (number | null)[]>();
  for (const entry of returns) {
    if (entry.month < 1 || entry.month > 12) continue;
    let row = byYear.get(entry.year);
    if (!row) {
      row = Array<number | null>(12).fill(null);
      byYear.set(entry.year, row);
    }
    row[entry.month - 1] = entry.return_pct;
  }
  return [...byYear.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([year, months]) => ({
      year,
      months,
      total: (months.reduce<number>((acc, v) => (v == null ? acc : acc * (1 + v / 100)), 1) - 1) * 100,
    }));
}

/**
 * Emerald for a winning month, crimson for a losing one, scaled by how big it was relative to the
 * strongest month on the grid — so one monster month never flattens everything else to the same
 * block of colour.
 */
function tint(value: number, peak: number): string | undefined {
  if (value === 0) return undefined;
  const strength = peak > 0 ? Math.min(1, Math.abs(value) / peak) : 1;
  const mix = (5 + 27 * strength).toFixed(1);
  return `color-mix(in oklab, var(--color-${value > 0 ? "up" : "down"}) ${mix}%, transparent)`;
}

/** Memoised: re-renders only for a new result, not for builder keystrokes or chart focus. */
export const MonthlyReturnsHeatmap = memo(function MonthlyReturnsHeatmap({ returns }: { returns: MonthlyReturn[] }) {
  const rows = useMemo(() => buildRows(returns), [returns]);
  const [open, setOpen] = useState(returns.length >= 2);

  const peak = useMemo(() => Math.max(0, ...returns.map((r) => Math.abs(r.return_pct))), [returns]);
  const positive = returns.filter((r) => r.return_pct > 0).length;
  const share = returns.length ? Math.round((positive / returns.length) * 100) : 0;

  if (!rows.length) return null;

  return (
    <Card>
      <div className="flex min-h-11 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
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
          Monthly returns
        </button>
        <Badge tone={positive * 2 >= returns.length ? "up" : "down"} title="Months that closed above the previous month">
          {positive} / {returns.length} positive · {share}%
        </Badge>
      </div>
      {open && (
        <div className="overflow-x-auto border-t border-line">
          <table className="w-full min-w-[720px] border-collapse font-mono text-[11px] tabular-nums">
            <thead className="bg-canvas/40 font-sans text-xs text-muted">
              <tr>
                <th scope="col" className="px-3 py-1.5 text-left font-medium">
                  Year
                </th>
                {MONTHS.map((month) => (
                  <th key={month} scope="col" className="px-2 py-1.5 text-right font-medium">
                    {month}
                  </th>
                ))}
                <th scope="col" className="border-l border-line px-3 py-1.5 text-right font-medium">
                  Total
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.year} className="border-t border-line">
                  <th scope="row" className="px-3 py-1.5 text-left font-semibold text-muted">
                    {row.year}
                  </th>
                  {row.months.map((value, index) => (
                    <td
                      key={MONTHS[index]}
                      style={value == null ? undefined : { backgroundColor: tint(value, peak) }}
                      className={cn(
                        "px-2 py-1.5 text-right",
                        value == null ? "text-faint/60" : value > 0 ? "text-up" : value < 0 ? "text-down" : "text-muted",
                      )}
                    >
                      {value == null ? "—" : formatPct(value, { digits: 1 })}
                    </td>
                  ))}
                  <td
                    className={cn(
                      "border-l border-line px-3 py-1.5 text-right font-semibold",
                      row.total > 0 ? "text-up" : row.total < 0 ? "text-down" : "text-muted",
                    )}
                  >
                    {formatPct(row.total, { digits: 1 })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
});
