"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EquityChart } from "@/components/charts";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, Spinner } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { Segmented } from "@/components/ui/segmented";
import { api } from "@/lib/api";
import { cn, errorMessage, formatDateUTC, formatNumber, formatPct, isIntraday } from "@/lib/format";
import { buildGridValues, discoverTunableParams, paramToSpec } from "@/lib/research-params";
import {
  MAX_WF_EVALUATIONS,
  MAX_WF_GRID,
  OBJECTIVE_METRICS,
  type ObjectiveMetric,
  type OptimizeParamSpec,
  type WalkForwardFold,
  type WalkForwardResponse,
  type WalkForwardVerdict,
} from "@/lib/research-types";
import type { StrategyConfig } from "@/lib/types";
import { AxisEditor, Metric, axisFor, type Axis } from "./controls";

interface Props {
  config: StrategyConfig;
  name: string;
}

type Mode = "fixed" | "optimized";

interface Run {
  status: "running" | "done" | "error";
  data?: WalkForwardResponse;
  error?: string;
}

const VERDICTS: Record<WalkForwardVerdict, { label: string; tone: "up" | "brand" | "warn" | "down"; blurb: string }> = {
  robust: {
    label: "Robust",
    tone: "up",
    blurb: "The edge held up on data the strategy was never fitted to.",
  },
  moderate: {
    label: "Moderate",
    tone: "brand",
    blurb: "Some of the edge survived out of sample, but with a lot of decay.",
  },
  weak: {
    label: "Weak",
    tone: "warn",
    blurb: "Little or nothing carried over to unseen data.",
  },
  overfit: {
    label: "Overfit risk",
    tone: "down",
    blurb: "In-sample made money and out-of-sample did not. That is the signature of curve fitting.",
  },
};

const day = (iso: string) => formatDateUTC(iso, false);

