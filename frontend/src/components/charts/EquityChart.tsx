"use client";
import { useEffect, useRef, useState } from "react";
import {
  BaselineSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type ISeriesApi,
  type LineData,
  type MouseEventParams,
  type SeriesMarker,
  type SeriesType,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { ToggleChip } from "@/components/ui/segmented";
import type { DrawdownPeriod } from "@/lib/drawdown";
import { formatDateUTC, formatPct, formatUsd } from "@/lib/format";
import { drawdownPct } from "./data";
import { CHART, MEDIUM, THIN, baseOptions } from "./theme";

const usdFormat = {
  type: "custom" as const,
  formatter: (v: number) => formatUsd(v, Math.abs(v) >= 1000 ? 0 : 2),
  minMove: 0.01,
};
const pctFormat = { type: "custom" as const, formatter: (v: number) => formatPct(v, { digits: 1 }), minMove: 0.01 };

function points(times: number[], values: ArrayLike<number>): LineData<Time>[] {
  const out = new Array<LineData<Time>>(times.length);
  for (let i = 0; i < times.length; i++) out[i] = { time: times[i] as UTCTimestamp, value: values[i] };
  return out;
}

function makeChart(host: HTMLElement, intraday: boolean): IChartApi {
  const options = baseOptions(getComputedStyle(host).fontFamily);
  options.timeScale = { ...options.timeScale, timeVisible: intraday, rightOffset: 2 };
  options.layout = { ...options.layout, panes: { ...options.layout?.panes, enableResize: false } };
  return createChart(host, options);
}

function legendFields(root: HTMLElement) {
  const fields = new Map<string, HTMLElement>();
  root.querySelectorAll<HTMLElement>("[data-k]").forEach((el) => fields.set(el.dataset.k as string, el));
  return (key: string, text: string) => {
    const el = fields.get(key);
    if (el && el.textContent !== text) el.textContent = text;
  };
}

// ── Single run: equity vs buy & hold, with drawdown underneath ─────────────────

interface EquityProps {
  times: number[];
  equity: number[];
  closes: number[];
  initialBalance: number;
  intraday: boolean;
}

export default function EquityChart({ times, equity, closes, initialBalance, intraday }: EquityProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const legendRef = useRef<HTMLDivElement>(null);
  const benchRef = useRef<ISeriesApi<"Line"> | null>(null);
  const [showBenchmark, setShowBenchmark] = useState(true);
  const showBenchmarkRef = useRef(showBenchmark);

  useEffect(() => {
    const host = hostRef.current;
    const legend = legendRef.current;
    if (!host || !legend || !times.length) return;
    const chart = makeChart(host, intraday);
    const n = times.length;

    const equitySeries = chart.addSeries(BaselineSeries, {
      baseValue: { type: "price", price: initialBalance },
      topLineColor: CHART.up,
      topFillColor1: "rgba(45,212,168,0.22)",
      topFillColor2: "rgba(45,212,168,0.02)",
      bottomLineColor: CHART.down,
      bottomFillColor1: "rgba(240,84,98,0.02)",
      bottomFillColor2: "rgba(240,84,98,0.22)",
      lineWidth: MEDIUM,
      priceFormat: usdFormat,
      priceLineVisible: false,
    });
    equitySeries.setData(points(times, equity));
    equitySeries.createPriceLine({
      price: initialBalance,
      color: CHART.level,
      lineWidth: THIN,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: "Start",
    });

    const first = closes[0] || 1;
    const benchmark = closes.map((close) => (initialBalance * close) / first);
    const bench = chart.addSeries(LineSeries, {
      color: CHART.benchmark,
      lineWidth: THIN,
      priceFormat: usdFormat,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      visible: showBenchmarkRef.current,
    });
    bench.setData(points(times, benchmark));
    benchRef.current = bench;

    const drawdown = drawdownPct(equity, initialBalance);
    const ddSeries = chart.addSeries(
      BaselineSeries,
      {
        baseValue: { type: "price", price: 0 },
        topLineColor: "rgba(0,0,0,0)",
        topFillColor1: "rgba(0,0,0,0)",
        topFillColor2: "rgba(0,0,0,0)",
        bottomLineColor: CHART.down,
        bottomFillColor1: "rgba(240,84,98,0.06)",
        bottomFillColor2: "rgba(240,84,98,0.32)",
        lineWidth: THIN,
        priceFormat: pctFormat,
        priceLineVisible: false,
        lastValueVisible: false,
      },
      1,
    );
    ddSeries.setData(points(times, drawdown));
    const panes = chart.panes();
    panes[0]?.setStretchFactor(3);
    panes[1]?.setStretchFactor(1);

    const set = legendFields(legend);
    const paint = (i: number) => {
      set("date", formatDateUTC(times[i] * 1000, intraday));
      set("equity", formatUsd(equity[i]));
      set("bench", formatUsd(benchmark[i]));
      set("dd", formatPct(drawdown[i], { signed: false }));
    };
    let painted = -1;
    const onMove = (param: MouseEventParams<Time>) => {
      const i = param.logical == null ? n - 1 : Math.min(n - 1, Math.max(0, Math.round(param.logical)));
      if (i !== painted) {
        painted = i;
        paint(i);
      }
    };
    chart.subscribeCrosshairMove(onMove);
    paint(n - 1);
    chart.timeScale().fitContent();

    return () => {
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
      benchRef.current = null;
    };
  }, [times, equity, closes, initialBalance, intraday]);

  useEffect(() => {
    showBenchmarkRef.current = showBenchmark;
    benchRef.current?.applyOptions({ visible: showBenchmark });
  }, [showBenchmark]);

  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 pb-1 pt-3 text-xs tabular-nums" ref={legendRef}>
        <span data-k="date" className="text-faint" />
        <span className="inline-flex items-center gap-1.5 text-muted">
          <span className="h-0.5 w-3 rounded-full bg-up" />
          Strategy <span data-k="equity" className="font-medium text-fg" />
        </span>
        <span className="inline-flex items-center gap-1.5 text-muted">
          <span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: CHART.benchmark }} />
          Buy &amp; hold <span data-k="bench" className="font-medium text-fg" />
        </span>
        <span className="inline-flex items-center gap-1.5 text-muted">
          <span className="h-2 w-3 rounded-sm bg-down/40" />
          Drawdown <span data-k="dd" className="font-medium text-fg" />
        </span>
        <span className="ml-auto">
          <ToggleChip
            pressed={showBenchmark}
            onClick={() => setShowBenchmark((v) => !v)}
            swatch={<span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: CHART.benchmark }} />}
          >
            Buy &amp; hold
          </ToggleChip>
        </span>
      </div>
      <div ref={hostRef} className="h-[280px] sm:h-[340px]" />
    </div>
  );
}

