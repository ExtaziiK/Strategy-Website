"use client";
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import {
  ChartTooltip,
  FillKey,
  HistogramChart,
  LineKey,
  TICK_TEXT,
  TOKENS,
  TooltipRow,
  stepKey,
  useElementWidth,
  type HistogramBar,
  type HistogramMarker,
} from "@/components/charts/svg";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, Spinner } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented, ToggleChip } from "@/components/ui/segmented";
import { api } from "@/lib/api";
import { linearScale, logScale, logTicks, nearestIndex, niceLinear, usdAxisFormatter } from "@/lib/chart-math";
import { cn, errorMessage, formatPct, formatUsd } from "@/lib/format";
import {
  MC_MAX_RUIN_PCT,
  MC_MAX_SEED,
  MC_MIN_RUIN_PCT,
  type MonteCarloMethod,
  type MonteCarloRequest,
  type MonteCarloSummary,
} from "@/lib/research-types";
import type { StrategyConfig } from "@/lib/types";

interface Props {
  config: StrategyConfig;
  name: string;
}

const METHODS: { value: MonteCarloMethod; label: string; hint: string }[] = [
  {
    value: "bootstrap",
    label: "Bootstrap",
    hint: "Draws trades with replacement, so the final balance varies too: a confidence interval on what this edge could earn over the same number of trades.",
  },
  {
    value: "shuffle",
    label: "Shuffle order",
    hint: "Reorders the same trades. Every path ends at the real final balance, so only the drawdown along the way changes.",
  },
];

const SIMULATIONS = ["250", "500", "1000", "2000"] as const;
type Simulations = (typeof SIMULATIONS)[number];

const DEFAULT_SEED = 42;
const MIN_TRADES = 2;

interface Run {
  status: "running" | "done" | "error";
  data?: MonteCarloSummary;
  /** The request that produced `data`, to tell when the settings have changed since. */
  signature?: string;
  error?: string;
}

const signatureOf = (request: MonteCarloRequest) => JSON.stringify(request);
const newSeed = () => Math.floor(Math.random() * MC_MAX_SEED);
const ddText = (value: number) => (value > 0 ? `−${value.toFixed(1)}%` : "0.0%");
/** Whole percents once a return reaches 10%, so a range still fits its tile. */
const roiText = (value: number) => formatPct(value, { digits: Math.abs(value) >= 10 ? 0 : 1 });

