"use client";
import { memo, useMemo, useState } from "react";
import { EquityChart, UnderwaterChart } from "@/components/charts";
import { Badge, Card, CardHeader } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { periodMs, underwaterSummary, worstDrawdowns, type DrawdownPeriod, type UnderwaterSummary } from "@/lib/drawdown";
import { cn, formatDateUTC, formatDuration, formatPct } from "@/lib/format";
import type { BacktestResponse } from "@/lib/types";

type View = "equity" | "underwater";

const VIEWS: { value: View; label: string }[] = [
  { value: "equity", label: "Equity" },
  { value: "underwater", label: "Underwater" },
];

/** Rows in the worst-drawdowns table. */
const WORST_COUNT = 5;

const ddText = (value: number) => (value < 0 ? formatPct(value, { signed: false }) : "0.00%");

interface Props {
  data: BacktestResponse;
  initialBalance: number;
  intraday: boolean;
}

/**
 * The equity curve, or the same run seen underwater: how far below its last high the account sat
 * at every candle, how long each slide lasted, and how long it took to climb back.
 *
 * Memoised: re-renders only for a new result, not for builder keystrokes or chart focus.
 */
export const EquityCard = memo(function EquityCard({ data, initialBalance, intraday }: Props) {
  const [view, setView] = useState<View>("equity");
  const times = data.candles.time;
  const summary = useMemo(() => underwaterSummary(times, data.equity, initialBalance), [times, data.equity, initialBalance]);
  const worst = useMemo(() => worstDrawdowns(summary.periods, WORST_COUNT), [summary.periods]);

  return (
    <Card>
      <CardHeader
        title={view === "equity" ? "Equity" : "Underwater drawdown"}
        meta={view === "equity" ? "Mark-to-market value at each candle close" : "Distance below the running high at each candle close"}
        actions={<Segmented label="Equity view" value={view} onChange={setView} options={VIEWS} />}
      />
      {view === "equity" ? (
        <EquityChart
          times={times}
          equity={data.equity}
          closes={data.candles.close}
          initialBalance={initialBalance}
          intraday={intraday}
        />
      ) : (
        <>
          <UnderwaterStats summary={summary} times={times} />
          <UnderwaterChart times={times} drawdown={summary.series} worst={worst} intraday={intraday} />
          {worst.length > 0 && <WorstDrawdowns worst={worst} times={times} intraday={intraday} />}
        </>
      )}
    </Card>
  );
});