// ── Underwater: drawdown from the running peak, full height ────────────────────

interface UnderwaterProps {
  times: number[];
  /** Drawdown at each candle in % (<= 0), aligned with `times`. */
  drawdown: number[];
  /** Deepest periods, deepest first: their troughs are numbered on the chart to match the table. */
  worst: DrawdownPeriod[];
  intraday: boolean;
}

/** How many of the worst drawdowns get a numbered trough marker. */
const UNDERWATER_MARKERS = 3;
/** Troughs closer than this share of the window would print their labels over each other. */
const MARKER_MIN_GAP = 0.03;

/** The deepest troughs worth numbering, keeping each one's rank in `worst` (its table row). */
function troughMarkers(worst: DrawdownPeriod[], n: number): { trough: number; rank: number }[] {
  const kept: { trough: number; rank: number }[] = [];
  worst.slice(0, UNDERWATER_MARKERS).forEach((period, rank) => {
    if (kept.every((k) => Math.abs(k.trough - period.trough) > n * MARKER_MIN_GAP)) kept.push({ trough: period.trough, rank });
  });
  return kept;
}

export function UnderwaterChart({ times, drawdown, worst, intraday }: UnderwaterProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const legendRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const host = hostRef.current;
    const legend = legendRef.current;
    if (!host || !legend || !times.length) return;
    const chart = makeChart(host, intraday);
    const n = times.length;

    const series = chart.addSeries(BaselineSeries, {
      baseValue: { type: "price", price: 0 },
      topLineColor: "rgba(0,0,0,0)",
      topFillColor1: "rgba(0,0,0,0)",
      topFillColor2: "rgba(0,0,0,0)",
      bottomLineColor: CHART.down,
      bottomFillColor1: "rgba(239,68,68,0.04)",
      bottomFillColor2: "rgba(239,68,68,0.28)",
      lineWidth: MEDIUM,
      priceFormat: pctFormat,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    series.setData(points(times, drawdown));
    series.createPriceLine({ price: 0, color: CHART.level, lineWidth: THIN, lineStyle: LineStyle.Solid, axisLabelVisible: false, title: "" });
    const deepest = worst[0];
    if (deepest) {
      series.createPriceLine({
        price: deepest.depth,
        color: CHART.text,
        lineWidth: THIN,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: "Max",
      });
    }
    // The markers plugin binary-searches by time, so the ranked troughs go back into time order.
    const markers: SeriesMarker<Time>[] = troughMarkers(worst, n)
      .map(({ trough, rank }) => ({
        time: times[trough] as UTCTimestamp,
        position: "belowBar" as const,
        shape: "arrowUp" as const,
        color: CHART.text,
        text: `#${rank + 1}`,
      }))
      .sort((a, b) => (a.time as number) - (b.time as number));
    const markerApi = createSeriesMarkers(series, markers);

    const set = legendFields(legend);
    const paint = (i: number) => {
      set("date", formatDateUTC(times[i] * 1000, intraday));
      set("dd", formatPct(drawdown[i], { signed: false }));
    };
    let painted = -1;
    const onMove = (param: MouseEventParams<Time>) => {
      const i = param.logical == null ? n - 1 : Math.min(n - 1, Math.max(0, Math.round(param.logical)));
      if (i !== painted) {
        painted = i;
        paint(i);
      }
    };
    chart.subscribeCrosshairMove(onMove);
    paint(n - 1);
    chart.timeScale().fitContent();

    return () => {
      chart.unsubscribeCrosshairMove(onMove);
      markerApi.detach();
      chart.remove();
    };
  }, [times, drawdown, worst, intraday]);

  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 pb-1 pt-3 text-xs tabular-nums" ref={legendRef}>
        <span data-k="date" className="text-faint" />
        <span className="inline-flex items-center gap-1.5 text-muted">
          <span className="h-2 w-3 rounded-sm bg-down/40" />
          Drawdown <span data-k="dd" className="font-medium text-fg" />
        </span>
        {worst[0] && (
          <span className="inline-flex items-center gap-1.5 text-muted">
            <svg width="14" height="6" aria-hidden="true" className="shrink-0">
              <line x1="1" x2="13" y1="3" y2="3" stroke={CHART.text} strokeWidth={1.5} strokeDasharray="3 2.5" />
            </svg>
            Max <span className="font-medium text-fg">{formatPct(worst[0].depth, { signed: false })}</span>
          </span>
        )}
        {worst.length > 0 && <span className="text-faint">Numbered arrows mark the deepest troughs</span>}
      </div>
      <div ref={hostRef} className="h-[280px] sm:h-[340px]" />
    </div>
  );
}

