"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ReturnsChart } from "@/components/charts";
import type { ReturnSeries } from "@/components/charts/EquityChart";
import { MonthlyReturnsHeatmap } from "@/components/results/MonthlyReturnsHeatmap";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, CoinBadge, Spinner } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, ToggleChip } from "@/components/ui/segmented";
import { api } from "@/lib/api";
import { COINS, coinMeta, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatPct, formatSignedUsd, formatUsd, isIntraday } from "@/lib/format";
import type { AllocationMode, CoinBacktestRow, PortfolioResponse } from "@/lib/research-types";
import type { StrategyConfig } from "@/lib/types";

interface Props {
  config: StrategyConfig;
  name: string;
  /** Load this coin into Draft A and jump to its full candlestick backtest. */
  onSelectCoin: (coin: CoinSymbol) => void;
}

interface Run {
  status: "running" | "done" | "error";
  data?: PortfolioResponse;
  error?: string;
}

const ALL_COINS = COINS.map((coin) => coin.symbol);
/**
 * The combined curve in series A cobalt (the app's "this is your strategy" colour), the benchmark in
 * the chart theme's muted slate. Literal mirrors of `CHART.seriesA` / `CHART.benchmark`: importing
 * the chart theme here would pull the charting library into this page's initial bundle.
 */
const PORTFOLIO_COLOR = "#3b82f6";
const BENCHMARK_COLOR = "#6b7587";
const BENCHMARK_ID = "Weighted B&H";

const pts = (value: number) => `${value >= 0 ? "+" : "−"}${Math.abs(value).toFixed(1)} pts`;
const ratio = (value: number | null | undefined) => (value == null ? "—" : value.toFixed(2));
const drawdownText = (value: number | null | undefined) =>
  value == null ? "—" : value > 0 ? `−${value.toFixed(2)}%` : "0.00%";

/** "∞" once a coin has winners and no losers at all. */
function profitFactorText(row: CoinBacktestRow): string {
  if (row.profit_factor != null) return row.profit_factor.toFixed(2);
  return row.total_trades > 0 && (row.roi_pct ?? 0) > 0 ? "∞" : "—";
}

