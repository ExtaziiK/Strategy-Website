"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, Spinner } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Switch } from "@/components/ui/segmented";
import { AxisEditor, Metric, axisFor, type Axis } from "./controls";
import { api } from "@/lib/api";
import { cn, errorMessage, formatNumber, formatPct } from "@/lib/format";
import {
  applyCellToConfig,
  buildGridValues,
  discoverTunableParams,
  paramToSpec,
} from "@/lib/research-params";
import {
  MAX_OPTIMIZE_COMBINATIONS,
  OBJECTIVE_METRICS,
  formatScore,
  type ObjectiveMetric,
  type OptimizeCell,
  type OptimizeParamSpec,
  type OptimizeResponse,
} from "@/lib/research-types";
import type { StrategyConfig } from "@/lib/types";

interface Props {
  config: StrategyConfig;
  name: string;
  onApplyConfig: (next: StrategyConfig) => void;
}

interface Run {
  status: "running" | "done" | "error";
  data?: OptimizeResponse;
  /** The specs that produced `data`, so any cell can be replayed onto the draft. */
  specs?: OptimizeParamSpec[];
  error?: string;
}

function cellKey(cell: OptimizeCell): string {
  return `${cell.x}:${cell.y ?? ""}`;
}

/** "∞" once a parameter set has winners and no losers at all. */
function profitFactorText(cell: OptimizeCell): string {
  if (cell.profit_factor != null) return cell.profit_factor.toFixed(2);
  return cell.total_trades > 0 && (cell.roi_pct ?? 0) > 0 ? "∞" : "—";
}

/**
 * Emerald above the anchor, crimson below it. The anchor is 0 when the grid straddles it (so a
 * losing combination always reads red) and the midpoint otherwise, which keeps contrast useful on
 * a grid of, say, win rates that are all between 40% and 60%.
 */
function makeScale(scores: number[]) {
  const lo = Math.min(...scores);
  const hi = Math.max(...scores);
  const anchor = lo < 0 && hi > 0 ? 0 : (lo + hi) / 2;
  return (score: number) => {
    const span = score >= anchor ? hi - anchor : anchor - lo;
    const strength = span > 1e-12 ? Math.min(1, Math.abs(score - anchor) / span) : 0;
    const mix = (4 + 30 * strength).toFixed(1);
    return {
      background: `color-mix(in oklab, var(--color-${score >= anchor ? "up" : "down"}) ${mix}%, transparent)`,
      strength,
      positive: score >= anchor,
    };
  };
}

