"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, Spinner } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { ApiError, api, botApi } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { BotMonitorResponse, BotRecord, BotStatusProbe, WalletsResponse } from "@/lib/bot-types";
import { COINS, coinOf, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatPct, formatPrice, formatSignedUsd, formatUsd } from "@/lib/format";
import { useLiveMids } from "@/lib/hyperliquid-ws";
import { cachedStrategies } from "@/lib/store";
import type { Strategy } from "@/lib/types";
import { LiveNewsPulse } from "@/components/research/LiveNewsPulse";
import { BotCard } from "./BotCard";
import { CreateBotPanel } from "./CreateBotPanel";
import { WalletPanel } from "./WalletPanel";

const TOKEN_STORAGE_KEY = "btc-backtester.bot-token";
/** Matches the backend poll interval, so the dashboard never shows a stale candle for long. */
const REFRESH_MS = 15_000;

type NetworkFilter = "all" | "mainnet" | "testnet" | "paper";
type CoinFilter = "ALL" | CoinSymbol;
type PanelKey = "deploy" | "wallets" | "news";

/** `localStorage` wins: a remembered device must survive the tab that stored it. */
function readStoredToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return (
      window.localStorage.getItem(TOKEN_STORAGE_KEY) ??
      window.sessionStorage.getItem(TOKEN_STORAGE_KEY) ??
      ""
    );
  } catch {
    return "";
  }
}

/** Exactly one store holds the token, so "remember" is never silently half-on. */
function writeStoredToken(value: string, remember: boolean) {
  try {
    const keep = remember ? window.localStorage : window.sessionStorage;
    const drop = remember ? window.sessionStorage : window.localStorage;
    keep.setItem(TOKEN_STORAGE_KEY, value);
    drop.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore storage errors (private mode, quota, disabled storage)
  }
}

function clearStoredToken() {
  try {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore
  }
}

async function loadBotSnapshot(activeToken: string, signal?: AbortSignal) {
  const [probe, stratList] = await Promise.all([
    botApi.status(activeToken || null, signal),
    api.listStrategies(signal).catch(() => null),
  ]);
  const canAccess = probe.authenticated || (!probe.auth_required && probe.insecure_local_allowed);
  if (!canAccess) {
    return { probe, stratList, bots: [] as BotRecord[], wallets: null as WalletsResponse | null };
  }
  const [bots, wallets] = await Promise.all([
    botApi.listBots(activeToken || null, signal),
    botApi.getWallets(activeToken || null, signal),
  ]);
  return { probe, stratList, bots, wallets };
}

function SummaryCard({
  title,
  children,
  tone = "neutral",
}: {
  title: string;
  children: React.ReactNode;
  tone?: "neutral" | "up" | "warn" | "down";
}) {
  const ring = {
    neutral: "border-line bg-panel",
    up: "border-up/25 bg-up/[0.05]",
    warn: "border-warn/30 bg-warn/[0.06]",
    down: "border-down/30 bg-down/[0.06]",
  }[tone];
  return (
    <div className={cn("panel-highlight rounded-xl border px-4 py-3.5", ring)}>
      <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-faint">{title}</p>
      <div className="mt-1.5">{children}</div>
    </div>
  );
}

/** Green once any live wallet is connected, amber while none are — never colour alone. */
function WalletDot({ connected }: { connected: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn("h-1.5 w-1.5 shrink-0 rounded-full", connected ? "bg-up" : "bg-warn")}
    />
  );
}

