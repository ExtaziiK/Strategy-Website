"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { Button, ButtonLink } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, CoinBadge, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { COINS, coinOf, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatPct, timeframeLabel } from "@/lib/format";
import { describeRules, directionBadge, directionOf } from "@/lib/rules";
import { cachedStrategies, forgetStrategy, rememberStrategies } from "@/lib/store";
import { TEMPLATES } from "@/lib/templates";
import type { Strategy } from "@/lib/types";
import { StrategyCard } from "./StrategyCard";

type Sort = "recent" | "return" | "name";
type CoinFilter = "ALL" | CoinSymbol;

function sortStrategies(items: Strategy[], sort: Sort): Strategy[] {
  const out = [...items];
  if (sort === "name") out.sort((a, b) => a.name.localeCompare(b.name));
  if (sort === "return") out.sort((a, b) => (b.last_result?.roi_pct ?? -Infinity) - (a.last_result?.roi_pct ?? -Infinity));
  return out;
}

function Templates() {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {TEMPLATES.map((t) => {
        const dir = directionOf(t.config);
        const side = directionBadge(t.config);
        const buy = describeRules(t.config.buy_rules);
        const short = describeRules(t.config.short_rules ?? [], t.config.short_logic);
        return (
          <Link
            key={t.key}
            href={`/strategy/new?template=${t.key}`}
            className="panel-highlight group rounded-xl border border-line bg-panel p-4 transition-all hover:border-brand/45 hover:bg-raised/60 focus-visible:outline-2 focus-visible:outline-brand"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-fg">{t.name}</h3>
              <span className="flex shrink-0 items-center gap-1.5">
                {side && <Badge tone="short">{side}</Badge>}
                <span className="font-mono text-[11px] text-faint">{timeframeLabel(t.config.timeframe)}</span>
              </span>
            </div>
            <p className="mt-1 text-xs leading-5 text-muted">{t.description}</p>
            {dir !== "short" && (
              <p className="mt-3 truncate text-[11px] text-faint" title={buy}>
                <span className="font-medium text-buy">Buy</span> {buy}
              </p>
            )}
            {dir !== "long" && (
              <p className={cn("truncate text-[11px] text-faint", dir === "short" ? "mt-3" : "mt-1")} title={short}>
                <span className="font-medium text-short">Short</span> {short}
              </p>
            )}
            <span className="mt-3 inline-flex items-center gap-1 text-xs font-medium text-brand-soft">
              Use template <Icon name="arrowRight" size={12} className="transition-transform group-hover:translate-x-0.5" />
            </span>
          </Link>
        );
      })}
    </div>
  );
}

