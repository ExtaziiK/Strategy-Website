"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Spinner } from "@/components/ui/misc";
import { botApi } from "@/lib/api";
import type { BotEvent, BotOrder, BotRecord, BotTickResponse } from "@/lib/bot-types";
import { cn, errorMessage, formatDateUTC, formatPrice, formatSignedUsd, formatUsd, timeAgo, timeframeLabel } from "@/lib/format";
import { directionBadge } from "@/lib/rules";

const STATUS_BADGE: Record<string, { label: string; tone: "up" | "neutral" | "warn" | "down" }> = {
  running: { label: "Running", tone: "up" },
  stopped: { label: "Stopped", tone: "neutral" },
  paused: { label: "Paused", tone: "warn" },
  error: { label: "Error", tone: "down" },
};

const MODE_BADGE: Record<string, { label: string; tone: "neutral" | "brand" | "warn" }> = {
  paper: { label: "Paper", tone: "neutral" },
  testnet: { label: "HL Testnet", tone: "brand" },
  mainnet: { label: "HL Mainnet", tone: "warn" },
};

export function BotCard({
  bot,
  token,
  onChanged,
  onDeleted,
}: {
  bot: BotRecord;
  token: string | null;
  onChanged: (updated: BotRecord) => void;
  onDeleted: (id: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmStartMainnet, setConfirmStartMainnet] = useState(false);
  const [confirmFlatten, setConfirmFlatten] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastTick, setLastTick] = useState<BotTickResponse | null>(null);

  const [logsOpen, setLogsOpen] = useState(false);
  const [logTab, setLogTab] = useState<"orders" | "events">("orders");
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [orders, setOrders] = useState<BotOrder[]>([]);
  const [events, setEvents] = useState<BotEvent[]>([]);

  const loadLogs = async () => {
    setLoadingLogs(true);
    try {
      const [ord, evt] = await Promise.all([
        botApi.listOrders(token, bot.id),
        botApi.listEvents(token, bot.id),
      ]);
      setOrders(ord);
      setEvents(evt);
    } catch (err) {
      setError(errorMessage(err, "Could not load bot logs."));
    } finally {
      setLoadingLogs(false);
    }
  };

  const toggleLogs = () => {
    const next = !logsOpen;
    setLogsOpen(next);
    if (next) void loadLogs();
  };

  const runAction = async (kind: string, fn: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await fn();
      if (logsOpen) await loadLogs();
    } catch (err) {
      setError(errorMessage(err, "Action failed."));
    } finally {
      setBusy(null);
    }
  };

  const handleStart = () => {
    if (bot.mode === "mainnet" && !confirmStartMainnet) {
      setConfirmStartMainnet(true);
      return;
    }
    setConfirmStartMainnet(false);
    void runAction("start", async () => {
      const updated = await botApi.startBot(token, bot.id, bot.mode === "mainnet");
      onChanged(updated);
    });
  };

  const handleStop = () =>
    void runAction("stop", async () => {
      const updated = await botApi.stopBot(token, bot.id, false);
      onChanged(updated);
    });

  const handleTick = () =>
    void runAction("tick", async () => {
      const res = await botApi.tickBot(token, bot.id);
      setLastTick(res);
      onChanged(res.bot);
    });

  const handleFlatten = () => {
    setConfirmFlatten(false);
    void runAction("flatten", async () => {
      const res = await botApi.flattenBot(token, bot.id);
      setLastTick(res);
      onChanged(res.bot);
    });
  };

  const handleDelete = () => {
    setConfirmDelete(false);
    void runAction("delete", async () => {
      await botApi.deleteBot(token, bot.id, false);
      onDeleted(bot.id);
    });
  };

  const st = STATUS_BADGE[bot.status] ?? STATUS_BADGE.stopped;
  const md = MODE_BADGE[bot.mode] ?? MODE_BADGE.paper;
  const sideLabel = directionBadge(bot.config);

  return (
    <article className="rounded-xl border border-line bg-panel p-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="truncate text-[15px] font-semibold text-fg">{bot.name}</h3>
            <Badge tone={st.tone}>
              {bot.status === "running" && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-up" />}
              {st.label}
            </Badge>
            <Badge tone={md.tone}>{md.label}</Badge>
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5">
            <Badge>{timeframeLabel(bot.config.timeframe)}</Badge>
            {sideLabel ? <Badge tone="short">{sideLabel}</Badge> : <Badge tone="buy">Long only</Badge>}
            <Badge tone="brand">{bot.leverage}× isolated</Badge>
            <Badge>Cap {formatUsd(bot.max_position_usd, 0)}</Badge>
            {bot.max_daily_loss_pct && <Badge tone="warn">Daily limit −{bot.max_daily_loss_pct}%</Badge>}
          </div>
        </div>
        <div className="text-right tabular-nums">
          <p
            className={cn(
              "text-lg font-semibold leading-6",
              bot.realized_pnl_usd > 0 ? "text-up" : bot.realized_pnl_usd < 0 ? "text-down" : "text-fg",
            )}
          >
            {formatSignedUsd(bot.realized_pnl_usd)}
          </p>
          <p className="text-[11px] text-faint">realized P&amp;L</p>
        </div>
      </header>

      <dl className="mt-4 grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-4">
        <div className="bg-canvas/70 px-3 py-2">
          <dt className="text-[11px] text-faint">Position</dt>
          <dd className="mt-0.5 text-[13px] font-medium tabular-nums text-fg">
            {bot.position_side ? (
              <span className={bot.position_side === "long" ? "text-buy" : "text-short"}>
                {bot.position_side.toUpperCase()} {bot.position_size_btc} BTC
              </span>
            ) : (
              <span className="text-muted">Flat</span>
            )}
          </dd>
        </div>
        <div className="bg-canvas/70 px-3 py-2">
          <dt className="text-[11px] text-faint">Entry / Liq</dt>
          <dd className="mt-0.5 truncate text-[13px] font-medium tabular-nums text-fg">
            {bot.entry_price ? `$${formatPrice(bot.entry_price)}` : "—"}
            {bot.liquidation_price ? ` / $${formatPrice(bot.liquidation_price)}` : ""}
          </dd>
        </div>
        <div className="bg-canvas/70 px-3 py-2">
          <dt className="text-[11px] text-faint">{bot.mode === "paper" ? "Paper Cash" : "Capital"}</dt>
          <dd className="mt-0.5 text-[13px] font-medium tabular-nums text-fg">
            {formatUsd(bot.mode === "paper" ? bot.paper_equity_usd : bot.capital_usd)}
          </dd>
        </div>
        <div className="bg-canvas/70 px-3 py-2">
          <dt className="text-[11px] text-faint">Daily P&amp;L · Heartbeat</dt>
          <dd className="mt-0.5 truncate text-[13px] font-medium tabular-nums text-fg">
            <span className={bot.daily_pnl_usd < 0 ? "text-down" : bot.daily_pnl_usd > 0 ? "text-up" : "text-muted"}>
              {formatSignedUsd(bot.daily_pnl_usd)}
            </span>
            <span className="text-faint"> · {bot.last_heartbeat_at ? timeAgo(bot.last_heartbeat_at) : "never"}</span>
          </dd>
        </div>
      </dl>

      {bot.last_signal_summary && (
        <p className="mt-2.5 text-xs text-muted">
          <span className="text-faint">Last signal:</span> {bot.last_signal_summary}
          {lastTick?.signal ? ` @ $${formatPrice(lastTick.signal.reference_price)}` : ""}
        </p>
      )}

      {bot.last_error && (
        <Alert tone="error" className="mt-3">
          {bot.last_error}
        </Alert>
      )}

      {error && (
        <Alert tone="error" className="mt-3">
          {error}
        </Alert>
      )}

      {confirmStartMainnet && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-warn/35 bg-warn/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">
            Start <strong>{bot.name}</strong> on <strong>Hyperliquid Mainnet</strong> (real USDC)?
          </span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmStartMainnet(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="primary" icon="play" loading={busy === "start"} onClick={handleStart}>
            Confirm Start Mainnet
          </Button>
        </div>
      )}

      {confirmFlatten && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-down/35 bg-down/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">
            Emergency flatten: close any open BTC position, cancel resting triggers, and stop this bot?
          </span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmFlatten(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="danger" icon="power" loading={busy === "flatten"} onClick={handleFlatten}>
            Flatten &amp; Stop
          </Button>
        </div>
      )}

      {confirmDelete && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-down/35 bg-down/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">Delete bot &ldquo;{bot.name}&rdquo; and its logs?</span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmDelete(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="danger" icon="trash" loading={busy === "delete"} onClick={handleDelete}>
            Delete
          </Button>
        </div>
      )}

      <footer className="mt-4 flex flex-wrap items-center gap-2">
        {bot.status === "running" ? (
          <Button size="sm" variant="secondary" icon="stop" loading={busy === "stop"} disabled={busy !== null} onClick={handleStop}>
            Stop
          </Button>
        ) : (
          <Button size="sm" variant="primary" icon="play" loading={busy === "start"} disabled={busy !== null} onClick={handleStart}>
            Start
          </Button>
        )}

        <Button
          size="sm"
          variant="secondary"
          icon="refresh"
          loading={busy === "tick"}
          disabled={busy !== null}
          onClick={handleTick}
          title="Run one immediate candle evaluation now"
        >
          Check now
        </Button>

        <Button
          size="sm"
          variant="danger-ghost"
          icon="power"
          loading={busy === "flatten"}
          disabled={busy !== null}
          onClick={() => setConfirmFlatten(true)}
          title="Close open position, cancel triggers, and stop bot"
        >
          Flatten
        </Button>

        <Button size="sm" variant="ghost" onClick={toggleLogs} className="ml-auto">
          <Icon name="chevronRight" size={13} className={cn("transition-transform", logsOpen && "rotate-90")} />
          Orders &amp; logs
        </Button>

        {bot.status !== "running" && !bot.position_side && (
          <Button
            size="sm"
            variant="danger-ghost"
            icon="trash"
            disabled={busy !== null}
            onClick={() => setConfirmDelete(true)}
            aria-label={`Delete ${bot.name}`}
            title="Delete bot"
          />
        )}
      </footer>

      {logsOpen && (
        <div className="mt-4 border-t border-line pt-3">
          <div className="mb-2.5 flex items-center gap-2">
            <Button size="xs" variant={logTab === "orders" ? "primary" : "ghost"} onClick={() => setLogTab("orders")}>
              Orders ({orders.length})
            </Button>
            <Button size="xs" variant={logTab === "events" ? "primary" : "ghost"} onClick={() => setLogTab("events")}>
              Events ({events.length})
            </Button>
            <Button size="xs" variant="ghost" icon="refresh" className="ml-auto" onClick={() => void loadLogs()} disabled={loadingLogs}>
              Refresh
            </Button>
          </div>

          {loadingLogs ? (
            <div className="flex items-center gap-2 py-4 text-xs text-muted">
              <Spinner size={14} /> Loading logs…
            </div>
          ) : logTab === "orders" ? (
            orders.length === 0 ? (
              <p className="py-3 text-xs text-faint">No orders executed yet.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[680px] text-xs tabular-nums">
                  <thead className="border-y border-line bg-canvas/40 text-faint">
                    <tr>
                      <th className="px-2.5 py-1.5 text-left font-medium">Time (UTC)</th>
                      <th className="px-2.5 py-1.5 text-left font-medium">Action</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">Size BTC</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">Price</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">Notional</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">Fee</th>
                      <th className="px-2.5 py-1.5 text-right font-medium">P&amp;L</th>
                      <th className="px-2.5 py-1.5 text-left font-medium">Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {orders.map((o) => (
                      <tr key={o.id} className="border-b border-line/50 last:border-0">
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
                        <td className="px-2.5 py-1.5 text-muted">
                          {o.reason ?? "—"}
                          {o.order_ref ? ` (#${o.order_ref})` : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          ) : events.length === 0 ? (
            <p className="py-3 text-xs text-faint">No events logged yet.</p>
          ) : (
            <ul className="max-h-72 space-y-1.5 overflow-y-auto pr-1 text-xs">
              {events.map((ev) => (
                <li key={ev.id} className="flex flex-wrap items-baseline gap-2 rounded-md border border-line/60 bg-canvas/40 px-2.5 py-1.5">
                  <span className="whitespace-nowrap text-[11px] tabular-nums text-faint">
                    {ev.created_at ? formatDateUTC(ev.created_at, true) : "—"}
                  </span>
                  <Badge tone={ev.level === "error" ? "down" : ev.level === "warning" ? "warn" : "neutral"}>
                    {ev.kind}
                  </Badge>
                  <span className="min-w-0 flex-1 text-fg/90">{ev.message}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </article>
  );
}
