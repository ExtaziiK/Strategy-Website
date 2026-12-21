"use client";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  CandlestickSeries,
  HistogramSeries,
  LineSeries,
  LineStyle,
  LineType,
  PriceScaleMode,
  createChart,
  createSeriesMarkers,
  type CandlestickData,
  type HistogramData,
  type ISeriesApi,
  type LogicalRange,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
  type WhitespaceData,
} from "lightweight-charts";
import { Button } from "@/components/ui/button";
import { ToggleChip } from "@/components/ui/segmented";
import { cn, formatDateUTC, formatPct, formatPrice, formatUsd, isIntraday, timeframeLabel } from "@/lib/format";
import { DEFAULT_PERIODS, parseValue, seriesLabel } from "@/lib/rules";
import type { BacktestResponse, StrategyConfig } from "@/lib/types";
import { lineData, tradeSpans } from "./data";
import { CHART, THIN, baseOptions, emaColor, lowerBound } from "./theme";
import { TradeLines, type TradeSpans } from "./trade-lines";

export interface FocusRequest {
  trade: number;
  nonce: number;
}

interface Props {
  data: BacktestResponse;
  config: StrategyConfig;
  focus?: FocusRequest | null;
}

/** Price labels on markers only while this few trades are in view. */
const LABEL_LIMIT = 24;

interface Model {
  intraday: boolean;
  emaKeys: string[];
  rsiKeys: string[];
  atrKeys: string[];
  hasMacd: boolean;
  hasStop: boolean;
  rsiLevels: number[];
  spans: TradeSpans;
  subPanes: number;
}

const byPeriod = (a: string, b: string) => Number(a.split("_")[1]) - Number(b.split("_")[1]);

function ruleColumns(config: StrategyConfig): Set<string> {
  const cols = new Set<string>();
  for (const rule of [...config.buy_rules, ...config.sell_rules, ...config.filters]) {
    if (rule.indicator in DEFAULT_PERIODS) cols.add(`${rule.indicator}_${rule.params.period ?? DEFAULT_PERIODS[rule.indicator]}`);
    if (typeof rule.value === "string") cols.add(rule.value.toLowerCase());
  }
  return cols;
}

function buildModel(data: BacktestResponse, config: StrategyConfig): Model {
  const keys = Object.keys(data.indicators);
  const used = ruleColumns(config);
  const emaKeys = keys.filter((k) => k.startsWith("ema_")).sort(byPeriod);
  const rsiKeys = keys.filter((k) => k.startsWith("rsi_")).sort(byPeriod);
  const atrKeys = keys.filter((k) => k.startsWith("atr_") && used.has(k)).sort(byPeriod);
  const hasMacd = keys.includes("macd") && keys.includes("macd_signal");
  const levels = new Set<number>();
  for (const rule of [...config.buy_rules, ...config.sell_rules, ...config.filters]) {
    const value = parseValue(rule.value);
    if (rule.indicator === "rsi" && value.kind === "number") levels.add(value.number);
  }
  return {
    intraday: isIntraday(config.timeframe),
    emaKeys,
    rsiKeys,
    atrKeys,
    hasMacd,
    hasStop: Boolean(data.trailing_stop),
    rsiLevels: levels.size ? [...levels].sort((a, b) => a - b) : [30, 70],
    spans: tradeSpans(data.candles.time, data.result.trades),
    subPanes: (rsiKeys.length ? 1 : 0) + (hasMacd ? 1 : 0) + (atrKeys.length ? 1 : 0),
  };
}

interface ChartHandle {
  applyVisibility(hidden: ReadonlySet<string>): void;
  setLogScale(on: boolean): void;
  focusTrade(index: number): void;
  fit(): void;
  destroy(): void;
}

