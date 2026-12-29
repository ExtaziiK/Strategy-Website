"use client";
import { memo, useMemo, useState } from "react";
import { ReturnsChart } from "@/components/charts";
import type { ReturnSeries } from "@/components/charts/EquityChart";
import { Card, CardHeader, Spinner } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { cn, formatPct, formatSignedUsd, formatUsd, isIntraday, periodLabel, timeframeLabel } from "@/lib/format";
import type { BacktestResponse, BacktestResult, StrategyConfig } from "@/lib/types";
import { BacktestView } from "./BacktestView";
import { profitFactorText } from "./MetricsPanel";

export interface CompareSlot {
  id: "A" | "B";
  color: string;
  status?: "running" | "done" | "error";
  error?: string;
  name?: string;
  data?: BacktestResponse;
  config?: StrategyConfig;
}

interface Row {
  label: string;
  value: (r: BacktestResult, c: StrategyConfig) => number | null;
  format: (v: number, r: BacktestResult) => string;
  better?: "high" | "low";
}

const ROWS: Row[] = [
  { label: "Net profit", value: (r, c) => r.final_balance - c.initial_balance, format: (v) => formatSignedUsd(v), better: "high" },
  { label: "Return", value: (r) => r.roi_pct, format: (v) => formatPct(v), better: "high" },
  { label: "Buy & hold", value: (r) => r.buy_hold_roi_pct, format: (v) => formatPct(v) },
  { label: "Max drawdown", value: (r) => r.max_drawdown, format: (v) => (v > 0 ? `\u2212${v.toFixed(2)}%` : "0.00%"), better: "low" },
  { label: "Win rate", value: (r) => r.win_rate, format: (v) => `${v.toFixed(1)}%`, better: "high" },
  { label: "Trades", value: (r) => r.total_trades, format: (v) => String(v) },
  { label: "Avg trade", value: (r) => (r.total_trades ? r.avg_trade_pct : null), format: (v) => formatPct(v), better: "high" },
  {
    label: "Profit factor",
    value: (r) => r.profit_factor ?? (r.winning_trades > 0 && r.losing_trades === 0 ? Infinity : null),
    format: (_v, r) => profitFactorText(r),
    better: "high",
  },
  { label: "Sharpe ratio", value: (r) => r.sharpe_ratio, format: (v) => v.toFixed(2), better: "high" },
  { label: "Sortino ratio", value: (r) => r.sortino_ratio ?? null, format: (v) => v.toFixed(2), better: "high" },
  { label: "Calmar ratio", value: (r) => r.calmar_ratio ?? null, format: (v) => v.toFixed(2), better: "high" },
  { label: "CAGR", value: (r) => r.cagr_pct ?? null, format: (v) => formatPct(v), better: "high" },
  { label: "Expectancy", value: (r) => (r.total_trades ? r.expectancy_pct ?? null : null), format: (v) => formatPct(v), better: "high" },
  {
    label: "Max loss streak",
    value: (r) => (r.total_trades ? r.max_consecutive_losses ?? null : null),
    format: (v) => `${v} in a row`,
    better: "low",
  },
  { label: "Time in market", value: (r) => r.exposure_pct, format: (v) => `${v.toFixed(1)}%` },
  { label: "Fees paid", value: (r) => r.total_fees, format: (v) => formatUsd(v), better: "low" },
];

/** Shown only once a run actually booked funding — it is meaningless on a spot-style backtest. */
const FUNDING_ROW: Row = {
  label: "Net funding",
  value: (r) => r.total_funding ?? 0,
  format: (v) => formatSignedUsd(v),
  better: "high",
};

function winner(row: Row, a?: CompareSlot, b?: CompareSlot): "A" | "B" | null {
  if (!row.better || !a?.data || !b?.data || !a.config || !b.config) return null;
  const va = row.value(a.data.result, a.config);
  const vb = row.value(b.data.result, b.config);
  if (va === null || vb === null || va === vb) return null;
  return (row.better === "high" ? va > vb : va < vb) ? "A" : "B";
}

function toSeries(id: string, color: string, name: string | undefined, data?: BacktestResponse, config?: StrategyConfig): ReturnSeries | null {
  if (!data || !config) return null;
  return {
    id,
    label: `${id} · ${name ?? ""}`,
    color,
    times: data.candles.time,
    equity: data.equity,
    initialBalance: config.initial_balance,
  };
}