// ── Compare: % return of several runs on one axis ──────────────────────────────

export interface ReturnSeries {
  id: string;
  label: string;
  color: string;
  times: number[];
  equity: number[];
  initialBalance: number;
}

export function ReturnsChart({ series, intraday }: { series: ReturnSeries[]; intraday: boolean }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const legendRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const host = hostRef.current;
    const legend = legendRef.current;
    if (!host || !legend || !series.length) return;
    const chart = makeChart(host, intraday);
    const set = legendFields(legend);

    const lines: { s: ReturnSeries; ret: ISeriesApi<SeriesType>; dd: ISeriesApi<SeriesType>; returns: number[]; drawdown: number[] }[] = [];
    series.forEach((s, index) => {
      const returns = s.equity.map((v) => (v / s.initialBalance - 1) * 100);
      const drawdown = drawdownPct(s.equity, s.initialBalance);
      const ret = chart.addSeries(LineSeries, {
        color: s.color,
        lineWidth: MEDIUM,
        priceFormat: pctFormat,
        priceLineVisible: false,
        title: s.id,
      });
      ret.setData(points(s.times, returns));
      if (index === 0) {
        ret.createPriceLine({ price: 0, color: CHART.level, lineWidth: THIN, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: "" });
      }
      const dd = chart.addSeries(
        LineSeries,
        { color: s.color, lineWidth: THIN, priceFormat: pctFormat, priceLineVisible: false, lastValueVisible: false },
        1,
      );
      dd.setData(points(s.times, drawdown));
      lines.push({ s, ret, dd, returns, drawdown });
    });
    const panes = chart.panes();
    panes[0]?.setStretchFactor(3);
    panes[1]?.setStretchFactor(1);

    const showFinal = () => {
      for (const { s, returns, drawdown } of lines) {
        set(`r-${s.id}`, formatPct(returns[returns.length - 1] ?? 0));
        set(`d-${s.id}`, formatPct(drawdown[drawdown.length - 1] ?? 0, { signed: false }));
      }
      set("date", "End of period");
    };
    const onMove = (param: MouseEventParams<Time>) => {
      if (param.time === undefined) return showFinal();
      set("date", formatDateUTC(Number(param.time) * 1000, intraday));
      for (const { s, ret, dd } of lines) {
        const r = param.seriesData.get(ret) as LineData<Time> | undefined;
        const d = param.seriesData.get(dd) as LineData<Time> | undefined;
        if (r?.value !== undefined) set(`r-${s.id}`, formatPct(r.value));
        if (d?.value !== undefined) set(`d-${s.id}`, formatPct(d.value, { signed: false }));
      }
    };
    chart.subscribeCrosshairMove(onMove);
    showFinal();
    chart.timeScale().fitContent();
    return () => {
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
    };
  }, [series, intraday]);

  return (
    <div>
      <div ref={legendRef} className="flex flex-wrap items-center gap-x-5 gap-y-2 px-4 pb-1 pt-3 text-xs tabular-nums">
        <span data-k="date" className="text-faint" />
        {series.map((s) => (
          <span key={s.id} className="inline-flex items-center gap-1.5 text-muted">
            <span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: s.color }} />
            <span className="max-w-48 truncate">{s.label}</span>
            <span data-k={`r-${s.id}`} className="font-medium text-fg" />
            <span className="text-faint">
              DD <span data-k={`d-${s.id}`} />
            </span>
          </span>
        ))}
      </div>
      <div ref={hostRef} className="h-[280px] sm:h-[340px]" />
    </div>
  );
}