function mountChart(host: HTMLElement, legend: HTMLElement, data: BacktestResponse, model: Model): ChartHandle {
  const { candles: c, indicators } = data;
  const trades = data.result.trades;
  const n = c.time.length;
  const time = (i: number) => c.time[i] as UTCTimestamp;

  const options = baseOptions(getComputedStyle(host).fontFamily);
  options.timeScale = { ...options.timeScale, timeVisible: model.intraday, rightOffset: 4 };
  const chart = createChart(host, options);
  let peak = 0;
  for (let i = 0; i < n; i++) if (c.high[i] > peak) peak = c.high[i];
  const priceFormat = {
    type: "custom" as const,
    formatter: peak >= 1000 ? (p: number) => formatUsd(p, 0).replace("$", "") : (p: number) => formatPrice(p),
    minMove: 0.01,
  };
  const lineBase = { lineWidth: THIN, priceLineVisible: false, crosshairMarkerVisible: false } as const;

  // ── Price pane ──────────────────────────────────────────────────────────────
  const candles = chart.addSeries(CandlestickSeries, {
    upColor: CHART.up,
    downColor: CHART.down,
    wickUpColor: CHART.up,
    wickDownColor: CHART.down,
    borderVisible: false,
    priceFormat,
  });
  const bars = new Array<CandlestickData<Time>>(n);
  for (let i = 0; i < n; i++) bars[i] = { time: time(i), open: c.open[i], high: c.high[i], low: c.low[i], close: c.close[i] };
  candles.setData(bars);
  // The default 20%/10% margins waste a lot of height on long histories (and reach below 0).
  candles.priceScale().applyOptions({ scaleMargins: { top: 0.1, bottom: 0.08 } });

  // Volume: a band along the bottom of the price pane, on its own hidden scale.
  const volume = chart.addSeries(HistogramSeries, {
    priceScaleId: "volume",
    priceFormat: { type: "volume" },
    lastValueVisible: false,
    priceLineVisible: false,
  });
  volume.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  const volumes = new Array<HistogramData<Time>>(n);
  for (let i = 0; i < n; i++) {
    volumes[i] = { time: time(i), value: c.volume[i], color: c.close[i] >= c.open[i] ? CHART.upVolume : CHART.downVolume };
  }
  volume.setData(volumes);

  const emaSeries = new Map<string, ISeriesApi<"Line">>();
  model.emaKeys.forEach((key, i) => {
    const series = chart.addSeries(LineSeries, { ...lineBase, color: emaColor(key, i), priceFormat, title: seriesLabel(key) });
    series.setData(lineData(c.time, indicators[key]));
    emaSeries.set(key, series);
  });

  let stop: ISeriesApi<"Line"> | null = null;
  if (data.trailing_stop) {
    stop = chart.addSeries(LineSeries, {
      ...lineBase,
      color: CHART.stop,
      lineStyle: LineStyle.Dashed,
      lineType: LineType.WithSteps,
      lastValueVisible: false,
      priceFormat,
    });
    stop.setData(lineData(c.time, data.trailing_stop));
  }

  // ── Trades: markers outside the candles + vertical lines on every pane ─────
  const { entry, exit } = model.spans;
  const markers = createSeriesMarkers(candles, []);
  let showTrades = true;
  const labelLimit = () => Math.min(LABEL_LIMIT, Math.floor(host.clientWidth / 64));
  let labelled = trades.length <= labelLimit();
  const buildMarkers = (): SeriesMarker<Time>[] => {
    const out: SeriesMarker<Time>[] = [];
    for (let i = 0; i < trades.length; i++) {
      out.push({
        time: time(entry[i]),
        position: "belowBar",
        shape: "circle",
        color: CHART.buy,
        text: labelled ? formatUsd(trades[i].entry_price, 0) : undefined,
      });
      out.push({
        time: time(exit[i]),
        position: "aboveBar",
        shape: "circle",
        color: CHART.sell,
        text: labelled ? formatUsd(trades[i].exit_price, 0) : undefined,
      });
    }
    return out;
  };
  const refreshMarkers = () => markers.setMarkers(showTrades ? buildMarkers() : []);
  refreshMarkers();
  const onRange = (range: LogicalRange | null) => {
    if (!range || !showTrades || !trades.length) return;
    const inView = lowerBound(entry, Math.ceil(range.to) + 1) - lowerBound(exit, Math.floor(range.from));
    const want = inView <= labelLimit();
    if (want !== labelled) {
      labelled = want;
      refreshMarkers();
    }
  };
  chart.timeScale().subscribeVisibleLogicalRangeChange(onRange);

  const layers: TradeLines[] = [];
  const addTradeLines = (pane: number, zones: boolean) => {
    if (!trades.length) return;
    const layer = new TradeLines(model.spans, zones);
    chart.panes()[pane].attachPrimitive(layer);
    layers.push(layer);
  };
  addTradeLines(0, true);

  // ── Oscillator panes ────────────────────────────────────────────────────────
  let pane = 0;
  if (model.rsiKeys.length) {
    pane += 1;
    model.rsiKeys.forEach((key, i) => {
      const series = chart.addSeries(
        LineSeries,
        {
          ...lineBase,
          color: CHART.rsi[i % CHART.rsi.length],
          title: seriesLabel(key),
          priceFormat: { type: "price", precision: 1, minMove: 0.1 },
          autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
        },
        pane,
      );
      series.setData(lineData(c.time, indicators[key]));
      if (i === 0) {
        // 0–100 with just enough room for the line width, instead of the default 20%/10% (→ 0–120).
        series.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.06 } });
        for (const level of model.rsiLevels) {
          series.createPriceLine({ price: level, color: CHART.level, lineWidth: THIN, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: "" });
        }
      }
    });
    addTradeLines(pane, false);
  }

  if (model.hasMacd) {
    pane += 1;
    const macdFormat = { type: "price" as const, precision: 2, minMove: 0.01 };
    const hist = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, priceFormat: macdFormat }, pane);
    const h = indicators.macd_hist ?? [];
    const histData = new Array<HistogramData<Time> | WhitespaceData<Time>>(n);
    for (let i = 0; i < n; i++) {
      const v = h[i];
      histData[i] = v == null ? { time: time(i) } : { time: time(i), value: v, color: v >= 0 ? CHART.histUp : CHART.histDown };
    }
    hist.setData(histData);
    chart.addSeries(LineSeries, { ...lineBase, color: CHART.macd, title: "MACD", priceFormat: macdFormat }, pane).setData(lineData(c.time, indicators.macd));
    chart.addSeries(LineSeries, { ...lineBase, color: CHART.signal, title: "Signal", priceFormat: macdFormat }, pane).setData(lineData(c.time, indicators.macd_signal));
    addTradeLines(pane, false);
  }

  if (model.atrKeys.length) {
    pane += 1;
    for (const key of model.atrKeys) {
      chart.addSeries(LineSeries, { ...lineBase, color: CHART.atr, title: seriesLabel(key), priceFormat }, pane).setData(lineData(c.time, indicators[key]));
    }
    addTradeLines(pane, false);
  }

  const panes = chart.panes();
  panes[0]?.setStretchFactor(3.3);
  for (let i = 1; i < panes.length; i++) panes[i].setStretchFactor(1);

  // ── Legend: written straight to the DOM on crosshair moves (no React renders) ─
  const fields = new Map<string, HTMLElement>();
  legend.querySelectorAll<HTMLElement>("[data-k]").forEach((el) => fields.set(el.dataset.k as string, el));
  const set = (key: string, text: string) => {
    const el = fields.get(key);
    if (el && el.textContent !== text) el.textContent = text;
  };
  const value = (series: (number | null)[] | undefined, i: number, format: (v: number) => string) => {
    const v = series?.[i];
    return v == null ? "—" : format(v);
  };
  const paint = (i: number) => {
    set("date", formatDateUTC(c.time[i] * 1000, model.intraday));
    set("o", formatPrice(c.open[i]));
    set("h", formatPrice(c.high[i]));
    set("l", formatPrice(c.low[i]));
    set("c", formatPrice(c.close[i]));
    const prev = i > 0 ? c.close[i - 1] : c.open[i];
    const change = prev ? (c.close[i] / prev - 1) * 100 : 0;
    const chg = fields.get("chg");
    if (chg) {
      chg.textContent = formatPct(change);
      chg.className = change >= 0 ? "text-up" : "text-down";
    }
    for (const key of model.emaKeys) set(key, value(indicators[key], i, formatPrice));
    for (const key of model.rsiKeys) set(key, value(indicators[key], i, (v) => v.toFixed(1)));
    for (const key of model.atrKeys) set(key, value(indicators[key], i, formatPrice));
    if (model.hasMacd) {
      set("macd", value(indicators.macd, i, (v) => v.toFixed(2)));
      set("macd_signal", value(indicators.macd_signal, i, (v) => v.toFixed(2)));
    }
    if (data.trailing_stop) set("stop", value(data.trailing_stop, i, formatPrice));
  };
  let painted = -1;
  const onMove = (param: MouseEventParams<Time>) => {
    if (!n) return;
    const i = param.logical == null ? n - 1 : Math.min(n - 1, Math.max(0, Math.round(param.logical)));
    if (i !== painted) {
      painted = i;
      paint(i);
    }
  };
  chart.subscribeCrosshairMove(onMove);
  if (n) paint(n - 1);
  chart.timeScale().fitContent();

  return {
    setLogScale(on) {
      candles.priceScale().applyOptions({ mode: on ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal });
    },
    applyVisibility(hidden) {
      for (const [key, series] of emaSeries) series.applyOptions({ visible: !hidden.has(key) });
      volume.applyOptions({ visible: !hidden.has("volume") });
      stop?.applyOptions({ visible: !hidden.has("stop") });
      const show = !hidden.has("trades");
      if (show !== showTrades) {
        showTrades = show;
        refreshMarkers();
        for (const layer of layers) layer.setVisible(show);
      }
    },
    focusTrade(index) {
      const from = entry[index];
      const to = exit[index];
      if (from === undefined) return;
      const pad = Math.max(16, Math.round((to - from) * 0.8));
      chart.timeScale().setVisibleLogicalRange({ from: from - pad, to: to + pad });
    },
    fit() {
      chart.timeScale().fitContent();
    },
    destroy() {
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRange);
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
    },
  };
}

