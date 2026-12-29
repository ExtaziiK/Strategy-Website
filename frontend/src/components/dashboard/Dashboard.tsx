"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import { ImportStrategyModal } from "@/components/strategy-io/ImportStrategyModal";
import { Button, ButtonLink } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Skeleton } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { COINS, coinMeta, coinOf, type CoinSymbol } from "@/lib/coins";
import { errorMessage, timeframeLabel } from "@/lib/format";
import { describeRule, describeRules, directionBadge, directionOf } from "@/lib/rules";
import { cachedStrategies, forgetStrategy, rememberStrategies } from "@/lib/store";
import { TEMPLATES } from "@/lib/templates";
import type { Strategy } from "@/lib/types";
import { useMediaQuery } from "@/lib/use-media-query";
import { StrategyCard } from "./StrategyCard";
import { StrategyTable, StrategyTableSkeleton } from "./StrategyTable";

type Sort = "recent" | "return" | "win_rate" | "name";
type CoinFilter = "ALL" | CoinSymbol;
type View = "table" | "grid";

const SORTS: { value: Sort; label: string }[] = [
  { value: "recent", label: "Newest" },
  { value: "return", label: "Best return" },
  { value: "win_rate", label: "Win rate" },
  { value: "name", label: "Name" },
];

/** Strategies without a backtest sort after every strategy that has one. */
const byMetricDesc = (pick: (s: Strategy) => number | null | undefined) => (a: Strategy, b: Strategy) =>
  (pick(b) ?? -Infinity) - (pick(a) ?? -Infinity);

function sortStrategies(items: Strategy[], sort: Sort): Strategy[] {
  // "recent" keeps the API order, which is newest first.
  if (sort === "recent") return items;
  const out = [...items];
  if (sort === "name") out.sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
  if (sort === "return") out.sort(byMetricDesc((s) => s.last_result?.roi_pct));
  if (sort === "win_rate") out.sort(byMetricDesc((s) => s.last_result?.win_rate));
  return out;
}

/** Everything a search can match: the name, the coin, and every rule's indicator and readable text. */
function searchHaystack(s: Strategy): string {
  const c = s.config;
  const coin = coinMeta(coinOf(c));
  const rules = [c.buy_rules, c.sell_rules, c.filters, c.short_rules ?? [], c.cover_rules ?? [], c.short_filters ?? []].flat();
  return [s.name, coin.symbol, coin.name, ...rules.map((r) => r.indicator), ...rules.map(describeRule)].join(" ").toLowerCase();
}

// ── View preference (table | grid), persisted per browser ───────────────────────
// A tiny external store: SSR-safe through `useSyncExternalStore`, synced across tabs through the
// `storage` event, and still usable in memory when storage is blocked.

const VIEW_STORAGE_KEY = "hyperbacktest.dashboard-view";
const viewListeners = new Set<() => void>();
let memoryView: View = "table";

function readView(): View {
  try {
    const stored = window.localStorage.getItem(VIEW_STORAGE_KEY);
    if (stored === "table" || stored === "grid") return stored;
  } catch {
    // Storage blocked (privacy mode, sandboxed iframe): fall back to memory.
  }
  return memoryView;
}

function writeView(view: View) {
  memoryView = view;
  try {
    window.localStorage.setItem(VIEW_STORAGE_KEY, view);
  } catch {
    // Memory still holds the choice for this tab.
  }
  viewListeners.forEach((fn) => fn());
}

function subscribeView(onChange: () => void) {
  viewListeners.add(onChange);
  const onStorage = (e: StorageEvent) => {
    if (e.key === VIEW_STORAGE_KEY) onChange();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    viewListeners.delete(onChange);
    window.removeEventListener("storage", onStorage);
  };
}

const VIEW_OPTIONS: { value: View; label: ReactNode }[] = [
  {
    value: "table",
    label: (
      <>
        <Icon name="rows" size={13} />
        Table
      </>
    ),
  },
  {
    value: "grid",
    label: (
      <>
        <Icon name="grid" size={13} />
        Grid
      </>
    ),
  },
];