export function PortfolioView({ config, name, onSelectCoin }: Props) {
  const [selected, setSelected] = useState<CoinSymbol[]>(ALL_COINS);
  const [allocation, setAllocation] = useState<AllocationMode>("equal");
  const [weights, setWeights] = useState<Record<string, number>>(() =>
    Object.fromEntries(ALL_COINS.map((coin) => [coin, 1])),
  );
  const [run, setRun] = useState<Run | null>(null);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  const toggleCoin = (coin: CoinSymbol) =>
    setSelected((current) =>
      current.includes(coin)
        ? current.filter((c) => c !== coin)
        : ALL_COINS.filter((c) => c === coin || current.includes(c)),
    );

  const weightTotal = selected.reduce((sum, coin) => sum + Math.max(0, weights[coin] ?? 0), 0);

  let problem: string | null = null;
  if (selected.length < 2) problem = "Pick at least 2 coins to build a portfolio.";
  else if (allocation === "custom" && weightTotal <= 0) problem = "Give at least one coin a weight above 0.";

  const start = useCallback(() => {
    if (problem) return;
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setRun({ status: "running" });
    api
      .portfolio(
        {
          config,
          coins: selected,
          allocation,
          weights:
            allocation === "custom"
              ? Object.fromEntries(selected.map((coin) => [coin, Math.max(0, weights[coin] ?? 0)]))
              : null,
        },
        next.signal,
      )
      .then(
        (data) => {
          if (!next.signal.aborted) setRun({ status: "done", data });
        },
        (err) => {
          if (!next.signal.aborted) {
            setRun({ status: "error", error: errorMessage(err, "The multi-coin run failed.") });
          }
        },
      );
  }, [allocation, config, problem, selected, weights]);

  const data = run?.data;
  const running = run?.status === "running";

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Multi-coin portfolio"
          meta={`Run ${name || "this strategy"} unchanged on every coin and combine the results`}
          actions={<Badge tone={problem ? "down" : "brand"}>{selected.length} coins</Badge>}
        />
        <div className="space-y-4 p-4">
          <Field label="Coins" hint="The same rules, the same window, one backtest per coin">
            <div className="flex flex-wrap gap-1.5">
              {COINS.map((coin) => (
                <ToggleChip
                  key={coin.symbol}
                  pressed={selected.includes(coin.symbol)}
                  onClick={() => toggleCoin(coin.symbol)}
                  title={`${coin.name} · listed ${coin.listingDate}`}
                  swatch={
                    <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: coin.color }} />
                  }
                >
                  {coin.symbol}
                </ToggleChip>
              ))}
            </div>
          </Field>

          <Field
            label="Allocation"
            hint={
              allocation === "equal"
                ? "The account is split evenly across every coin that has data"
                : "Relative sizes: 3 and 1 is the same portfolio as 75 and 25"
            }
          >
            <Segmented
              label="Allocation"
              value={allocation}
              onChange={setAllocation}
              options={[
                { value: "equal", label: "Equal weight" },
                { value: "custom", label: "Custom weights" },
              ]}
              className="h-9"
            />
          </Field>

          {allocation === "custom" && selected.length > 0 && (
            <div className="grid grid-cols-2 gap-2.5 rounded-md border border-line bg-canvas/40 p-3 sm:grid-cols-3 xl:grid-cols-6">
              {selected.map((coin) => {
                const weight = Math.max(0, weights[coin] ?? 0);
                const share = weightTotal > 0 ? (weight / weightTotal) * 100 : 0;
                return (
                  <Field
                    key={coin}
                    label={
                      <span className="flex items-center gap-1.5">
                        <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: coinMeta(coin).color }} />
                        {coin}
                      </span>
                    }
                    hint={<span className="font-mono tabular-nums">{share.toFixed(1)}%</span>}
                  >
                    <NumberInput
                      size="sm"
                      value={weights[coin] ?? 0}
                      onChange={(value) => setWeights((w) => ({ ...w, [coin]: value }))}
                      min={0}
                      max={1000}
                      step={1}
                    />
                  </Field>
                );
              })}
            </div>
          )}

          {problem && (
            <p role="alert" className="flex items-start gap-1.5 text-xs text-down">
              <Icon name="alert" size={14} className="mt-px shrink-0" />
              {problem}
            </p>
          )}

          <div className="flex items-center gap-3">
            <Button variant="primary" icon="compare" loading={running} disabled={!!problem} onClick={start}>
              Run multi-coin portfolio
            </Button>
            {running && (
              <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
                <Spinner size={12} /> Backtesting {selected.length} coins…
              </span>
            )}
            {data && !running && <span className="text-xs text-faint">{(data.elapsed_ms / 1000).toFixed(1)}s</span>}
          </div>
        </div>
      </Card>

      {run?.status === "error" && (
        <Alert tone="error" title="The multi-coin run failed" action={<Button size="sm" onClick={start}>Try again</Button>}>
          {run.error}
        </Alert>
      )}

      {data && (
        <div aria-busy={running} className={cn("space-y-4 transition-opacity", running && "pointer-events-none opacity-50")}>
          <PortfolioTiles data={data} />
          <EquityCard data={data} intraday={isIntraday(config.timeframe)} />
          <CoinMatrix data={data} onSelectCoin={onSelectCoin} />
          <CorrelationCard data={data} />
          {data.monthly_returns.length >= 2 && <MonthlyReturnsHeatmap returns={data.monthly_returns} />}
        </div>
      )}
    </div>
  );
}

// ── Combined KPIs ────────────────────────────────────────────────────────────

interface Tile {
  label: string;
  value: string;
  tone?: "up" | "down";
  sub?: string;
  subTone?: "up" | "down";
  badge?: string;
  badgeTone?: "up" | "warn";
  title?: string;
}

