"use client";
import { memo, useMemo, useState, type PointerEvent, type ReactNode } from "react";
import {
  ChartTooltip,
  HistogramChart,
  LineKey,
  ShapeKey,
  TICK_TEXT,
  TOKENS,
  TooltipRow,
  stepKey,
  useElementWidth,
  type HistogramMarker,
} from "@/components/charts/svg";
import { Metric } from "@/components/research/controls";
import { Icon } from "@/components/ui/icons";
import { Card } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { linearScale, niceLinear } from "@/lib/chart-math";
import { cn, formatDateUTC, formatPct, formatSignedUsd } from "@/lib/format";
import {
  distributionStats,
  excursionPoints,
  excursionStats,
  sessionBuckets,
  sideStats,
  signAlignedHistogram,
  singleSession,
  weekdayBuckets,
  type BucketStats,
  type ExcursionPoint,
  type SideStats,
} from "@/lib/trade-diagnostics";
import type { TradeRecord } from "@/lib/types";
import { REASONS } from "./TradeTable";

type Tab = "distribution" | "excursion" | "timing";

const TABS: { value: Tab; label: string }[] = [
  { value: "distribution", label: "P&L distribution" },
  { value: "excursion", label: "MAE / MFE" },
  { value: "timing", label: "Timing & side" },
];

interface Props {
  trades: TradeRecord[];
  intraday: boolean;
  /** Show a trade on the price chart (its index in `trades`). */
  onSelectTrade?: (index: number) => void;
}

/**
 * How the closed trades are distributed, how far each one ran for and against the position while
 * it was open, and when and on which side the P&L was made. Everything is derived from
 * `result.trades` in the browser, so the panel costs no extra request.
 *
 * Memoised: the charts here only depend on the trades; focusing a trade must not redraw them.
 */
export const TradeDiagnostics = memo(function TradeDiagnostics({ trades, intraday, onSelectTrade }: Props) {
  const [open, setOpen] = useState(true);
  const [tab, setTab] = useState<Tab>("distribution");

  return (
    <Card>
      <div className={cn("flex min-h-11 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2", open && "border-b border-line")}>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="inline-flex cursor-pointer items-center gap-2 rounded text-sm font-semibold text-fg focus-visible:outline-2 focus-visible:outline-brand"
        >
          <Icon
            name="chevronRight"
            size={14}
            className={cn("text-muted transition-transform motion-reduce:transition-none", open && "rotate-90")}
          />
          Trade diagnostics
          <span className="font-mono text-xs font-normal tabular-nums text-faint">{trades.length}</span>
        </button>
        {open && (
          <div className="ml-auto">
            <Segmented label="Diagnostics view" value={tab} onChange={setTab} options={TABS} />
          </div>
        )}
      </div>
      {open &&
        (tab === "distribution" ? (
          <DistributionPanel trades={trades} />
        ) : tab === "excursion" ? (
          <ExcursionPanel trades={trades} intraday={intraday} onSelectTrade={onSelectTrade} />
        ) : (
          <TimingPanel trades={trades} />
        ))}
    </Card>
  );
});

const toneOf = (value: number): "up" | "down" | undefined => (value > 0 ? "up" : value < 0 ? "down" : undefined);

function Note({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-start gap-1.5 text-xs text-muted">
      <Icon name="info" size={14} className="mt-px shrink-0 text-faint" />
      <span>{children}</span>
    </p>
  );
}

// ── Tab 1: P&L distribution ──────────────────────────────────────────────────

function skewReading(skew: number | null): string {
  if (skew == null) return "Too few distinct returns to measure the shape of the distribution.";
  if (skew > 0.5) return "Returns skew right: a few large winners carry the results, with many small losses between them.";
  if (skew < -0.5) return "Returns skew left: frequent small gains with occasional large losses, which is the profile hurt most by a tail event.";
  return "Returns are roughly symmetric around the mean.";
}

