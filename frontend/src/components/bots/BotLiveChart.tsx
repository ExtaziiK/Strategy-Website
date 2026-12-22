"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type CandlestickData,
  type HistogramData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { Spinner } from "@/components/ui/misc";
import { ToggleChip } from "@/components/ui/segmented";
import { botApi } from "@/lib/api";
import type { BotChartResponse } from "@/lib/bot-types";
import { coinMeta, priceMinMove } from "@/lib/coins";
import { cn, errorMessage, formatDateUTC, formatPct, formatPrice, timeframeLabel } from "@/lib/format";
import {
  HL_WS_NATIVE_INTERVALS,
  candleOpenSec,
  hlWs,
  type LiveCandleTick,
  type WsStatus,
} from "@/lib/hyperliquid-ws";
import { seriesLabel } from "@/lib/rules";
import { lineData } from "@/components/charts/data";
import { CHART, THIN, baseOptions, emaColor, lowerBound, smaColor } from "@/components/charts/theme";

const QUICK_TFS = ["5m", "15m", "1h", "4h", "1d"] as const;
const TICK_THROTTLE_MS = 220;

interface Props {
  botId: string;
  token: string | null;
  strategyTimeframe: string;
  /** Re-sync levels/markers when the parent monitor polls a new wave. */
  refreshNonce: number;
}

function overlayColor(key: string, emaIdx: number, smaIdx: number): { color: string; dashed: boolean } {
  if (key.startsWith("ema_")) return { color: emaColor(key, emaIdx), dashed: false };
  if (key.startsWith("sma_")) return { color: smaColor(smaIdx), dashed: false };
  if (key.startsWith("bb_middle_")) return { color: CHART.bbMiddle, dashed: true };
  if (key.startsWith("bb_")) return { color: CHART.bbUpper, dashed: false };
  if (key.startsWith("donchian_")) return { color: CHART.donchianHigh, dashed: true };
  return { color: CHART.brand, dashed: false };
}

function isIntradayInterval(tf: string): boolean {
  const m = /^(\d+)([mhdw])$/i.exec(tf.trim());
  return Boolean(m && (m[2].toLowerCase() === "m" || m[2].toLowerCase() === "h"));
}

function formatTfChip(tf: string): string {
  const m = /^(\d+)([mhdw])$/i.exec(tf.trim());
  if (!m) return timeframeLabel(tf);
  return `${m[1]}${m[2].toLowerCase() === "m" ? "m" : m[2].toUpperCase()}`;
}

function nearestBarTime(times: number[], target: number): number | null {
  if (!times.length) return null;
  const idx = lowerBound(times, target);
  if (idx === 0) return times[0];
  if (idx >= times.length) return times[times.length - 1];
  return Math.abs(times[idx] - target) < Math.abs(times[idx - 1] - target) ? times[idx] : times[idx - 1];
}