export function MonteCarloView({ config, name }: Props) {
  const [method, setMethod] = useState<MonteCarloMethod>("bootstrap");
  const [simulations, setSimulations] = useState<Simulations>("500");
  const [ruinPct, setRuinPct] = useState(50);
  const [seed, setSeed] = useState(DEFAULT_SEED);
  const [run, setRun] = useState<Run | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const controlsRef = useRef<HTMLDivElement>(null);

  useEffect(() => () => controller.current?.abort(), []);

  const request = useMemo<MonteCarloRequest>(
    () => ({ config, simulations: Number(simulations), method, ruin_drawdown_pct: ruinPct, seed }),
    [config, simulations, method, ruinPct, seed],
  );

  const start = useCallback(
    (overrides?: Partial<MonteCarloRequest>) => {
      // Number fields hold on to text they can't accept yet (e.g. "150" as a percentage).
      const invalid = controlsRef.current?.querySelector<HTMLElement>("[data-invalid]");
      if (invalid) {
        invalid.focus();
        setProblem("Fix the highlighted field first.");
        return;
      }
      setProblem(null);
      const payload = { ...request, ...overrides };
      controller.current?.abort();
      const next = new AbortController();
      controller.current = next;
      // Keep the previous result on screen, dimmed, until the new one lands.
      setRun((r) => ({ status: "running", data: r?.data, signature: r?.signature }));
      api.monteCarlo(payload, next.signal).then(
        (data) => {
          if (!next.signal.aborted) setRun({ status: "done", data, signature: signatureOf(payload) });
        },
        (err) => {
          if (!next.signal.aborted) {
            setRun((r) => ({ ...r, status: "error", error: errorMessage(err, "The Monte Carlo run failed.") }));
          }
        },
      );
    },
    [request],
  );

  const reroll = () => {
    const next = newSeed();
    setSeed(next);
    start({ seed: next });
  };

  const data = run?.data;
  const running = run?.status === "running";
  const stale = Boolean(data && run?.signature && run.signature !== signatureOf(request));
  const methodMeta = METHODS.find((m) => m.value === method) ?? METHODS[0];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Monte Carlo stress test"
          meta={`Re-sequence the trades of ${name || "this strategy"} to see the range of outcomes it could have had`}
          actions={<Badge tone="brand">{Number(simulations).toLocaleString("en-US")} paths</Badge>}
        />
        <div ref={controlsRef} className="space-y-4 p-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-[auto_auto_minmax(0,1fr)]">
            <Field label="Method">
              <Segmented label="Resampling method" value={method} onChange={setMethod} options={METHODS} className="h-9" />
            </Field>
            <Field label="Simulations">
              <Segmented
                label="Number of simulations"
                value={simulations}
                onChange={setSimulations}
                options={SIMULATIONS.map((value) => ({ value, label: Number(value).toLocaleString("en-US") }))}
                className="h-9"
              />
            </Field>
            <div className="grid grid-cols-[7rem_minmax(0,13rem)] gap-3">
              <Field label="Ruin drawdown" hint={`${MC_MIN_RUIN_PCT}–${MC_MAX_RUIN_PCT}%`}>
                <NumberInput value={ruinPct} onChange={setRuinPct} min={MC_MIN_RUIN_PCT} max={MC_MAX_RUIN_PCT} step={5} suffix="%" />
              </Field>
              <Field label="Seed" hint="Same seed, same paths">
                <div className="flex gap-1.5">
                  <NumberInput value={seed} onChange={setSeed} min={0} max={MC_MAX_SEED} integer aria-label="Random seed" />
                  <Button
                    variant="secondary"
                    icon="dice"
                    onClick={reroll}
                    disabled={running}
                    title="Draw a new random seed and run again"
                  >
                    Re-roll
                  </Button>
                </div>
              </Field>
            </div>
          </div>
          <p className="text-xs text-faint">{methodMeta.hint}</p>

          {problem && (
            <p role="alert" className="flex items-start gap-1.5 text-xs text-down">
              <Icon name="alert" size={14} className="mt-px shrink-0" />
              {problem}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <Button variant="primary" icon="play" loading={running} onClick={() => start()}>
              Run simulation
            </Button>
            {running && (
              <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
                <Spinner size={12} /> Backtesting once, then simulating {Number(simulations).toLocaleString("en-US")} paths…
              </span>
            )}
            {data && !running && <span className="text-xs text-faint">{(data.elapsed_ms / 1000).toFixed(1)}s</span>}
            {stale && !running && (
              <button
                type="button"
                onClick={() => start()}
                className="inline-flex h-6 items-center gap-1.5 rounded-md border border-warn/30 bg-warn/10 px-2 text-xs font-medium text-warn transition-colors hover:bg-warn/15 focus-visible:outline-2 focus-visible:outline-brand"
              >
                <Icon name="refresh" size={12} />
                Settings changed: run again
              </button>
            )}
          </div>
        </div>
      </Card>

      {run?.status === "error" && (
        <Alert tone="error" title="The Monte Carlo run failed" action={<Button size="sm" onClick={() => start()}>Try again</Button>}>
          {run.error}
        </Alert>
      )}

      {data && (
        <div aria-busy={running} className={cn("space-y-4 transition-opacity", running && "pointer-events-none opacity-50")}>
          {data.trade_count < MIN_TRADES ? <TooFewTrades count={data.trade_count} /> : <Results data={data} />}
        </div>
      )}
    </div>
  );
}

function TooFewTrades({ count }: { count: number }) {
  return (
    <Card className="flex flex-col items-center px-6 py-12 text-center">
      <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-line bg-raised text-muted">
        <Icon name="dice" size={22} />
      </div>
      <h2 className="mt-4 text-base font-semibold text-fg">Not enough trades to stress-test</h2>
      <p className="mt-1.5 max-w-md text-sm text-muted">
        This backtest closed {count === 0 ? "no trades" : count === 1 ? "a single trade" : `${count} trades`}. Re-sequencing needs at
        least {MIN_TRADES}, and a meaningful spread needs dozens: widen the period or loosen the entry rules, then run it again.
      </p>
    </Card>
  );
}

function Results({ data }: { data: MonteCarloSummary }) {
  const [scale, setScale] = useState<"linear" | "log">("linear");
  const [showPaths, setShowPaths] = useState(true);
  const methodLabel = METHODS.find((m) => m.value === data.method)?.label.toLowerCase() ?? data.method;

  return (
    <>
      <SummaryTiles data={data} />
      <Card>
        <CardHeader
          title="Equity paths"
          meta={`Balance after each trade across ${data.simulations.toLocaleString("en-US")} ${methodLabel} paths of ${data.trade_count} trades`}
          actions={
            <>
              {data.sample_paths.length > 0 && (
                <ToggleChip
                  pressed={showPaths}
                  onClick={() => setShowPaths((v) => !v)}
                  swatch={<LineKey color={TOKENS.muted} width={1} />}
                  title="Draw a handful of individual simulated paths, from the best outcome to the worst"
                >
                  Sample paths
                </ToggleChip>
              )}
              <Segmented
                label="Balance axis"
                value={scale}
                onChange={setScale}
                options={[
                  { value: "linear", label: "Linear" },
                  { value: "log", label: "Log" },
                ]}
              />
            </>
          }
        />
        <FanChart data={data} log={scale === "log"} showPaths={showPaths} />
        <Checkpoints data={data} />
      </Card>
      <RoiHistogram data={data} />
    </>
  );
}

// ── KPI strip ────────────────────────────────────────────────────────────────

function SummaryTiles({ data }: { data: MonteCarloSummary }) {
  const shuffle = data.method === "shuffle";
  const ruinTone = data.prob_ruin_pct <= 0 ? "up" : data.prob_ruin_pct < 5 ? "warn" : "down";
  const tiles: { label: string; value: string; tone?: "up" | "down" | "warn"; sub: string; title?: string }[] = [
    {
      label: "Median final balance",
      value: formatUsd(data.median_final_balance, 0),
      tone: data.median_roi_pct > 0 ? "up" : data.median_roi_pct < 0 ? "down" : undefined,
      sub: `${formatPct(data.median_roi_pct, { digits: 1 })} ROI · actual ${formatPct(data.actual_roi_pct, { digits: 1 })}`,
      title: "The middle outcome: half the simulated paths ended above it, half below",
    },
    {
      label: "5th–95th percentile",
      value:
        data.p5_roi_pct === data.p95_roi_pct
          ? formatPct(data.p5_roi_pct, { digits: 1 })
          : `${roiText(data.p5_roi_pct)} to ${roiText(data.p95_roi_pct)}`,
      sub: shuffle
        ? "Shuffle keeps the final balance fixed"
        : `${formatUsd(data.p5_final_balance, 0)} – ${formatUsd(data.p95_final_balance, 0)}`,
      title: `90% of the simulated paths ended between ${formatPct(data.p5_roi_pct)} and ${formatPct(data.p95_roi_pct)}`,
    },
    {
      label: "Probability of profit",
      value: `${data.prob_profit_pct.toFixed(1)}%`,
      tone: data.prob_profit_pct >= 50 ? "up" : "down",
      sub: `Paths ending above ${formatUsd(data.initial_balance, 0)}`,
    },
    {
      label: "95th pct max drawdown",
      value: ddText(data.p95_max_drawdown_pct),
      tone: data.p95_max_drawdown_pct > 0 ? "down" : undefined,
      sub: `Worst ${ddText(data.worst_max_drawdown_pct)} · actual ${ddText(data.actual_max_drawdown_pct)}`,
      title:
        "1 path in 20 fell further than this from its peak. Measured on closed trades, so the actual figure can sit below the backtest's candle-level drawdown.",
    },
    {
      label: `Risk of ruin (≥${data.ruin_drawdown_pct.toFixed(0)}% DD)`,
      value: `${data.prob_ruin_pct.toFixed(1)}%`,
      tone: ruinTone,
      sub: `Median drawdown ${ddText(data.median_max_drawdown_pct)}`,
      title: `Share of paths whose drawdown reached ${data.ruin_drawdown_pct}% at some point`,
    },
  ];
  // One row once the results column can hold it (the range tile gets a little extra width), two
  // columns below that with the fifth tile spanning both, so the hairline grid never has a hole.
  return (
    <div className="@container">
      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line @3xl:grid-cols-[1fr_1.3fr_1fr_1fr_1fr]">
        {tiles.map((tile) => (
          <div key={tile.label} title={tile.title} className="min-w-0 bg-panel px-4 py-3 last:col-span-2 @3xl:last:col-span-1">
            <dt className="truncate text-xs text-muted">{tile.label}</dt>
            <dd
              className={cn(
                "mt-1 truncate font-mono text-xl font-semibold leading-7 tabular-nums",
                tile.tone === "up" ? "text-up" : tile.tone === "down" ? "text-down" : tile.tone === "warn" ? "text-warn" : "text-fg",
              )}
            >
              {tile.value}
            </dd>
            <dd className="mt-0.5 text-xs tabular-nums text-muted">{tile.sub}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

// ── Percentile fan ───────────────────────────────────────────────────────────

const F_MARGIN = { top: 14, right: 16, bottom: 30, left: 64 };
const F_HEIGHT = 340;

/** Band fills: a wash, never a block. The inner band is a second, denser coat of the same hue. */
const OUTER_OPACITY = 0.12;
const INNER_OPACITY = 0.22;

function FanChart({ data, log, showPaths }: { data: MonteCarloSummary; log: boolean; showPaths: boolean }) {
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const bands = data.bands;

  const geometry = useMemo(() => {
    if (!width || bands.length < 2) return null;
    const innerW = Math.max(10, width - F_MARGIN.left - F_MARGIN.right);
    const innerH = Math.max(10, F_HEIGHT - F_MARGIN.top - F_MARGIN.bottom);
    const base = F_MARGIN.top + innerH;
    const xs = bands.map((b) => b.trade_index);
    const x = linearScale(0, data.trade_count || 1, F_MARGIN.left, F_MARGIN.left + innerW);

    let lo = data.initial_balance;
    let hi = data.initial_balance;
    let minPositive = Infinity;
    const take = (v: number) => {
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      if (v > 0 && v < minPositive) minPositive = v;
    };
    for (const b of bands) {
      take(b.p5);
      take(b.p95);
      take(b.actual);
    }
    if (showPaths) for (const path of data.sample_paths) for (const v of path) take(v);

    // A log axis needs a positive floor; a wiped-out path (0) is pinned to it.
    const useLog = log && Number.isFinite(minPositive) && hi > minPositive;
    let y: (value: number) => number;
    let ticks: number[];
    if (useLog) {
      const d0 = minPositive / 1.05;
      const d1 = hi * 1.05;
      y = logScale(d0, d1, base, F_MARGIN.top);
      ticks = logTicks(d0, d1);
    } else {
      const axis = niceLinear(lo, hi, 5);
      y = linearScale(axis.domain[0], axis.domain[1], base, F_MARGIN.top);
      ticks = axis.ticks;
    }

    const px = xs.map(x);
    const path = (values: number[]) => {
      let d = "";
      for (let i = 0; i < values.length; i++) d += `${i ? "L" : "M"}${px[i].toFixed(1)},${y(values[i]).toFixed(1)}`;
      return d;
    };
    const area = (upper: number[], lower: number[]) => {
      let d = path(upper);
      for (let i = lower.length - 1; i >= 0; i--) d += `L${px[i].toFixed(1)},${y(lower[i]).toFixed(1)}`;
      return `${d}Z`;
    };
    const col = (key: "p5" | "p25" | "p50" | "p75" | "p95" | "actual") => bands.map((b) => b[key]);

    const xTicks = niceLinear(0, data.trade_count, Math.max(2, Math.floor(innerW / 90)))
      .ticks.filter((t) => t >= 0 && t <= data.trade_count && Number.isInteger(t));

    return {
      innerW,
      base,
      xs,
      px,
      x,
      y,
      ticks,
      xTicks,
      format: usdAxisFormatter(ticks),
      outer: area(col("p95"), col("p5")),
      inner: area(col("p75"), col("p25")),
      median: path(col("p50")),
      actual: path(col("actual")),
      samples: showPaths ? data.sample_paths.map(path) : [],
      startY: y(data.initial_balance),
      useLog,
    };
  }, [bands, data.initial_balance, data.sample_paths, data.trade_count, log, showPaths, width]);

  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (!geometry) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const share = (e.clientX - rect.left - F_MARGIN.left) / geometry.innerW;
    setHover(nearestIndex(geometry.xs, share * data.trade_count));
  };

  const band = hover != null ? bands[hover] : undefined;
  const hx = hover != null ? geometry?.px[hover] : undefined;

  return (
    <div className="px-4 pb-2 pt-3">
      <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5">
          <FillKey color={TOKENS.brand} opacity={OUTER_OPACITY * 2} />
          5th–95th pct
        </span>
        <span className="inline-flex items-center gap-1.5">
          <FillKey color={TOKENS.brand} opacity={(OUTER_OPACITY + INNER_OPACITY) * 2} />
          25th–75th pct
        </span>
        <span className="inline-flex items-center gap-1.5">
          <LineKey color={TOKENS.brandSoft} dashed />
          Median
        </span>
        <span className="inline-flex items-center gap-1.5">
          <LineKey color={TOKENS.fg} width={2.5} />
          Actual backtest
        </span>
        {showPaths && data.sample_paths.length > 0 && (
          <span className="inline-flex items-center gap-1.5">
            <LineKey color={TOKENS.muted} width={1} />
            {data.sample_paths.length} sample paths
          </span>
        )}
        {log && geometry && !geometry.useLog && <span className="text-faint">Log axis needs a positive range: showing linear</span>}
      </div>
      <div
        ref={ref}
        className="relative rounded focus-visible:outline-2 focus-visible:outline-brand"
        style={{ height: F_HEIGHT }}
        tabIndex={0}
        role="group"
        aria-label={`Percentile fan of ${data.simulations} simulated equity paths over ${data.trade_count} trades. Use the arrow keys to read each trade.`}
        onKeyDown={(e) => {
          const next = stepKey(e, hover, bands.length);
          if (next !== null) setHover(next);
        }}
        onBlur={() => setHover(null)}
      >
        {geometry && (
          <svg
            width={width}
            height={F_HEIGHT}
            aria-hidden="true"
            className="block"
            onPointerMove={onPointerMove}
            onPointerLeave={() => setHover(null)}
          >
            <rect width={width} height={F_HEIGHT} fill="transparent" />
            {geometry.ticks.map((t) => (
              <g key={`y${t}`}>
                <line
                  x1={F_MARGIN.left}
                  x2={F_MARGIN.left + geometry.innerW}
                  y1={geometry.y(t)}
                  y2={geometry.y(t)}
                  stroke={TOKENS.line}
                  strokeWidth={1}
                />
                <text x={F_MARGIN.left - 8} y={geometry.y(t)} dy="0.32em" textAnchor="end" className={TICK_TEXT}>
                  {geometry.format(t)}
                </text>
              </g>
            ))}
            <line
              x1={F_MARGIN.left}
              x2={F_MARGIN.left + geometry.innerW}
              y1={geometry.base}
              y2={geometry.base}
              stroke={TOKENS.lineStrong}
              strokeWidth={1}
            />
            {geometry.xTicks.map((t) => (
              <text key={`x${t}`} x={geometry.x(t)} y={geometry.base + 16} textAnchor="middle" className={TICK_TEXT}>
                {t.toLocaleString("en-US")}
              </text>
            ))}
            <text x={F_MARGIN.left + geometry.innerW} y={geometry.base + 27} textAnchor="end" className="fill-faint text-[10px]">
              Trades
            </text>

            <path d={geometry.outer} fill={TOKENS.brand} fillOpacity={OUTER_OPACITY} />
            <path d={geometry.inner} fill={TOKENS.brand} fillOpacity={INNER_OPACITY} />
            {geometry.samples.map((d, i) => (
              <path key={i} d={d} fill="none" stroke={TOKENS.muted} strokeOpacity={0.35} strokeWidth={1} strokeLinejoin="round" />
            ))}

            {/* Starting balance: the line every path has to stay above to be in profit. */}
            <line
              x1={F_MARGIN.left}
              x2={F_MARGIN.left + geometry.innerW}
              y1={geometry.startY}
              y2={geometry.startY}
              stroke={TOKENS.muted}
              strokeWidth={1.5}
              strokeDasharray="6 4"
            />
            <text x={F_MARGIN.left + 6} y={geometry.startY - 5} className="fill-muted text-[10px] tabular-nums">
              Start {formatUsd(data.initial_balance, 0)}
            </text>

            <path
              d={geometry.median}
              fill="none"
              stroke={TOKENS.brandSoft}
              strokeWidth={1.75}
              strokeDasharray="6 4"
              strokeLinejoin="round"
            />
            <path d={geometry.actual} fill="none" stroke={TOKENS.fg} strokeWidth={2.5} strokeLinejoin="round" strokeLinecap="round" />

            {band && hx != null && (
              <g>
                <line x1={hx} x2={hx} y1={F_MARGIN.top} y2={geometry.base} stroke={TOKENS.lineStrong} strokeWidth={1} />
                <circle cx={hx} cy={geometry.y(band.p50)} r={3.5} fill={TOKENS.brandSoft} stroke={TOKENS.surface} strokeWidth={2} />
                <circle cx={hx} cy={geometry.y(band.actual)} r={4.5} fill={TOKENS.fg} stroke={TOKENS.surface} strokeWidth={2} />
              </g>
            )}
          </svg>
        )}
        {geometry && band && hx != null && (
          <ChartTooltip
            x={hx}
            y={Math.min(geometry.base - 60, Math.max(F_MARGIN.top + 60, geometry.y(band.p50)))}
            width={width}
            title={band.trade_index === 0 ? "Before the first trade" : `After trade ${band.trade_index} of ${data.trade_count}`}
          >
            <TooltipRow swatch={<LineKey color={TOKENS.fg} width={2.5} />} label="Actual" value={formatUsd(band.actual, 0)} />
            <TooltipRow swatch={<FillKey color={TOKENS.brand} opacity={0.3} />} label="95th pct" value={formatUsd(band.p95, 0)} />
            <TooltipRow swatch={<FillKey color={TOKENS.brand} opacity={0.6} />} label="75th pct" value={formatUsd(band.p75, 0)} />
            <TooltipRow swatch={<LineKey color={TOKENS.brandSoft} dashed />} label="Median" value={formatUsd(band.p50, 0)} />
            <TooltipRow swatch={<FillKey color={TOKENS.brand} opacity={0.6} />} label="25th pct" value={formatUsd(band.p25, 0)} />
            <TooltipRow swatch={<FillKey color={TOKENS.brand} opacity={0.3} />} label="5th pct" value={formatUsd(band.p5, 0)} />
          </ChartTooltip>
        )}
      </div>
    </div>
  );
}

/** The fan as numbers, at a quarter, half, three quarters and all of the trades. */
function Checkpoints({ data }: { data: MonteCarloSummary }) {
  const { bands, trade_count: tradeCount } = data;
  const columns = useMemo(() => {
    const xs = bands.map((b) => b.trade_index);
    const picked = new Set<number>();
    for (const share of [0.25, 0.5, 0.75, 1]) {
      const i = nearestIndex(xs, share * tradeCount);
      if (i > 0) picked.add(i);
    }
    return [...picked].sort((a, b) => a - b).map((i) => bands[i]);
  }, [bands, tradeCount]);

  const rows: { label: string; key: "p95" | "p75" | "p50" | "p25" | "p5" | "actual"; strong?: boolean }[] = [
    { label: "95th pct", key: "p95" },
    { label: "75th pct", key: "p75" },
    { label: "Median", key: "p50", strong: true },
    { label: "25th pct", key: "p25" },
    { label: "5th pct", key: "p5" },
    { label: "Actual", key: "actual", strong: true },
  ];

  if (!columns.length) return null;
  return (
    <div className="overflow-x-auto border-t border-line">
      <table className="w-full min-w-[520px] border-collapse font-mono text-[11px] tabular-nums">
        <caption className="sr-only">Simulated balance percentiles at checkpoints through the trades</caption>
        <thead className="bg-canvas/40 font-sans text-xs text-muted">
          <tr>
            <th scope="col" className="px-4 py-1.5 text-left font-medium">
              Balance after
            </th>
            {columns.map((band) => (
              <th key={band.trade_index} scope="col" className="px-3 py-1.5 text-right font-medium">
                {band.trade_index === tradeCount ? `Trade ${band.trade_index} (final)` : `Trade ${band.trade_index}`}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key} className="border-t border-line">
              <th scope="row" className={cn("px-4 py-1.5 text-left font-sans font-medium", row.strong ? "text-fg" : "text-muted")}>
                {row.label}
              </th>
              {columns.map((band) => (
                <td
                  key={band.trade_index}
                  className={cn("px-3 py-1.5 text-right", row.strong ? "font-semibold text-fg" : "text-muted")}
                >
                  {formatUsd(band[row.key], 0)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ── Final ROI distribution ───────────────────────────────────────────────────

function RoiHistogram({ data }: { data: MonteCarloSummary }) {
  const bins = useMemo<HistogramBar[]>(
    () => data.final_roi_histogram.map((b) => ({ min: b.bin_min, max: b.bin_max, count: b.count })),
    [data.final_roi_histogram],
  );
  const markers = useMemo<HistogramMarker[]>(() => {
    if (!bins.length) return [];
    const out: HistogramMarker[] = [
      { value: data.actual_roi_pct, label: `Actual ${formatPct(data.actual_roi_pct, { digits: 1 })}`, tone: "strong" },
    ];
    // Under "shuffle" every path ends where the backtest did: the median is the actual.
    if (data.method === "bootstrap") {
      out.push({ value: data.median_roi_pct, label: `Median ${formatPct(data.median_roi_pct, { digits: 1 })}`, tone: "reference" });
    }
    if (bins[0].min < 0 && bins[bins.length - 1].max > 0) out.push({ value: 0, label: "Break-even", tone: "reference" });
    return out;
  }, [bins, data.actual_roi_pct, data.median_roi_pct, data.method]);

  if (!bins.length) return null;
  const span = bins[bins.length - 1].max - bins[0].min;
  const digits = span < 10 ? 1 : 0;
  // Every path in one bin (always the case under "shuffle"): a one-bar chart says less than the number.
  const single = bins.filter((b) => b.count > 0).length <= 1;

  return (
    <Card>
      <CardHeader
        title="Final return distribution"
        meta={`Where the ${data.simulations.toLocaleString("en-US")} simulated paths finished`}
        actions={
          <Badge tone={data.prob_profit_pct >= 50 ? "up" : "down"}>{data.prob_profit_pct.toFixed(1)}% profitable</Badge>
        }
      />
      <div className="space-y-3 p-4">
        {single ? (
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 rounded-md border border-line bg-canvas/40 px-4 py-5">
            <span
              className={cn(
                "font-mono text-3xl font-semibold",
                data.median_roi_pct > 0 ? "text-up" : data.median_roi_pct < 0 ? "text-down" : "text-fg",
              )}
            >
              {formatPct(data.median_roi_pct)}
            </span>
            <span className="text-sm text-muted">
              every one of the {data.simulations.toLocaleString("en-US")} paths finished here ({formatUsd(data.median_final_balance, 0)})
            </span>
          </div>
        ) : (
          <HistogramChart
            bins={bins}
            markers={markers}
            formatValue={(v) => formatPct(v, { digits })}
            unit={{ one: "path", many: "paths" }}
            ariaLabel={`Histogram of final returns across ${data.simulations} simulated paths`}
          />
        )}
        <p className="text-xs text-faint">
          {data.method === "shuffle"
            ? "Shuffling reorders the same trades, so every path ends at the backtest's own balance. Switch to Bootstrap to see how much the return itself could vary."
            : `90% of paths returned between ${formatPct(data.p5_roi_pct, { digits: 1 })} and ${formatPct(data.p95_roi_pct, { digits: 1 })}. Bootstrap assumes future trades are drawn from the same distribution as these ${data.trade_count}.`}
        </p>
      </div>
    </Card>
  );
}
