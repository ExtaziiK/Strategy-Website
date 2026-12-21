"use client";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, Spinner } from "@/components/ui/misc";
import { ApiError, api, botApi } from "@/lib/api";
import type { BotRecord, BotStatusProbe, WalletsResponse } from "@/lib/bot-types";
import { errorMessage } from "@/lib/format";
import { cachedStrategies } from "@/lib/store";
import type { Strategy } from "@/lib/types";
import { BotCard } from "./BotCard";
import { CreateBotPanel } from "./CreateBotPanel";
import { WalletPanel } from "./WalletPanel";

const TOKEN_STORAGE_KEY = "btc-backtester.bot-token";

function readStoredToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY) ?? "";
  } catch {
    return "";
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

export function BotsPage({ initialStrategyId }: { initialStrategyId: string | null }) {
  const [token, setToken] = useState<string>(() => readStoredToken());
  const [tokenDraft, setTokenDraft] = useState<string>("");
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

  const applySnapshot = useCallback(
    (snap: { probe: BotStatusProbe; stratList: Strategy[] | null; bots: BotRecord[]; wallets: WalletsResponse | null }) => {
      setStatus(snap.probe);
      if (snap.stratList) setStrategies(snap.stratList);
      setBots(snap.bots);
      setWallets(snap.wallets);
      setAuthError(null);
      setError(null);
    },
    [],
  );

  const refresh = useCallback(
    async (activeToken: string, silent = false) => {
      if (!silent) setRefreshing(true);
      try {
        const snap = await loadBotSnapshot(activeToken);
        applySnapshot(snap);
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
  }, [token, applySnapshot]);

  // Poll live bot state every 10s while at least one bot is running.
  const hasRunning = bots.some((b) => b.status === "running");
  useEffect(() => {
    if (!hasRunning) return;
    const id = window.setInterval(() => {
      void refresh(token, true);
    }, 10_000);
    return () => window.clearInterval(id);
  }, [hasRunning, token, refresh]);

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
      try {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, cleaned);
      } catch {
        // ignore storage errors
      }
      setToken(cleaned);
      setTokenDraft("");
    } catch (err) {
      setAuthError(errorMessage(err, "Could not verify token."));
    }
  };

  const lock = () => {
    try {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // ignore
    }
    setToken("");
    setBots([]);
    setWallets(null);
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

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Hyperliquid Trading Bots</h1>
          <p className="mt-1 text-sm text-muted">
            Deploy saved strategies as automated BTC perpetual bots on Paper, Hyperliquid Testnet, or Mainnet.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {status && (
            <>
              <Badge tone={status.runner_alive ? "up" : "warn"}>
                Runner: {status.runner_alive ? "Active" : "Paused"}
              </Badge>
              <Badge tone="neutral">Store: {status.storage_backend}</Badge>
              {status.authenticated && (
                <Button size="xs" variant="ghost" icon="lock" onClick={lock}>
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
            Enter your server&apos;s <code className="rounded bg-raised px-1 py-0.5">BOT_API_SECRET</code>. Stored only
            for this browser tab session.
          </p>
          <form onSubmit={unlock} className="mt-3 flex gap-2">
            <TextInput
              type="password"
              value={tokenDraft}
              onChange={(e) => setTokenDraft(e.target.value)}
              placeholder="Paste BOT_API_SECRET…"
              autoComplete="off"
              className="flex-1"
            />
            <Button type="submit" size="sm" variant="primary" icon="lock">
              Unlock
            </Button>
          </form>
          {authError && <p className="mt-2 text-xs text-down">{authError}</p>}
        </Card>
      ) : (
        <div className="space-y-6">
          <WalletPanel
            token={token || null}
            wallets={wallets}
            canConfigureLive={canUseLive}
            onUpdated={(w) => setWallets(w)}
          />

          <CreateBotPanel
            token={token || null}
            strategies={strategies}
            initialStrategyId={initialStrategyId}
            wallets={wallets}
            canUseLive={canUseLive}
            onCreated={(created) => setBots((prev) => [created, ...prev])}
          />

          <section className="space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-muted">
                Active &amp; saved bots ({bots.length})
              </h2>
              {hasRunning && (
                <span className="text-xs text-faint">Auto-refreshing every 10s</span>
              )}
            </div>

            {bots.length === 0 ? (
              <div className="rounded-xl border border-dashed border-line px-4 py-8 text-center text-sm text-faint">
                No trading bots yet. Pick a strategy above and click <strong>Create &amp; Start Bot</strong> to launch
                your first Paper or Hyperliquid bot.
              </div>
            ) : (
              <div className="grid gap-4 xl:grid-cols-2">
                {bots.map((bot) => (
                  <BotCard
                    key={bot.id}
                    bot={bot}
                    token={token || null}
                    onChanged={(updated) =>
                      setBots((prev) => prev.map((item) => (item.id === updated.id ? updated : item)))
                    }
                    onDeleted={(id) => setBots((prev) => prev.filter((item) => item.id !== id))}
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
