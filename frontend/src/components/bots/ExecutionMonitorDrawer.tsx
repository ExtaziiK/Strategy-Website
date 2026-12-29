"use client";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Badge, Spinner } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import type {
  AlertSeverity,
  BotEvent,
  BotMonitorResponse,
  BotOrder,
  MonitorAlert,
} from "@/lib/bot-types";
import type { CoinSymbol } from "@/lib/coins";
import { cn, formatDateUTC, formatPrice, formatSignedUsd, formatUsd, timeAgo } from "@/lib/format";

export type DrawerTab = "monitor" | "orders" | "events";

const SEVERITY: Record<AlertSeverity, { tone: "down" | "warn" | "brand"; label: string; ring: string }> = {
  critical: { tone: "down", label: "Critical", ring: "border-down/35 bg-down/[0.07]" },
  warning: { tone: "warn", label: "Warning", ring: "border-warn/35 bg-warn/[0.07]" },
  info: { tone: "brand", label: "Info", ring: "border-brand/30 bg-brand/[0.06]" },
};

/** "Long" / "Short" / "Flat" for a nullable position side. */
const sideName = (side: string | null | undefined) => (side ? side.charAt(0).toUpperCase() + side.slice(1) : "Flat");

const MODE_TONE: Record<string, "neutral" | "brand" | "warn"> = {
  paper: "neutral",
  testnet: "brand",
  mainnet: "warn",
};

/** Events that mean "something needed attention", regardless of the level the backend stamped. */
const ALERT_KINDS = new Set([
  "missed_candle",
  "error",
  "position_reconciled",
  "margin_clamped",
  "order_warning",
  "circuit_breaker",
]);
const TRADE_KINDS = new Set([
  "position_opened",
  "position_closed",
  "mode_switched",
  "native_sl_synced",
  "started",
  "stopped",
  "emergency_flatten",
  "created",
]);

function StatCard({
  title,
  tone,
  headline,
  children,
}: {
  title: string;
  tone: "up" | "warn" | "down" | "neutral";
  headline: React.ReactNode;
  children?: React.ReactNode;
}) {
  const ring = {
    up: "border-up/25 bg-up/[0.05]",
    warn: "border-warn/30 bg-warn/[0.06]",
    down: "border-down/30 bg-down/[0.06]",
    neutral: "border-line bg-canvas/60",
  }[tone];
  const headlineColor = { up: "text-up", warn: "text-warn", down: "text-down", neutral: "text-fg" }[tone];
  return (
    <div className={cn("rounded-md border px-2.5 py-2", ring)}>
      <p className="text-xs text-muted">{title}</p>
      <p className={cn("mt-0.5 text-[13px] font-semibold", headlineColor)}>{headline}</p>
      {children && <div className="mt-1 space-y-0.5 text-xs tabular-nums text-muted">{children}</div>}
    </div>
  );
}

function AlertCard({ alert }: { alert: MonitorAlert }) {
  const severity = SEVERITY[alert.severity] ?? SEVERITY.info;
  return (
    <li className={cn("rounded-md border px-2.5 py-2", severity.ring)}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={severity.tone}>{severity.label}</Badge>
        <span className="min-w-0 flex-1 text-[13px] font-medium leading-5 text-fg">{alert.title}</span>
        {alert.timestamp && (
          <span className="text-[11px] tabular-nums text-faint">{formatDateUTC(alert.timestamp, true)}</span>
        )}
      </div>
      <p className="mt-1 text-xs leading-5 text-muted">{alert.detail}</p>
    </li>
  );
}