function DistributionPanel({ trades }: { trades: TradeRecord[] }) {
  const stats = useMemo(() => distributionStats(trades), [trades]);
  const bins = useMemo(() => signAlignedHistogram(trades.map((t) => t.pnl_pct)), [trades]);
  const markers = useMemo<HistogramMarker[]>(
    () =>
      stats
        ? [
            { value: stats.median, label: `Median ${formatPct(stats.median)}`, tone: "strong" },
            { value: stats.mean, label: `Mean ${formatPct(stats.mean)}`, tone: "reference" },
          ]
        : [],
    [stats],
  );
  if (!stats || !bins.length) return null;

  const span = bins[bins.length - 1].max - bins[0].min;
  const digits = span < 10 ? 1 : 0;
  const gap = stats.mean - stats.median;

  return (
    <div className="space-y-4 p-4">
      <dl className="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-x-4 gap-y-3">
        <Metric label="Wins / losses" value={`${stats.wins} / ${stats.losses}`} title="Trades with a net P&L above / below 0" />
        <Metric label="Win rate" value={`${stats.winRate.toFixed(1)}%`} tone={stats.winRate >= 50 ? "up" : "down"} />
        <Metric label="Median return" value={formatPct(stats.median)} tone={toneOf(stats.median)} title="The typical trade, on margin" />
        <Metric label="Mean return" value={formatPct(stats.mean)} tone={toneOf(stats.mean)} title="Average return per trade, on margin" />
        <Metric label="Std deviation" value={`${stats.stdev.toFixed(2)}%`} title="Sample standard deviation of trade returns" />
        <Metric
          label="Skewness"
          value={stats.skewness == null ? "—" : stats.skewness.toFixed(2)}
          title="Above 0: a longer right tail (big winners). Below 0: a longer left tail (big losers)."
        />
        <Metric
          label="Tail ratio"
          value={stats.tailRatio == null ? "—" : stats.tailRatio.toFixed(2)}
          tone={stats.tailRatio == null ? undefined : stats.tailRatio >= 1 ? "up" : "down"}
          title="95th-percentile return over the size of the 5th: above 1, the best trades outsize the worst"
        />
        <Metric label="Best trade" value={formatPct(stats.best)} tone={toneOf(stats.best)} />
        <Metric label="Worst trade" value={formatPct(stats.worst)} tone={toneOf(stats.worst)} />
      </dl>

      <HistogramChart
        bins={bins}
        markers={markers}
        formatValue={(v) => formatPct(v, { digits })}
        unit={{ one: "trade", many: "trades" }}
        ariaLabel={`Histogram of ${stats.count} trade returns`}
      />

      <div className="space-y-1.5">
        <Note>
          Tails: the best 5% of trades returned {formatPct(stats.p95)} or more, the worst 5% {formatPct(stats.p5)} or less.{" "}
          {skewReading(stats.skewness)}
        </Note>
        {Math.abs(gap) >= 0.05 && (
          <Note>
            {gap > 0
              ? `The mean sits ${gap.toFixed(2)} pts above the median: outlier winners lift the average, so the typical trade earns less than it suggests.`
              : `The mean sits ${Math.abs(gap).toFixed(2)} pts below the median: outlier losers drag the average below the typical trade.`}
          </Note>
        )}
        <p className="text-xs text-faint">Returns are net of fees, slippage and funding, on the position&apos;s margin (leveraged).</p>
      </div>
    </div>
  );
}

// ── Tab 2: MAE / MFE excursions ──────────────────────────────────────────────

function ExcursionPanel({
  trades,
  intraday,
  onSelectTrade,
}: {
  trades: TradeRecord[];
  intraday: boolean;
  onSelectTrade?: (index: number) => void;
}) {
  const points = useMemo(() => excursionPoints(trades), [trades]);
  const stats = useMemo(() => excursionStats(points), [points]);

  if (!points.length) {
    return (
      <div className="p-4">
        <Note>This result was stored before excursion tracking existed. Run the backtest again to record each trade&apos;s MAE and MFE.</Note>
      </div>
    );
  }

  return (
    <div className="space-y-4 p-4">
      <dl className="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-x-4 gap-y-3">
        <Metric
          label="Edge ratio"
          value={stats.edgeRatio == null ? "—" : stats.edgeRatio.toFixed(2)}
          tone={stats.edgeRatio == null ? undefined : stats.edgeRatio >= 1 ? "up" : "down"}
          title="Mean MFE over mean |MAE|: above 1, trades ran further in your favour than against you"
        />
        <Metric
          label="Winners' MAE, 90%"
          value={stats.winnerMae90 == null ? "—" : formatPct(stats.winnerMae90)}
          title="90% of winning trades never sat deeper than this while open: a stop beyond it would have kept them"
        />
        <Metric
          label="Losers' median MFE"
          value={stats.loserMedianMfe == null ? "—" : formatPct(stats.loserMedianMfe)}
          title="How far the typical losing trade was in profit at its best: a profit lock there would have rescued some"
        />
        <Metric
          label="Winner capture"
          value={stats.winnerCapture == null ? "—" : `${stats.winnerCapture.toFixed(0)}%`}
          title="Median share of their best open profit that winning trades kept at the exit"
        />
      </dl>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5">
          <ShapeKey shape="circle" color={TOKENS.up} />
          Winners <span className="font-mono tabular-nums text-fg">{stats.winners}</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <ShapeKey shape="diamond" color={TOKENS.down} />
          Losers <span className="font-mono tabular-nums text-fg">{stats.losers}</span>
        </span>
        <span className="inline-flex items-center gap-1.5">
          <LineKey color={TOKENS.muted} dashed width={1.5} />
          MFE = |MAE|
        </span>
        {stats.winnerMae90 != null && stats.winnerMae90 < 0 && (
          <span className="inline-flex items-center gap-1.5">
            <LineKey color={TOKENS.brandSoft} dashed width={1.5} />
            90% of winners&apos; MAE
          </span>
        )}
        {points.length < trades.length && (
          <span className="text-faint">{trades.length - points.length} trades without excursions left out</span>
        )}
      </div>

      <ExcursionScatter points={points} winnerMae90={stats.winnerMae90} intraday={intraday} onSelect={onSelectTrade} />

      <p className="text-xs text-faint">
        MAE is the worst open loss and MFE the best open profit each trade reached, on margin (leveraged). Points above the diagonal ran
        further for the position than against it.{onSelectTrade ? " Click a point to show the trade on the price chart." : ""}
      </p>
    </div>
  );
}

