"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Spinner } from "@/components/ui/misc";
import { botApi } from "@/lib/api";
import type {
  BotEvent,
  BotMode,
  BotMonitorResponse,
  BotOrder,
  BotRecord,
  BotTickResponse,
  MonitorHealth,
} from "@/lib/bot-types";
import {
  cn,
  errorMessage,
  formatPct,
  formatPrice,
  formatSignedUsd,
  formatUsd,
  timeAgo,
  timeframeLabel,
} from "@/lib/format";
import { directionBadge } from "@/lib/rules";
import { EquitySparkline } from "./EquitySparkline";
import { ExecutionMonitorDrawer, type DrawerTab } from "./ExecutionMonitorDrawer";
import { StrategyProgressPanel } from "./StrategyProgressPanel";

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

const HEALTH_BADGE: Record<MonitorHealth, { label: string; tone: "up" | "warn" | "down" }> = {
  healthy: { label: "Synced", tone: "up" },
  warning: { label: "Warning", tone: "warn" },
  critical: { label: "Alert", tone: "down" },
};

const pad2 = (n: number) => String(n).padStart(2, "0");

/** "02h 14m" when far out, "14m 03s" in the final hour — the shape an operator scans fastest. */
function countdownLabel(ms: number): string {
  if (ms <= 0) return "closing now";
  const total = Math.floor(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours > 0) return `${pad2(hours)}h ${pad2(minutes)}m`;
  if (minutes > 0) return `${pad2(minutes)}m ${pad2(seconds)}s`;
  return `${seconds}s`;
}

function KpiCell({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="bg-canvas/70 px-3 py-2">
      <dt className="text-[11px] text-faint">{label}</dt>
      <dd className="mt-0.5 truncate text-[13px] font-medium tabular-nums text-fg">{children}</dd>
    </div>
  );
}