export function WalkForwardView({ config, name }: Props) {
  const params = useMemo(() => discoverTunableParams(config), [config]);
  const [folds, setFolds] = useState(5);
  const [inSample, setInSample] = useState(70);
  const [anchored, setAnchored] = useState(false);
  const [mode, setMode] = useState<Mode>("fixed");
  const [metric, setMetric] = useState<ObjectiveMetric>("sharpe_ratio");
  const [minTrades, setMinTrades] = useState(3);
  const [axis1, setAxis1] = useState<Axis | null>(() => axisFor(params[0]));
  const [axis2, setAxis2] = useState<Axis | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  // Resolved during render, so a strategy change (a template, an applied cell) can never leave the
  // selectors pointing at a knob that no longer exists.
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
  const grid = mode === "optimized" ? values1.length * (param2 ? values2.length : 1) : 0;
  const evaluations = grid * folds;

  let problem: string | null = null;
  if (mode === "optimized") {
    if (!param1) problem = "This strategy has no parameters to re-optimize yet. Add a rule first.";
    else if (values1.length < 2) problem = "Parameter 1 needs at least 2 steps.";
    else if (param2 && values2.length < 2) problem = "Parameter 2 needs at least 2 steps.";
    else if (param2 && resolved2 && resolved1 && resolved2.id === resolved1.id) problem = "Pick a different second parameter.";
    else if (grid > MAX_WF_GRID) problem = `${grid} combinations per fold is over the ${MAX_WF_GRID} limit.`;
    else if (evaluations > MAX_WF_EVALUATIONS) {
      problem = `${folds} folds × ${grid} combinations is ${evaluations} backtests, over the ${MAX_WF_EVALUATIONS} limit.`;
    }
  }

  const start = useCallback(() => {
    if (problem) return;
    const specs: OptimizeParamSpec[] = [];
    if (mode === "optimized" && param1) {
      specs.push(paramToSpec(param1, values1, true));
      if (param2) specs.push(paramToSpec(param2, values2, true));
    }
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setRun({ status: "running" });
    api
      .walkForward(
        {
          config,
          n_folds: folds,
          in_sample_pct: inSample,
          anchored,
          params: specs,
          metric,
          min_trades: minTrades,
        },
        next.signal,
      )
      .then(
        (data) => {
          if (!next.signal.aborted) setRun({ status: "done", data });
        },
        (err) => {
          if (!next.signal.aborted) {
            setRun({ status: "error", error: errorMessage(err, "The walk-forward run failed.") });
          }
        },
      );
  }, [anchored, config, folds, inSample, metric, minTrades, mode, param1, param2, problem, values1, values2]);

  const data = run?.data;
  const running = run?.status === "running";

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Walk-forward validation"
          meta={`Test ${name || "this strategy"} fold by fold on data it was never fitted to`}
          actions={
            mode === "optimized" ? (
              <Badge tone={problem ? "down" : evaluations > 150 ? "warn" : "brand"}>
                {evaluations} runs · {grid}/fold
              </Badge>
            ) : (
              <Badge tone="brand">{folds * 2} runs</Badge>
            )
          }
        />
        <div className="space-y-4 p-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-[6rem_8rem_auto]">
            <Field label="Folds" hint="2–8">
              <NumberInput value={folds} onChange={setFolds} min={2} max={8} integer />
            </Field>
            <Field label="In-sample %" hint="50–85" >
              <NumberInput value={inSample} onChange={setInSample} min={50} max={85} step={5} integer suffix="%" />
            </Field>
            <Field
              label="In-sample window"
              hint={anchored ? "Always starts at the first candle and grows" : "Fixed length, slides with each fold"}
              className="col-span-2 sm:col-span-1"
            >
              <Segmented
                label="In-sample window"
                value={anchored ? "anchored" : "rolling"}
                onChange={(value) => setAnchored(value === "anchored")}
                options={[
                  { value: "rolling", label: "Rolling" },
                  { value: "anchored", label: "Anchored" },
                ]}
                className="h-9"
              />
            </Field>
          </div>

          <Field
            label="What to test"
            hint={
              mode === "fixed"
                ? "Runs these exact settings on every fold: does the configuration survive different regimes?"
                : "Re-runs the grid on each fold's in-sample slice and trades the winner out of sample: does the tuning generalise?"
            }
          >
            <Segmented
              label="Walk-forward mode"
              value={mode}
              onChange={setMode}
              options={[
                { value: "fixed", label: "Fixed stability" },
                { value: "optimized", label: "Re-optimize per fold" },
              ]}
              className="h-9"
            />
          </Field>

          {mode === "optimized" && (
            <div className="space-y-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_7rem]">
                <Field label="Objective metric" hint="What each fold is tuned for">
                  <Select value={metric} onChange={(e) => setMetric(e.target.value as ObjectiveMetric)}>
                    {OBJECTIVE_METRICS.map((option) => (
                      <option key={option.value} value={option.value} title={option.hint}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Min trades" hint="Per fold">
                  <NumberInput value={minTrades} onChange={setMinTrades} min={0} max={500} integer />
                </Field>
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
                  Add 2nd parameter
                </Button>
              )}
            </div>
          )}

          {problem && (
            <p role="alert" className="flex items-start gap-1.5 text-xs text-down">
              <Icon name="alert" size={14} className="mt-px shrink-0" />
              {problem}
            </p>
          )}

          <div className="flex items-center gap-3">
            <Button variant="primary" icon="shield" loading={running} disabled={!!problem} onClick={start}>
              Run walk-forward
            </Button>
            {running && (
              <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
                <Spinner size={12} /> Testing {folds} folds…
              </span>
            )}
            {data && !running && (
              <span className="text-xs text-faint">{(data.elapsed_ms / 1000).toFixed(1)}s</span>
            )}
          </div>
        </div>
      </Card>

      {run?.status === "error" && (
        <Alert tone="error" title="The walk-forward run failed" action={<Button size="sm" onClick={start}>Try again</Button>}>
          {run.error}
        </Alert>
      )}

      {data && (
        <div aria-busy={running} className={cn("space-y-4 transition-opacity", running && "pointer-events-none opacity-50")}>
          <VerdictCard data={data} />
          <OutOfSampleTiles data={data} />
          <Card>
            <CardHeader
              title="Stitched out-of-sample equity"
              meta="Every fold's unseen window, compounded end to end"
            />
            <EquityChart
              times={data.oos_times}
              equity={data.oos_equity}
              closes={data.oos_benchmark}
              initialBalance={config.initial_balance}
              intraday={isIntraday(config.timeframe)}
            />
          </Card>
          <FoldTable data={data} />
        </div>
      )}
    </div>
  );
}