export default function Dashboard() {
  const { user, loading: authLoading, authRevision, openAuthModal } = useAuth();
  const [strategies, setStrategies] = useState<Strategy[] | null>(() => cachedStrategies());
  const [error, setError] = useState<string | null>(null);
  const [sort, setSort] = useState<Sort>("recent");
  const [coinFilter, setCoinFilter] = useState<CoinFilter>("ALL");
  const [attempt, setAttempt] = useState(0);

  // `authRevision` changes whenever *whose* strategies these are changes, so the list refetches
  // under the new scope instead of showing the previous session's rows.
  useEffect(() => {
    const controller = new AbortController();
    api.listStrategies(controller.signal).then(
      (items) => {
        rememberStrategies(items);
        setStrategies(items);
        setError(null);
      },
      (err) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Could not load strategies."));
      },
    );
    return () => controller.abort();
  }, [attempt, authRevision]);

  const coinCounts = useMemo(() => {
    const map: Record<string, number> = { ALL: strategies?.length ?? 0 };
    for (const c of COINS) map[c.symbol] = 0;
    for (const s of strategies ?? []) {
      const sym = coinOf(s.config);
      map[sym] = (map[sym] ?? 0) + 1;
    }
    return map;
  }, [strategies]);

  const sorted = useMemo(() => {
    if (!strategies) return [];
    const filtered = coinFilter === "ALL" ? strategies : strategies.filter((s) => coinOf(s.config) === coinFilter);
    return sortStrategies(filtered, sort);
  }, [strategies, coinFilter, sort]);

  const bestRoi = useMemo(() => {
    if (!strategies || strategies.length === 0) return null;
    let best: number | null = null;
    for (const s of strategies) {
      const roi = s.last_result?.roi_pct;
      if (typeof roi === "number" && (best === null || roi > best)) best = roi;
    }
    return best;
  }, [strategies]);

  const remove = async (id: string) => {
    await api.deleteStrategy(id);
    forgetStrategy(id);
    setStrategies((items) => items?.filter((s) => s.id !== id) ?? null);
  };

  const loading = strategies === null && !error;
  const empty = strategies !== null && strategies.length === 0;

  return (
    <div className="space-y-6">
      {/* Intel.trade / Hyperliquid-inspired obsidian-emerald header banner */}
      <section className="panel-highlight relative overflow-hidden rounded-2xl border border-line bg-panel px-5 py-5 sm:px-6 sm:py-6">
        <div
          aria-hidden="true"
          className="bg-dot-matrix pointer-events-none absolute inset-0 opacity-45 [mask-image:radial-gradient(ellipse_75%_80%_at_80%_20%,#000_20%,transparent_80%)]"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-brand/[0.08] blur-3xl"
        />

        <div className="relative flex flex-wrap items-end justify-between gap-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-soft/85">
                01 · Strategy Terminal
              </p>
              {user ? (
                <span
                  title="Saved strategies are private to this account"
                  className="inline-flex h-5 max-w-full items-center gap-1.5 rounded-md border border-brand/25 bg-brand/[0.07] px-1.5 text-[11px] font-medium text-brand-soft"
                >
                  <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
                  <span className="truncate">Signed in as {user.display_name}</span>
                </span>
              ) : (
                !authLoading && (
                  <button
                    type="button"
                    onClick={openAuthModal}
                    className="cursor-pointer rounded text-[11px] font-medium text-faint underline decoration-dotted underline-offset-4 transition-colors hover:text-brand-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
                  >
                    Sign in to keep private strategies
                  </button>
                )
              )}
            </div>
            <h1 className="mt-1 flex flex-wrap items-baseline gap-2.5 text-2xl font-semibold tracking-tight text-fg sm:text-[28px]">
              <span>Strategies</span>
              {strategies && strategies.length > 0 && (
                <span className="font-mono text-sm font-medium text-faint">({strategies.length})</span>
              )}
            </h1>
            <p className="mt-1 max-w-2xl text-sm text-muted">
              Design rule-based systems across{" "}
              <span className="font-mono text-xs text-fg/90">BTC · ETH · SOL · DOGE · HYPE · XMR</span>, verify them on
              multi-year candle data, and launch directly onto Hyperliquid.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {strategies && strategies.length > 1 && (
              <Select
                size="sm"
                aria-label="Sort strategies"
                value={sort}
                onChange={(e) => setSort(e.target.value as Sort)}
                className="w-auto"
              >
                <option value="recent">Newest first</option>
                <option value="return">Best return</option>
                <option value="name">Name</option>
              </Select>
            )}
            <ButtonLink href="/bots" variant="secondary" icon="bot">
              Live bots
            </ButtonLink>
            <ButtonLink href="/strategy/new" variant="primary" icon="plus">
              New strategy
            </ButtonLink>
          </div>
        </div>

        {/* Hairline KPI strip modeled after the Hyperliquid Wrapped footer bar */}
        <dl className="relative mt-5 grid grid-cols-2 gap-4 border-t border-line/80 pt-4 sm:grid-cols-4">
          <div>
            <dd className="font-mono text-lg font-semibold tabular-nums text-fg">{COINS.length}</dd>
            <dt className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">Supported Assets</dt>
          </div>
          <div className="border-l border-line/60 pl-4">
            <dd className="font-mono text-lg font-semibold tabular-nums text-fg">{strategies?.length ?? "—"}</dd>
            <dt className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">Saved Strategies</dt>
          </div>
          <div className="sm:border-l sm:border-line/60 sm:pl-4">
            <dd
              className={cn(
                "font-mono text-lg font-semibold tabular-nums",
                bestRoi !== null && bestRoi > 0 ? "text-up" : "text-fg",
              )}
            >
              {bestRoi !== null ? formatPct(bestRoi) : "—"}
            </dd>
            <dt className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">Top Backtest ROI</dt>
          </div>
          <div className="border-l border-line/60 pl-4">
            <dd className="font-mono text-lg font-semibold text-brand-soft">Hyperliquid</dd>
            <dt className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">1-Click Bot Venue</dt>
          </div>
        </dl>
      </section>

      {/* Asset filter pills */}
      {strategies && strategies.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter strategies by asset">
          <button
            type="button"
            onClick={() => setCoinFilter("ALL")}
            aria-pressed={coinFilter === "ALL"}
            className={cn(
              "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 font-mono text-xs font-medium transition-colors",
              coinFilter === "ALL"
                ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                : "border-line bg-panel text-muted hover:border-line-strong hover:text-fg",
            )}
          >
            All <span className="text-faint">{coinCounts.ALL}</span>
          </button>
          {COINS.map((c) => {
            const active = coinFilter === c.symbol;
            return (
              <button
                key={c.symbol}
                type="button"
                onClick={() => setCoinFilter(c.symbol)}
                aria-pressed={active}
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 font-mono text-xs font-medium transition-colors",
                  active
                    ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                    : "border-line bg-panel text-muted hover:border-line-strong hover:text-fg",
                )}
              >
                <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
                {c.symbol}
                {coinCounts[c.symbol] > 0 && <span className="text-faint">{coinCounts[c.symbol]}</span>}
              </button>
            );
          })}
        </div>
      )}

      {error && (
        <Alert
          tone="error"
          title="Couldn't load your strategies"
          action={
            <Button
              size="sm"
              icon="refresh"
              onClick={() => {
                setError(null);
                setAttempt((a) => a + 1);
              }}
            >
              Retry
            </Button>
          }
        >
          {error}
        </Alert>
      )}

      {loading && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-busy="true" aria-label="Loading strategies">
          {Array.from({ length: 3 }, (_, i) => (
            <div key={i} className="space-y-3 rounded-xl border border-line bg-panel p-5">
              <Skeleton className="h-5 w-2/3" />
              <div className="flex gap-1.5">
                <Skeleton className="h-5 w-12" />
                <Skeleton className="h-5 w-10" />
                <Skeleton className="h-5 w-20" />
              </div>
              <Skeleton className="h-3.5 w-full" />
              <Skeleton className="h-3.5 w-4/5" />
              <Skeleton className="h-[106px] w-full rounded-lg" />
              <Skeleton className="h-8 w-40" />
            </div>
          ))}
        </div>
      )}

      {empty && (
        <div className="space-y-5">
          <div className="panel-highlight bg-dot-matrix rounded-xl border border-dashed border-line-strong bg-panel/70 px-6 py-10 text-center">
            <h2 className="text-base font-semibold text-fg">No strategies yet</h2>
            <p className="mx-auto mt-1.5 max-w-md text-sm text-muted">
              Start from a template below, or build your own across BTC, ETH, SOL, DOGE, HYPE, or XMR.
            </p>
            <div className="mt-4 flex flex-wrap justify-center gap-1.5">
              {COINS.map((c) => (
                <CoinBadge key={c.symbol} coin={c.symbol} />
              ))}
            </div>
            <ButtonLink href="/strategy/new" variant="primary" icon="plus" className="mt-5">
              Start from scratch
            </ButtonLink>
          </div>
          <h2 className="font-mono text-xs font-semibold uppercase tracking-[0.14em] text-muted">Verified Templates</h2>
          <Templates />
        </div>
      )}

      {!empty && strategies && strategies.length > 0 && sorted.length === 0 && (
        <div className="rounded-xl border border-dashed border-line px-6 py-10 text-center text-sm text-muted">
          No saved <span className="font-mono font-semibold text-fg">{coinFilter}</span> strategies yet.{" "}
          <Link href="/strategy/new" className="font-medium text-brand-soft underline underline-offset-4 hover:text-brand">
            Create one now
          </Link>{" "}
          or clear the filter.
        </div>
      )}

      {sorted.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {sorted.map((s) => (
            <StrategyCard key={s.id} strategy={s} onDelete={remove} />
          ))}
        </div>
      )}
    </div>
  );
}