export function BotCard({
  bot,
  token,
  refreshNonce,
  mainnetReady,
  testnetReady,
  onChanged,
  onDeleted,
  onMonitor,
}: {
  bot: BotRecord;
  token: string | null;
  /** Bumped by the parent poll cycle so every card refreshes in one wave, not on its own clock. */
  refreshNonce: number;
  mainnetReady: boolean;
  testnetReady: boolean;
  onChanged: (updated: BotRecord) => void;
  onDeleted: (id: string) => void;
  onMonitor?: (botId: string, monitor: BotMonitorResponse | null) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmStartMainnet, setConfirmStartMainnet] = useState(false);
  const [confirmFlatten, setConfirmFlatten] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmSwitch, setConfirmSwitch] = useState<BotMode | null>(null);
  const [closeOnSwitch, setCloseOnSwitch] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastTick, setLastTick] = useState<BotTickResponse | null>(null);

  const [monitor, setMonitor] = useState<BotMonitorResponse | null>(null);
  const [monitorLoading, setMonitorLoading] = useState(true);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("monitor");
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [orders, setOrders] = useState<BotOrder[]>([]);
  const [events, setEvents] = useState<BotEvent[]>([]);

  const [now, setNow] = useState(() => Date.now());

  const botId = bot.id;
  // Kept in a ref so a new callback identity from the parent never re-triggers the monitor fetch.
  const onMonitorRef = useRef(onMonitor);
  useEffect(() => {
    onMonitorRef.current = onMonitor;
  }, [onMonitor]);

  // A monitor failure must never mask the controls: the card stays fully operable without it.
  const applyMonitor = useCallback((data: BotMonitorResponse | null) => {
    setMonitor(data);
    setMonitorLoading(false);
    onMonitorRef.current?.(botId, data);
  }, [botId]);

  const loadMonitor = useCallback(async () => {
    try {
      applyMonitor(await botApi.getBotMonitor(token, botId));
    } catch {
      applyMonitor(null);
    }
  }, [token, botId, applyMonitor]);

  // Mount, and every parent poll wave, land here so all cards refresh in one synchronized pass.
  useEffect(() => {
    const controller = new AbortController();
    botApi
      .getBotMonitor(token, botId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) applyMonitor(data);
      })
      .catch(() => {
        if (!controller.signal.aborted) applyMonitor(null);
      });
    return () => controller.abort();
  }, [token, botId, refreshNonce, applyMonitor]);

  useEffect(() => () => onMonitorRef.current?.(botId, null), [botId]);

  const nextCloseMs = monitor?.execution.next_candle_close_ms ?? null;
  useEffect(() => {
    if (nextCloseMs === null) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [nextCloseMs]);

  const loadLogs = useCallback(async () => {
    setLoadingLogs(true);
    try {
      const [ord, evt] = await Promise.all([botApi.listOrders(token, botId), botApi.listEvents(token, botId)]);
      setOrders(ord);
      setEvents(evt);
    } catch (err) {
      setError(errorMessage(err, "Could not load bot logs."));
    } finally {
      setLoadingLogs(false);
    }
  }, [token, botId]);

  const toggleDrawer = () => {
    const next = !drawerOpen;
    setDrawerOpen(next);
    if (next) void loadLogs();
  };

  const runAction = async (kind: string, fn: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await fn();
      await loadMonitor();
      if (drawerOpen) await loadLogs();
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

  const performSwitch = (target: BotMode, closePosition: boolean) => {
    setConfirmSwitch(null);
    return runAction("switch", async () => {
      const res = await botApi.switchBotMode(token, bot.id, {
        target_mode: target,
        confirm_mainnet: target === "mainnet",
        close_position: closePosition,
        auto_start: true,
      });
      setLastTick(res);
      onChanged(res.bot);
    });
  };

  const requestSwitch = (target: BotMode) => {
    setError(null);
    setCloseOnSwitch(Boolean(bot.position_side));
    // Flat and heading to testnet/paper: nothing can be lost, so skip the confirmation entirely.
    if (target !== "mainnet" && !bot.position_side) {
      void performSwitch(target, false);
      return;
    }
    setConfirmSwitch(target);
  };

  const st = STATUS_BADGE[bot.status] ?? STATUS_BADGE.stopped;
  const md = MODE_BADGE[bot.mode] ?? MODE_BADGE.paper;
  const sideLabel = directionBadge(bot.config);
  const health = monitor ? HEALTH_BADGE[monitor.health] : null;

  const performance = monitor?.performance;
  const totalPnl = performance ? performance.total_pnl_usd : bot.realized_pnl_usd;
  const unrealized = performance?.unrealized_pnl_usd ?? 0;
  const roi = performance?.roi_pct ?? 0;
  const equity = performance?.current_equity_usd ?? (bot.mode === "paper" ? bot.paper_equity_usd : bot.capital_usd);
  const markPrice = monitor?.progress.btc_price ?? null;
  const liveLiq = monitor?.progress.protection.liquidation_price ?? bot.liquidation_price;

  const targetMode: BotMode = bot.mode === "mainnet" ? "testnet" : "mainnet";
  const switchReady = targetMode === "mainnet" ? mainnetReady : testnetReady;
  const switchTitle = switchReady
    ? targetMode === "mainnet"
      ? "Flatten, switch to Hyperliquid Mainnet, reset daily stats, start and sync"
      : "Switch back to Hyperliquid Testnet"
    : targetMode === "mainnet"
      ? "Configure your Hyperliquid Mainnet API wallet above first"
      : "Configure your Hyperliquid Testnet API wallet above first";

  return (
    <article
      className={cn(
        "rounded-xl border bg-panel p-5",
        monitor?.health === "critical"
          ? "border-down/40"
          : monitor?.health === "warning"
            ? "border-warn/35"
            : "border-line",
      )}
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="truncate text-[15px] font-semibold text-fg">{bot.name}</h3>
            <Badge tone={st.tone}>
              {bot.status === "running" && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-up" />}
              {st.label}
            </Badge>
            <Badge tone={md.tone}>{md.label}</Badge>
            {health && (
              <Badge tone={health.tone} title={monitor ? `${monitor.alerts.length} active alert(s)` : undefined}>
                {health.label}
                {monitor?.health === "healthy" && <Icon name="check" size={10} />}
              </Badge>
            )}
            {nextCloseMs !== null && (
              <span className="inline-flex h-5 items-center gap-1 rounded-md border border-line bg-raised px-1.5 text-[11px] tabular-nums text-muted">
                <Icon name="clock" size={10} className="text-faint" />
                {timeframeLabel(bot.config.timeframe)} close in {countdownLabel(nextCloseMs - now)}
              </span>
            )}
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
              totalPnl > 0 ? "text-up" : totalPnl < 0 ? "text-down" : "text-fg",
            )}
          >
            {formatSignedUsd(totalPnl)}
          </p>
          <div className="mt-0.5 flex items-center justify-end gap-1.5">
            <span className="text-[11px] text-faint">total P&amp;L</span>
            <Badge tone={roi > 0 ? "up" : roi < 0 ? "down" : "neutral"}>{formatPct(roi, { digits: 2 })} ROI</Badge>
          </div>
          {unrealized !== 0 && (
            <p className="mt-0.5 text-[11px] text-faint">
              incl. <span className={unrealized > 0 ? "text-up" : "text-down"}>{formatSignedUsd(unrealized)}</span>{" "}
              unrealized
            </p>
          )}
        </div>
      </header>

      <dl className="mt-4 grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-3 xl:grid-cols-5">
        <KpiCell label="Position">
          {bot.position_side ? (
            <span className={bot.position_side === "long" ? "text-buy" : "text-short"}>
              {bot.position_side.toUpperCase()} {bot.position_size_btc} BTC
              <span className="text-faint"> · {bot.leverage}×</span>
            </span>
          ) : (
            <span className="text-muted">Flat</span>
          )}
        </KpiCell>
        <KpiCell label="Entry / Mark / Liq">
          {bot.entry_price ? `$${formatPrice(bot.entry_price)}` : "—"}
          {markPrice ? ` / $${formatPrice(markPrice)}` : ""}
          {liveLiq ? <span className="text-down"> / ${formatPrice(liveLiq)}</span> : ""}
        </KpiCell>
        <KpiCell label={bot.mode === "paper" ? "Paper Equity / Cash" : "Equity / Capital"}>
          {formatUsd(equity)}
          <span className="text-faint"> / {formatUsd(bot.capital_usd, 0)}</span>
        </KpiCell>
        <KpiCell label="Win Rate · Profit Factor">
          {performance && performance.closed_trades > 0 ? (
            <>
              <span className={performance.win_rate >= 50 ? "text-up" : "text-muted"}>
                {performance.win_rate.toFixed(0)}%
              </span>
              <span className="text-faint">
                {" "}
                ({performance.winning_trades}W/{performance.losing_trades}L) ·{" "}
                {performance.profit_factor === null ? "∞" : performance.profit_factor.toFixed(2)}
              </span>
            </>
          ) : (
            <span className="text-muted">No closed trades</span>
          )}
        </KpiCell>
        <KpiCell label="Daily P&amp;L · Heartbeat">
          <span className={bot.daily_pnl_usd < 0 ? "text-down" : bot.daily_pnl_usd > 0 ? "text-up" : "text-muted"}>
            {formatSignedUsd(bot.daily_pnl_usd)}
          </span>
          <span className="text-faint"> · {bot.last_heartbeat_at ? timeAgo(bot.last_heartbeat_at) : "never"}</span>
        </KpiCell>
      </dl>

      {performance && performance.equity_curve.length > 0 && (
        <div className="mt-3">
          <div className="flex items-baseline justify-between">
            <span className="text-[11px] uppercase tracking-wide text-faint">Equity curve</span>
            <span className="text-[11px] tabular-nums text-faint">
              Max DD <span className="text-down">{performance.max_drawdown_pct.toFixed(1)}%</span>
            </span>
          </div>
          <EquitySparkline
            points={performance.equity_curve}
            baseline={performance.capital_usd || bot.capital_usd}
            className="mt-1"
          />
        </div>
      )}

      {monitor ? (
        <StrategyProgressPanel progress={monitor.progress} />
      ) : monitorLoading ? (
        <div className="mt-3 flex items-center gap-2 text-[11px] text-faint">
          <Spinner size={12} /> Loading strategy progress…
        </div>
      ) : (
        <p className="mt-3 text-[11px] text-faint">
          Strategy progress unavailable — the execution monitor did not respond.
        </p>
      )}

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

      {confirmSwitch && (
        <div
          className={cn(
            "mt-3 rounded-lg border px-3 py-2.5 text-xs",
            confirmSwitch === "mainnet" ? "border-warn/40 bg-warn/[0.08]" : "border-brand/35 bg-brand/[0.07]",
          )}
        >
          <p className="font-medium text-fg">
            {confirmSwitch === "mainnet" ? (
              <>
                {bot.mode === "paper" ? "Paper" : "Testnet"} → <strong>Hyperliquid Mainnet (Real USDC)</strong>
              </>
            ) : (
              <>
                Mainnet → <strong>Hyperliquid Testnet</strong>
              </>
            )}
          </p>
          <p className="mt-1 text-muted">
            {confirmSwitch === "mainnet"
              ? "This bot will trade real money at the next candle close. Daily stats reset, the bot starts, and one candle is evaluated immediately."
              : "The bot leaves mainnet and resumes on testnet funds."}
          </p>
          {bot.position_side && (
            <label className="mt-2 flex items-center gap-2 text-[12px] text-fg">
              <input
                type="checkbox"
                checked={closeOnSwitch}
                onChange={(e) => setCloseOnSwitch(e.target.checked)}
                className="h-3.5 w-3.5 accent-brand"
              />
              Close open {bot.mode} {bot.position_side.toUpperCase()} position ({bot.position_size_btc} BTC) &amp;
              switch
            </label>
          )}
          <div className="mt-2.5 flex flex-wrap items-center justify-end gap-2">
            <Button size="xs" variant="ghost" onClick={() => setConfirmSwitch(null)}>
              Cancel
            </Button>
            <Button
              size="xs"
              variant={confirmSwitch === "mainnet" ? "primary" : "secondary"}
              icon="bolt"
              loading={busy === "switch"}
              onClick={() => void performSwitch(confirmSwitch, closeOnSwitch)}
            >
              {confirmSwitch === "mainnet" ? "Switch & Start on Mainnet" : "Switch & Start on Testnet"}
            </Button>
          </div>
        </div>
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

        {/* The single most expensive click in the product, deliberately never buried in a modal. */}
        <Button
          size="sm"
          variant={targetMode === "mainnet" ? "primary" : "secondary"}
          icon="bolt"
          loading={busy === "switch"}
          disabled={busy !== null || !switchReady}
          onClick={() => requestSwitch(targetMode)}
          title={switchTitle}
          className={
            targetMode === "mainnet" && switchReady
              ? "border border-warn/50 bg-warn/15 text-warn shadow-none hover:bg-warn/25"
              : undefined
          }
        >
          {targetMode === "mainnet" ? "Jump to Mainnet" : "Switch to Testnet"}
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

        <Button size="sm" variant="ghost" onClick={toggleDrawer} className="ml-auto">
          <Icon name="chevronRight" size={13} className={cn("transition-transform", drawerOpen && "rotate-90")} />
          Monitor &amp; logs
          {monitor && monitor.health !== "healthy" && !drawerOpen && (
            <span
              className={cn(
                "h-1.5 w-1.5 animate-pulse rounded-full",
                monitor.health === "critical" ? "bg-down" : "bg-warn",
              )}
            />
          )}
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

      {drawerOpen && (
        <ExecutionMonitorDrawer
          monitor={monitor}
          orders={orders}
          events={events}
          loading={loadingLogs}
          tab={drawerTab}
          onTabChange={setDrawerTab}
          onRefresh={() => {
            void loadLogs();
            void loadMonitor();
          }}
        />
      )}
    </article>
  );
}