export function OptimizeView({ config, name, onApplyConfig }: Props) {
  const params = useMemo(() => discoverTunableParams(config), [config]);
  const [metric, setMetric] = useState<ObjectiveMetric>("sharpe_ratio");
  const [minTrades, setMinTrades] = useState(5);
  const [sync, setSync] = useState(true);
  const [axis1, setAxis1] = useState<Axis | null>(() => axisFor(params[0]));
  const [axis2, setAxis2] = useState<Axis | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  // The strategy can change under us (a template, a copy, an applied cell), so the stored axis is
  // resolved against the current catalogue on every render rather than patched in an effect.
  const resolved1 = axis1 && params.some((p) => p.id === axis1.id) ? axis1 : axisFor(params[0]);
  const resolved2 = axis2 && params.some((p) => p.id === axis2.id) ? axis2 : null;
  const param1 = params.find((p) => p.id === resolved1?.id);
  const param2 = params.find((p) => p.id === resolved2?.id);
  const values1 = useMemo(
    () => (param1 && resolved1 ? buildGridValues(resolved1.min, resolved1.max, resolved1.step, param1.integer) : []),
    [param1, resolved1],
  );
  const values2 = useMemo(
    () => (param2 && resolved2 ? buildGridValues(resolved2.min, resolved2.max, resolved2.step, param2.integer) : []),
    [param2, resolved2],
  );
  const combinations = values1.length * (param2 ? values2.length : 1);

  let problem: string | null = null;
  if (!param1) problem = "This strategy has no parameters to sweep yet. Add a rule first.";
  else if (values1.length < 2) problem = "Parameter 1 needs at least 2 steps: widen the range or lower the step.";
  else if (param2 && values2.length < 2) problem = "Parameter 2 needs at least 2 steps: widen the range or lower the step.";
  else if (param2 && resolved2 && resolved1 && resolved2.id === resolved1.id) problem = "Pick a different second parameter.";
  else if (combinations > MAX_OPTIMIZE_COMBINATIONS) {
    problem = `${combinations} runs is over the ${MAX_OPTIMIZE_COMBINATIONS} limit. Raise a step or narrow a range.`;
  }

  const start = useCallback(() => {
    if (!param1 || problem) return;
    const specs = [paramToSpec(param1, values1, sync)];
    if (param2) specs.push(paramToSpec(param2, values2, sync));
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setSelected(null);
    setRun({ status: "running" });
    api.optimize({ config, params: specs, metric, min_trades: minTrades }, next.signal).then(
      (data) => {
        if (!next.signal.aborted) setRun({ status: "done", data, specs });
      },
      (err) => {
        if (!next.signal.aborted) {
          setRun({ status: "error", error: errorMessage(err, "The optimization failed.") });
        }
      },
    );
  }, [config, metric, minTrades, param1, param2, problem, sync, values1, values2]);

  const applyCell = (cell: OptimizeCell) => {
    const specs = run?.specs;
    if (!specs) return;
    const best = run.data?.best;
    // `best_config` is what the backend actually ran, so prefer it for the winning cell.
    if (best && run.data?.best_config && cellKey(best) === cellKey(cell)) {
      onApplyConfig(run.data.best_config);
      return;
    }
    onApplyConfig(applyCellToConfig(config, specs, cell.x, cell.y));
  };

  const data = run?.data;
  const running = run?.status === "running";

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Parameter optimizer"
          meta={`Grid-search ${name || "this strategy"} over its own history`}
          actions={
            <Badge tone={problem ? "down" : combinations > 60 ? "warn" : "brand"} title="Backtests this sweep will run">
              {combinations} {combinations === 1 ? "run" : "runs"}
            </Badge>
          }
        />
        <div className="space-y-4 p-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_7rem_auto] sm:items-end">
            <Field label="Objective metric" hint="The sweep is ranked and coloured by this">
              <Select value={metric} onChange={(e) => setMetric(e.target.value as ObjectiveMetric)}>
                {OBJECTIVE_METRICS.map((option) => (
                  <option key={option.value} value={option.value} title={option.hint}>
                    {option.label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Min trades" hint="Floor to win">
              <NumberInput value={minTrades} onChange={setMinTrades} min={0} max={500} integer />
            </Field>
            <label className="flex items-center gap-2 pb-2 text-xs text-muted sm:pb-2.5">
              <Switch checked={sync} onChange={setSync} label="Keep mirrored rules in step" />
              <span>
                Sync matching rules
                <span className="block text-faint">Move the same indicator on every side at once</span>
              </span>
            </label>
          </div>

          <AxisEditor
            index={1}
            params={params}
            axis={resolved1}
            param={param1}
            count={values1.length}
            onChange={setAxis1}
          />

          {param2 && resolved2 ? (
            <AxisEditor
              index={2}
              params={params}
              axis={resolved2}
              param={param2}
              count={values2.length}
              onChange={setAxis2}
              onRemove={() => setAxis2(null)}
            />
          ) : (
            <Button
              size="sm"
              variant="secondary"
              icon="plus"
              onClick={() => setAxis2(axisFor(params.find((p) => p.id !== resolved1?.id)))}
              disabled={params.length < 2}
            >
              Add 2nd parameter (2D heatmap)
            </Button>
          )}

          {problem && (
            <p role="alert" className="flex items-start gap-1.5 text-xs text-down">
              <Icon name="alert" size={14} className="mt-px shrink-0" />
              {problem}
            </p>
          )}

          <div className="flex items-center gap-3">
            <Button variant="primary" icon="sparkle" loading={running} disabled={!!problem} onClick={start}>
              Run optimization
            </Button>
            {running && (
              <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
                <Spinner size={12} /> Running {combinations} backtests…
              </span>
            )}
            {data && !running && (
              <span className="text-xs text-faint">
                {data.valid_combinations}/{data.total_combinations} valid · {(data.elapsed_ms / 1000).toFixed(1)}s
              </span>
            )}
          </div>
        </div>
      </Card>

      {run?.status === "error" && (
        <Alert tone="error" title="The optimization failed" action={<Button size="sm" onClick={start}>Try again</Button>}>
          {run.error}
        </Alert>
      )}

      {data && (
        <div aria-busy={running} className={cn("space-y-4 transition-opacity", running && "pointer-events-none opacity-50")}>
          <BaselineVsBest data={data} onApply={() => data.best && applyCell(data.best)} />
          {data.y_values.length > 0 ? (
            <Heatmap data={data} selected={selected} onSelect={setSelected} onApply={applyCell} />
          ) : (
            <RankedTable data={data} onApply={applyCell} />
          )}
        </div>
      )}
    </div>
  );
}

// ── Results ───────────────────────────────────────────────────────────────────

function BaselineVsBest({ data, onApply }: { data: OptimizeResponse; onApply: () => void }) {
  const { baseline, best, metric } = data;
  const delta = best?.score != null && baseline.score != null ? best.score - baseline.score : null;

  return (
    <Card>
      <CardHeader
        title="Current settings vs best found"
        meta={OBJECTIVE_METRICS.find((m) => m.value === metric)?.label}
        actions={
          best ? (
            <Button size="sm" variant="primary" icon="check" onClick={onApply}>
              Apply best to strategy
            </Button>
          ) : undefined
        }
      />
      <div className="grid grid-cols-1 divide-y divide-line sm:grid-cols-2 sm:divide-x sm:divide-y-0">
        <dl className="grid grid-cols-3 gap-3 p-4">
          <div className="col-span-3 -mb-1 text-xs font-medium text-muted">Current settings</div>
          <Metric label="Score" value={formatScore(baseline.score, metric)} />
          <Metric
            label="Return"
            value={baseline.roi_pct == null ? "—" : formatPct(baseline.roi_pct)}
            tone={(baseline.roi_pct ?? 0) >= 0 ? "up" : "down"}
          />
          <Metric label="Max DD" value={baseline.max_drawdown == null ? "—" : `−${baseline.max_drawdown.toFixed(2)}%`} />
          <div className="col-span-3 text-xs text-faint">{baseline.total_trades} trades</div>
        </dl>
        <dl className="grid grid-cols-3 gap-3 bg-brand/[0.04] p-4">
          <div className="col-span-3 -mb-1 flex flex-wrap items-center gap-2 text-xs font-medium text-brand-soft">
            Best found
            {best && (
              <span className="font-mono text-[11px] text-muted">
                {data.x_label} {formatNumber(best.x)}
                {best.y != null && data.y_label ? ` · ${data.y_label} ${formatNumber(best.y)}` : ""}
              </span>
            )}
          </div>
          {best ? (
            <>
              <Metric
                label="Score"
                value={formatScore(best.score, metric)}
                tone={delta == null ? undefined : delta > 0 ? "up" : delta < 0 ? "down" : undefined}
              />
              <Metric
                label="Return"
                value={best.roi_pct == null ? "—" : formatPct(best.roi_pct)}
                tone={(best.roi_pct ?? 0) >= 0 ? "up" : "down"}
              />
              <Metric label="Max DD" value={best.max_drawdown == null ? "—" : `−${best.max_drawdown.toFixed(2)}%`} />
              <div className="col-span-3 flex flex-wrap items-center gap-2 text-xs text-faint">
                {best.total_trades} trades
                {delta != null && (
                  <Badge tone={delta > 0 ? "up" : delta < 0 ? "down" : "neutral"}>
                    {delta > 0 ? "+" : delta < 0 ? "−" : ""}
                    {Math.abs(delta).toFixed(2)} vs current
                  </Badge>
                )}
              </div>
            </>
          ) : (
            <p className="col-span-3 text-sm text-muted">
              No combination cleared the minimum trade count. Lower it, or widen the ranges.
            </p>
          )}
        </dl>
      </div>
    </Card>
  );
}

function CellDetail({
  cell,
  data,
  onApply,
}: {
  cell: OptimizeCell;
  data: OptimizeResponse;
  onApply: (cell: OptimizeCell) => void;
}) {
  return (
    <div className="border-t border-line bg-canvas/40 px-4 py-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-fg">
          {data.x_label} {formatNumber(cell.x)}
          {cell.y != null && data.y_label ? ` · ${data.y_label} ${formatNumber(cell.y)}` : ""}
        </span>
        {!cell.valid && <Badge tone="down">Invalid combination</Badge>}
        {cell.valid && !cell.meets_min_trades && <Badge tone="warn">Below min trades</Badge>}
        {cell.valid && (
          <Button size="xs" variant="secondary" icon="check" className="ml-auto" onClick={() => onApply(cell)}>
            Apply this cell
          </Button>
        )}
      </div>
      {cell.valid ? (
        <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-4 lg:grid-cols-8">
          <Metric label="Score" value={formatScore(cell.score, data.metric)} />
          <Metric
            label="Return"
            value={cell.roi_pct == null ? "—" : formatPct(cell.roi_pct)}
            tone={(cell.roi_pct ?? 0) >= 0 ? "up" : "down"}
          />
          <Metric label="Max DD" value={cell.max_drawdown == null ? "—" : `−${cell.max_drawdown.toFixed(2)}%`} />
          <Metric label="Sharpe" value={cell.sharpe_ratio?.toFixed(2) ?? "—"} />
          <Metric label="Sortino" value={cell.sortino_ratio?.toFixed(2) ?? "—"} />
          <Metric label="Calmar" value={cell.calmar_ratio?.toFixed(2) ?? "—"} />
          <Metric label="Win rate" value={cell.win_rate == null ? "—" : `${cell.win_rate.toFixed(1)}%`} />
          <Metric label="Trades" value={String(cell.total_trades)} />
        </dl>
      ) : (
        <p className="text-xs text-muted">{cell.skipped_reason ?? "This combination is not a valid strategy."}</p>
      )}
    </div>
  );
}

function Heatmap({
  data,
  selected,
  onSelect,
  onApply,
}: {
  data: OptimizeResponse;
  selected: string | null;
  onSelect: (key: string | null) => void;
  onApply: (cell: OptimizeCell) => void;
}) {
  const byKey = useMemo(() => new Map(data.cells.map((cell) => [cellKey(cell), cell])), [data.cells]);
  const scale = useMemo(() => {
    const scores = data.cells
      .filter((c) => c.valid && c.meets_min_trades && c.score != null)
      .map((c) => c.score as number);
    return scores.length ? makeScale(scores) : null;
  }, [data.cells]);
  const bestKey = data.best ? cellKey(data.best) : null;
  const detail = selected ? byKey.get(selected) : null;

  // Highest y at the top, so the grid reads like a chart rather than a spreadsheet.
  const rows = [...data.y_values].reverse();

  return (
    <Card>
      <CardHeader
        title="Heatmap"
        meta={`${data.x_label} (columns) × ${data.y_label ?? ""} (rows)`}
        actions={<span className="text-xs text-faint">Click any cell to inspect it</span>}
      />
      <div className="overflow-x-auto p-4">
        <div
          className="grid min-w-max gap-0.5"
          style={{ gridTemplateColumns: `auto repeat(${data.x_values.length}, minmax(3.75rem, 1fr))` }}
        >
          <div />
          {data.x_values.map((x) => (
            <div key={x} className="pb-1 text-center font-mono text-[10px] text-faint">
              {formatNumber(x)}
            </div>
          ))}
          {rows.map((y) => (
            <HeatmapRow
              key={y}
              y={y}
              xValues={data.x_values}
              byKey={byKey}
              scale={scale}
              bestKey={bestKey}
              selected={selected}
              metric={data.metric}
              onSelect={onSelect}
            />
          ))}
        </div>
        <p className="mt-2 text-[11px] text-faint">
          Rows: {data.y_label}. Dimmed cells were skipped as invalid or fell below the minimum trade
          count. The ringed cell is the best valid combination.
        </p>
      </div>
      {detail && <CellDetail cell={detail} data={data} onApply={onApply} />}
    </Card>
  );
}

function HeatmapRow({
  y,
  xValues,
  byKey,
  scale,
  bestKey,
  selected,
  metric,
  onSelect,
}: {
  y: number;
  xValues: number[];
  byKey: Map<string, OptimizeCell>;
  scale: ReturnType<typeof makeScale> | null;
  bestKey: string | null;
  selected: string | null;
  metric: ObjectiveMetric;
  onSelect: (key: string | null) => void;
}) {
  return (
    <>
      <div className="flex items-center pr-2 text-right font-mono text-[10px] text-faint">{formatNumber(y)}</div>
      {xValues.map((x) => {
        const key = `${x}:${y}`;
        const cell = byKey.get(key);
        const usable = !!cell?.valid && cell.meets_min_trades && cell.score != null;
        const paint = usable && scale ? scale(cell.score as number) : null;
        return (
          <button
            key={key}
            type="button"
            aria-pressed={selected === key}
            title={
              cell
                ? cell.valid
                  ? `${formatScore(cell.score, metric)} · ${cell.total_trades} trades`
                  : (cell.skipped_reason ?? "Invalid combination")
                : "Not run"
            }
            onClick={() => onSelect(selected === key ? null : key)}
            style={paint ? { backgroundColor: paint.background } : undefined}
            className={cn(
              "relative flex h-10 cursor-pointer items-center justify-center rounded-md border font-mono text-[11px] tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-brand",
              selected === key ? "border-brand ring-1 ring-brand" : "border-line/60 hover:border-line-strong",
              key === bestKey && selected !== key && "border-brand/70 ring-1 ring-brand/40",
              !cell?.valid
                ? "bg-raised/40 text-faint/50"
                : !cell.meets_min_trades
                  ? "bg-raised/30 text-faint/70"
                  : paint?.positive
                    ? "text-up"
                    : "text-down",
            )}
          >
            {cell?.valid ? formatScore(cell.score, metric) : "—"}
            {key === bestKey && (
              <Icon name="sparkle" size={9} className="absolute right-0.5 top-0.5 text-brand" />
            )}
          </button>
        );
      })}
    </>
  );
}

const TH = "px-2 py-1.5 text-right font-medium";

function RankedTable({ data, onApply }: { data: OptimizeResponse; onApply: (cell: OptimizeCell) => void }) {
  const bestKey = data.best ? cellKey(data.best) : null;
  const rows = useMemo(() => {
    const ranked = [...data.cells];
    ranked.sort((a, b) => {
      const usableA = a.valid && a.score != null;
      const usableB = b.valid && b.score != null;
      if (usableA !== usableB) return usableA ? -1 : 1;
      return (b.score ?? 0) - (a.score ?? 0);
    });
    return ranked;
  }, [data.cells]);
  const scores = rows.filter((c) => c.valid && c.score != null).map((c) => c.score as number);
  const peak = scores.length ? Math.max(...scores.map(Math.abs)) : 0;

  return (
    <Card>
      <CardHeader title="Ranked results" meta={`${data.x_label}, best first`} />
      <div className="overflow-x-auto border-t border-line">
        <table className="w-full min-w-[920px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="bg-canvas/40 text-faint">
            <tr>
              <th scope="col" className="px-3 py-1.5 text-left font-medium uppercase tracking-[0.12em]">
                {data.x_label}
              </th>
              <th scope="col" className="px-2 py-1.5 text-left font-medium">
                Score
              </th>
              <th scope="col" className={TH}>Return</th>
              <th scope="col" className={TH}>Max DD</th>
              <th scope="col" className={TH}>Sharpe</th>
              <th scope="col" className={TH}>Sortino</th>
              <th scope="col" className={TH}>Calmar</th>
              <th scope="col" className={TH}>Win rate</th>
              <th scope="col" className={TH}>PF</th>
              <th scope="col" className={TH}>Trades</th>
              <th scope="col" className="px-3 py-1.5 text-right font-medium" />
            </tr>
          </thead>
          <tbody>
            {rows.map((cell) => {
              const key = cellKey(cell);
              const score = cell.score ?? 0;
              const width = peak > 0 && cell.valid ? Math.min(100, (Math.abs(score) / peak) * 100) : 0;
              return (
                <tr
                  key={key}
                  className={cn(
                    "border-t border-line/60",
                    key === bestKey && "bg-brand/[0.06]",
                    !cell.valid && "text-faint/60",
                    cell.valid && !cell.meets_min_trades && "text-faint/80",
                  )}
                >
                  <th scope="row" className="whitespace-nowrap px-3 py-1.5 text-left font-semibold text-fg">
                    <span className="inline-flex items-center gap-1.5">
                      {key === bestKey && <Icon name="sparkle" size={11} className="text-brand" />}
                      {formatNumber(cell.x)}
                      {!cell.valid && <span className="text-[10px] font-normal text-faint">skipped</span>}
                      {cell.valid && !cell.meets_min_trades && (
                        <span className="text-[10px] font-normal text-warn" title="Below the minimum trade count">
                          thin
                        </span>
                      )}
                    </span>
                  </th>
                  <td className="px-2 py-1.5">
                    <span className="flex items-center gap-2">
                      <span className="h-1.5 w-20 shrink-0 overflow-hidden rounded-full bg-raised">
                        <span
                          className={cn("block h-full rounded-full", score >= 0 ? "bg-up" : "bg-down")}
                          style={{ width: `${width}%` }}
                        />
                      </span>
                      <span className={cn("w-14", score >= 0 ? "text-up" : "text-down")}>
                        {cell.valid ? formatScore(cell.score, data.metric) : "—"}
                      </span>
                    </span>
                  </td>
                  <td className={cn("px-2 py-1.5 text-right", (cell.roi_pct ?? 0) >= 0 ? "text-up" : "text-down")}>
                    {cell.roi_pct == null ? "—" : formatPct(cell.roi_pct)}
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    {cell.max_drawdown == null ? "—" : `−${cell.max_drawdown.toFixed(2)}%`}
                  </td>
                  <td className="px-2 py-1.5 text-right">{cell.sharpe_ratio?.toFixed(2) ?? "—"}</td>
                  <td className="px-2 py-1.5 text-right">{cell.sortino_ratio?.toFixed(2) ?? "—"}</td>
                  <td className="px-2 py-1.5 text-right">{cell.calmar_ratio?.toFixed(2) ?? "—"}</td>
                  <td className="px-2 py-1.5 text-right">
                    {cell.win_rate == null ? "—" : `${cell.win_rate.toFixed(1)}%`}
                  </td>
                  <td className="px-2 py-1.5 text-right">{profitFactorText(cell)}</td>
                  <td className="px-2 py-1.5 text-right">{cell.total_trades}</td>
                  <td className="px-3 py-1 text-right">
                    {cell.valid ? (
                      <Button size="xs" variant="ghost" onClick={() => onApply(cell)}>
                        Apply
                      </Button>
                    ) : (
                      <span title={cell.skipped_reason ?? undefined} className="text-[10px] text-faint">
                        —
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