function UnderwaterStats({ summary, times }: { summary: UnderwaterSummary; times: number[] }) {
  const { deepest, longest } = summary;
  const at = (index: number) => formatDateUTC(times[index] * 1000, false);
  const tiles: { label: string; value: string; tone?: "down"; sub: string; title?: string }[] = [
    {
      label: "Max drawdown",
      value: deepest ? ddText(deepest.depth) : "0.00%",
      tone: deepest ? "down" : undefined,
      sub: deepest ? `Trough ${at(deepest.trough)}` : "Never below a prior high",
      title: "Deepest peak-to-trough fall of the mark-to-market equity curve",
    },
    {
      label: "Longest underwater",
      value: longest ? formatDuration(longest.ms) : "—",
      sub: longest ? (longest.period.recovery == null ? "Not recovered yet" : `Recovered ${at(longest.period.recovery)}`) : "No drawdown",
      title: "Longest stretch from a high to the candle the account first got back to it",
    },
    {
      label: "Time underwater",
      value: `${summary.underwaterPct.toFixed(1)}%`,
      sub: `${summary.periods.length.toLocaleString("en-US")} drawdown ${summary.periods.length === 1 ? "period" : "periods"}`,
      title: "Share of candles that closed below a prior high",
    },
    {
      label: "Current drawdown",
      value: ddText(summary.current),
      tone: summary.current < 0 ? "down" : undefined,
      sub: summary.current < 0 ? "Still below the last high" : "At a high at the end",
    },
    {
      label: "Ulcer index",
      value: summary.ulcerIndex.toFixed(2),
      sub: "RMS drawdown",
      title: "Root-mean-square drawdown across every candle: punishes deep and long drawdowns alike. Lower is better.",
    },
  ];
  // Two columns (the fifth tile spanning both) until the card is wide enough for one row: an odd
  // tile out would leave a hole in the hairline grid.
  return (
    <div className="@container border-b border-line">
      <dl className="grid grid-cols-2 gap-px bg-line @3xl:grid-cols-5">
        {tiles.map((tile) => (
          <div key={tile.label} title={tile.title} className="min-w-0 bg-panel px-4 py-2.5 last:col-span-2 @3xl:last:col-span-1">
            <dt className="truncate text-xs text-muted">{tile.label}</dt>
            <dd className={cn("mt-0.5 truncate font-mono text-base font-semibold tabular-nums", tile.tone === "down" ? "text-down" : "text-fg")}>
              {tile.value}
            </dd>
            <dd className="mt-0.5 truncate text-xs tabular-nums text-faint">{tile.sub}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

const TH = "px-3 py-1.5 font-medium";

function WorstDrawdowns({ worst, times, intraday }: { worst: DrawdownPeriod[]; times: number[]; intraday: boolean }) {
  const at = (index: number) => formatDateUTC(times[index] * 1000, intraday);
  return (
    <div className="border-t border-line">
      <div className="flex items-center gap-2 px-4 pb-1.5 pt-3">
        <h3 className="text-xs font-semibold text-fg">Worst drawdowns</h3>
        <span className="text-xs text-faint">Deepest first, numbered as on the chart</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="bg-canvas/40 font-sans text-xs text-muted">
            <tr>
              <th scope="col" className={cn(TH, "text-left")}>#</th>
              <th scope="col" className={cn(TH, "text-left")}>Peak</th>
              <th scope="col" className={cn(TH, "text-left")}>Trough</th>
              <th scope="col" className={cn(TH, "text-left")}>Recovered</th>
              <th scope="col" className={cn(TH, "text-right")}>Depth</th>
              <th scope="col" className={cn(TH, "text-right")} title="Peak to trough">
                Decline
              </th>
              <th scope="col" className={cn(TH, "text-right")} title="Trough back to the peak">
                Recovery
              </th>
              <th scope="col" className={cn(TH, "text-right")} title="Peak to recovery, or to the end of the data">
                Total
              </th>
            </tr>
          </thead>
          <tbody>
            {worst.map((period, rank) => {
              const decline = (times[period.trough] - times[period.peak]) * 1000;
              const recovery = period.recovery == null ? null : (times[period.recovery] - times[period.trough]) * 1000;
              return (
                <tr key={period.peak} className="border-t border-line">
                  <th scope="row" className="px-3 py-1.5 text-left font-semibold text-fg">
                    {rank + 1}
                  </th>
                  <td className="whitespace-nowrap px-3 py-1.5 text-muted">{at(period.peak)}</td>
                  <td className="whitespace-nowrap px-3 py-1.5 text-muted">{at(period.trough)}</td>
                  <td className="whitespace-nowrap px-3 py-1.5">
                    {period.recovery == null ? <Badge tone="warn">Not recovered</Badge> : <span className="text-muted">{at(period.recovery)}</span>}
                  </td>
                  <td className="px-3 py-1.5 text-right font-semibold text-down">{ddText(period.depth)}</td>
                  <td className="px-3 py-1.5 text-right">{formatDuration(decline)}</td>
                  <td className="px-3 py-1.5 text-right">{recovery == null ? "—" : formatDuration(recovery)}</td>
                  <td className="px-3 py-1.5 text-right">
                    {formatDuration(periodMs(period, times))}
                    {period.recovery == null && <span className="font-sans text-faint"> so far</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