export default function BacktestChart({ data, config, focus }: Props) {
  const frameRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const legendRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ChartHandle | null>(null);
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set(["volume"]));
  const hiddenRef = useRef(hidden);
  const [logScale, setLogScale] = useState(false);
  const logRef = useRef(logScale);
  const [fullscreen, setFullscreen] = useState(false);
  const model = useMemo(() => buildModel(data, config), [data, config]);

  useEffect(() => {
    const host = hostRef.current;
    const legend = legendRef.current;
    if (!host || !legend) return;
    const handle = mountChart(host, legend, data, model);
    handle.applyVisibility(hiddenRef.current);
    handle.setLogScale(logRef.current);
    chartRef.current = handle;
    return () => {
      handle.destroy();
      chartRef.current = null;
    };
  }, [data, model]);

  useEffect(() => {
    hiddenRef.current = hidden;
    chartRef.current?.applyVisibility(hidden);
  }, [hidden]);

  useEffect(() => {
    logRef.current = logScale;
    chartRef.current?.setLogScale(logScale);
  }, [logScale]);

  useEffect(() => {
    if (!focus) return;
    chartRef.current?.focusTrade(focus.trade);
    frameRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [focus]);

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement === frameRef.current);
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);

  const toggle = (key: string) =>
    setHidden((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void frameRef.current?.requestFullscreen?.();
  };

  const hasTrades = data.result.trades.length > 0;
  const lowerRow = model.rsiKeys.length > 0 || model.hasMacd || model.atrKeys.length > 0;

  return (
    <div ref={frameRef} className="chart-frame flex flex-col overflow-hidden rounded-xl border border-line bg-panel">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-line px-3 py-2">
        {model.emaKeys.map((key, i) => (
          <ToggleChip
            key={key}
            pressed={!hidden.has(key)}
            onClick={() => toggle(key)}
            swatch={<span className="h-0.5 w-3.5 rounded-full" style={{ backgroundColor: emaColor(key, i) }} />}
          >
            {seriesLabel(key)}
          </ToggleChip>
        ))}
        {hasTrades && (
          <ToggleChip
            pressed={!hidden.has("trades")}
            onClick={() => toggle("trades")}
            swatch={
              <span className="flex gap-0.5">
                <span className="h-2 w-2 rounded-full bg-buy" />
                <span className="h-2 w-2 rounded-full bg-sell" />
              </span>
            }
          >
            Trades
          </ToggleChip>
        )}
        {model.hasStop && (
          <ToggleChip
            pressed={!hidden.has("stop")}
            onClick={() => toggle("stop")}
            swatch={<span className="w-3.5 border-t border-dashed border-sell" />}
          >
            Trailing stop
          </ToggleChip>
        )}
        <ToggleChip
          pressed={!hidden.has("volume")}
          onClick={() => toggle("volume")}
          swatch={
            <span className="flex h-2.5 items-end gap-px">
              <span className="h-1.5 w-1 bg-up/70" />
              <span className="h-2.5 w-1 bg-down/70" />
              <span className="h-2 w-1 bg-up/70" />
            </span>
          }
        >
          Volume
        </ToggleChip>
        <ToggleChip pressed={logScale} onClick={() => setLogScale((v) => !v)} title="Logarithmic price scale: equal % moves look equal">
          Log
        </ToggleChip>
        <div className="ml-auto flex items-center gap-0.5">
          {hasTrades && (
            <span className="mr-2 hidden items-center gap-3 text-[11px] text-faint lg:flex">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-buy" /> Buy
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-sell" /> Sell
              </span>
            </span>
          )}
          <Button size="xs" variant="ghost" icon="fit" title="Show the whole period" aria-label="Show the whole period" onClick={() => chartRef.current?.fit()} />
          <Button
            size="xs"
            variant="ghost"
            icon={fullscreen ? "minimize" : "maximize"}
            title={fullscreen ? "Exit full screen" : "Full screen"}
            aria-label={fullscreen ? "Exit full screen" : "Full screen"}
            onClick={toggleFullscreen}
          />
        </div>
      </div>

      <div className={cn("relative", fullscreen && "min-h-0 flex-1")}>
        <div
          ref={legendRef}
          className="pointer-events-none absolute left-3 top-2 z-10 flex max-w-[calc(100%-7rem)] flex-col gap-0.5 text-[11px] leading-4 text-muted tabular-nums"
        >
          <div className="flex flex-wrap items-center gap-x-2.5">
            <span className="font-semibold text-fg">BTC/USDT · {timeframeLabel(config.timeframe)}</span>
            <span data-k="date" className="text-faint" />
            <span>
              O <span data-k="o" className="text-fg" />
            </span>
            <span>
              H <span data-k="h" className="text-fg" />
            </span>
            <span>
              L <span data-k="l" className="text-fg" />
            </span>
            <span>
              C <span data-k="c" className="text-fg" />
            </span>
            <span data-k="chg" />
          </div>
          {(model.emaKeys.length > 0 || model.hasStop) && (
            <div className="flex flex-wrap items-center gap-x-2.5">
              {model.emaKeys.map((key, i) => (
                <span key={key} className={cn("inline-flex items-center gap-1", hidden.has(key) && "opacity-40")}>
                  <span className="h-0.5 w-2.5 rounded-full" style={{ backgroundColor: emaColor(key, i) }} />
                  {seriesLabel(key)} <span data-k={key} className="text-fg" />
                </span>
              ))}
              {model.hasStop && (
                <span className={cn("inline-flex items-center gap-1", hidden.has("stop") && "opacity-40")}>
                  <span className="w-2.5 border-t border-dashed border-sell" />
                  Stop <span data-k="stop" className="text-fg" />
                </span>
              )}
            </div>
          )}
          {lowerRow && (
            <div className="flex flex-wrap items-center gap-x-2.5">
              {model.rsiKeys.map((key, i) => (
                <span key={key} className="inline-flex items-center gap-1">
                  <span className="h-0.5 w-2.5 rounded-full" style={{ backgroundColor: CHART.rsi[i % CHART.rsi.length] }} />
                  {seriesLabel(key)} <span data-k={key} className="text-fg" />
                </span>
              ))}
              {model.hasMacd && (
                <>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-0.5 w-2.5 rounded-full" style={{ backgroundColor: CHART.macd }} />
                    MACD <span data-k="macd" className="text-fg" />
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-0.5 w-2.5 rounded-full" style={{ backgroundColor: CHART.signal }} />
                    Signal <span data-k="macd_signal" className="text-fg" />
                  </span>
                </>
              )}
              {model.atrKeys.map((key) => (
                <span key={key} className="inline-flex items-center gap-1">
                  <span className="h-0.5 w-2.5 rounded-full" style={{ backgroundColor: CHART.atr }} />
                  {seriesLabel(key)} <span data-k={key} className="text-fg" />
                </span>
              ))}
            </div>
          )}
        </div>
        <div
          ref={hostRef}
          className={cn(fullscreen ? "absolute inset-0" : "h-[calc(330px+var(--sub)*105px)] sm:h-[calc(450px+var(--sub)*135px)]")}
          style={{ "--sub": model.subPanes } as CSSProperties}
        />
      </div>
    </div>
  );
}