/** Memoised: typing in the settings form leaves both compared runs untouched. */
export const CompareView = memo(function CompareView({ slots }: { slots: [CompareSlot, CompareSlot] }) {
  const [detail, setDetail] = useState<"A" | "B">("A");
  const [a, b] = slots;

  // Rebuild the returns chart only when a result changes, not on every status update.
  const seriesA = useMemo(() => toSeries(a.id, a.color, a.name, a.data, a.config), [a.id, a.color, a.name, a.data, a.config]);
  const seriesB = useMemo(() => toSeries(b.id, b.color, b.name, b.data, b.config), [b.id, b.color, b.name, b.data, b.config]);
  const series = useMemo(() => [seriesA, seriesB].filter((s): s is ReturnSeries => s !== null), [seriesA, seriesB]);

  const intraday = slots.some((s) => s.config && isIntraday(s.config.timeframe));
  const selected = detail === "A" ? a : b;
  const rows = useMemo(
    () => (slots.some((s) => (s.data?.result.total_funding ?? 0) !== 0) ? [...ROWS, FUNDING_ROW] : ROWS),
    [slots],
  );

  return (
    <div className="space-y-4">
      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm tabular-nums">
            <thead>
              <tr className="border-b border-line text-left">
                <th scope="col" className="w-[34%] px-4 py-3 text-xs font-medium text-muted">
                  Metric
                </th>
                {slots.map((slot) => (
                  <th key={slot.id} scope="col" className="px-4 py-3 text-right align-top">
                    <span className="inline-flex max-w-full items-center justify-end gap-2 font-semibold text-fg">
                      <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: slot.color }} />
                      <span className="truncate">
                        {slot.id} · {slot.name || "Untitled"}
                      </span>
                      {slot.status === "running" && <Spinner size={13} className="text-muted" />}
                    </span>
                    <span className="mt-0.5 block text-[11px] font-normal text-faint">
                      {slot.config ? `${timeframeLabel(slot.config.timeframe)} · ${periodLabel(slot.config)}` : "Not run yet"}
                    </span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const best = winner(row, a, b);
                return (
                  <tr key={row.label} className="border-b border-line transition-colors last:border-0 hover:bg-raised/40">
                    <th scope="row" className="px-4 py-2 text-left text-xs font-medium text-muted">
                      {row.label}
                    </th>
                    {slots.map((slot) => {
                      const v = slot.data && slot.config ? row.value(slot.data.result, slot.config) : null;
                      const text = slot.data ? (v === null ? "—" : row.format(v, slot.data.result)) : slot.status === "error" ? "Failed" : "—";
                      return (
                        <td
                          key={slot.id}
                          className={cn(
                            "px-4 py-2 text-right font-mono text-[13px]",
                            best === slot.id ? "bg-up/[0.06] font-semibold text-fg" : "text-fg/80",
                          )}
                        >
                          {best === slot.id && <span className="sr-only">Better: </span>}
                          {text}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {slots.some((s) => s.status === "error") && (
          <div className="border-t border-line px-4 py-2.5 text-xs text-down">
            {slots
              .filter((s) => s.status === "error")
              .map((s) => `${s.id}: ${s.error}`)
              .join(" · ")}
          </div>
        )}
      </Card>

      {series.length > 0 && (
        <Card>
          <CardHeader title="Returns" meta="Percent return and drawdown of each run" />
          <ReturnsChart series={series} intraday={intraday} />
        </Card>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
        <h3 className="text-sm font-semibold text-fg">Details</h3>
        <Segmented
          label="Show details for"
          value={detail}
          onChange={setDetail}
          options={slots.map((s) => ({
            value: s.id,
            label: (
              <>
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: s.color }} />
                {s.id} · <span className="max-w-32 truncate">{s.name || "Untitled"}</span>
              </>
            ),
          }))}
        />
      </div>
      {selected.data && selected.config ? (
        <BacktestView
          key={selected.id}
          data={selected.data}
          config={selected.config}
          name={selected.name ?? selected.id}
          storageKey={`compare:${selected.id}`}
          tradesOpen={false}
          showMetrics={false}
        />
      ) : (
        <Card className="px-4 py-10 text-center text-sm text-faint">
          {selected.status === "running" ? "Running…" : `Run the backtest to see the details of ${selected.id}.`}
        </Card>
      )}
    </div>
  );
});