function PortfolioTiles({ data }: { data: PortfolioResponse }) {
  const edge = data.roi_pct - data.buy_hold_roi_pct;
  const saved = data.diversification_dd_reduction;
  const total = data.coins.length;
  const tiles: Tile[] = [
    {
      label: "Portfolio return",
      value: formatPct(data.roi_pct),
      tone: data.roi_pct >= 0 ? "up" : "down",
      sub: `vs B&H ${pts(edge)}`,
      subTone: edge >= 0 ? "up" : "down",
      title: "Every coin's equity curve, blended at its allocated weight",
    },
    {
      label: "Final balance",
      value: formatUsd(data.final_balance),
      sub: `from ${formatUsd(data.initial_balance, 0)}`,
    },
    {
      label: "Max drawdown",
      value: drawdownText(data.max_drawdown),
      tone: data.max_drawdown > 0 ? "down" : undefined,
      sub: `Avg coin ${drawdownText(data.avg_single_coin_max_drawdown)}`,
      badge: saved > 0 ? `−${saved.toFixed(1)} pts vs avg coin` : undefined,
      badgeTone: "up",
      title: "Peak to trough on the combined curve, against the mean drawdown of the coins on their own",
    },
    {
      label: "Sharpe & Sortino",
      value: `${ratio(data.sharpe_ratio)} · ${ratio(data.sortino_ratio)}`,
      sub: "Annualised · downside only",
      title: "Risk-adjusted return of the combined curve",
    },
    {
      label: "Calmar & CAGR",
      value: `${ratio(data.calmar_ratio)} · ${data.cagr_pct == null ? "—" : formatPct(data.cagr_pct, { digits: 1 })}`,
      sub: "Per unit of drawdown · compounded",
    },
    {
      label: "Coins",
      value: `${data.profitable_coins}/${data.available_coins} profitable`,
      sub: `${data.beat_bh_coins}/${data.available_coins} beat B&H · ${data.total_trades} trades`,
      badge: data.available_coins < total ? `${total - data.available_coins} unavailable` : undefined,
      badgeTone: "warn",
    },
  ];
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-3 xl:grid-cols-6">
      {tiles.map((tile) => (
        <div key={tile.label} title={tile.title} className="min-w-0 bg-panel px-4 py-3">
          <dt className="truncate text-xs text-muted">{tile.label}</dt>
          <dd
            className={cn(
              "mt-1 truncate font-mono text-xl font-semibold leading-7 tabular-nums",
              tile.tone === "up" ? "text-up" : tile.tone === "down" ? "text-down" : "text-fg",
            )}
          >
            {tile.value}
          </dd>
          {tile.sub && (
            <dd
              className={cn(
                "mt-0.5 truncate text-xs tabular-nums",
                tile.subTone === "up" ? "text-up" : tile.subTone === "down" ? "text-down" : "text-muted",
              )}
            >
              {tile.sub}
            </dd>
          )}
          {tile.badge && (
            <dd className="mt-1">
              <Badge tone={tile.badgeTone ?? "up"}>{tile.badge}</Badge>
            </dd>
          )}
        </div>
      ))}
    </dl>
  );
}

// ── Equity curves ────────────────────────────────────────────────────────────

function EquityCard({ data, intraday }: { data: PortfolioResponse; intraday: boolean }) {
  const available = useMemo(() => data.coins.filter((row) => row.status === "ok"), [data.coins]);
  // Every coin is drawn by default: seeing which one carried the blend (and which one dragged it
  // down) is the reason this screen exists.
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = (id: string) =>
    setHidden((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const series = useMemo(() => {
    const out: ReturnSeries[] = [
      {
        id: "Portfolio",
        label: "Portfolio",
        color: PORTFOLIO_COLOR,
        times: data.times,
        equity: data.equity,
        initialBalance: data.initial_balance,
      },
    ];
    for (const row of available) {
      if (hidden.has(row.coin)) continue;
      out.push({
        id: row.coin,
        label: row.coin,
        color: coinMeta(row.coin).color,
        times: row.times,
        equity: row.equity,
        initialBalance: data.initial_balance,
      });
    }
    if (!hidden.has(BENCHMARK_ID)) {
      out.push({
        id: BENCHMARK_ID,
        label: BENCHMARK_ID,
        color: BENCHMARK_COLOR,
        times: data.times,
        equity: data.benchmark,
        initialBalance: data.initial_balance,
      });
    }
    return out;
  }, [available, data, hidden]);

  return (
    <Card>
      <CardHeader
        title="Portfolio vs every coin"
        meta="Percentage return, rebased to the start of the window"
        actions={
          <div className="flex flex-wrap items-center gap-1.5">
            {available.map((row) => (
              <ToggleChip
                key={row.coin}
                pressed={!hidden.has(row.coin)}
                onClick={() => toggle(row.coin)}
                title={`${coinMeta(row.coin).name} on its own`}
                swatch={<span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: coinMeta(row.coin).color }} />}
              >
                {row.coin}
              </ToggleChip>
            ))}
            <ToggleChip
              pressed={!hidden.has(BENCHMARK_ID)}
              onClick={() => toggle(BENCHMARK_ID)}
              title="Buying and holding the same blend of coins"
              swatch={<span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: BENCHMARK_COLOR }} />}
            >
              Weighted B&amp;H
            </ToggleChip>
          </div>
        }
      />
      <ReturnsChart series={series} intraday={intraday} />
    </Card>
  );
}