// ── Sections ────────────────────────────────────────────────────────────────────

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
            className="flex flex-col rounded-lg border border-line bg-panel p-4 transition-colors hover:border-line-strong hover:bg-raised focus-visible:outline-2 focus-visible:outline-brand"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-fg">{t.name}</h3>
              <span className="flex shrink-0 items-center gap-1.5">
                {side && <Badge tone="short">{side}</Badge>}
                <Badge className="font-mono">{timeframeLabel(t.config.timeframe)}</Badge>
              </span>
            </div>
            <p className="mt-1 text-xs leading-5 text-muted">{t.description}</p>
            <div className="mt-auto space-y-0.5 pt-3 text-xs">
              {dir !== "short" && (
                <p className="truncate text-faint" title={buy}>
                  <span className="font-medium text-buy">Buy</span> {buy}
                </p>
              )}
              {dir !== "long" && (
                <p className="truncate text-faint" title={short}>
                  <span className="font-medium text-short">Short</span> {short}
                </p>
              )}
            </div>
          </Link>
        );
      })}
    </div>
  );
}

function GridSkeleton() {
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-busy="true" aria-label="Loading strategies">
      {Array.from({ length: 3 }, (_, i) => (
        <div key={i} className="space-y-3 rounded-lg border border-line bg-panel p-4">
          <Skeleton className="h-5 w-2/3" />
          <div className="flex gap-1.5">
            <Skeleton className="h-5 w-12" />
            <Skeleton className="h-5 w-10" />
            <Skeleton className="h-5 w-20" />
          </div>
          <Skeleton className="h-3.5 w-full" />
          <Skeleton className="h-3.5 w-4/5" />
          <Skeleton className="h-[86px] w-full" />
          <Skeleton className="h-8 w-48" />
        </div>
      ))}
    </div>
  );
}

