"use client";
import { memo, useCallback, useEffect, useId, useRef, useState, type Ref } from "react";
import { BotLiveChart } from "@/components/charts";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, CoinBadge, Spinner } from "@/components/ui/misc";
import { botApi } from "@/lib/api";
import { candlesLeft, sizingBadge, sizingDetail } from "@/lib/bot-engine";
import type {
  AccountSnapshot,
  BotEvent,
  BotMode,
  BotMonitorResponse,
  BotOrder,
  BotRecord,
  BotTickResponse,
  MonitorHealth,
} from "@/lib/bot-types";
import { coinOf } from "@/lib/coins";
import {
  cn,
  errorMessage,
  formatAssetSize,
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
import { StrategyProgressPanel, entryReadiness, exitTriggerLabel } from "./StrategyProgressPanel";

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

const HEALTH_BADGE: Record<MonitorHealth, { label: string; tone: "up" | "warn" | "down"; ring: string }> = {
  healthy: { label: "Synced", tone: "up", ring: "border-up/25 bg-up/10 text-up hover:bg-up/20" },
  warning: { label: "Warning", tone: "warn", ring: "border-warn/30 bg-warn/10 text-warn hover:bg-warn/20" },
  critical: { label: "Alert", tone: "down", ring: "border-down/25 bg-down/10 text-down hover:bg-down/20" },
};

/** The four panels the card can expand; at most one is open at a time. */
type Section = "chart" | "equity" | "rules" | "monitor";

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
    <div className="bg-panel px-3 py-2">
      <dt className="text-[11px] text-muted">{label}</dt>
      {/* Never truncated: a half-shown position size or fill price is worse than a wrapped one. */}
      <dd className="mt-0.5 font-mono text-[13px] font-medium leading-5 tabular-nums text-fg">{children}</dd>
    </div>
  );
}

/** One pill of the bottom disclosure bar. */
function SectionPill({
  open,
  onToggle,
  icon,
  label,
  count,
  liveDot = false,
  tone = "warn",
  buttonRef,
  controls,
}: {
  open: boolean;
  onToggle: () => void;
  buttonRef?: Ref<HTMLButtonElement>;
  /** Id of the panel this pill opens, announced while it is open. */
  controls?: string;
  icon: "chart" | "sparkle" | "panel";
  label: string;
  count?: number;
  liveDot?: boolean;
  tone?: "warn" | "down";
}) {
  return (
    <button
      ref={buttonRef}
      type="button"
      aria-expanded={open}
      aria-controls={open ? controls : undefined}
      onClick={onToggle}
      className={cn(
        "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none",
        open
          ? "border-line-strong bg-hover text-fg"
          : "border-line bg-transparent text-muted hover:border-line-strong hover:text-fg",
      )}
    >
      {liveDot && (
        <span
          aria-hidden="true"
          className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-brand motion-reduce:animate-none"
        />
      )}
      <Icon name={icon} size={12} className="shrink-0" />
      {label}
      {count !== undefined && count > 0 && (
        <span
          className={cn(
            "inline-flex h-4 min-w-4 items-center justify-center rounded px-1 font-mono text-[10px] font-semibold tabular-nums",
            tone === "down" ? "bg-down/15 text-down" : "bg-warn/15 text-warn",
          )}
        >
          {count}
        </span>
      )}
      <Icon
        name="chevronDown"
        size={12}
        className={cn("shrink-0 transition-transform motion-reduce:transition-none", open && "rotate-180")}
      />
    </button>
  );
}