function VerdictCard({ data }: { data: WalkForwardResponse }) {
  const verdict = VERDICTS[data.verdict];
  const decay = data.avg_oos_roi_pct - data.avg_is_roi_pct;

  return (
    <Card>
      <CardHeader
        title="Verdict"
        meta={
          data.mode === "optimized"
            ? `Re-optimized per fold on ${OBJECTIVE_METRICS.find((m) => m.value === data.metric)?.label}`
            : "Fixed settings on every fold"
        }
        actions={<Badge tone={verdict.tone}>{verdict.label}</Badge>}
      />
      <div className="space-y-3 p-4">
        <p className="text-sm text-muted">{verdict.blurb}</p>
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          <Metric
            label="WFE"
            value={data.wfe_pct == null ? "—" : `${data.wfe_pct.toFixed(0)}%`}
            tone={data.wfe_pct == null ? undefined : data.wfe_pct >= 50 ? "up" : "down"}
            title="Walk-forward efficiency: out-of-sample return as a share of in-sample return, per day. 50%+ is usually considered tradeable."
          />
          <Metric
            label="Profitable folds"
            value={`${data.profitable_folds}/${data.n_folds}`}
            tone={data.profitable_folds * 2 >= data.n_folds ? "up" : "down"}
          />
          <Metric
            label="Beat buy & hold"
            value={`${data.beat_bh_folds}/${data.n_folds}`}
            tone={data.beat_bh_folds * 2 >= data.n_folds ? "up" : undefined}
          />
          <Metric
            label="Avg in-sample"
            value={formatPct(data.avg_is_roi_pct)}
            tone={data.avg_is_roi_pct >= 0 ? "up" : "down"}
            title="Mean return across the folds the strategy was fitted on"
          />
          <Metric
            label="Avg out-of-sample"
            value={formatPct(data.avg_oos_roi_pct)}
            tone={data.avg_oos_roi_pct >= 0 ? "up" : "down"}
            title="Mean return across the folds the strategy had never seen"
          />
        </dl>
        <p className="text-xs text-faint">
          {data.anchored ? "Anchored" : "Rolling"} in-sample windows ·{" "}
          {decay < 0
            ? `${Math.abs(decay).toFixed(1)} pts of average return lost out of sample`
            : `${decay.toFixed(1)} pts better out of sample than in`}
        </p>
      </div>
    </Card>
  );
}

function OutOfSampleTiles({ data }: { data: WalkForwardResponse }) {
  const edge = data.oos_roi_pct - data.oos_buy_hold_roi_pct;
  const tiles: { label: string; value: string; tone?: "up" | "down"; sub?: string; title?: string }[] = [
    {
      label: "OOS return",
      value: formatPct(data.oos_roi_pct),
      tone: data.oos_roi_pct >= 0 ? "up" : "down",
      sub: `${edge >= 0 ? "Ahead by" : "Behind by"} ${Math.abs(edge).toFixed(1)} pts`,
      title: "Compounded across every out-of-sample window",
    },
    { label: "OOS buy & hold", value: formatPct(data.oos_buy_hold_roi_pct), sub: "Same windows, held" },
    {
      label: "OOS max drawdown",
      value: data.oos_max_drawdown > 0 ? `−${data.oos_max_drawdown.toFixed(2)}%` : "0.00%",
      tone: data.oos_max_drawdown > 0 ? "down" : undefined,
      sub: "On the stitched curve",
    },
    { label: "OOS Sharpe", value: data.oos_sharpe?.toFixed(2) ?? "—", sub: "Annualised" },
    { label: "OOS Sortino", value: data.oos_sortino?.toFixed(2) ?? "—", sub: "Downside only" },
    {
      label: "OOS trades",
      value: String(data.oos_total_trades),
      sub: `${(data.oos_total_trades / data.n_folds).toFixed(1)} per fold`,
    },
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
      {tiles.map((tile) => (
        <div
          key={tile.label}
          title={tile.title}
          className="panel-highlight min-w-0 rounded-xl border border-line bg-panel px-4 py-3.5"
        >
          <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-faint">{tile.label}</dt>
          <dd
            className={cn(
              "mt-1 truncate font-mono text-xl font-semibold tracking-tight tabular-nums",
              tile.tone === "up" ? "text-up" : tile.tone === "down" ? "text-down" : "text-fg",
            )}
          >
            {tile.value}
          </dd>
          {tile.sub && <dd className="mt-0.5 truncate text-xs text-muted">{tile.sub}</dd>}
        </div>
      ))}
    </dl>
  );
}