// ── Cross-coin performance matrix ────────────────────────────────────────────

type SortKey =
  | "order"
  | "weight_pct"
  | "roi_pct"
  | "buy_hold_roi_pct"
  | "alpha_pct"
  | "max_drawdown"
  | "sharpe_ratio"
  | "sortino_ratio"
  | "win_rate"
  | "profit_factor"
  | "total_trades"
  | "total_funding";

const TH = "px-2 py-1.5 text-right font-medium";

function sortValue(row: CoinBacktestRow, key: SortKey, order: number): number {
  if (key === "order") return order;
  const value = row[key];
  return typeof value === "number" ? value : Number.NEGATIVE_INFINITY;
}

function CoinMatrix({ data, onSelectCoin }: { data: PortfolioResponse; onSelectCoin: (coin: CoinSymbol) => void }) {
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "order", dir: 1 });
  const showFunding = data.coins.some((row) => row.total_funding !== 0);

  const { ok, missing } = useMemo(() => {
    const indexed = data.coins.map((row, index) => ({ row, index }));
    const available = indexed.filter((entry) => entry.row.status === "ok");
    available.sort(
      (a, b) => (sortValue(a.row, sort.key, a.index) - sortValue(b.row, sort.key, b.index)) * sort.dir,
    );
    return {
      ok: available.map((entry) => entry.row),
      missing: indexed.filter((entry) => entry.row.status !== "ok").map((entry) => entry.row),
    };
  }, [data.coins, sort]);

  const header = (key: SortKey, label: string) => {
    const active = sort.key === key;
    return (
      <th scope="col" className={TH} aria-sort={active ? (sort.dir === 1 ? "ascending" : "descending") : undefined}>
        <button
          type="button"
          onClick={() => setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : -1 }))}
          className="inline-flex w-full items-center justify-end gap-1 rounded text-inherit hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
        >
          {label}
          <Icon name="chevronDown" size={12} className={cn("transition-transform", !active && "opacity-0", active && sort.dir === 1 && "rotate-180")} />
        </button>
      </th>
    );
  };

  return (
    <Card>
      <CardHeader
        title="Cross-coin performance"
        meta={`${data.available_coins} of ${data.coins.length} coins had data for this window`}
      />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1040px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="bg-canvas/40 font-sans text-xs text-muted">
            <tr>
              <th scope="col" className="px-3 py-1.5 text-left font-medium">
                <button
                  type="button"
                  onClick={() => setSort((s) => ({ key: "order", dir: s.key === "order" && s.dir === 1 ? -1 : 1 }))}
                  className="inline-flex cursor-pointer items-center gap-1 rounded text-inherit hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
                >
                  Coin
                  <Icon
                    name="chevronDown"
                    size={12}
                    className={cn("transition-transform", sort.key !== "order" && "opacity-0", sort.key === "order" && sort.dir === 1 && "rotate-180")}
                  />
                </button>
              </th>
              {header("weight_pct", "Weight")}
              {header("roi_pct", "Return")}
              {header("buy_hold_roi_pct", "Buy & hold")}
              {header("alpha_pct", "Alpha")}
              {header("max_drawdown", "Max DD")}
              {header("sharpe_ratio", "Sharpe")}
              {header("sortino_ratio", "Sortino")}
              {header("win_rate", "Win rate")}
              {header("profit_factor", "PF")}
              {header("total_trades", "Trades")}
              {showFunding && header("total_funding", "Funding")}
              <th scope="col" className="px-3 py-1.5 text-right font-medium">
                <span className="sr-only">Inspect</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {ok.map((row) => (
              <tr key={row.coin} className="border-t border-line">
                <th scope="row" className="px-3 py-1.5 text-left font-normal">
                  <span className="flex items-center gap-1.5">
                    <CoinBadge coin={row.coin} />
                    {row.listing_clamped && row.actual_start_date && (
                      <span className="text-[10px] text-faint" title="This coin launched after the window started; its share waited in cash">
                        since {row.actual_start_date.slice(0, 7)}
                      </span>
                    )}
                  </span>
                </th>
                <td className="px-2 py-1.5 text-right text-muted">{row.weight_pct.toFixed(1)}%</td>
                <td className={cn("px-2 py-1.5 text-right font-semibold", (row.roi_pct ?? 0) >= 0 ? "text-up" : "text-down")}>
                  {formatPct(row.roi_pct ?? 0)}
                </td>
                <td className="px-2 py-1.5 text-right text-muted">{formatPct(row.buy_hold_roi_pct ?? 0)}</td>
                <td className={cn("px-2 py-1.5 text-right", (row.alpha_pct ?? 0) >= 0 ? "text-up/80" : "text-down/80")}>
                  {pts(row.alpha_pct ?? 0)}
                </td>
                <td className="px-2 py-1.5 text-right">{drawdownText(row.max_drawdown)}</td>
                <td className="px-2 py-1.5 text-right">{ratio(row.sharpe_ratio)}</td>
                <td className="px-2 py-1.5 text-right">{ratio(row.sortino_ratio)}</td>
                <td className="px-2 py-1.5 text-right">{row.win_rate == null ? "—" : `${row.win_rate.toFixed(1)}%`}</td>
                <td className="px-2 py-1.5 text-right">{profitFactorText(row)}</td>
                <td className="px-2 py-1.5 text-right">{row.total_trades}</td>
                {showFunding && (
                  <td className={cn("px-2 py-1.5 text-right", row.total_funding > 0 ? "text-up/80" : row.total_funding < 0 ? "text-down/80" : "text-faint")}>
                    {row.total_funding !== 0 ? formatSignedUsd(row.total_funding) : "—"}
                  </td>
                )}
                <td className="px-3 py-1 text-right">
                  <Button size="xs" variant="ghost" icon="chart" onClick={() => onSelectCoin(row.coin)} title={`Backtest ${row.coin} on its own`}>
                    Inspect
                  </Button>
                </td>
              </tr>
            ))}
            {missing.map((row) => (
              <tr key={row.coin} className="border-t border-line opacity-55">
                <th scope="row" className="px-3 py-1.5 text-left font-normal">
                  <CoinBadge coin={row.coin} />
                </th>
                <td className="px-2 py-1.5 text-right text-faint">—</td>
                <td colSpan={showFunding ? 11 : 10} className="px-2 py-1.5 text-left text-[11px] text-faint">
                  {row.error || "No market data for this period"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ── Correlation ──────────────────────────────────────────────────────────────

/**
 * Amber for a pair that moves together (nothing is diversified away above ~0.7) and emerald for a
 * pair that does not, because a low or negative correlation is what makes the blend worth holding.
 */
function correlationTint(value: number): string | undefined {
  if (value > 0.7) {
    const mix = (6 + 26 * Math.min(1, (value - 0.7) / 0.3)).toFixed(1);
    return `color-mix(in oklab, var(--color-down) ${mix}%, transparent)`;
  }
  if (value < 0.3) {
    const mix = (6 + 26 * Math.min(1, (0.3 - value) / 1.3)).toFixed(1);
    return `color-mix(in oklab, var(--color-up) ${mix}%, transparent)`;
  }
  return undefined;
}

function CorrelationCard({ data }: { data: PortfolioResponse }) {
  const coins = data.correlation_coins;
  if (coins.length < 2) return null;
  return (
    <Card>
      <CardHeader
        title="Return correlation"
        meta="Candle-by-candle equity returns; green pairs are the ones diversification actually pays for"
      />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[420px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="bg-canvas/40 font-sans text-xs text-muted">
            <tr>
              <th scope="col" className="px-3 py-1.5 text-left font-medium">
                Pair
              </th>
              {coins.map((coin) => (
                <th key={coin} scope="col" className="px-2 py-1.5 text-right font-medium">
                  {coin}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {coins.map((coin, row) => (
              <tr key={coin} className="border-t border-line">
                <th scope="row" className="px-3 py-1.5 text-left font-semibold text-muted">
                  <span className="flex items-center gap-1.5">
                    <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: coinMeta(coin).color }} />
                    {coin}
                  </span>
                </th>
                {coins.map((other, column) => {
                  const value = data.correlation_matrix[row]?.[column] ?? null;
                  const diagonal = row === column;
                  return (
                    <td
                      key={other}
                      style={diagonal || value == null ? undefined : { backgroundColor: correlationTint(value) }}
                      className={cn(
                        "px-2 py-1.5 text-right",
                        diagonal ? "text-faint" : value == null ? "text-faint/60" : value > 0.7 ? "text-down" : value < 0.3 ? "text-up" : "text-muted",
                      )}
                      title={value == null ? "Too few overlapping candles to measure" : `${coin} vs ${other}`}
                    >
                      {value == null ? "—" : value.toFixed(2)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
