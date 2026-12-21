"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { Button, ButtonLink } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Skeleton } from "@/components/ui/misc";
import { api } from "@/lib/api";
import { cn, errorMessage, timeframeLabel } from "@/lib/format";
import { describeRules, directionBadge, directionOf } from "@/lib/rules";
import { cachedStrategies, forgetStrategy, rememberStrategies } from "@/lib/store";
import { TEMPLATES } from "@/lib/templates";
import type { Strategy } from "@/lib/types";
import { StrategyCard } from "./StrategyCard";

type Sort = "recent" | "return" | "name";

function sortStrategies(items: Strategy[], sort: Sort): Strategy[] {
  const out = [...items];
  if (sort === "name") out.sort((a, b) => a.name.localeCompare(b.name));
  if (sort === "return") out.sort((a, b) => (b.last_result?.roi_pct ?? -Infinity) - (a.last_result?.roi_pct ?? -Infinity));
  return out; // "recent": the API already returns newest first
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
            className="group rounded-xl border border-line bg-panel p-4 transition-colors hover:border-brand/50 hover:bg-raised/40 focus-visible:outline-2 focus-visible:outline-brand"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">{t.name}</h3>
              <span className="flex shrink-0 items-center gap-1.5">
                {side && <Badge tone="short">{side}</Badge>}
                <span className="text-[11px] text-faint">{timeframeLabel(t.config.timeframe)}</span>
              </span>
            </div>
            <p className="mt-1 text-xs text-muted">{t.description}</p>
            {dir !== "short" && (
              <p className="mt-3 truncate text-[11px] text-faint" title={buy}>
                <span className="text-buy">Buy</span> {buy}
              </p>
            )}
            {dir !== "long" && (
              <p className={cn("truncate text-[11px] text-faint", dir === "short" ? "mt-3" : "mt-1")} title={short}>
                <span className="text-short">Short</span> {short}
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
  const [strategies, setStrategies] = useState<Strategy[] | null>(() => cachedStrategies());
  const [error, setError] = useState<string | null>(null);
  const [sort, setSort] = useState<Sort>("recent");
  const [attempt, setAttempt] = useState(0);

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
  }, [attempt]);

  const sorted = useMemo(() => (strategies ? sortStrategies(strategies, sort) : []), [strategies, sort]);

  const remove = async (id: string) => {
    await api.deleteStrategy(id);
    forgetStrategy(id);
    setStrategies((items) => items?.filter((s) => s.id !== id) ?? null);
  };

  const loading = strategies === null && !error;
  const empty = strategies !== null && strategies.length === 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            Strategies
            {strategies && strategies.length > 0 && <span className="ml-2 text-base font-normal text-faint">{strategies.length}</span>}
          </h1>
          <p className="mt-1 text-sm text-muted">Rule-based BTC/USDT strategies, backtested on Binance history.</p>
        </div>
        <div className="flex items-center gap-2">
          {strategies && strategies.length > 1 && (
            <Select size="sm" aria-label="Sort strategies" value={sort} onChange={(e) => setSort(e.target.value as Sort)} className="w-auto">
              <option value="recent">Newest first</option>
              <option value="return">Best return</option>
              <option value="name">Name</option>
            </Select>
          )}
          <ButtonLink href="/strategy/new" variant="primary" icon="plus">
            New strategy
          </ButtonLink>
        </div>
      </div>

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
                <Skeleton className="h-5 w-10" />
                <Skeleton className="h-5 w-20" />
                <Skeleton className="h-5 w-16" />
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
          <div className="rounded-xl border border-dashed border-line-strong px-6 py-10 text-center">
            <h2 className="text-base font-semibold">No strategies yet</h2>
            <p className="mx-auto mt-1.5 max-w-md text-sm text-muted">
              Start from a template below, or build your own from scratch with RSI, EMA, MACD and ATR conditions.
            </p>
            <ButtonLink href="/strategy/new" variant="primary" icon="plus" className="mt-5">
              Start from scratch
            </ButtonLink>
          </div>
          <h2 className="text-sm font-semibold text-muted">Templates</h2>
          <Templates />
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