const TH = "px-2 py-1.5 text-right font-medium";

function paramText(fold: WalkForwardFold): string {
  const entries = Object.entries(fold.chosen_params);
  if (!entries.length) return "—";
  return entries.map(([label, value]) => `${label.replace(/^.*?#\d+ /, "")} ${formatNumber(value)}`).join(" · ");
}

function FoldTable({ data }: { data: WalkForwardResponse }) {
  const optimized = data.mode === "optimized";
  return (
    <Card>
      <CardHeader title="Per-fold breakdown" meta="In-sample is what it was fitted on; out-of-sample is the test" />
      <div className="overflow-x-auto border-t border-line">
        <table className="w-full min-w-[1000px] border-collapse font-mono text-[11px] tabular-nums">
          <thead className="bg-canvas/40 text-faint">
            <tr>
              <th scope="col" className="px-3 py-1.5 text-left font-medium uppercase tracking-[0.12em]">
                Fold
              </th>
              <th scope="col" className="px-2 py-1.5 text-left font-medium">In-sample</th>
              <th scope="col" className="px-2 py-1.5 text-left font-medium">Out-of-sample</th>
              {optimized && (
                <th scope="col" className="px-2 py-1.5 text-left font-medium">Chosen</th>
              )}
              <th scope="col" className={TH}>IS return</th>
              <th scope="col" className={TH}>IS Sharpe</th>
              <th scope="col" className={TH}>OOS return</th>
              <th scope="col" className={TH}>OOS B&amp;H</th>
              <th scope="col" className={TH}>OOS DD</th>
              <th scope="col" className={TH}>OOS Sharpe</th>
              <th scope="col" className={TH}>Win rate</th>
              <th scope="col" className={TH}>Trades</th>
            </tr>
          </thead>
          <tbody>
            {data.folds.map((fold) => (
              <tr key={fold.fold} className="border-t border-line/60">
                <th scope="row" className="px-3 py-1.5 text-left font-semibold text-fg">
                  #{fold.fold}
                </th>
                <td className="whitespace-nowrap px-2 py-1.5 text-faint">
                  {day(fold.is_start)} → {day(fold.is_end)}
                </td>
                <td className="whitespace-nowrap px-2 py-1.5 text-muted">
                  {day(fold.oos_start)} → {day(fold.oos_end)}
                </td>
                {optimized && (
                  <td className="whitespace-nowrap px-2 py-1.5 text-brand-soft" title={paramText(fold)}>
                    {paramText(fold)}
                  </td>
                )}
                <td className={cn("px-2 py-1.5 text-right", fold.is_roi_pct >= 0 ? "text-up/80" : "text-down/80")}>
                  {formatPct(fold.is_roi_pct)}
                </td>
                <td className="px-2 py-1.5 text-right text-faint">{fold.is_sharpe?.toFixed(2) ?? "—"}</td>
                <td
                  className={cn(
                    "px-2 py-1.5 text-right font-semibold",
                    fold.oos_roi_pct >= 0 ? "text-up" : "text-down",
                  )}
                >
                  {formatPct(fold.oos_roi_pct)}
                </td>
                <td className="px-2 py-1.5 text-right text-muted">{formatPct(fold.oos_buy_hold_roi_pct)}</td>
                <td className="px-2 py-1.5 text-right">
                  {fold.oos_max_drawdown > 0 ? `−${fold.oos_max_drawdown.toFixed(1)}%` : "0.0%"}
                </td>
                <td className="px-2 py-1.5 text-right">{fold.oos_sharpe?.toFixed(2) ?? "—"}</td>
                <td className="px-2 py-1.5 text-right">{fold.oos_win_rate.toFixed(1)}%</td>
                <td className="px-2 py-1.5 text-right">{fold.oos_trades}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