/** Memoised: the page re-renders every second for live prices; a card only follows when its own bot, monitor wave or coin price changes. */
export const BotCard = memo(function BotCard({
  bot,
  token,
  refreshNonce,
  livePrice,
  mainnetReady,
  testnetReady,
  venueAccount = null,
  onChanged,
  onDeleted,
  onMonitor,
}: {
  bot: BotRecord;
  token: string | null;
  /** Bumped by the parent poll cycle so every card refreshes in one wave, not on its own clock. */
  refreshNonce: number;
  /** Real-time Hyperliquid mark price for this bot's coin from the shared page WebSocket. */
  livePrice?: number | null;
  mainnetReady: boolean;
  testnetReady: boolean;
  /** Live Hyperliquid account on this bot's network (shared by every bot there); null for paper. */
  venueAccount?: AccountSnapshot | null;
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

  // Everything secondary starts collapsed: the card must be readable in two seconds.
  const [openSection, setOpenSection] = useState<Section | null>(null);
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("monitor");
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [orders, setOrders] = useState<BotOrder[]>([]);
  const [events, setEvents] = useState<BotEvent[]>([]);
  const monitorPill = useRef<HTMLButtonElement | null>(null);
  const monitorId = useId();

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

  /** Clicking the open pill closes it; clicking another swaps straight to it. */
  const toggleSection = (section: Section) => {
    const next = openSection === section ? null : section;
    setOpenSection(next);
    if (next === "monitor") void loadLogs();
  };

  const runAction = async (kind: string, fn: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await fn();
      await loadMonitor();
      if (openSection === "monitor") await loadLogs();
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

  const coin = coinOf(bot.config);
  const st = STATUS_BADGE[bot.status] ?? STATUS_BADGE.stopped;
  const md = MODE_BADGE[bot.mode] ?? MODE_BADGE.paper;
  const sideLabel = directionBadge(bot.config);
  const health = monitor ? HEALTH_BADGE[monitor.health] : null;

  const performance = monitor?.performance;
  const markPrice = livePrice ?? monitor?.progress.btc_price ?? null;
  const liveUnrealized =
    bot.position_side && bot.entry_price && bot.position_size_btc > 0 && markPrice
      ? (bot.position_side === "long" ? markPrice - bot.entry_price : bot.entry_price - markPrice) *
        bot.position_size_btc
      : (performance?.unrealized_pnl_usd ?? 0);
  const unrealized = Number.isFinite(liveUnrealized) ? liveUnrealized : 0;
  const realized = performance ? performance.realized_pnl_usd : bot.realized_pnl_usd;
  const totalPnl = realized + unrealized;
  const capitalBase = performance?.capital_usd || bot.capital_usd;
  const roi = capitalBase > 0 ? (totalPnl / capitalBase) * 100 : (performance?.roi_pct ?? 0);
  const equity = capitalBase > 0 ? capitalBase + totalPnl : (performance?.current_equity_usd ?? bot.capital_usd);

  const progress = monitor?.progress ?? null;
  const protection = progress?.protection ?? null;
  const side = progress?.position_side ?? bot.position_side;
  const liveLiq = protection?.liquidation_price ?? bot.liquidation_price;
  const rules = progress?.rules ?? [];

  const venue = bot.mode === "paper" ? null : venueAccount;
  // A flat bot's next entry commits up to its capital as margin, and the runner clamps live margin
  // to the withdrawable balance rather than let Hyperliquid reject the order.
  const marginShort = Boolean(venue && !side && venue.withdrawable_usd < bot.capital_usd);
  const venueTitle = venue
    ? `Hyperliquid ${bot.mode} equity: ${formatUsd(venue.account_value_usd)} · ` +
      `Withdrawable: ${formatUsd(venue.withdrawable_usd)}` +
      (marginShort
        ? ` — below this bot's ${formatUsd(bot.capital_usd, 0)} capital, so live orders may clamp to the available margin`
        : "")
    : undefined;

  const targetMode: BotMode = bot.mode === "mainnet" ? "testnet" : "mainnet";
  const switchReady = targetMode === "mainnet" ? mainnetReady : testnetReady;
  const switchTitle = switchReady
    ? targetMode === "mainnet"
      ? "Flatten, switch to Hyperliquid Mainnet, reset daily stats, start and sync"
      : "Switch back to Hyperliquid Testnet"
    : targetMode === "mainnet"
      ? "Configure your Hyperliquid Mainnet API wallet above first"
      : "Configure your Hyperliquid Testnet API wallet above first";

  // One subtitle instead of a nine-badge wall.
  const metaLine = [
    timeframeLabel(bot.config.timeframe),
    sideLabel ?? "Long only",
    `${bot.leverage}× isolated`,
    `Cap ${formatUsd(bot.max_position_usd, 0)}`,
    nextCloseMs !== null ? `Closes in ${countdownLabel(nextCloseMs - now)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const issueCount = monitor ? monitor.alerts.length + monitor.parity.missed_trades.length : 0;
  const armed = Boolean(protection?.breakeven_armed);
  const lockGain =
    protection?.entry_price && protection.breakeven_lock_price
      ? side === "long"
        ? ((protection.breakeven_lock_price - protection.entry_price) / protection.entry_price) * 100
        : ((protection.entry_price - protection.breakeven_lock_price) / protection.entry_price) * 100
      : null;
  const nativeSynced =
    protection?.native_sl_synced_price != null &&
    protection.effective_stop_price != null &&
    Math.abs(protection.native_sl_synced_price - protection.effective_stop_price) /
      Math.max(1, Math.abs(protection.effective_stop_price)) <=
      0.001;
  // Distance the market still has to travel before the lock arms, as a plain percentage.
  const toArmingPct =
    protection?.breakeven_trigger_price && protection.current_price
      ? (Math.abs(protection.breakeven_trigger_price - protection.current_price) / protection.current_price) * 100
      : null;
  const armingProgress = Math.min(100, Math.max(0, protection?.breakeven_progress_pct ?? 0));
  const exitTrigger = side ? exitTriggerLabel(rules, side) : null;

  // Engine v7 (absent from a pre-v7 backend): dynamic sizing, partial take profit, loss-streak pause.
  const engine = monitor?.engine ?? null;
  const sizing = sizingBadge(engine, bot.config);
  const sizingTitle =
    sizing && engine?.effective_size_pct != null
      ? `${sizingDetail(engine.sizing_mode, bot.config)}. ${
          side
            ? `The open position committed ${engine.effective_size_pct.toFixed(1)}% of capital as margin.`
            : `The next entry would commit ${engine.effective_size_pct.toFixed(1)}% of capital as margin, sized on the last closed candle.`
        }`
      : undefined;
  const partialTaken = Boolean(side && engine?.partial_tp_taken);
  const partialPrice = partialTaken ? null : (protection?.partial_tp_price ?? engine?.partial_tp_price ?? null);
  const partialSlice =
    engine?.partial_tp_size_pct != null
      ? `${Number(engine.partial_tp_size_pct.toFixed(2))}% of the position`
      : "A slice of the position";
  const lossPause =
    engine?.loss_pause_active ? (
      <span
        title={`${engine.max_consecutive_losses_pause} losing positions in a row paused new entries for ${engine.loss_pause_candles} candles. Exits and protective stops keep running.`}
        className="inline-flex h-5 items-center gap-1 rounded border border-warn/30 bg-warn/10 px-1.5 text-xs font-medium tabular-nums text-warn"
      >
        <Icon name="shield" size={10} />
        Loss pause · {candlesLeft(engine.loss_pause_remaining_candles)}
      </span>
    ) : null;

  const riskFacts: { key: string; label?: string; text: string; tone: string; title?: string }[] = [];
  if (protection?.effective_stop_price != null) {
    riskFacts.push({
      key: "sl",
      label: "SL",
      text: `$${formatPrice(protection.effective_stop_price)}`,
      tone: "text-down",
    });
  }
  if (partialPrice) {
    riskFacts.push({
      key: "ptp",
      label: "Partial TP",
      text: `$${formatPrice(partialPrice)}`,
      tone: "text-up",
      title: `${partialSlice} closes here, once; the rest keeps running${
        engine?.partial_tp_move_sl_to_be ? " with its stop moved to breakeven" : ""
      }`,
    });
  }
  if (liveLiq) {
    riskFacts.push({ key: "liq", label: "Liq", text: `$${formatPrice(liveLiq)}`, tone: "text-down" });
  }
  if (exitTrigger) {
    riskFacts.push({ key: "exit", text: exitTrigger, tone: "text-sell" });
  }

  const longEntry = entryReadiness(rules, "long");
  const shortEntry = entryReadiness(rules, "short");
  const cooldownLeft = progress?.cooldown_remaining_candles ?? 0;
  const cooldownTotal = progress?.cooldown_total_candles ?? 0;

  return (
    <article
      className={cn(
        "min-w-0 overflow-hidden rounded-lg border bg-panel p-4 transition-colors",
        monitor?.health === "critical"
          ? "border-down/40"
          : monitor?.health === "warning"
            ? "border-warn/35"
            : "border-line hover:border-line-strong",
      )}
    >
      <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[15px] font-semibold text-fg">{bot.name}</h3>
            <CoinBadge coin={coin} />
            <Badge tone={st.tone}>
              {bot.status === "running" && (
                <span
                  aria-hidden="true"
                  className="h-1.5 w-1.5 animate-pulse rounded-full bg-up motion-reduce:animate-none"
                />
              )}
              {st.label}
            </Badge>
            <Badge tone={md.tone}>{md.label}</Badge>
            {health && (
              <button
                type="button"
                onClick={() => toggleSection("monitor")}
                aria-expanded={openSection === "monitor"}
                title={`${monitor?.alerts.length ?? 0} active alert(s) — open the execution monitor`}
                className={cn(
                  "inline-flex h-5 cursor-pointer items-center gap-1 whitespace-nowrap rounded border px-1.5 text-[11px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand motion-reduce:transition-none",
                  health.ring,
                )}
              >
                <Icon name={monitor?.health === "healthy" ? "check" : "alert"} size={10} />
                {health.label}
              </button>
            )}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1">
            <p className="text-xs tabular-nums text-muted">{metaLine}</p>
            {sizing && (
              <Badge tone="neutral" title={sizingTitle} className="tabular-nums">
                {sizing}
              </Badge>
            )}
          </div>
        </div>

        <div className="text-right font-mono tabular-nums">
          <p
            className={cn(
              "text-xl font-semibold leading-7",
              totalPnl > 0 ? "text-up" : totalPnl < 0 ? "text-down" : "text-fg",
            )}
          >
            {formatSignedUsd(totalPnl)}
          </p>
          <div className="mt-0.5 flex items-center justify-end gap-1.5">
            <span className="text-xs text-muted">total P&amp;L</span>
            <Badge tone={roi > 0 ? "up" : roi < 0 ? "down" : "neutral"}>{formatPct(roi, { digits: 2 })} ROI</Badge>
          </div>
          {unrealized !== 0 && (
            <p className="mt-0.5 text-xs text-muted">
              incl. <span className={unrealized > 0 ? "text-up" : "text-down"}>{formatSignedUsd(unrealized)}</span>{" "}
              unrealized
            </p>
          )}
        </div>
      </header>

      <dl className="mt-3 grid grid-cols-2 gap-px overflow-hidden rounded-md border border-line bg-line lg:grid-cols-4">
        <KpiCell label="Position">
          {bot.position_side ? (
            <span className={bot.position_side === "long" ? "text-buy" : "text-short"}>
              {bot.position_side === "long" ? "Long" : "Short"} {formatAssetSize(bot.position_size_btc, coin)}
            </span>
          ) : (
            <span className="text-muted">Flat</span>
          )}
        </KpiCell>

        <KpiCell label={bot.entry_price ? "Entry → live mark" : `${coin} mark`}>
          {bot.entry_price ? (
            <>
              ${formatPrice(bot.entry_price)}
              <span className="text-muted"> → </span>
              {markPrice ? `$${formatPrice(markPrice)}` : "—"}
            </>
          ) : markPrice ? (
            `$${formatPrice(markPrice)}`
          ) : (
            <span className="text-muted">—</span>
          )}
        </KpiCell>

        <KpiCell label={bot.mode === "paper" ? "Paper equity / cash" : "Equity / capital"}>
          {formatUsd(equity)}
          <span className="text-muted"> / {formatUsd(bot.capital_usd, 0)}</span>
          {venue && (
            <span title={venueTitle} className="mt-0.5 block text-[11px] font-normal leading-4 text-muted">
              <span className="font-sans text-faint">HL wallet</span> {formatUsd(venue.account_value_usd)}
              {/* Own line: it wraps in a narrow cell anyway, and a dangling separator reads worse. */}
              {marginShort && <span className="block text-warn">{formatUsd(venue.withdrawable_usd)} free</span>}
            </span>
          )}
        </KpiCell>

        <KpiCell label="Win rate · heartbeat">
          {performance && performance.closed_trades > 0 ? (
            <>
              <span className={performance.win_rate >= 50 ? "text-up" : "text-muted"}>
                {performance.win_rate.toFixed(0)}%
              </span>{" "}
              ({performance.winning_trades}W/{performance.losing_trades}L)
            </>
          ) : (
            <span className="text-muted">No closed trades</span>
          )}
          <span className="text-muted"> · {bot.last_heartbeat_at ? timeAgo(bot.last_heartbeat_at) : "never"}</span>
        </KpiCell>
      </dl>

      {/* ── Live status strip: protection when in a trade, entry readiness when flat ───────── */}
      {side && protection ? (
        <div
          className={cn(
            "mt-2.5 rounded-md border px-3 py-2",
            armed ? "border-sky-400/40 bg-sky-400/[0.07]" : "border-line bg-canvas/60",
          )}
        >
          {armed ? (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="inline-flex h-5 items-center gap-1 rounded border border-sky-400/40 bg-sky-400/10 px-1.5 text-[11px] font-semibold text-sky-300">
                <Icon name="lock" size={10} />
                Profit lock armed
              </span>
              <span className="text-[13px] font-semibold tabular-nums text-sky-200">
                @ ${formatPrice(protection.breakeven_lock_price ?? 0)}
                {lockGain !== null && <span className="ml-1 text-xs">({formatPct(lockGain, { digits: 1 })})</span>}
              </span>
              <span
                className={cn("ml-auto text-xs font-medium", nativeSynced ? "text-up" : "text-warn")}
                title={
                  nativeSynced
                    ? `Native Hyperliquid stop resting at $${formatPrice(protection.native_sl_synced_price ?? 0)}`
                    : "No native exchange stop: the bot enforces this level on its 15s poll cycle"
                }
              >
                {nativeSynced ? (
                  <>
                    Native SL synced <Icon name="check" size={11} className="inline" />
                  </>
                ) : (
                  "15s bot guard"
                )}
              </span>
            </div>
          ) : protection.breakeven_trigger_price !== null ? (
            <>
              <p className="text-xs tabular-nums text-muted">
                <span className="font-medium text-fg">Profit lock:</span>{" "}
                {toArmingPct !== null ? `${toArmingPct.toFixed(1)}% away · arms` : "arms"} @ $
                {formatPrice(protection.breakeven_trigger_price)}
                <span className="text-faint"> → </span>
                locks ${formatPrice(protection.breakeven_lock_price ?? 0)}
              </p>
              <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-raised">
                <div
                  className="h-full rounded-full bg-sky-400 transition-all duration-700 motion-reduce:transition-none"
                  style={{ width: `${armingProgress}%` }}
                />
              </div>
            </>
          ) : null}

          {(riskFacts.length > 0 || partialTaken || lossPause) && (
            <p
              className={cn(
                "flex flex-wrap items-center gap-x-2 gap-y-1 text-xs tabular-nums text-muted",
                (armed || protection.breakeven_trigger_price !== null) && "mt-1.5",
              )}
            >
              {riskFacts.map((fact, i) => (
                <span key={fact.key} title={fact.title}>
                  {i > 0 && <span className="mr-2 text-faint">·</span>}
                  {fact.label ? `${fact.label} ` : null}
                  <span className={cn("font-medium", fact.tone)}>{fact.text}</span>
                </span>
              ))}
              {partialTaken && (
                <span
                  title={`${partialSlice} was closed at the partial take profit${
                    engine && engine.position_realized_pnl_usd !== 0
                      ? ` (banked ${formatSignedUsd(engine.position_realized_pnl_usd)})`
                      : ""
                  }; the runner stays open`}
                  className="inline-flex h-5 items-center gap-1 rounded border border-line bg-raised px-1.5 text-[11px] font-medium text-muted"
                >
                  <Icon name="check" size={10} />
                  Partial TP taken
                </span>
              )}
              {lossPause}
            </p>
          )}
        </div>
      ) : monitor ? (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-md border border-line bg-canvas/60 px-3 py-2">
          <span className="text-xs font-medium text-muted">Entry readiness</span>
          {lossPause}
          {[longEntry, shortEntry].map(
            (entry) =>
              entry && (
                <span
                  key={entry.group}
                  className={cn(
                    "inline-flex h-5 items-center gap-1 rounded border px-1.5 text-xs font-medium tabular-nums",
                    entry.ready
                      ? "border-up/30 bg-up/10 text-up"
                      : entry.group === "long"
                        ? "border-buy/25 bg-buy/[0.07] text-buy"
                        : "border-short/25 bg-short/[0.07] text-short",
                  )}
                >
                  {entry.label}: {entry.met}/{entry.total}
                  {entry.ready ? (
                    <>
                      {" "}
                      ready <Icon name="check" size={10} />
                    </>
                  ) : (
                    entry.hint && <span className="font-normal text-muted">({entry.hint})</span>
                  )}
                </span>
              ),
          )}
          {cooldownLeft > 0 && (
            <span className="inline-flex h-5 items-center gap-1 rounded border border-warn/30 bg-warn/10 px-1.5 text-xs font-medium tabular-nums text-warn">
              <Icon name="clock" size={10} />
              Cooldown {cooldownLeft}/{cooldownTotal || cooldownLeft}
            </span>
          )}
          {!longEntry && !shortEntry && (
            <span className="text-xs text-muted">Waiting for one closed candle of history</span>
          )}
        </div>
      ) : monitorLoading ? (
        <div className="mt-2.5 flex items-center gap-2 text-xs text-muted">
          <Spinner size={12} /> Loading live strategy state…
        </div>
      ) : (
        <p className="mt-2.5 text-xs text-muted">
          Live strategy state unavailable — the execution monitor did not respond.
        </p>
      )}

      {bot.last_signal_summary && (
        <p className="mt-2 text-xs text-muted">
          <span className="text-faint">Last signal:</span> {bot.last_signal_summary}
          {lastTick?.signal ? ` @ $${formatPrice(lastTick.signal.reference_price)}` : ""}
        </p>
      )}

      {bot.last_error && (
        <Alert tone="error" className="mt-2.5">
          {bot.last_error}
        </Alert>
      )}

      {error && (
        <Alert tone="error" className="mt-2.5">
          {error}
        </Alert>
      )}

      {confirmSwitch && (
        <div
          className={cn(
            "mt-2.5 rounded-md border px-3 py-2.5 text-xs",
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
          <p className="mt-1 leading-5 text-muted">
            {confirmSwitch === "mainnet"
              ? "This bot will trade real money at the next candle close. Daily stats reset, the bot starts, and one candle is evaluated immediately."
              : "The bot leaves mainnet and resumes on testnet funds."}
          </p>
          {bot.position_side && (
            <label className="mt-2 flex cursor-pointer items-center gap-2 text-xs text-fg">
              <input
                type="checkbox"
                checked={closeOnSwitch}
                onChange={(e) => setCloseOnSwitch(e.target.checked)}
                className="h-3.5 w-3.5 cursor-pointer accent-brand"
              />
              Close open {bot.mode} {bot.position_side} position ({formatAssetSize(bot.position_size_btc, coin)}) &amp;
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
              {confirmSwitch === "mainnet" ? "Switch & start on Mainnet" : "Switch & start on Testnet"}
            </Button>
          </div>
        </div>
      )}

      {confirmStartMainnet && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-md border border-warn/35 bg-warn/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">
            Start <strong>{bot.name}</strong> on <strong>Hyperliquid Mainnet</strong> (real USDC)?
          </span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmStartMainnet(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="primary" icon="play" loading={busy === "start"} onClick={handleStart}>
            Confirm mainnet start
          </Button>
        </div>
      )}

      {confirmFlatten && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-md border border-down/35 bg-down/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">
            Emergency flatten: close any open {coin} position, cancel resting triggers, and stop this bot?
          </span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmFlatten(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="danger" icon="power" loading={busy === "flatten"} onClick={handleFlatten}>
            Flatten &amp; stop
          </Button>
        </div>
      )}

      {confirmDelete && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-md border border-down/35 bg-down/[0.08] px-3 py-2 text-xs">
          <span className="mr-auto text-fg">Delete bot &ldquo;{bot.name}&rdquo; and its logs?</span>
          <Button size="xs" variant="ghost" onClick={() => setConfirmDelete(false)}>
            Cancel
          </Button>
          <Button size="xs" variant="danger" icon="trash" loading={busy === "delete"} onClick={handleDelete}>
            Delete
          </Button>
        </div>
      )}

      <footer className="mt-3 flex flex-wrap items-center gap-2">
        {bot.status === "running" ? (
          <Button
            size="sm"
            variant="secondary"
            icon="stop"
            loading={busy === "stop"}
            disabled={busy !== null}
            onClick={handleStop}
          >
            Stop
          </Button>
        ) : (
          <Button
            size="sm"
            variant="primary"
            icon="play"
            loading={busy === "start"}
            disabled={busy !== null}
            onClick={handleStart}
          >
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
              ? "border border-warn/50 bg-warn/15 text-warn hover:bg-warn/25"
              : undefined
          }
        >
          {targetMode === "mainnet" ? "Jump to Mainnet" : "Switch to Testnet"}
        </Button>

        {/* Nothing to flatten on a stopped, flat bot — so the button is not offered at all. */}
        {(bot.position_side || bot.status === "running") && (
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
        )}

        {bot.status !== "running" && !bot.position_side && (
          <Button
            size="sm"
            variant="danger-ghost"
            icon="trash"
            disabled={busy !== null}
            onClick={() => setConfirmDelete(true)}
            aria-label={`Delete ${bot.name}`}
            title="Delete bot"
            className="ml-auto"
          />
        )}
      </footer>

      {/* ── Progressive disclosure: live candlestick chart, equity, rules & execution monitor ── */}
      <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-line pt-3">
        <SectionPill
          open={openSection === "chart"}
          onToggle={() => toggleSection("chart")}
          icon="chart"
          label="Live chart"
          liveDot={bot.status === "running"}
        />
        <SectionPill
          open={openSection === "equity"}
          onToggle={() => toggleSection("equity")}
          icon="chart"
          label="Equity curve"
        />
        <SectionPill
          open={openSection === "rules"}
          onToggle={() => toggleSection("rules")}
          icon="sparkle"
          label="Rules & ladder"
        />
        <SectionPill
          open={openSection === "monitor"}
          onToggle={() => toggleSection("monitor")}
          buttonRef={monitorPill}
          controls={monitorId}
          icon="panel"
          label="Monitor & logs"
          count={issueCount}
          tone={monitor?.health === "critical" ? "down" : "warn"}
        />
      </div>

      {openSection === "chart" && (
        <BotLiveChart
          botId={bot.id}
          token={token}
          strategyTimeframe={bot.config.timeframe}
          refreshNonce={refreshNonce}
        />
      )}

      {openSection === "equity" &&
        (performance && performance.equity_curve.length > 0 ? (
          <div className="mt-2.5">
            <EquitySparkline
              points={performance.equity_curve}
              baseline={performance.capital_usd || bot.capital_usd}
            />
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs tabular-nums sm:grid-cols-4">
              <div className="flex items-baseline justify-between gap-2">
                <dt className="text-muted">Max DD</dt>
                <dd className="font-medium text-down">{performance.max_drawdown_pct.toFixed(1)}%</dd>
              </div>
              <div className="flex items-baseline justify-between gap-2">
                <dt className="text-muted">Profit factor</dt>
                <dd className="font-medium text-fg">
                  {performance.closed_trades === 0
                    ? "—"
                    : performance.profit_factor === null
                      ? "∞"
                      : performance.profit_factor.toFixed(2)}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-2">
                <dt className="text-muted">Fees</dt>
                <dd className="font-medium text-fg">{formatUsd(performance.total_fees_usd)}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-2">
                <dt className="text-muted">Avg slippage</dt>
                <dd className="font-medium text-fg">
                  {performance.avg_slippage_bps === null ? "—" : `${performance.avg_slippage_bps.toFixed(1)} bps`}
                </dd>
              </div>
            </dl>
          </div>
        ) : (
          <p className="mt-2.5 text-xs text-muted">No equity history yet for this network.</p>
        ))}

      {openSection === "rules" &&
        (monitor ? (
          <StrategyProgressPanel progress={monitor.progress} />
        ) : (
          <p className="mt-2.5 text-xs text-muted">Strategy progress unavailable for this bot.</p>
        ))}

      {openSection === "monitor" && (
        <ExecutionMonitorDrawer
          id={monitorId}
          botName={bot.name}
          config={bot.config}
          onClose={() => {
            setOpenSection(null);
            monitorPill.current?.focus();
          }}
          coin={coin}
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
});