export default function Dashboard() {
  const { user, loading: authLoading, authRevision, openAuthModal } = useAuth();
  const [strategies, setStrategies] = useState<Strategy[] | null>(() => cachedStrategies());
  const [error, setError] = useState<string | null>(null);
  const [sort, setSort] = useState<Sort>("recent");
  const [coinFilter, setCoinFilter] = useState<CoinFilter>("ALL");
  const [query, setQuery] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [importOpen, setImportOpen] = useState(false);
  const preferredView = useSyncExternalStore(subscribeView, readView, () => "table" as View);
  // Below `md` a table cannot show its numbers without scrolling, so phones always get cards.
  const wide = useMediaQuery("(min-width: 48rem)", true);
  const view: View = wide ? preferredView : "grid";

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

  const haystacks = useMemo(() => new Map((strategies ?? []).map((s) => [s.id, searchHaystack(s)])), [strategies]);

  const terms = useMemo(() => query.trim().toLowerCase().split(/\s+/).filter(Boolean), [query]);

  const visible = useMemo(() => {
    if (!strategies) return [];
    const filtered = strategies.filter((s) => {
      if (coinFilter !== "ALL" && coinOf(s.config) !== coinFilter) return false;
      if (terms.length === 0) return true;
      const hay = haystacks.get(s.id) ?? "";
      return terms.every((t) => hay.includes(t));
    });
    return sortStrategies(filtered, sort);
  }, [strategies, coinFilter, terms, haystacks, sort]);

  // Only assets that have strategies get a filter, plus the active one so it can always be cleared.
  const coinOptions = useMemo(
    () => [
      {
        value: "ALL" as CoinFilter,
        label: (
          <>
            All <span className="font-mono tabular-nums text-faint">{coinCounts.ALL}</span>
          </>
        ),
      },
      ...COINS.filter((c) => coinCounts[c.symbol] > 0 || coinFilter === c.symbol).map((c) => ({
        value: c.symbol as CoinFilter,
        label: (
          <>
            <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
            <span className="font-mono">{c.symbol}</span>
            <span className="font-mono tabular-nums text-faint">{coinCounts[c.symbol]}</span>
          </>
        ),
      })),
    ],
    [coinCounts, coinFilter],
  );

  // Stable, so memoised rows and cards skip re-rendering while the search box is typed into.
  const remove = useCallback(async (id: string) => {
    await api.deleteStrategy(id);
    forgetStrategy(id);
    setStrategies((items) => items?.filter((s) => s.id !== id) ?? null);
  }, []);

  const closeImport = useCallback(() => setImportOpen(false), []);
  const onImported = useCallback((saved: Strategy) => {
    setStrategies((items) => [saved, ...(items ?? []).filter((s) => s.id !== saved.id)]);
  }, []);

  const clearFilters = () => {
    setQuery("");
    setCoinFilter("ALL");
  };

  const loading = strategies === null && !error;
  const empty = strategies !== null && strategies.length === 0;
  const hasStrategies = strategies !== null && strategies.length > 0;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
        <div className="min-w-0">
          <h1 className="flex items-baseline gap-2.5 text-2xl font-semibold text-fg">
            Strategies
            {hasStrategies && (
              <span className="font-mono text-sm font-normal tabular-nums text-faint">{strategies.length}</span>
            )}
          </h1>
          <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
            <p>Backtest rule-based strategies on years of data and deploy them to Hyperliquid.</p>
            {user ? (
              <span className="inline-flex min-w-0 items-center gap-1.5 text-xs text-faint" title="Strategies you save are private to this account">
                <Icon name="user" size={12} className="shrink-0" />
                <span className="truncate">Signed in as {user.display_name}</span>
              </span>
            ) : (
              !authLoading && (
                <button
                  type="button"
                  onClick={openAuthModal}
                  className="cursor-pointer rounded-sm text-xs font-medium text-brand-soft underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
                >
                  Sign in to keep strategies private
                </button>
              )
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" icon="upload" onClick={() => setImportOpen(true)} aria-haspopup="dialog">
            Import JSON
          </Button>
          <ButtonLink href="/bots" variant="secondary" icon="bot">
            Live bots
          </ButtonLink>
          <ButtonLink href="/strategy/new" variant="primary" icon="plus">
            New strategy
          </ButtonLink>
        </div>
      </header>

      {hasStrategies && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative w-full sm:w-72">
            <Icon name="search" size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape" && query) {
                  e.preventDefault();
                  setQuery("");
                }
              }}
              placeholder="Search name, coin or indicator"
              aria-label="Search strategies"
              autoComplete="off"
              spellCheck={false}
              className="h-8 w-full min-w-0 rounded-md border border-line bg-raised pl-8 pr-8 text-[13px] text-fg transition-colors placeholder:text-faint hover:border-line-strong focus-visible:border-brand focus-visible:outline-2 focus-visible:-outline-offset-1 focus-visible:outline-brand"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery("")}
                aria-label="Clear search"
                className="absolute right-1 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 cursor-pointer items-center justify-center rounded text-faint hover:bg-hover hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
              >
                <Icon name="x" size={12} />
              </button>
            )}
          </div>

          {(coinOptions.length > 2 || coinFilter !== "ALL") && (
            <Segmented
              label="Filter by asset"
              value={coinFilter}
              onChange={setCoinFilter}
              options={coinOptions}
              className="max-w-full overflow-x-auto"
            />
          )}

          <div className="ml-auto flex items-center gap-2">
            <Select
              size="sm"
              aria-label="Sort strategies"
              value={sort}
              onChange={(e) => setSort(e.target.value as Sort)}
              className="w-auto"
            >
              {SORTS.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </Select>
            {wide && <Segmented label="Layout" value={view} onChange={writeView} options={VIEW_OPTIONS} />}
          </div>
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

      {loading && (view === "table" ? <StrategyTableSkeleton rows={4} /> : <GridSkeleton />)}

      {empty && (
        <div className="space-y-6">
          <section className="rounded-lg border border-line bg-panel px-5 py-6">
            <h2 className="text-base font-semibold text-fg">No strategies yet</h2>
            <p className="mt-1 max-w-xl text-sm text-muted">
              Pick a template below to start with working rules, or build your own on BTC, ETH, SOL, DOGE, HYPE or XMR.
            </p>
            <ButtonLink href="/strategy/new" variant="secondary" size="sm" icon="plus" className="mt-4">
              Start from scratch
            </ButtonLink>
          </section>
          <section aria-labelledby="templates-heading" className="space-y-3">
            <h2 id="templates-heading" className="text-sm font-semibold text-fg">
              Templates
            </h2>
            <Templates />
          </section>
        </div>
      )}

      {hasStrategies && visible.length === 0 && (
        <div className="rounded-lg border border-line bg-panel px-6 py-10 text-center">
          <p className="text-sm font-medium text-fg">
            {terms.length > 0 ? `No strategies match “${query.trim()}”` : `No ${coinFilter} strategies`}
          </p>
          <p className="mt-1 text-sm text-muted">
            {terms.length > 0 ? "Search covers names, coins and rule indicators." : "Choose another asset or create one."}
          </p>
          <Button size="sm" className="mt-4" onClick={clearFilters}>
            Clear filters
          </Button>
        </div>
      )}

      {visible.length > 0 &&
        (view === "table" ? (
          <StrategyTable strategies={visible} onDelete={remove} />
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {visible.map((s) => (
              <StrategyCard key={s.id} strategy={s} onDelete={remove} />
            ))}
          </div>
        ))}

      <ImportStrategyModal open={importOpen} onClose={closeImport} onSaved={onImported} />
    </div>
  );
}
