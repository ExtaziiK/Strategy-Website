"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Card, Spinner } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { ApiError, api, botApi } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type {
  AccountSnapshot,
  BotMonitorResponse,
  BotRecord,
  BotStatusProbe,
  HyperliquidNetwork,
  WalletsResponse,
} from "@/lib/bot-types";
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
type VenueAccounts = Partial<Record<HyperliquidNetwork, AccountSnapshot>>;

const LIVE_NETWORKS: readonly HyperliquidNetwork[] = ["mainnet", "testnet"];
const VENUE_LABEL: Record<HyperliquidNetwork, string> = { mainnet: "HL Mainnet", testnet: "Testnet" };

const NETWORK_OPTIONS: { value: NetworkFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "mainnet", label: "Mainnet" },
  { value: "testnet", label: "Testnet" },
  { value: "paper", label: "Paper" },
];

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

/** One cell of the fleet summary strip: a sentence-case label, a headline figure, a context line. */
function SummaryCell({
  label,
  value,
  valueClassName,
  children,
}: {
  label: string;
  value: React.ReactNode;
  valueClassName?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="min-w-0 bg-panel px-4 py-3">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className={cn("mt-1 font-mono text-xl font-semibold leading-7 tabular-nums text-fg", valueClassName)}>
        {value}
      </dd>
      {children && (
        <dd className="mt-1 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-xs tabular-nums text-muted">
          {children}
        </dd>
      )}
    </div>
  );
}

