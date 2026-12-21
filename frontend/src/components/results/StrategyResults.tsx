"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { preloadCharts } from "@/components/charts";
import { PageHeaderSkeleton, ResultsSkeleton } from "@/components/states";
import { Button, ButtonLink } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Spinner } from "@/components/ui/misc";
import { ApiError, api } from "@/lib/api";
import { cn, errorMessage, exchangeLabel, periodLabel, timeframeLabel } from "@/lib/format";
import { describeRules } from "@/lib/rules";
import { cachedStrategy, rememberResult, rememberStrategy } from "@/lib/store";
import type { BacktestResponse, Strategy } from "@/lib/types";
import { BacktestView } from "./BacktestView";

interface LoadError {
  message: string;
  status: number;
}

function Header({ strategy, id, running, onRerun }: { strategy: Strategy | null; id: string; running: boolean; onRerun: () => void }) {
  if (!strategy) return <PageHeaderSkeleton />;
  const { config } = strategy;
  const exits = [
    config.sell_rules.length ? describeRules(config.sell_rules) : "",
    config.trailing_stop_atr ? `trailing stop ${config.trailing_stop_atr}× ATR(${config.trailing_stop_atr_period})` : "",
  ]
    .filter(Boolean)
    .join(" or ");
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-4">
      <div className="min-w-0 flex-1">
        <Link href="/" className="inline-flex items-center gap-1 rounded text-xs font-medium text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-brand">
          <Icon name="arrowLeft" size={12} /> Strategies
        </Link>
        <h1 className="mt-1.5 truncate text-2xl font-semibold tracking-tight">{strategy.name}</h1>
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          <Badge>{timeframeLabel(config.timeframe)}</Badge>
          <Badge>{periodLabel(config)}</Badge>
          <Badge>{exchangeLabel(config.exchange)}</Badge>
          <Badge>${config.initial_balance.toLocaleString("en-US")} start</Badge>
          {config.position_size_pct < 100 && <Badge>{config.position_size_pct}% position size</Badge>}
        </div>
        <dl className="mt-3 grid max-w-4xl gap-1 text-xs">
          <div className="flex gap-2">
            <dt className="w-14 shrink-0 text-faint">Buy</dt>
            <dd className="text-muted">{describeRules(config.buy_rules)}</dd>
          </div>
          <div className="flex gap-2">
            <dt className="w-14 shrink-0 text-faint">Sell</dt>
            <dd className="text-muted">{exits || "At the end of the period"}</dd>
          </div>
          {config.filters.length > 0 && (
            <div className="flex gap-2">
              <dt className="w-14 shrink-0 text-faint">Only if</dt>
              <dd className="text-muted">{describeRules(config.filters)}</dd>
            </div>
          )}
        </dl>
      </div>
      <div className="flex items-center gap-2">
        <Button size="sm" variant="ghost" icon="refresh" onClick={onRerun} disabled={running} title="Run again on the latest candles">
          Run again
        </Button>
        <ButtonLink href={`/strategy/new?from=${id}`} size="sm" variant="secondary" icon="copy">
          Duplicate
        </ButtonLink>
        <ButtonLink href={`/strategy/${id}/edit`} size="sm" variant="primary" icon="edit">
          Edit strategy
        </ButtonLink>
      </div>
    </div>
  );
}

export default function StrategyResults({ id }: { id: string }) {
  const [strategy, setStrategy] = useState<Strategy | null>(() => cachedStrategy(id));
  const [data, setData] = useState<BacktestResponse | null>(null);
  const [error, setError] = useState<LoadError | null>(null);
  const [running, setRunning] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    preloadCharts();
    // In parallel: the header can render long before the backtest finishes.
    api.getStrategy(id, controller.signal).then(
      (s) => {
        rememberStrategy(s);
        setStrategy(s);
      },
      () => {}, // the backtest request reports the error
    );
    api.runBacktest({ strategy_id: id }, controller.signal).then(
      (response) => {
        rememberResult(id, response.result);
        setData(response);
        setError(null);
        setRunning(false);
      },
      (err) => {
        if (controller.signal.aborted) return;
        setError({ message: errorMessage(err, "The backtest failed."), status: err instanceof ApiError ? err.status : 0 });
        setRunning(false);
      },
    );
    return () => controller.abort();
  }, [id, attempt]);

  useEffect(() => {
    if (strategy) document.title = `${strategy.name} · BTC Backtester`;
  }, [strategy]);

  const rerun = () => {
    setRunning(true);
    setError(null);
    setAttempt((a) => a + 1);
  };

  if (error?.status === 404) {
    return (
      <div className="mx-auto flex max-w-md flex-col items-center py-24 text-center">
        <h1 className="text-2xl font-semibold tracking-tight">Strategy not found</h1>
        <p className="mt-2 text-sm text-muted">It may have been deleted.</p>
        <ButtonLink href="/" variant="primary" icon="arrowLeft" className="mt-6">
          Back to strategies
        </ButtonLink>
      </div>
    );
  }

  const config = strategy?.config;
  return (
    <div className="space-y-6">
      <Header strategy={strategy} id={id} running={running} onRerun={rerun} />

      {error && (
        <Alert
          tone="error"
          title="The backtest failed"
          action={
            error.status === 422 ? (
              <ButtonLink href={`/strategy/${id}/edit`} size="sm" icon="edit">
                Open editor
              </ButtonLink>
            ) : (
              <Button size="sm" icon="refresh" onClick={rerun}>
                Try again
              </Button>
            )
          }
        >
          {error.message}
        </Alert>
      )}

      {!error && (!data || !config) && <ResultsSkeleton />}

      {data && config && strategy && (
        <div className="relative">
          {running && (
            <p role="status" className="absolute -top-4 right-0 flex items-center gap-1.5 text-xs text-muted">
              <Spinner size={12} /> Updating…
            </p>
          )}
          <div aria-busy={running} className={cn("transition-opacity duration-200", running && "pointer-events-none opacity-50")}>
            <BacktestView data={data} config={config} name={strategy.name} />
          </div>
        </div>
      )}
    </div>
  );
}