export default function BotLiveChart({ botId, token, strategyTimeframe, refreshNonce }: Props) {
  const normStratTf = strategyTimeframe.trim().toLowerCase();
  const [tfOverride, setTfOverride] = useState<string | null>(null);
  const selectedTf = tfOverride ?? normStratTf;
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{
    key: string;
    data: BotChartResponse | null;
    error: string | null;
  }>({ key: "", data: null, error: null });
  const [wsStatus, setWsStatus] = useState<WsStatus>(() => hlWs.getStatus());

  const [showOverlays, setShowOverlays] = useState(true);
  const [showLevels, setShowLevels] = useState(true);
  const [showOrders, setShowOrders] = useState(true);
  const [tall, setTall] = useState(false);

  const hostRef = useRef<HTMLDivElement>(null);
  const readoutRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const overlaySeriesRef = useRef<ISeriesApi<"Line">[]>([]);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const markersApiRef = useRef<ReturnType<typeof createSeriesMarkers<Time>> | null>(null);
  const lastBarRef = useRef<{ time: number; open: number; high: number; low: number; close: number; volume: number } | null>(null);
  const hoveringRef = useRef(false);

  const requestKey = `${botId}:${selectedTf}`;
  const data = state.key === requestKey ? state.data : null;
  const error = state.key === requestKey ? state.error : null;
  const loading = state.key !== requestKey;

  const tfOptions = useMemo(() => {
    const ordered: string[] = [normStratTf];
    for (const tf of QUICK_TFS) {
      if (!ordered.includes(tf)) ordered.push(tf);
    }
    return ordered;
  }, [normStratTf]);

  // Fetch cached historical candles + overlays + protection levels + fills on mount, TF switch, or poll wave.
  useEffect(() => {
    const controller = new AbortController();
    botApi
      .getBotChart(token, botId, { bars: 180, timeframe: selectedTf, signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) {
          setState({ key: requestKey, data: res, error: null });
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setState((prev) => ({
            key: requestKey,
            data: prev.key === requestKey ? prev.data : null,
            error: errorMessage(err, "Could not load live chart data."),
          }));
        }
      });
    return () => controller.abort();
  }, [token, botId, selectedTf, requestKey, refreshNonce, attempt]);

  // Imperative DOM writer for the OHLC / Live price readout (zero React re-renders on tick/hover).
  const paintReadout = useCallback(
    (bar: { time: number; open: number; high: number; low: number; close: number; volume?: number }, intraday: boolean) => {
      const root = readoutRef.current;
      if (!root) return;
      const set = (k: string, text: string, cls?: string) => {
        const el = root.querySelector<HTMLElement>(`[data-k="${k}"]`);
        if (!el) return;
        if (el.textContent !== text) el.textContent = text;
        if (cls !== undefined) el.className = cls;
      };
      const chg = bar.open > 0 ? ((bar.close - bar.open) / bar.open) * 100 : 0;
      const up = bar.close >= bar.open;
      set("date", formatDateUTC(bar.time * 1000, intraday));
      set("o", `$${formatPrice(bar.open)}`);
      set("h", `$${formatPrice(bar.high)}`);
      set("l", `$${formatPrice(bar.low)}`);
      set("c", `$${formatPrice(bar.close)}`, cn("font-semibold tabular-nums", up ? "text-up" : "text-down"));
      set("chg", formatPct(chg, { digits: 2 }), cn("font-medium tabular-nums", up ? "text-up" : "text-down"));
    },
    [],
  );

  // Build / rebuild chart when historical dataset changes.
  useEffect(() => {
    const host = hostRef.current;
    if (!host || !data || data.candles.time.length === 0) return;

    const c = data.candles;
    const n = c.time.length;
    const intraday = isIntradayInterval(data.timeframe);
    const samplePrice = c.close[n - 1] || c.high[n - 1] || 1;
    const minMove = priceMinMove(samplePrice, data.coin);
    const priceFormat = {
      type: "custom" as const,
      formatter: (p: number) => `$${formatPrice(p)}`,
      minMove,
    };

    const options = baseOptions(getComputedStyle(host).fontFamily);
    options.timeScale = { ...options.timeScale, timeVisible: intraday, rightOffset: 6 };
    options.layout = { ...options.layout, panes: { ...options.layout?.panes, enableResize: false } };

    const chart = createChart(host, options);
    chartRef.current = chart;

    const candles = chart.addSeries(CandlestickSeries, {
      upColor: CHART.up,
      downColor: CHART.down,
      wickUpColor: CHART.up,
      wickDownColor: CHART.down,
      borderVisible: false,
      priceFormat,
      lastValueVisible: true,
      priceLineVisible: true,
      priceLineColor: CHART.brand,
      priceLineStyle: LineStyle.Dotted,
      priceLineWidth: THIN,
    });
    candleSeriesRef.current = candles;

    const bars: CandlestickData<Time>[] = new Array(n);
    const vols: HistogramData<Time>[] = new Array(n);
    for (let i = 0; i < n; i++) {
      const t = c.time[i] as UTCTimestamp;
      bars[i] = { time: t, open: c.open[i], high: c.high[i], low: c.low[i], close: c.close[i] };
      vols[i] = {
        time: t,
        value: c.volume[i],
        color: c.close[i] >= c.open[i] ? CHART.upVolume : CHART.downVolume,
      };
    }
    candles.setData(bars);
    candles.priceScale().applyOptions({ scaleMargins: { top: 0.1, bottom: 0.18 } });

    const volume = chart.addSeries(HistogramSeries, {
      priceScaleId: "volume",
      priceFormat: { type: "volume" },
      lastValueVisible: false,
      priceLineVisible: false,
    });
    volume.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    volume.setData(vols);
    volumeSeriesRef.current = volume;

    // Strategy price-pane overlays (EMA, SMA, Bollinger, Donchian)
    const overlays: ISeriesApi<"Line">[] = [];
    let emaIdx = 0;
    let smaIdx = 0;
    for (const [key, values] of Object.entries(data.overlays)) {
      const style = overlayColor(key, emaIdx, smaIdx);
      if (key.startsWith("ema_")) emaIdx += 1;
      if (key.startsWith("sma_")) smaIdx += 1;
      const line = chart.addSeries(LineSeries, {
        color: style.color,
        lineWidth: THIN,
        lineStyle: style.dashed ? LineStyle.Dashed : LineStyle.Solid,
        priceFormat,
        priceLineVisible: false,
        crosshairMarkerVisible: false,
        lastValueVisible: false,
        title: seriesLabel(key),
        visible: showOverlays,
      });
      line.setData(lineData(c.time, values));
      overlays.push(line);
    }
    overlaySeriesRef.current = overlays;

    // Order markers snapped to actual candle timestamps
    const markers: SeriesMarker<Time>[] = [];
    for (const ord of data.orders) {
      const snapped = nearestBarTime(c.time, ord.time);
      if (snapped === null) continue;
      const isOpen = ord.action === "open";
      const isLong = ord.side === "long";
      markers.push({
        time: snapped as UTCTimestamp,
        position: isOpen ? (isLong ? "belowBar" : "aboveBar") : isLong ? "aboveBar" : "belowBar",
        shape: isOpen ? (isLong ? "arrowUp" : "arrowDown") : "circle",
        color: isOpen ? (isLong ? CHART.buy : CHART.short) : isLong ? CHART.sell : CHART.cover,
        text: isOpen ? (isLong ? "LONG" : "SHORT") : "EXIT",
      });
    }
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    const markersApi = createSeriesMarkers(candles, showOrders ? markers : []);
    markersApiRef.current = markersApi;

    // Active position protection horizontal lines
    const lines: IPriceLine[] = [];
    const lv = data.levels;
    const side = data.position_side;
    const addLine = (price: number | null | undefined, color: string, title: string, lineStyle: LineStyle) => {
      if (!price || !Number.isFinite(price) || price <= 0) return;
      lines.push(
        candles.createPriceLine({
          price,
          color,
          lineWidth: THIN,
          lineStyle,
          axisLabelVisible: true,
          title,
        }),
      );
    };
    if (showLevels && side) {
      addLine(lv.entry_price, side === "long" ? CHART.buy : CHART.short, `${side.toUpperCase()} Entry`, LineStyle.Solid);
      if (lv.breakeven_armed && lv.breakeven_lock_price) {
        addLine(lv.breakeven_lock_price, CHART.breakevenStop, "Profit Lock", LineStyle.Dashed);
      } else if (lv.breakeven_trigger_price) {
        addLine(lv.breakeven_trigger_price, CHART.breakevenStop, "Lock Arms", LineStyle.Dotted);
      }
      if (lv.effective_stop_price && lv.effective_stop_price !== lv.breakeven_lock_price) {
        addLine(lv.effective_stop_price, CHART.stopLoss, "Stop", LineStyle.Dashed);
      }
      if (lv.take_profit_price) {
        addLine(lv.take_profit_price, CHART.takeProfit, "TP", LineStyle.Dashed);
      }
      if (lv.liquidation_price && Math.abs(lv.liquidation_price - samplePrice) / samplePrice < 0.28) {
        addLine(lv.liquidation_price, CHART.down, "Liq", LineStyle.SparseDotted);
      }
    }
    priceLinesRef.current = lines;

    // Initialize lastBarRef + readout
    const tail = {
      time: c.time[n - 1],
      open: c.open[n - 1],
      high: c.high[n - 1],
      low: c.low[n - 1],
      close: c.close[n - 1],
      volume: c.volume[n - 1],
    };
    lastBarRef.current = tail;
    paintReadout(tail, intraday);

    // Crosshair hover readout
    const onMove = (param: MouseEventParams<Time>) => {
      if (param.time === undefined) {
        hoveringRef.current = false;
        if (lastBarRef.current) paintReadout(lastBarRef.current, intraday);
        return;
      }
      hoveringRef.current = true;
      const bar = param.seriesData.get(candles) as CandlestickData<Time> | undefined;
      if (bar && typeof bar.close === "number") {
        paintReadout(
          { time: Number(bar.time), open: bar.open, high: bar.high, low: bar.low, close: bar.close },
          intraday,
        );
      }
    };
    chart.subscribeCrosshairMove(onMove);

    // Show the most recent ~90 bars cleanly on initial open (zoomable/scrollable across all 180)
    const visibleBars = Math.min(n, 95);
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - visibleBars), to: n + 4 });

    return () => {
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
      overlaySeriesRef.current = [];
      priceLinesRef.current = [];
      markersApiRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  // Toggle overlay visibility without tearing down the chart.
  useEffect(() => {
    for (const line of overlaySeriesRef.current) line.applyOptions({ visible: showOverlays });
  }, [showOverlays]);

  // Toggle order markers without tearing down the chart.
  useEffect(() => {
    const api = markersApiRef.current;
    if (!api || !data) return;
    if (!showOrders) {
      api.setMarkers([]);
      return;
    }
    const c = data.candles;
    const markers: SeriesMarker<Time>[] = [];
    for (const ord of data.orders) {
      const snapped = nearestBarTime(c.time, ord.time);
      if (snapped === null) continue;
      const isOpen = ord.action === "open";
      const isLong = ord.side === "long";
      markers.push({
        time: snapped as UTCTimestamp,
        position: isOpen ? (isLong ? "belowBar" : "aboveBar") : isLong ? "aboveBar" : "belowBar",
        shape: isOpen ? (isLong ? "arrowUp" : "arrowDown") : "circle",
        color: isOpen ? (isLong ? CHART.buy : CHART.short) : isLong ? CHART.sell : CHART.cover,
        text: isOpen ? (isLong ? "LONG" : "SHORT") : "EXIT",
      });
    }
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    api.setMarkers(markers);
  }, [showOrders, data]);

  // Toggle horizontal protection levels without rebuilding candles.
  useEffect(() => {
    const candles = candleSeriesRef.current;
    if (!candles || !data) return;
    for (const line of priceLinesRef.current) {
      try {
        candles.removePriceLine(line);
      } catch {
        // ignore if already removed
      }
    }
    priceLinesRef.current = [];
    if (!showLevels || !data.position_side) return;

    const lv = data.levels;
    const side = data.position_side;
    const lastClose = lastBarRef.current?.close ?? data.candles.close[data.candles.close.length - 1] ?? 1;
    const addLine = (price: number | null | undefined, color: string, title: string, lineStyle: LineStyle) => {
      if (!price || !Number.isFinite(price) || price <= 0) return;
      priceLinesRef.current.push(
        candles.createPriceLine({ price, color, lineWidth: THIN, lineStyle, axisLabelVisible: true, title }),
      );
    };
    addLine(lv.entry_price, side === "long" ? CHART.buy : CHART.short, `${side.toUpperCase()} Entry`, LineStyle.Solid);
    if (lv.breakeven_armed && lv.breakeven_lock_price) {
      addLine(lv.breakeven_lock_price, CHART.breakevenStop, "Profit Lock", LineStyle.Dashed);
    } else if (lv.breakeven_trigger_price) {
      addLine(lv.breakeven_trigger_price, CHART.breakevenStop, "Lock Arms", LineStyle.Dotted);
    }
    if (lv.effective_stop_price && lv.effective_stop_price !== lv.breakeven_lock_price) {
      addLine(lv.effective_stop_price, CHART.stopLoss, "Stop", LineStyle.Dashed);
    }
    if (lv.take_profit_price) addLine(lv.take_profit_price, CHART.takeProfit, "TP", LineStyle.Dashed);
    if (lv.liquidation_price && Math.abs(lv.liquidation_price - lastClose) / lastClose < 0.28) {
      addLine(lv.liquidation_price, CHART.down, "Liq", LineStyle.SparseDotted);
    }
  }, [showLevels, data]);

  // Live Hyperliquid WebSocket feed -> imperative throttled `series.update(...)`.
  useEffect(() => {
    if (!data) return;
    const coin = data.coin;
    const tf = data.timeframe.toLowerCase();
    const intraday = isIntradayInterval(tf);
    const nativeWs = HL_WS_NATIVE_INTERVALS.has(tf);

    let pendingBar: { time: number; open: number; high: number; low: number; close: number; volume: number } | null = null;
    let rafId: number | null = null;
    let lastDraw = 0;

    const flush = () => {
      rafId = null;
      if (!pendingBar || document.hidden) return;
      const now = performance.now();
      if (now - lastDraw < TICK_THROTTLE_MS) {
        rafId = window.requestAnimationFrame(flush);
        return;
      }
      lastDraw = now;
      const bar = pendingBar;
      pendingBar = null;
      const candles = candleSeriesRef.current;
      const vol = volumeSeriesRef.current;
      if (!candles) return;
      try {
        candles.update({
          time: bar.time as UTCTimestamp,
          open: bar.open,
          high: bar.high,
          low: bar.low,
          close: bar.close,
        });
        vol?.update({
          time: bar.time as UTCTimestamp,
          value: bar.volume,
          color: bar.close >= bar.open ? CHART.upVolume : CHART.downVolume,
        });
      } catch {
        // Ignore transient timestamp ordering mismatch during timeframe swaps.
      }
      if (!hoveringRef.current) paintReadout(bar, intraday);
    };

    const queue = (next: { time: number; open: number; high: number; low: number; close: number; volume: number }) => {
      lastBarRef.current = next;
      pendingBar = next;
      if (!document.hidden && rafId === null) {
        rafId = window.requestAnimationFrame(flush);
      }
    };

    const unsubStatus = hlWs.subscribeStatus(setWsStatus);

    const unsubCandle = nativeWs
      ? hlWs.subscribeCandle(coin, tf, (tick: LiveCandleTick) => {
          const prev = lastBarRef.current;
          if (!prev || tick.time < prev.time) return;
          if (tick.time === prev.time) {
            queue({
              time: prev.time,
              open: prev.open,
              high: Math.max(prev.high, tick.high),
              low: Math.min(prev.low, tick.low),
              close: tick.close,
              volume: Math.max(prev.volume, tick.volume),
            });
          } else {
            queue({
              time: tick.time,
              open: tick.open,
              high: tick.high,
              low: tick.low,
              close: tick.close,
              volume: tick.volume,
            });
          }
        })
      : () => {};

    // Also subscribe to `allMids` so sub-second mark moves keep the forming candle alive
    // (especially on custom resampled timeframes like 6h or 3d that HL doesn't push directly).
    const unsubMids = hlWs.subscribeMids((mids) => {
      const mid = mids[coin];
      const prev = lastBarRef.current;
      if (!mid || !prev) return;
      const bucket = candleOpenSec(Math.floor(Date.now() / 1000), tf);
      if (bucket < prev.time) return;
      if (bucket === prev.time) {
        if (prev.close === mid && prev.high >= mid && prev.low <= mid) return;
        queue({
          time: prev.time,
          open: prev.open,
          high: Math.max(prev.high, mid),
          low: Math.min(prev.low, mid),
          close: mid,
          volume: prev.volume,
        });
      } else {
        queue({
          time: bucket,
          open: prev.close,
          high: Math.max(prev.close, mid),
          low: Math.min(prev.close, mid),
          close: mid,
          volume: 0,
        });
      }
    });

    const onVisibility = () => {
      if (!document.hidden && pendingBar && rafId === null) {
        rafId = window.requestAnimationFrame(flush);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      unsubStatus();
      unsubCandle();
      unsubMids();
      document.removeEventListener("visibilitychange", onVisibility);
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
  }, [data, paintReadout]);

  const meta = coinMeta(data?.coin);
  const overlayCount = data ? Object.keys(data.overlays).length : 0;
  const hasLevels = Boolean(data?.position_side);

  return (
    <div className="mt-3 w-full min-w-0 overflow-hidden rounded-xl border border-line bg-canvas/80">
      {/* Compact real-time toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-panel/70 px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider",
              wsStatus === "live"
                ? "border-brand/35 bg-brand/10 text-brand-soft"
                : wsStatus === "reconnecting" || wsStatus === "connecting"
                  ? "border-warn/35 bg-warn/10 text-warn"
                  : "border-line bg-raised text-muted",
            )}
          >
            <span
              aria-hidden="true"
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                wsStatus === "live"
                  ? "animate-pulse bg-brand motion-reduce:animate-none"
                  : wsStatus === "reconnecting" || wsStatus === "connecting"
                    ? "bg-warn"
                    : "bg-faint",
              )}
            />
            {wsStatus === "live" ? "Live" : wsStatus === "reconnecting" ? "Syncing" : "Feed"}
          </span>
          <span className="font-mono text-xs font-semibold text-fg">{meta.pair}</span>

          <div role="group" aria-label="Chart timeframe" className="inline-flex items-center rounded-md border border-line bg-canvas p-0.5">
            {tfOptions.map((tf) => {
              const active = selectedTf === tf;
              const isStrategy = tf === normStratTf;
              return (
                <button
                  key={tf}
                  type="button"
                  onClick={() => setTfOverride(tf === normStratTf ? null : tf)}
                  title={isStrategy ? "Bot strategy timeframe (includes strategy overlays)" : `Switch chart to ${tf}`}
                  className={cn(
                    "cursor-pointer rounded px-1.5 py-0.5 font-mono text-[11px] font-medium transition-colors",
                    active
                      ? "bg-brand/15 text-brand-soft"
                      : "text-muted hover:text-fg",
                  )}
                >
                  {formatTfChip(tf)}
                  {isStrategy && <span className="ml-0.5 text-[9px] text-brand">•</span>}
                </button>
              );
            })}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1">
          {overlayCount > 0 && (
            <ToggleChip pressed={showOverlays} onClick={() => setShowOverlays((v) => !v)}>
              Indicators
            </ToggleChip>
          )}
          {hasLevels && (
            <ToggleChip pressed={showLevels} onClick={() => setShowLevels((v) => !v)}>
              Levels
            </ToggleChip>
          )}
          {data && data.orders.length > 0 && (
            <ToggleChip pressed={showOrders} onClick={() => setShowOrders((v) => !v)}>
              Fills ({data.orders.length})
            </ToggleChip>
          )}
          <Button
            size="xs"
            variant="ghost"
            icon="fit"
            title="Fit candles"
            aria-label="Fit chart"
            onClick={() => chartRef.current?.timeScale().fitContent()}
          />
          <Button
            size="xs"
            variant="ghost"
            icon={tall ? "minimize" : "maximize"}
            title={tall ? "Compact height" : "Expand height"}
            aria-label={tall ? "Compact height" : "Expand height"}
            onClick={() => setTall((v) => !v)}
          />
        </div>
      </div>

      {/* Live OHLC telemetry strip */}
      <div
        ref={readoutRef}
        className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line/60 bg-canvas/70 px-3 py-1.5 font-mono text-[11px] tabular-nums text-muted"
      >
        <span data-k="date" className="text-faint">
          —
        </span>
        <span>
          O <span data-k="o" className="text-fg">—</span>
        </span>
        <span>
          H <span data-k="h" className="text-fg">—</span>
        </span>
        <span>
          L <span data-k="l" className="text-fg">—</span>
        </span>
        <span>
          C <span data-k="c" className="font-semibold text-fg">—</span>
        </span>
        <span data-k="chg" className="font-medium text-muted">
          —
        </span>
      </div>

      {/* Interactive chart canvas */}
      <div className="relative w-full min-w-0 overflow-hidden">
        {loading && !data && (
          <div className="flex h-[270px] items-center justify-center gap-2 text-xs text-muted">
            <Spinner size={14} /> Loading live candlesticks…
          </div>
        )}
        {error && !data && (
          <div className="flex h-[220px] flex-col items-center justify-center gap-2 px-4 text-center text-xs text-down">
            <Icon name="alert" size={16} />
            <p>{error}</p>
            <Button size="xs" variant="secondary" icon="refresh" onClick={() => setAttempt((a) => a + 1)}>
              Retry
            </Button>
          </div>
        )}
        <div
          ref={hostRef}
          className={cn(
            "w-full min-w-0 overflow-hidden transition-[height] duration-200",
            !data && "hidden",
            tall ? "h-[410px]" : "h-[275px] sm:h-[300px]",
          )}
        />
      </div>
    </div>
  );
}