/** Up/down colour for a signed figure; `zero` is the class used when it is exactly flat. */
function signTone(value: number, zero = "text-muted"): string {
  return value > 0 ? "text-up" : value < 0 ? "text-down" : zero;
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
  // Live Hyperliquid account per connected network, re-read on every poll wave.
  const [venueAccounts, setVenueAccounts] = useState<VenueAccounts>({});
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
  // Stable handlers, so the memoised cards and panels skip the once-a-second live-price re-render.
  const handleBotChanged = useCallback((updated: BotRecord) => {
    setBots((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
  }, []);
  const handleBotDeleted = useCallback((id: string) => {
    setBots((prev) => prev.filter((item) => item.id !== id));
  }, []);
  const handleBotCreated = useCallback((created: BotRecord) => {
    setBots((prev) => [created, ...prev]);
    setOpenPanel(null);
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
    setVenueAccounts({});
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

  // The wallet endpoints refuse a caller without a verified secret/admin session (503), so only an
  // operator who can trade live polls them.
  const venueEnabled = unlocked && canUseLive;
  const mainnetConfigured = Boolean(wallets?.mainnet.configured);
  const testnetConfigured = Boolean(wallets?.testnet.configured);

  // Initial load, then once per poll wave (`refreshNonce`): one read-only snapshot per connected
  // wallet. A failed read keeps the last good figure, so a transient Hyperliquid error neither
  // breaks the page nor blanks the balance.
  useEffect(() => {
    if (!venueEnabled) return;
    const networks = LIVE_NETWORKS.filter((net) => (net === "mainnet" ? mainnetConfigured : testnetConfigured));
    if (networks.length === 0) return;
    let cancelled = false;
    void Promise.allSettled(networks.map((net) => botApi.testWallet(token || null, net))).then((results) => {
      if (cancelled) return;
      // Rebuilt from the wallets still connected, so a removed wallet's balance is dropped too.
      setVenueAccounts((prev) => {
        const next: VenueAccounts = {};
        networks.forEach((net, i) => {
          const result = results[i];
          const snap = result.status === "fulfilled" ? result.value : prev[net];
          if (snap) next[net] = snap;
        });
        return next;
      });
    });
    return () => {
      cancelled = true;
    };
  }, [venueEnabled, token, mainnetConfigured, testnetConfigured, refreshNonce]);

  // Reads are gated on the current wallet list too, so a just-removed wallet never lingers. The
  // stored objects pass through untouched: the memoised cards only re-render when a fetch lands.
  const mainnetVenue = venueEnabled && mainnetConfigured ? venueAccounts.mainnet ?? null : null;
  const testnetVenue = venueEnabled && testnetConfigured ? venueAccounts.testnet ?? null : null;
  const venueLines = (
    [
      ["mainnet", mainnetVenue],
      ["testnet", testnetVenue],
    ] as const
  ).filter((entry): entry is readonly [HyperliquidNetwork, AccountSnapshot] => entry[1] !== null);

  const counts = useMemo(
    () => ({
      all: bots.length,
      mainnet: bots.filter((b) => b.mode === "mainnet").length,
      testnet: bots.filter((b) => b.mode === "testnet").length,
      paper: bots.filter((b) => b.mode === "paper").length,
    }),
    [bots],
  );

  // Only coins that have bots get a filter, plus the active one so a stale filter can always be cleared.
  const coinOptions = useMemo(() => {
    const present = new Set<CoinSymbol>(bots.map((b) => coinOf(b.config)));
    return [
      { value: "ALL" as CoinFilter, label: "All coins" },
      ...COINS.filter((c) => present.has(c.symbol) || coinFilter === c.symbol).map((c) => ({
        value: c.symbol as CoinFilter,
        label: (
          <>
            <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
            <span className="font-mono">{c.symbol}</span>
          </>
        ),
      })),
    ];
  }, [bots, coinFilter]);

  const visibleBots = useMemo(
    () =>
      bots.filter((b) => {
        if (networkFilter !== "all" && b.mode !== networkFilter) return false;
        if (coinFilter !== "ALL" && coinOf(b.config) !== coinFilter) return false;
        return true;
      }),
    [bots, networkFilter, coinFilter],
  );

  const filtered = networkFilter !== "all" || coinFilter !== "ALL";
  const clearFilters = () => {
    setNetworkFilter("all");
    setCoinFilter("ALL");
  };

  const portfolio = useMemo(() => {
    let equity = 0;
    let totalPnl = 0;
    let unrealized = 0;
    let longs = 0;
    let shorts = 0;
    let flat = 0;
    let running = 0;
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
      if (bot.status === "running") running += 1;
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
      running,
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
      <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
        <div className="min-w-0">
          <h1 className="flex items-baseline gap-2.5 text-2xl font-semibold text-fg">
            Trading bots
            {unlocked && bots.length > 0 && (
              <span className="font-mono text-sm font-normal tabular-nums text-faint">{bots.length}</span>
            )}
          </h1>
          <p className="mt-1 text-sm text-muted">
            Run strategies on Hyperliquid perpetuals in paper, testnet or mainnet mode, with live charts and an
            execution monitor.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {status && (
            <>
              <span
                title={`Background poll loop · store: ${status.storage_backend}`}
                className={cn(
                  "inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium",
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
                {status.runner_alive ? "Runner active" : "Runner paused"}
              </span>
              {status.admin_unlocked && user && (
                <span
                  title={`Unlocked by your allowlisted account (${user.email ?? user.display_name})`}
                  className="inline-flex h-8 max-w-[220px] items-center gap-1.5 rounded-md border border-line bg-raised px-2.5 text-xs font-medium text-muted"
                >
                  <Icon name="shield" size={12} className="shrink-0 text-brand-soft" />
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
      </header>

      {confirmKillAll && (
        <Alert
          tone="error"
          title="Emergency kill switch: flatten every active bot?"
          action={
            <div className="flex items-center gap-2">
              <Button size="xs" variant="ghost" onClick={() => setConfirmKillAll(false)}>
                Cancel
              </Button>
              <Button size="xs" variant="danger" icon="power" loading={killingAll} onClick={handleKillAll}>
                Confirm kill all
              </Button>
            </div>
          }
        >
          This immediately closes every open position across all bots, cancels resting trigger orders, and stops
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
              <Button type="submit" variant="primary" icon="lock">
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
                Sign in with wallet or Google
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
            <dl
              aria-label="Fleet summary"
              className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line lg:grid-cols-4"
            >
              <SummaryCell
                label="Active bots"
                value={
                  <>
                    {portfolio.running}
                    <span className="text-sm font-normal text-faint"> / {visibleBots.length}</span>
                  </>
                }
              >
                <span className="text-buy">{portfolio.longs} long</span>
                <span className="text-faint">·</span>
                <span className="text-short">{portfolio.shorts} short</span>
                <span className="text-faint">·</span>
                <span>{portfolio.flat} flat</span>
              </SummaryCell>

              <SummaryCell
                label="Total P&L"
                value={formatSignedUsd(portfolio.totalPnl)}
                valueClassName={signTone(portfolio.totalPnl, "text-fg")}
              >
                <span className={signTone(portfolio.roi)}>{formatPct(portfolio.roi, { digits: 2 })} ROI</span>
                {portfolio.unrealized !== 0 && (
                  <>
                    <span className="text-faint">·</span>
                    <span>
                      incl. <span className={signTone(portfolio.unrealized)}>{formatSignedUsd(portfolio.unrealized)}</span>{" "}
                      open
                    </span>
                  </>
                )}
              </SummaryCell>

              <SummaryCell label="Live equity" value={formatUsd(portfolio.equity)}>
                <span>on {formatUsd(portfolio.capital, 0)} capital</span>
                {portfolio.btcPrice ? (
                  <>
                    <span className="text-faint">·</span>
                    <span>
                      BTC <span className="text-fg">${formatPrice(portfolio.btcPrice)}</span>
                    </span>
                  </>
                ) : null}
                {wsStatus === "live" && (
                  <span className="inline-flex items-center gap-1 text-up" title="Marked to the live Hyperliquid feed">
                    <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-up" />
                    Live
                  </span>
                )}
                {venueLines.length > 0 && (
                  <span className="flex basis-full flex-wrap items-baseline gap-x-3 gap-y-0.5 font-mono">
                    {venueLines.map(([net, snap]) => (
                      <span
                        key={net}
                        title={`Hyperliquid ${net} account equity: ${formatUsd(snap.account_value_usd)} · Withdrawable: ${formatUsd(snap.withdrawable_usd)}`}
                      >
                        <span className="font-sans text-faint">{VENUE_LABEL[net]}</span>{" "}
                        <span className="text-fg">{formatUsd(snap.account_value_usd)}</span>
                      </span>
                    ))}
                  </span>
                )}
              </SummaryCell>

              <SummaryCell
                label="Alerts"
                value={monitorTone === "up" ? 0 : attentionCount}
                valueClassName={monitorTone === "up" ? "text-up" : "text-down"}
              >
                <span className={monitorTone === "up" ? undefined : "text-down"}>
                  {monitorTone === "up"
                    ? "All bots synced"
                    : `bot${attentionCount === 1 ? "" : "s"} need${attentionCount === 1 ? "s" : ""} attention`}
                </span>
                <span className="text-faint">·</span>
                <span>
                  {portfolio.missedTrades} missed trade{portfolio.missedTrades === 1 ? "" : "s"}
                </span>
                <span className="text-faint">·</span>
                <span>
                  {portfolio.reporting}/{visibleBots.length} reporting
                </span>
              </SummaryCell>
            </dl>
          )}

          {bots.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                label="Filter bots by network"
                value={networkFilter}
                onChange={setNetworkFilter}
                options={NETWORK_OPTIONS.map((o) => ({
                  value: o.value,
                  label: (
                    <>
                      {o.label} <span className="font-mono tabular-nums text-faint">{counts[o.value]}</span>
                    </>
                  ),
                }))}
                className="max-w-full overflow-x-auto"
              />
              {(coinOptions.length > 2 || coinFilter !== "ALL") && (
                <Segmented
                  label="Filter bots by coin"
                  value={coinFilter}
                  onChange={setCoinFilter}
                  options={coinOptions}
                  className="max-w-full overflow-x-auto"
                />
              )}
              <div className="ml-auto flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant={openPanel === "deploy" ? "primary" : "secondary"}
                  icon="plus"
                  aria-expanded={openPanel === "deploy"}
                  onClick={() => setOpenPanel(openPanel === "deploy" ? null : "deploy")}
                >
                  Deploy bot
                </Button>
                <Button
                  size="sm"
                  variant={openPanel === "news" ? "primary" : "secondary"}
                  icon="news"
                  aria-expanded={openPanel === "news"}
                  onClick={() => setOpenPanel(openPanel === "news" ? null : "news")}
                >
                  News pulse
                </Button>
                <Button
                  size="sm"
                  variant={openPanel === "wallets" ? "primary" : "secondary"}
                  icon="shield"
                  aria-expanded={openPanel === "wallets"}
                  onClick={() => setOpenPanel(openPanel === "wallets" ? null : "wallets")}
                  title={anyWalletConnected ? "A live Hyperliquid wallet is connected" : "No live wallet connected yet"}
                >
                  API wallets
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
              onUpdated={setWallets}
            />
          )}

          {(openPanel === "deploy" || bots.length === 0) && (
            <CreateBotPanel
              token={token || null}
              strategies={strategies}
              initialStrategyId={initialStrategyId}
              wallets={wallets}
              canUseLive={canUseLive}
              onCreated={handleBotCreated}
            />
          )}

          <section className="space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
              <h2 className="flex items-baseline gap-2 text-sm font-semibold text-fg">
                Bots
                <span className="font-mono text-xs font-normal tabular-nums text-faint">
                  {filtered ? `${visibleBots.length} of ${bots.length}` : bots.length}
                </span>
              </h2>
              {hasLiveWork && <span className="text-xs text-faint">Auto-refreshing every 15s</span>}
            </div>

            {bots.length === 0 ? (
              <div className="rounded-lg border border-dashed border-line px-4 py-8 text-center text-sm text-muted">
                No trading bots yet. Pick a strategy above and click <strong className="font-medium text-fg">Create &amp; start</strong>{" "}
                to launch your first paper or Hyperliquid bot.
              </div>
            ) : visibleBots.length === 0 ? (
              <div className="rounded-lg border border-line bg-panel px-6 py-10 text-center">
                <p className="text-sm font-medium text-fg">No bots match these filters</p>
                <p className="mt-1 text-sm text-muted">All {bots.length} bots are hidden by the network or coin filter.</p>
                <Button size="sm" className="mt-4" onClick={clearFilters}>
                  Clear filters
                </Button>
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
                    venueAccount={bot.mode === "mainnet" ? mainnetVenue : bot.mode === "testnet" ? testnetVenue : null}
                    onChanged={handleBotChanged}
                    onDeleted={handleBotDeleted}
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