const S_MARGIN = { top: 14, right: 18, bottom: 40, left: 52 };
const S_HEIGHT = 300;
/** Nearest-point hover: the pointer only has to be this close (px), not on the 8px mark itself. */
const HIT_RADIUS = 28;
const POINT_R = 4;

function diamond(cx: number, cy: number, r: number): string {
  return `M${cx} ${cy - r}L${cx + r} ${cy}L${cx} ${cy + r}L${cx - r} ${cy}Z`;
}

const pointColor = (p: ExcursionPoint) => (p.win ? TOKENS.up : p.trade.pnl < 0 ? TOKENS.down : TOKENS.faint);

function ExcursionScatter({
  points,
  winnerMae90,
  intraday,
  onSelect,
}: {
  points: ExcursionPoint[];
  winnerMae90: number | null;
  intraday: boolean;
  onSelect?: (index: number) => void;
}) {
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const geometry = useMemo(() => {
    if (!width || !points.length) return null;
    const innerW = Math.max(10, width - S_MARGIN.left - S_MARGIN.right);
    const innerH = Math.max(10, S_HEIGHT - S_MARGIN.top - S_MARGIN.bottom);
    let minMae = 0;
    let maxMfe = 0;
    for (const p of points) {
      if (p.mae < minMae) minMae = p.mae;
      if (p.mfe > maxMfe) maxMfe = p.mfe;
    }
    const xAxis = niceLinear(minMae < 0 ? minMae : -1, 0, Math.max(2, Math.floor(innerW / 80)));
    const yAxis = niceLinear(0, maxMfe > 0 ? maxMfe : 1, 5);
    const [x0, x1] = xAxis.domain;
    const [y0, y1] = yAxis.domain;
    const x = linearScale(x0, x1, S_MARGIN.left, S_MARGIN.left + innerW);
    const y = linearScale(y0, y1, S_MARGIN.top + innerH, S_MARGIN.top);
    const xStep = xAxis.ticks.length > 1 ? Math.abs(xAxis.ticks[1] - xAxis.ticks[0]) : 1;
    const yStep = yAxis.ticks.length > 1 ? Math.abs(yAxis.ticks[1] - yAxis.ticks[0]) : 1;
    return {
      innerW,
      innerH,
      x,
      y,
      xTicks: xAxis.ticks,
      yTicks: yAxis.ticks,
      xDigits: xStep < 1 ? 1 : 0,
      yDigits: yStep < 1 ? 1 : 0,
      placed: points.map((p) => ({ px: x(p.mae), py: y(p.mfe) })),
      diagonal: Math.min(-x0, y1),
      base: S_MARGIN.top + innerH,
      right: S_MARGIN.left + innerW,
      minX: x0,
    };
  }, [points, width]);

  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (!geometry) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    let best = -1;
    let bestD = HIT_RADIUS * HIT_RADIUS;
    for (let i = 0; i < geometry.placed.length; i++) {
      const dx = geometry.placed[i].px - mx;
      const dy = geometry.placed[i].py - my;
      const d = dx * dx + dy * dy;
      if (d <= bestD) {
        bestD = d;
        best = i;
      }
    }
    setHover(best >= 0 ? best : null);
  };

  const hovered = hover != null ? points[hover] : undefined;
  const at = hover != null ? geometry?.placed[hover] : undefined;
  const showStopLine = geometry && winnerMae90 != null && winnerMae90 < 0 && winnerMae90 >= geometry.minX;

  return (
    <div
      ref={ref}
      className={cn("relative rounded focus-visible:outline-2 focus-visible:outline-brand", hovered && onSelect && "cursor-pointer")}
      style={{ height: S_HEIGHT }}
      tabIndex={0}
      role="group"
      aria-label={`Scatter of ${points.length} trades, worst open loss against best open profit. Use the arrow keys to read each trade${onSelect ? " and Enter to show it on the price chart" : ""}.`}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && hovered && onSelect) {
          e.preventDefault();
          onSelect(hovered.index);
          return;
        }
        const next = stepKey(e, hover, points.length);
        if (next !== null) setHover(next);
      }}
      onBlur={() => setHover(null)}
    >
      {geometry && (
        <svg
          width={width}
          height={S_HEIGHT}
          aria-hidden="true"
          className="block"
          onPointerMove={onPointerMove}
          onPointerLeave={() => setHover(null)}
          onClick={() => {
            if (hovered && onSelect) onSelect(hovered.index);
          }}
        >
          {geometry.yTicks.map((t) => (
            <g key={`y${t}`}>
              <line
                x1={S_MARGIN.left}
                x2={geometry.right}
                y1={geometry.y(t)}
                y2={geometry.y(t)}
                stroke={t === 0 ? TOKENS.lineStrong : TOKENS.line}
                strokeWidth={1}
              />
              <text x={S_MARGIN.left - 8} y={geometry.y(t)} dy="0.32em" textAnchor="end" className={TICK_TEXT}>
                {formatPct(t, { signed: false, digits: geometry.yDigits })}
              </text>
            </g>
          ))}
          {geometry.xTicks.map((t) => (
            <g key={`x${t}`}>
              <line
                x1={geometry.x(t)}
                x2={geometry.x(t)}
                y1={S_MARGIN.top}
                y2={geometry.base}
                stroke={t === 0 ? TOKENS.lineStrong : TOKENS.line}
                strokeWidth={1}
              />
              <text x={geometry.x(t)} y={geometry.base + 16} textAnchor="middle" className={TICK_TEXT}>
                {formatPct(t, { digits: geometry.xDigits })}
              </text>
            </g>
          ))}
          <text x={S_MARGIN.left + geometry.innerW / 2} y={geometry.base + 33} textAnchor="middle" className="fill-muted text-[11px]">
            Max adverse excursion (worst open loss)
          </text>
          <text
            transform={`translate(12 ${S_MARGIN.top + geometry.innerH / 2}) rotate(-90)`}
            textAnchor="middle"
            className="fill-muted text-[11px]"
          >
            Max favourable excursion
          </text>

          {/* MFE = |MAE|: above it, a trade ran further for the position than against it. */}
          <line
            x1={geometry.x(0)}
            y1={geometry.y(0)}
            x2={geometry.x(-geometry.diagonal)}
            y2={geometry.y(geometry.diagonal)}
            stroke={TOKENS.muted}
            strokeWidth={1.5}
            strokeDasharray="6 4"
          />
          {showStopLine && (
            <g>
              <line
                x1={geometry.x(winnerMae90)}
                x2={geometry.x(winnerMae90)}
                y1={S_MARGIN.top}
                y2={geometry.base}
                stroke={TOKENS.brandSoft}
                strokeWidth={1.5}
                strokeDasharray="6 4"
              />
              <text
                x={geometry.x(winnerMae90) + (geometry.x(winnerMae90) > S_MARGIN.left + 120 ? -6 : 6)}
                y={S_MARGIN.top + 11}
                textAnchor={geometry.x(winnerMae90) > S_MARGIN.left + 120 ? "end" : "start"}
                className="fill-muted text-[11px] tabular-nums"
              >
                90% of winners {formatPct(winnerMae90)}
              </text>
            </g>
          )}

          {points.map((p, i) => {
            const { px, py } = geometry.placed[i];
            const color = pointColor(p);
            return p.trade.pnl < 0 ? (
              <path key={i} d={diamond(px, py, POINT_R + 0.75)} fill={color} fillOpacity={0.75} stroke={TOKENS.surface} strokeWidth={1} />
            ) : (
              <circle key={i} cx={px} cy={py} r={POINT_R} fill={color} fillOpacity={0.75} stroke={TOKENS.surface} strokeWidth={1} />
            );
          })}
          {hovered && at && (
            <circle cx={at.px} cy={at.py} r={POINT_R + 3.5} fill="none" stroke={TOKENS.fg} strokeWidth={1.5} />
          )}
        </svg>
      )}
      {geometry && hovered && at && (
        <ChartTooltip
          x={at.px}
          y={at.py}
          width={width}
          title={`Trade #${hovered.index + 1} · ${formatDateUTC(hovered.trade.entry_date, intraday)}`}
        >
          <TooltipRow label="Side" value={(hovered.trade.side ?? "long") === "short" ? "Short" : "Long"} />
          <TooltipRow
            label="Exit"
            value={REASONS[hovered.trade.exit_reason ?? ""]?.label ?? (hovered.trade.exit_reason || "—")}
          />
          <TooltipRow label="MAE" value={formatPct(hovered.mae)} />
          <TooltipRow label="MFE" value={formatPct(hovered.mfe)} />
          <TooltipRow
            swatch={<ShapeKey shape={hovered.trade.pnl < 0 ? "diamond" : "circle"} color={pointColor(hovered)} />}
            label="Final P&L"
            value={formatPct(hovered.trade.pnl_pct)}
          />
        </ChartTooltip>
      )}
    </div>
  );
}