export function BotsPage({ initialStrategyId }: { initialStrategyId: string | null }) {
  const { user, authRevision, openAuthModal } = useAuth();
  const [token, setToken] = useState<string>(() => readStoredToken());
  const [tokenDraft, setTokenDraft] = useState<string>("");
  const [rememberDevice, setRememberDevice] = useState(true);
  const [status, setStatus] = useState<BotStatusProbe | null>(null);
  const [wallets, setWallets] = useState<WalletsResponse | null>(null);
  const [bots, setBots] = useState<BotRecord[]>([]);
  const [strategies, setStrategies] = useState<Strategy[]>(() => cachedStrategies() ?? []);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const [confirmKillAll, setConfirmKillAll] = useState(false);
  const [killingAll, setKillingAll] = useState(false);

  const [refreshNonce, setRefreshNonce] = useState(0);
  const [monitors, setMonitors] = useState<Record<string, BotMonitorResponse | null>>({});
  const [networkFilter, setNetworkFilter] = useState<NetworkFilter>("all");
  const [coinFilter, setCoinFilter] = useState<CoinFilter>("ALL");
  const [openPanel, setOpenPanel] = useState<PanelKey | null>(initialStrategyId ? "deploy" : null);
  const panelDecided = useRef(Boolean(initialStrategyId));

  const handleMonitor = useCallback((botId: string, monitor: BotMonitorResponse | null) => {
    setMonitors((prev) => (prev[botId] === monitor ? prev : { ...prev, [botId]: monitor }));
  }, []);

  const applySnapshot = useCallback(
    (snap: { probe: BotStatusProbe; stratList: Strategy[] | null; bots: BotRecord[]; wallets: WalletsResponse | null }) => {
      setStatus(snap.probe);
      if (snap.stratList) setStrategies(snap.stratList);
      setBots(snap.bots);
      setWallets(snap.wallets);
      setAuthError(null);
      setError(null);
      // With no bots yet the deploy panel is the whole point of the page; once bots exist the
      // running fleet takes center stage instead.
      if (!panelDecided.current) {
        panelDecided.current = true;
        if (snap.bots.length === 0) setOpenPanel("deploy");
      }
    },
    [],
  );

  const refresh = useCallback(
    async (activeToken: string, silent = false) => {
      if (!silent) setRefreshing(true);
      try {
        const snap = await loadBotSnapshot(activeToken);
        applySnapshot(snap);
        setRefreshNonce((n) => n + 1);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthError("Invalid bot access token. Check BOT_API_SECRET on your backend.");
        } else {
          setError(errorMessage(err, "Could not reach the bot API."));
        }
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [applySnapshot],
  );

  // `authRevision` is in the dependencies so signing in as an allowlisted admin unlocks this page
  // immediately — the session, not just BOT_API_SECRET, can authorise the bot API.
  useEffect(() => {
    const controller = new AbortController();
    loadBotSnapshot(token, controller.signal)
      .then((snap) => {
        if (!controller.signal.aborted) applySnapshot(snap);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 401) {
          setAuthError("Invalid bot access token. Check BOT_API_SECRET on your backend.");
        } else {
          setError(errorMessage(err, "Could not reach the bot API."));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [token, applySnapshot, authRevision]);

  // One 15s wave refreshes the fleet and every card's monitor together.
  const hasLiveWork = bots.some((b) => b.status === "running" || b.position_side);
  useEffect(() => {
    if (!hasLiveWork) return;
    const id = window.setInterval(() => {
      void refresh(token, true);
    }, REFRESH_MS);
    return () => window.clearInterval(id);
  }, [hasLiveWork, token, refresh]);

  const unlock = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = tokenDraft.trim();
    if (!cleaned) return;
    setAuthError(null);
    try {
      const probe = await botApi.status(cleaned);
      if (!probe.authenticated) {
        setAuthError("Token did not match BOT_API_SECRET on the server.");
        return;
      }
      writeStoredToken(cleaned, rememberDevice);
      setToken(cleaned);
      setTokenDraft("");
    } catch (err) {
      setAuthError(errorMessage(err, "Could not verify token."));
    }
  };

  const lock = () => {
    clearStoredToken();
    setToken("");
    setBots([]);
    setWallets(null);
    setMonitors({});
  };

  const handleKillAll = async () => {
    setKillingAll(true);
    setConfirmKillAll(false);
    setError(null);
    try {
      const res = await botApi.killAll(token || null);
      if (res.bots.length > 0) {
        const byId = new Map(res.bots.map((b) => [b.id, b]));
        setBots((prev) => prev.map((b) => byId.get(b.id) ?? b));
        setRefreshNonce((n) => n + 1);
      } else {
        await refresh(token, true);
      }
    } catch (err) {
      setError(errorMessage(err, "Kill-all failed."));
    } finally {
      setKillingAll(false);
    }
  };

  const unlocked = Boolean(status && (status.authenticated || (!status.auth_required && status.insecure_local_allowed)));
  const canUseLive = Boolean(status?.authenticated);
  const serverUnconfigured = Boolean(status && !status.auth_configured && !status.insecure_local_allowed);
  // Single shared Hyperliquid WebSocket feeding real-time marks for all 6 coins into every card.
  const { mids: liveMids, status: wsStatus } = useLiveMids(unlocked, 1_000);

  const counts = useMemo(
    () => ({
      all: bots.length,
      mainnet: bots.filter((b) => b.mode === "mainnet").length,
      testnet: bots.filter((b) => b.mode === "testnet").length,
      paper: bots.filter((b) => b.mode === "paper").length,
    }),
    [bots],
  );

  const activeCoins = useMemo(() => {
    const present = new Set<CoinSymbol>(bots.map((b) => coinOf(b.config)));
    return COINS.filter((c) => present.has(c.symbol));
  }, [bots]);

  const visibleBots = useMemo(
    () =>
      bots.filter((b) => {
        if (networkFilter !== "all" && b.mode !== networkFilter) return false;
        if (coinFilter !== "ALL" && coinOf(b.config) !== coinFilter) return false;
        return true;
      }),
    [bots, networkFilter, coinFilter],
  );

  const portfolio = useMemo(() => {
    let equity = 0;
    let totalPnl = 0;
    let unrealized = 0;
    let longs = 0;
    let shorts = 0;
    let flat = 0;
    let capital = 0;
    let needAttention = 0;
    let missedTrades = 0;
    let reporting = 0;
    let btcPrice: number | null = liveMids.BTC ?? null;

    for (const bot of visibleBots) {
      const monitor = monitors[bot.id] ?? null;
      const coin = coinOf(bot.config);
      const liveMark = liveMids[coin] ?? monitor?.progress.btc_price ?? null;
      capital += bot.capital_usd;
      if (monitor) {
        reporting += 1;
        const botUnrealized =
          bot.position_side && bot.entry_price && bot.position_size_btc > 0 && liveMark
            ? (bot.position_side === "long" ? liveMark - bot.entry_price : bot.entry_price - liveMark) *
              bot.position_size_btc
            : monitor.performance.unrealized_pnl_usd;
        const botTotalPnl = monitor.performance.realized_pnl_usd + botUnrealized;
        const baseCap = monitor.performance.capital_usd || bot.capital_usd;
        equity += baseCap + botTotalPnl;
        totalPnl += botTotalPnl;
        unrealized += botUnrealized;
        missedTrades += monitor.parity.missed_trades.length;
        if (monitor.health !== "healthy") needAttention += 1;
        if (btcPrice === null && coin === "BTC" && monitor.progress.btc_price) btcPrice = monitor.progress.btc_price;
      } else {
        equity += bot.mode === "paper" ? bot.paper_equity_usd || bot.capital_usd : bot.capital_usd;
        totalPnl += bot.realized_pnl_usd;
      }
      if (bot.position_side === "long") longs += 1;
      else if (bot.position_side === "short") shorts += 1;
      else flat += 1;
    }

    return {
      equity,
      totalPnl,
      unrealized,
      capital,
      longs,
      shorts,
      flat,
      needAttention,
      missedTrades,
      reporting,
      btcPrice,
      roi: capital > 0 ? (totalPnl / capital) * 100 : 0,
    };
  }, [visibleBots, monitors, liveMids]);

  const mainnetReady = Boolean(wallets?.mainnet.configured && canUseLive);
  const testnetReady = Boolean(wallets?.testnet.configured && canUseLive);
  const anyWalletConnected = Boolean(wallets?.mainnet.configured || wallets?.testnet.configured);
  const monitorTone = portfolio.needAttention > 0 || portfolio.missedTrades > 0 ? "down" : "up";
  // A bot can be flagged purely by missed trades, so floor the count at 1 rather than letting the
  // missed-trade total stand in for a bot count.
  const attentionCount = Math.max(portfolio.needAttention, 1);

  return (
    <div className="space-y-6">
      <section className="panel-highlight relative overflow-hidden rounded-2xl border border-line bg-panel px-5 py-5 sm:px-6">
        <div
          aria-hidden="true"
          className="bg-dot-matrix pointer-events-none absolute inset-0 opacity-45 [mask-image:radial-gradient(ellipse_75%_80%_at_80%_20%,#000_20%,transparent_80%)]"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-brand/[0.08] blur-3xl"
        />
        <div className="relative flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-soft/85">
              02 · Automated Execution
            </p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight text-fg sm:text-[28px]">
              Hyperliquid Trading Bots
            </h1>
            <p className="mt-1 text-sm text-muted">
              Deploy strategies across{" "}
              <span className="font-mono text-xs text-fg/90">BTC · ETH · SOL · DOGE · HYPE · XMR</span> perpetuals on
              Paper, Testnet, or Mainnet with real-time charts.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {status && (
              <>
                <span
                  title={`Background poll loop · store: ${status.storage_backend}`}
                  className={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 font-mono text-xs font-medium",
                    status.runner_alive ? "border-up/25 bg-up/[0.07] text-up" : "border-warn/30 bg-warn/[0.07] text-warn",
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn(
                      "h-1.5 w-1.5 rounded-full motion-reduce:animate-none",
                      status.runner_alive ? "animate-pulse bg-up" : "bg-warn",
                    )}
                  />
                  {status.runner_alive ? "Runner Active" : "Paused"}
                </span>
                {status.admin_unlocked && user && (
                  <span
                    title={`Unlocked by your allowlisted account (${user.email ?? user.display_name})`}
                    className="inline-flex h-7 max-w-[220px] items-center gap-1.5 rounded-lg border border-brand/30 bg-brand/[0.09] px-2.5 font-mono text-xs font-medium text-brand-soft"
                  >
                    <Icon name="shield" size={12} className="shrink-0" />
                    <span className="truncate">Admin · {user.display_name}</span>
                  </span>
                )}
                {/* Only meaningful when a BOT_API_SECRET is actually stored — an admin unlocked by
                    their session has no token to forget. */}
                {status.authenticated && Boolean(token) && (
                  <Button size="sm" variant="ghost" icon="lock" onClick={lock} title="Forget the stored token on this device">
                    Lock
                  </Button>
                )}
              </>
            )}
            <Button size="sm" variant="secondary" icon="refresh" loading={refreshing} onClick={() => void refresh(token)}>
              Refresh
            </Button>
            {unlocked && bots.some((b) => b.status === "running" || b.position_side) && (
              <Button
                size="sm"
                variant="danger"
                icon="power"
                loading={killingAll}
                onClick={() => setConfirmKillAll(true)}
              >
                Kill all
              </Button>
            )}
          </div>
        </div>
      </section>

      {confirmKillAll && (
        <Alert
          tone="error"
          title="Emergency Kill Switch — flatten every active bot?"
          action={
            <div className="flex items-center gap-2">
              <Button size="xs" variant="ghost" onClick={() => setConfirmKillAll(false)}>
                Cancel
              </Button>
              <Button size="xs" variant="danger" icon="power" loading={killingAll} onClick={handleKillAll}>
                Confirm Kill All
              </Button>
            </div>
          }
        >
          This immediately closes every open BTC position across all bots, cancels resting trigger orders, and stops
          polling.
        </Alert>
      )}

      {error && <Alert tone="error">{error}</Alert>}

      {loading ? (
        <div className="flex items-center gap-2 py-8 text-sm text-muted">
          <Spinner size={16} /> Checking bot runner status…
        </div>
      ) : serverUnconfigured ? (
        <Alert tone="warn" title="Trading bot controls are locked on the server (fail-closed)">
          <p>
            To protect real funds on a publicly reachable API, set{" "}
            <code className="rounded bg-raised px-1 py-0.5 text-xs">BOT_API_SECRET</code> in your backend{" "}
            <code className="rounded bg-raised px-1 py-0.5 text-xs">.env</code> (or{" "}
            <code className="rounded bg-raised px-1 py-0.5 text-xs">deploy/vps/api.env</code>) and restart the API.
          </p>
          <p className="mt-1.5 text-xs text-muted">
            For local paper-only testing without a secret, set{" "}
            <code className="rounded bg-raised px-1 py-0.5 text-xs">BOT_ALLOW_LOCAL_INSECURE=true</code> locally (never
            on the VPS).
          </p>
        </Alert>
      ) : !unlocked ? (
        <Card className="max-w-lg p-5">
          <div className="flex items-center gap-2 text-sm font-semibold text-fg">
            <Icon name="lock" size={16} className="text-brand-soft" />
            Unlock bot controls
          </div>
          <p className="mt-1 text-xs text-muted">
            Enter your server&apos;s <code className="rounded bg-raised px-1 py-0.5">BOT_API_SECRET</code>.{" "}
            {rememberDevice
              ? "Kept on this device until you click Lock."
              : "Kept only for this browser tab session."}
          </p>
          <form onSubmit={unlock} className="mt-3 space-y-2.5">
            <div className="flex gap-2">
              <TextInput
                type="password"
                name="bot-api-secret"
                value={tokenDraft}
                onChange={(e) => setTokenDraft(e.target.value)}
                placeholder="Paste BOT_API_SECRET…"
                autoComplete="current-password"
                aria-label="Bot API secret"
                spellCheck={false}
                className="flex-1"
              />
              <Button type="submit" size="sm" variant="primary" icon="lock">
                Unlock
              </Button>
            </div>
            <label className="flex w-fit cursor-pointer items-center gap-2 text-xs text-muted">
              <input
                type="checkbox"
                checked={rememberDevice}
                onChange={(e) => setRememberDevice(e.target.checked)}
                className="h-3.5 w-3.5 cursor-pointer accent-brand"
              />
              Remember on this device
            </label>
          </form>
          {authError && <p className="mt-2 text-xs text-down">{authError}</p>}

          {/* The second way in: an account on AUTH_ADMIN_EMAILS / AUTH_ADMIN_WALLETS unlocks this
              page from its session, with no shared secret to paste. */}
          {!user ? (
            <div className="mt-4 border-t border-line pt-3.5">
              <p className="text-xs text-muted">Have an admin account?</p>
              <Button size="sm" variant="secondary" icon="user" className="mt-2" onClick={openAuthModal}>
                Sign in with Wallet or Google
              </Button>
            </div>
          ) : (
            !user.is_admin && (
              <p className="mt-4 border-t border-line pt-3.5 text-[11px] leading-5 text-faint">
                Signed in as <span className="font-medium text-muted">{user.display_name}</span> (not in{" "}
                <span className="font-mono">AUTH_ADMIN_EMAILS</span> /{" "}
                <span className="font-mono">AUTH_ADMIN_WALLETS</span>). Unlock with{" "}
                <code className="rounded bg-raised px-1 py-0.5">BOT_API_SECRET</code> above, or ask the operator to
                allowlist this account.
              </p>
            )
          )}
        </Card>
      ) : (
        <div className="space-y-6">
          {bots.length > 0 && (
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <SummaryCard title="Portfolio Equity &amp; P&L">
                <p className="font-mono text-xl font-semibold tabular-nums text-fg">{formatUsd(portfolio.equity)}</p>
                <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs tabular-nums">
                  <span
                    className={cn(
                      "font-semibold",
                      portfolio.totalPnl > 0 ? "text-up" : portfolio.totalPnl < 0 ? "text-down" : "text-muted",
                    )}
                  >
                    {formatSignedUsd(portfolio.totalPnl)}
                  </span>
                  <Badge tone={portfolio.roi > 0 ? "up" : portfolio.roi < 0 ? "down" : "neutral"}>
                    {formatPct(portfolio.roi, { digits: 2 })}
                  </Badge>
                  {portfolio.unrealized !== 0 && (
                    <span className="text-muted">
                      incl.{" "}
                      <span className={portfolio.unrealized > 0 ? "text-up" : "text-down"}>
                        {formatSignedUsd(portfolio.unrealized)}
                      </span>{" "}
                      open
                    </span>
                  )}
                </div>
              </SummaryCard>

              <SummaryCard title="Live Markets &amp; Active Exposure">
                <div className="flex items-baseline gap-2">
                  <p className="font-mono text-xl font-semibold tabular-nums text-fg">
                    {portfolio.btcPrice ? `$${formatPrice(portfolio.btcPrice)}` : "—"}
                  </p>
                  <span className="font-mono text-[11px] text-faint">
                    BTC {wsStatus === "live" ? "· WS live" : ""}
                  </span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  <Badge tone="buy">{portfolio.longs} Long</Badge>
                  <Badge tone="short">{portfolio.shorts} Short</Badge>
                  <Badge tone="neutral">{portfolio.flat} Flat</Badge>
                </div>
              </SummaryCard>

              <SummaryCard title="Execution Monitor" tone={monitorTone}>
                <p
                  className={cn(
                    "text-[15px] font-semibold",
                    monitorTone === "up" ? "text-up" : "text-down",
                  )}
                >
                  {monitorTone === "up" ? (
                    <>
                      All Bots Synced <Icon name="check" size={13} className="inline" />
                    </>
                  ) : (
                    `${attentionCount} Bot${attentionCount === 1 ? "" : "s"} Need Attention`
                  )}
                </p>
                <p className="mt-1 text-xs tabular-nums text-muted">
                  {portfolio.missedTrades === 0 ? "0 missed trades" : `${portfolio.missedTrades} missed trades`}
                  <span className="text-faint">
                    {" "}
                    · {portfolio.reporting}/{visibleBots.length} reporting
                  </span>
                </p>
              </SummaryCard>
            </div>
          )}

          {bots.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <Segmented
                  label="Filter bots by network"
                  value={networkFilter}
                  onChange={setNetworkFilter}
                  options={[
                    { value: "all", label: `All (${counts.all})` },
                    { value: "mainnet", label: `Mainnet (${counts.mainnet})` },
                    { value: "testnet", label: `Testnet (${counts.testnet})` },
                    { value: "paper", label: `Paper (${counts.paper})` },
                  ]}
                  className="flex-wrap"
                />
                {activeCoins.length > 1 && (
                  <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter bots by coin">
                    <button
                      type="button"
                      onClick={() => setCoinFilter("ALL")}
                      className={cn(
                        "h-7 cursor-pointer rounded-md border px-2 font-mono text-xs transition-colors",
                        coinFilter === "ALL"
                          ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                          : "border-line bg-panel text-muted hover:text-fg",
                      )}
                    >
                      All coins
                    </button>
                    {activeCoins.map((c) => (
                      <button
                        key={c.symbol}
                        type="button"
                        onClick={() => setCoinFilter(c.symbol)}
                        className={cn(
                          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2 font-mono text-xs transition-colors",
                          coinFilter === c.symbol
                            ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                            : "border-line bg-panel text-muted hover:text-fg",
                        )}
                      >
                        <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
                        {c.symbol}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant={openPanel === "deploy" ? "primary" : "secondary"}
                  icon="plus"
                  aria-expanded={openPanel === "deploy"}
                  onClick={() => setOpenPanel(openPanel === "deploy" ? null : "deploy")}
                >
                  Deploy Bot
                </Button>
                <Button
                  size="sm"
                  variant={openPanel === "news" ? "primary" : "secondary"}
                  icon="news"
                  aria-expanded={openPanel === "news"}
                  onClick={() => setOpenPanel(openPanel === "news" ? null : "news")}
                >
                  News Pulse
                </Button>
                <Button
                  size="sm"
                  variant={openPanel === "wallets" ? "primary" : "secondary"}
                  icon="shield"
                  aria-expanded={openPanel === "wallets"}
                  onClick={() => setOpenPanel(openPanel === "wallets" ? null : "wallets")}
                  title={anyWalletConnected ? "A live Hyperliquid wallet is connected" : "No live wallet connected yet"}
                >
                  API Wallets
                  <WalletDot connected={anyWalletConnected} />
                </Button>
              </div>
            </div>
          )}

          {openPanel === "news" && (
            <LiveNewsPulse initialCoin={coinFilter} compact />
          )}

          {(openPanel === "wallets" || bots.length === 0) && (
            <WalletPanel
              token={token || null}
              wallets={wallets}
              canConfigureLive={canUseLive}
              onUpdated={(w) => setWallets(w)}
            />
          )}

          {(openPanel === "deploy" || bots.length === 0) && (
            <CreateBotPanel
              token={token || null}
              strategies={strategies}
              initialStrategyId={initialStrategyId}
              wallets={wallets}
              canUseLive={canUseLive}
              onCreated={(created) => {
                setBots((prev) => [created, ...prev]);
                setOpenPanel(null);
              }}
            />
          )}

          <section className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-muted">
                Active &amp; saved bots ({visibleBots.length}
                {networkFilter !== "all" ? ` of ${bots.length}` : ""})
              </h2>
              {hasLiveWork && <span className="text-xs text-faint">Auto-refreshing every 15s</span>}
            </div>

            {bots.length === 0 ? (
              <div className="rounded-xl border border-dashed border-line px-4 py-8 text-center text-sm text-faint">
                No trading bots yet. Pick a strategy above and click <strong>Create &amp; Start Bot</strong> to launch
                your first Paper or Hyperliquid bot.
              </div>
            ) : visibleBots.length === 0 ? (
              <div className="rounded-xl border border-dashed border-line px-4 py-8 text-center text-sm text-faint">
                No {networkFilter} bots. Clear the filter to see all {bots.length}.
              </div>
            ) : (
              <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-2">
                {visibleBots.map((bot) => (
                  <BotCard
                    key={bot.id}
                    bot={bot}
                    token={token || null}
                    refreshNonce={refreshNonce}
                    livePrice={liveMids[coinOf(bot.config)] ?? null}
                    mainnetReady={mainnetReady}
                    testnetReady={testnetReady}
                    onChanged={(updated) =>
                      setBots((prev) => prev.map((item) => (item.id === updated.id ? updated : item)))
                    }
                    onDeleted={(id) => setBots((prev) => prev.filter((item) => item.id !== id))}
                    onMonitor={handleMonitor}
                  />
                ))}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