export function ExecutionMonitorDrawer({
  id,
  coin = "BTC",
  monitor,
  orders,
  events,
  loading,
  tab,
  onTabChange,
  onRefresh,
  onClose,
}: {
  /** Lets the toggle that opens the drawer point at it with `aria-controls`. */
  id?: string;
  /** Escape inside the drawer collapses it; the caller returns focus to the toggle. */
  onClose?: () => void;
  coin?: CoinSymbol;
  monitor: BotMonitorResponse | null;
  orders: BotOrder[];
  events: BotEvent[];
  loading: boolean;
  tab: DrawerTab;
  onTabChange: (tab: DrawerTab) => void;
  onRefresh: () => void;
}) {
  const [eventFilter, setEventFilter] = useState<"all" | "alerts" | "trades">("all");

  const filteredEvents = useMemo(() => {
    if (eventFilter === "all") return events;
    if (eventFilter === "alerts") {
      return events.filter((e) => e.level !== "info" || ALERT_KINDS.has(e.kind));
    }
    return events.filter((e) => TRADE_KINDS.has(e.kind));
  }, [events, eventFilter]);

  const parity = monitor?.parity;
  const execution = monitor?.execution;
  const performance = monitor?.performance;
  const alertCount = monitor?.alerts.length ?? 0;
  const missedTrades = parity?.missed_trades ?? [];

  return (
    <div
      id={id}
      role="region"
      aria-label="Execution monitor"
      className="mt-4 border-t border-line pt-3"
      onKeyDown={(event) => {
        if (event.key === "Escape" && onClose) {
          event.preventDefault();
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <div className="mb-2.5 flex flex-wrap items-center gap-2">
        <Segmented
          label="Execution monitor view"
          value={tab}
          onChange={onTabChange}
          options={[
            {
              value: "monitor",
              label: (
                <>
                  Monitor
                  {alertCount > 0 && (
                    <span className="inline-flex h-4 min-w-4 items-center justify-center rounded bg-down/15 px-1 font-mono text-[10px] font-semibold tabular-nums text-down">
                      {alertCount}
                    </span>
                  )}
                </>
              ),
            },
            {
              value: "orders",
              label: (
                <>
                  Orders <span className="font-mono tabular-nums text-faint">{orders.length}</span>
                </>
              ),
            },
            {
              value: "events",
              label: (
                <>
                  Events <span className="font-mono tabular-nums text-faint">{events.length}</span>
                </>
              ),
            },
          ]}
        />
        <Button size="xs" variant="ghost" icon="refresh" className="ml-auto" onClick={onRefresh} disabled={loading}>
          Refresh
        </Button>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 py-4 text-xs text-muted">
          <Spinner size={14} /> Loading execution data…
        </div>
      ) : tab === "monitor" ? (
        !monitor ? (
          <p className="py-3 text-xs text-muted">Execution monitor unavailable for this bot.</p>
        ) : (
          <div className="space-y-2.5">
            <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard
                title="Strategy parity"
                tone={parity?.in_sync ? "up" : "down"}
                headline={parity?.in_sync ? "In sync" : "Position drift"}
              >
                <p>
                  Expected{" "}
                  <span className="text-fg">{sideName(parity?.expected_side)}</span> · Actual{" "}
                  <span className="text-fg">{sideName(parity?.actual_side)}</span>
                </p>
                <p>
                  Orders: expected <span className="text-fg">{parity?.expected_trades ?? 0}</span> · executed{" "}
                  <span className="text-fg">{parity?.executed_orders ?? 0}</span>
                </p>
                <p>
                  Missed trades:{" "}
                  <span className={missedTrades.length > 0 ? "text-down" : "text-up"}>{missedTrades.length}</span>
                </p>
              </StatCard>

              <StatCard
                title="Candle & runner sync"
                tone={
                  (execution?.missed_candles_logged ?? 0) > 0 || (execution?.candle_lag_count ?? 0) > 0
                    ? "warn"
                    : "up"
                }
                headline={
                  (execution?.missed_candles_logged ?? 0) > 0
                    ? `${execution?.missed_candles_logged} missed candles`
                    : "0 missed candles"
                }
              >
                <p>
                  Heartbeat:{" "}
                  <span className="text-fg">
                    {execution?.heartbeat_age_sec !== null && execution?.heartbeat_age_sec !== undefined
                      ? `${execution.heartbeat_age_sec}s ago`
                      : "never"}
                  </span>
                </p>
                <p>
                  Candle lag: <span className="text-fg">{execution?.candle_lag_count ?? 0}</span> · Runner{" "}
                  <span className={execution?.runner_alive ? "text-up" : "text-warn"}>
                    {execution?.runner_alive ? "alive" : "paused"}
                  </span>
                </p>
                <p>
                  Next close:{" "}
                  <span className="text-fg">
                    {execution?.next_candle_close_ms ? `${formatDateUTC(execution.next_candle_close_ms, true)} UTC` : "—"}
                  </span>
                </p>
              </StatCard>

              <StatCard
                title="Execution quality"
                tone="neutral"
                headline={
                  parity?.avg_slippage_bps !== null && parity?.avg_slippage_bps !== undefined
                    ? `${parity.avg_slippage_bps.toFixed(1)} bps avg slippage`
                    : "No fills yet"
                }
              >
                <p>
                  Fees: <span className="text-fg">{formatUsd(performance?.total_fees_usd ?? 0)}</span>
                </p>
                <p>
                  Reconciliations: <span className="text-fg">{execution?.reconciliations_count ?? 0}</span>
                </p>
                <p>
                  Native SL:{" "}
                  <span className={execution?.native_sl_synced_price ? "text-up" : "text-faint"}>
                    {execution?.native_sl_synced_price
                      ? `$${formatPrice(execution.native_sl_synced_price)}`
                      : "not resting"}
                  </span>
                </p>
              </StatCard>

              <StatCard
                title="Alerts feed"
                tone={
                  monitor.health === "critical" ? "down" : monitor.health === "warning" ? "warn" : "up"
                }
                headline={alertCount === 0 ? "No active alerts" : `${alertCount} active alert${alertCount > 1 ? "s" : ""}`}
              >
                <p>
                  Errors 24h: <span className="text-fg">{execution?.error_events_24h ?? 0}</span> · Warnings 24h{" "}
                  <span className="text-fg">{execution?.warning_events_24h ?? 0}</span>
                </p>
                <p>
                  Checked: <span className="text-fg">{timeAgo(monitor.checked_at) || "just now"}</span>
                </p>
              </StatCard>
            </div>

            {alertCount === 0 ? (
              <div className="flex items-start gap-2 rounded-md border border-up/25 bg-up/[0.05] px-2.5 py-2">
                <Icon name="check" size={14} className="mt-0.5 shrink-0 text-up" />
                <p className="text-[13px] leading-5 text-up">
                  Zero missing trades, zero missed candles, and full strategy parity verified
                  <span className="ml-1 text-xs text-muted">
                    against a shadow backtest of the last {parity?.window_candles ?? 0} candles.
                  </span>
                </p>
              </div>
            ) : (
              <ul className="space-y-1.5">
                {monitor.alerts.map((alert, index) => (
                  <AlertCard key={`${alert.code}-${index}`} alert={alert} />
                ))}
              </ul>
            )}

            {parity?.detail && <p className="text-xs text-muted">{parity.detail}</p>}

            {missedTrades.length > 0 && (
              <div>
                <h5 className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-down">
                  <Icon name="alert" size={12} />
                  Missed trades ({missedTrades.length})
                </h5>
                <div className="overflow-x-auto rounded-md border border-down/30">
                  <table className="w-full min-w-[460px] text-xs tabular-nums">
                    <thead className="bg-down/[0.07] text-muted">
                      <tr>
                        <th className="px-2.5 py-1.5 text-left font-medium">Time (UTC)</th>
                        <th className="px-2.5 py-1.5 text-left font-medium">Expected</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">Expected price</th>
                        <th className="px-2.5 py-1.5 text-left font-medium">Reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {missedTrades.map((trade, index) => (
                        <tr key={`${trade.timestamp}-${index}`} className="border-t border-down/20">
                          <td className="whitespace-nowrap px-2.5 py-1.5 text-muted">
                            {formatDateUTC(trade.timestamp, true)}
                          </td>
                          <td className="px-2.5 py-1.5">
                            <Badge tone={trade.side === "short" ? "short" : "buy"}>
                              {trade.action} {trade.side}
                            </Badge>
                          </td>
                          <td className="px-2.5 py-1.5 text-right text-fg">${formatPrice(trade.expected_price)}</td>
                          <td className="px-2.5 py-1.5 text-muted">{trade.reason ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )
      ) : tab === "orders" ? (
        orders.length === 0 ? (
          <p className="py-3 text-xs text-muted">No orders executed yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-md border border-line">
            <table className="w-full min-w-[820px] text-xs tabular-nums">
              <thead className="border-b border-line bg-canvas/40 text-muted">
                <tr>
                  <th className="px-2.5 py-1.5 text-left font-medium">Mode</th>
                  <th className="px-2.5 py-1.5 text-left font-medium">Time (UTC)</th>
                  <th className="px-2.5 py-1.5 text-left font-medium">Action</th>
                  <th className="px-2.5 py-1.5 text-right font-medium">Size {coin}</th>
                  <th className="px-2.5 py-1.5 text-right font-medium">Fill</th>
                  <th className="px-2.5 py-1.5 text-right font-medium">Notional</th>
                  <th className="px-2.5 py-1.5 text-right font-medium">Fee</th>
                  <th className="px-2.5 py-1.5 text-right font-medium">P&amp;L</th>
                  <th className="px-2.5 py-1.5 text-left font-medium">Reason</th>
                  <th className="px-2.5 py-1.5 text-left font-medium">Status</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((o) => (
                  <tr key={o.id} className="border-b border-line last:border-0 transition-colors hover:bg-raised/60">
                    <td className="px-2.5 py-1.5">
                      <Badge tone={MODE_TONE[o.mode] ?? "neutral"}>{o.mode}</Badge>
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-1.5 text-muted">
                      {o.created_at ? formatDateUTC(o.created_at, true) : "—"}
                    </td>
                    <td className="px-2.5 py-1.5">
                      <Badge tone={o.side === "short" ? "short" : "buy"}>
                        {o.action} {o.side}
                      </Badge>
                    </td>
                    <td className="px-2.5 py-1.5 text-right text-fg">{o.size_btc}</td>
                    <td className="px-2.5 py-1.5 text-right text-fg">${formatPrice(o.price)}</td>
                    <td className="px-2.5 py-1.5 text-right text-muted">{formatUsd(o.notional_usd)}</td>
                    <td className="px-2.5 py-1.5 text-right text-muted">{formatUsd(o.fee_usd, 2)}</td>
                    <td
                      className={cn(
                        "px-2.5 py-1.5 text-right font-medium",
                        o.realized_pnl_usd > 0 ? "text-up" : o.realized_pnl_usd < 0 ? "text-down" : "text-muted",
                      )}
                    >
                      {o.action === "close" ? formatSignedUsd(o.realized_pnl_usd) : "—"}
                    </td>
                    <td className="px-2.5 py-1.5 text-muted">{o.reason ?? "—"}</td>
                    <td className="px-2.5 py-1.5">
                      <Badge tone={o.status === "reconciled" ? "warn" : "neutral"}>{o.status}</Badge>
                      {o.order_ref && <span className="ml-1 text-[11px] text-faint">#{o.order_ref}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      ) : (
        <div>
          <Segmented
            label="Event severity filter"
            value={eventFilter}
            onChange={setEventFilter}
            options={[
              { value: "all", label: `All (${events.length})` },
              { value: "alerts", label: "Alerts & warnings" },
              { value: "trades", label: "Trades & mode" },
            ]}
            className="mb-2"
          />
          {filteredEvents.length === 0 ? (
            <p className="py-3 text-xs text-muted">
              {events.length === 0 ? "No events logged yet." : "No events match this filter."}
            </p>
          ) : (
            <ul className="max-h-72 space-y-1.5 overflow-y-auto pr-1 text-xs">
              {filteredEvents.map((ev) => (
                <li
                  key={ev.id}
                  className={cn(
                    "flex flex-wrap items-baseline gap-2 rounded-md border px-2.5 py-1.5",
                    ev.level === "error"
                      ? "border-down/30 bg-down/[0.06]"
                      : ev.level === "warning" || ALERT_KINDS.has(ev.kind)
                        ? "border-warn/30 bg-warn/[0.05]"
                        : "border-line bg-canvas/40",
                  )}
                >
                  <span className="whitespace-nowrap text-xs tabular-nums text-faint">
                    {ev.created_at ? formatDateUTC(ev.created_at, true) : "—"}
                  </span>
                  <Badge
                    tone={
                      ev.level === "error"
                        ? "down"
                        : ev.level === "warning" || ALERT_KINDS.has(ev.kind)
                          ? "warn"
                          : "neutral"
                    }
                  >
                    {ev.kind}
                  </Badge>
                  <span className="min-w-0 flex-1 text-fg/90">{ev.message}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