// ── Tab 3: timing and side ───────────────────────────────────────────────────

const TH = "px-3 py-1.5 font-medium";
const NUM = "px-3 py-1.5 text-right";

/** Net P&L as a bar either side of a zero line, scaled to the largest bucket in the table. */
function NetBar({ value, scale }: { value: number; scale: number }) {
  const share = scale > 0 ? Math.min(1, Math.abs(value) / scale) : 0;
  return (
    <span aria-hidden="true" className="relative inline-block h-2 w-16 align-middle">
      <span className="absolute inset-y-[-2px] left-1/2 w-px bg-line-strong" />
      {share > 0 && (
        <span
          className={cn("absolute inset-y-0 rounded-sm", value > 0 ? "left-1/2 bg-up/70" : "right-1/2 bg-down/70")}
          style={{ width: `${share * 50}%` }}
        />
      )}
    </span>
  );
}

function BucketTable({ title, caption, rows }: { title: string; caption: string; rows: BucketStats[] }) {
  const scale = Math.max(0, ...rows.map((r) => Math.abs(r.netPnl)));
  return (
    <div className="min-w-0 overflow-hidden rounded-md border border-line">
      <div className="flex items-baseline gap-2 border-b border-line bg-canvas/40 px-3 py-2">
        <h3 className="text-xs font-semibold text-fg">{title}</h3>
        <span className="text-xs text-faint">{caption}</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[420px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="font-sans text-xs text-muted">
            <tr>
              <th scope="col" className={cn(TH, "text-left")}>
                {title === "Day of week" ? "Day" : "Hours"}
              </th>
              <th scope="col" className={cn(TH, "text-right")}>Trades</th>
              <th scope="col" className={cn(TH, "text-right")}>Win rate</th>
              <th scope="col" className={cn(TH, "text-right")}>Avg return</th>
              <th scope="col" className={cn(TH, "text-right")}>Net P&amp;L</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const empty = row.count === 0;
              return (
                <tr key={row.label} className={cn("border-t border-line", empty && "text-faint")}>
                  <th scope="row" className={cn("px-3 py-1.5 text-left font-semibold", empty ? "text-faint" : "text-muted")}>
                    {row.label}
                  </th>
                  <td className={NUM}>{row.count}</td>
                  <td className={NUM}>{empty ? "—" : `${row.winRate.toFixed(0)}%`}</td>
                  <td className={cn(NUM, !empty && (row.avgReturn > 0 ? "text-up" : row.avgReturn < 0 ? "text-down" : undefined))}>
                    {empty ? "—" : formatPct(row.avgReturn)}
                  </td>
                  <td className={cn(NUM, "whitespace-nowrap")}>
                    {empty ? (
                      "—"
                    ) : (
                      <span className="inline-flex items-center gap-2">
                        <span className={row.netPnl > 0 ? "text-up" : row.netPnl < 0 ? "text-down" : undefined}>
                          {formatSignedUsd(row.netPnl, 0)}
                        </span>
                        <NetBar value={row.netPnl} scale={scale} />
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const profitFactorText = (pf: number | null) => (pf == null ? "—" : Number.isFinite(pf) ? pf.toFixed(2) : "∞");

function SideTable({ sides }: { sides: SideStats[] }) {
  const total = sides.reduce((acc, s) => acc + s.netPnl, 0);
  return (
    <div className="min-w-0 overflow-hidden rounded-md border border-line">
      <div className="flex items-baseline gap-2 border-b border-line bg-canvas/40 px-3 py-2">
        <h3 className="text-xs font-semibold text-fg">Long vs short</h3>
        <span className="text-xs text-faint">Where the P&amp;L came from</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="font-sans text-xs text-muted">
            <tr>
              <th scope="col" className={cn(TH, "text-left")}>Side</th>
              <th scope="col" className={cn(TH, "text-right")}>Trades</th>
              <th scope="col" className={cn(TH, "text-right")}>Win rate</th>
              <th scope="col" className={cn(TH, "text-right")}>Avg return</th>
              <th scope="col" className={cn(TH, "text-right")}>Gross profit</th>
              <th scope="col" className={cn(TH, "text-right")}>Gross loss</th>
              <th scope="col" className={cn(TH, "text-right")}>Profit factor</th>
              <th scope="col" className={cn(TH, "text-right")}>Net P&amp;L</th>
              <th scope="col" className={cn(TH, "text-right")} title="Share of the combined net P&L">
                Share
              </th>
            </tr>
          </thead>
          <tbody>
            {sides.map((side) => (
              <tr key={side.side} className="border-t border-line">
                <th scope="row" className="px-3 py-1.5 text-left font-sans font-semibold text-fg">
                  <span className="inline-flex items-center gap-1.5">
                    <span aria-hidden="true" className={cn("h-1.5 w-1.5 rounded-full", side.side === "long" ? "bg-buy" : "bg-short")} />
                    {side.label}
                  </span>
                </th>
                <td className={NUM}>{side.count}</td>
                <td className={NUM}>{side.count ? `${side.winRate.toFixed(1)}%` : "—"}</td>
                <td className={cn(NUM, side.avgReturn > 0 ? "text-up" : side.avgReturn < 0 ? "text-down" : undefined)}>
                  {side.count ? formatPct(side.avgReturn) : "—"}
                </td>
                <td className={cn(NUM, "text-muted")}>{formatSignedUsd(side.grossProfit, 0)}</td>
                <td className={cn(NUM, "text-muted")}>{formatSignedUsd(-side.grossLoss, 0)}</td>
                <td className={cn(NUM, side.profitFactor != null && (side.profitFactor >= 1 ? "text-up" : "text-down"))}>
                  {profitFactorText(side.profitFactor)}
                </td>
                <td className={cn(NUM, "font-semibold", side.netPnl > 0 ? "text-up" : side.netPnl < 0 ? "text-down" : undefined)}>
                  {formatSignedUsd(side.netPnl, 0)}
                </td>
                <td className={cn(NUM, "text-muted")}>
                  {Math.abs(total) > 1e-9 ? `${((side.netPnl / total) * 100).toFixed(0)}%` : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function TimingPanel({ trades }: { trades: TradeRecord[] }) {
  const days = useMemo(() => weekdayBuckets(trades), [trades]);
  const sessions = useMemo(() => sessionBuckets(trades), [trades]);
  const oneSession = useMemo(() => singleSession(trades), [trades]);
  const sides = useMemo(() => sideStats(trades), [trades]);
  const bothSides = sides.every((s) => s.count > 0);
  const onlySide = sides.find((s) => s.count > 0);

  return (
    <div className="space-y-4 p-4">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <BucketTable title="Day of week" caption="Entry day, UTC" rows={days} />
        {oneSession ? (
          <div className="flex items-center rounded-md border border-dashed border-line px-4 py-6">
            <Note>
              Every entry opened in the same 4-hour block (daily or weekly candles), so there is no intraday session split to show.
            </Note>
          </div>
        ) : (
          <BucketTable title="Session" caption="4-hour entry block, UTC" rows={sessions} />
        )}
      </div>
      {bothSides ? (
        <SideTable sides={sides} />
      ) : (
        onlySide && <Note>Every trade was {onlySide.side}, so there is no long vs short split.</Note>
      )}
      <p className="text-xs text-faint">
        Trades are grouped by when they were entered, in UTC. A partial take profit counts as a trade of its own, as in the trade count.
      </p>
    </div>
  );
}
