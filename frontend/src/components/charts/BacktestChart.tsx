"use client";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  CandlestickSeries,
  CrosshairMode,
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
import { coinMeta, priceMinMove } from "@/lib/coins";
import { cn, formatDateUTC, formatPct, formatPrice, formatUsd, isIntraday, timeframeLabel } from "@/lib/format";
import { DEFAULT_PERIODS, activeRules, dayOfWeekName, fearGreedZone, monthName, parseValue, seriesLabel } from "@/lib/rules";
import type { BacktestResponse, StrategyConfig } from "@/lib/types";
import { lineData, tradeSpans } from "./data";
import { DrawingRail, DrawingStatusBar } from "./drawings/DrawingToolbar";
import {
  anchorToPixel,
  hitTestDrawing,
  hitTestHandle,
  medianStepSeconds,
  moveDrawingHandle,
  pixelToAnchor,
  timeToX,
  translateDrawing,
  type ScreenPoint,
} from "./drawings/geometry";
import { DrawingLayer } from "./drawings/primitive";
import { loadDrawings, saveDrawings } from "./drawings/storage";
import {
  DEFAULT_DRAWING_STYLE,
  newDrawingId,
  type AnchorPoint,
  type Drawing,
  type DrawingStyle,
  type PositionDrawing,
  type ToolType,
} from "./drawings/types";
import { CHART, THIN, baseOptions, emaColor, hmaColor, lowerBound, smaColor } from "./theme";
import { TradeLines, type TradeSpans } from "./trade-lines";
import {
  activeTradeAt,
  describeActiveTradeLine,
  findTradeEventsNearX,
  positionTradeTooltip,
  renderTradeTooltip,
} from "./trade-tooltip";

export interface FocusRequest {
  trade: number;
  nonce: number;
}

interface Props {
  data: BacktestResponse;
  config: StrategyConfig;
  focus?: FocusRequest | null;
  /** Key used to persist user drawings in localStorage per strategy/view. */
  storageKey?: string;
}

/** Price labels on markers only while this few trades are in view. */
const LABEL_LIMIT = 24;
/** Sub-panes beyond this one stop adding height, so busy charts stay usable. */
const MAX_SIZED_PANES = 4;

/** One line inside a price-pane overlay (a Bollinger group has three). */
interface OverlayPart {
  key: string;
  label: string;
  color: string;
  style: LineStyle;
  /** Multi-timeframe series only update when their own candle closes, so they are drawn stepped. */
  stepped?: boolean;
}

/** A group of price-pane lines behind a single toggle chip. */
interface Overlay {
  key: string;
  label: string;
  color: string;
  dashed: boolean;
  parts: OverlayPart[];
}

/** An exit level drawn on the price pane (stepped, from a top-level response array). */
interface LevelLine {
  key: string;
  label: string;
  color: string;
  values: (number | null)[];
}

interface PaneSeries {
  key: string;
  label: string;
  color: string;
}

/** An oscillator pane: its series, reference lines and how to read its values. */
interface PaneSpec {
  id: string;
  /** "macd" also draws the histogram; everything else is plain lines. */
  kind: "lines" | "macd";
  series: PaneSeries[];
  /** Histogram column for a "macd" pane ("macd_hist", or "macd_hist@1d" for an MTF one). */
  histKey?: string;
  levels: number[];
  /** Fixed price range, for the 0–100 oscillators. */
  range?: [number, number];
  precision: number;
  /** Price axis in dollars (ATR) instead of plain numbers. */
  money?: boolean;
  /** Price axis in compact volume units (OBV: 1.2K, 3.4M, −5.6B). */
  volume?: boolean;
  /** Legend readout. */
  format: (value: number) => string;
}

interface Model {
  intraday: boolean;
  overlays: Overlay[];
  levels: LevelLine[];
  panes: PaneSpec[];
  spans: TradeSpans;
  subPanes: number;
  /** At least one short trade: the chart switches to the Long/Short legend. */
  hasShorts: boolean;
}

/**
 * A multi-timeframe column is "<indicator>@<timeframe>" (engine v5). Everything that classifies a
 * column by what it *is* reads `baseOf`; everything that labels it reads the suffix too.
 */
const baseOf = (key: string) => {
  const at = key.indexOf("@");
  return at < 0 ? key : key.slice(0, at);
};
const tfOf = (key: string) => {
  const at = key.indexOf("@");
  return at < 0 ? "" : key.slice(at + 1);
};

/** "bb_upper_20" / "bb_upper_20@1d" -> 20 (the period is the last segment of the base name). */
const periodOf = (key: string) => {
  const base = baseOf(key);
  return Number(base.slice(base.lastIndexOf("_") + 1));
};
const byPeriod = (a: string, b: string) => periodOf(a) - periodOf(b) || a.localeCompare(b);
const keysWith = (keys: string[], prefix: string) =>
  keys.filter((k) => baseOf(k).startsWith(prefix)).sort(byPeriod);

/** Every column of exactly this indicator: the base-timeframe one first, then each "@tf" variant. */
const keysNamed = (keys: string[], name: string) =>
  keys.filter((k) => baseOf(k) === name).sort((a, b) => tfOf(a).localeCompare(tfOf(b)));

/** Distinct `(period, timeframe)` groups across a band family's prefixes, ascending. */
function bandGroups(keys: string[], prefixes: string[]): { period: number; tf: string }[] {
  const seen = new Map<string, { period: number; tf: string }>();
  for (const prefix of prefixes) {
    for (const key of keysWith(keys, prefix)) {
      const group = { period: periodOf(key), tf: tfOf(key) };
      seen.set(`${group.period}@${group.tf}`, group);
    }
  }
  return [...seen.values()].sort((a, b) => a.period - b.period || a.tf.localeCompare(b.tf));
}

const decimals = (precision: number) => (value: number) => value.toFixed(precision);

const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
/** "1.23M" / "−456.7K": OBV is a running sum of volume, so its raw digits say nothing. */
const compact = (value: number) => (value < 0 ? `−${COMPACT.format(-value)}` : COMPACT.format(value));

/** A signed % small enough that two decimals would flatten it (a one-bar EMA slope). */
const signedPct = (digits: number) => (value: number) =>
  `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(digits)}%`;

/** Indicator columns referenced by the rules the engine evaluates (both sides when shorting). */
function ruleColumns(config: StrategyConfig): Set<string> {
  const cols = new Set<string>();
  for (const rule of activeRules(config)) {
    // A multi-timeframe rule reads "<column>@<tf>", so both sides carry the rule's own suffix.
    const suffix = rule.timeframe ? `@${rule.timeframe}` : "";
    if (rule.indicator in DEFAULT_PERIODS) {
      cols.add(`${rule.indicator}_${rule.params.period ?? DEFAULT_PERIODS[rule.indicator]}${suffix}`);
    }
    if (typeof rule.value === "string") cols.add(`${rule.value.toLowerCase()}${suffix}`);
  }
  return cols;
}

/** Numeric thresholds a strategy uses for `indicator` (plus optional anchor levels). */
function ruleLevels(config: StrategyConfig, indicators: readonly string[], fallback: number[], include: number[] = []): number[] {
  const levels = new Set<number>(include);
  let matched = false;
  for (const rule of activeRules(config)) {
    const value = parseValue(rule.value);
    if (indicators.includes(rule.indicator) && value.kind === "number") {
      levels.add(value.number);
      matched = true;
    }
  }
  return matched ? [...levels].sort((a, b) => a - b) : fallback;
}

/** RSI thresholds the strategy actually uses, so the reference lines match the rules. */
function rsiLevels(config: StrategyConfig): number[] {
  return ruleLevels(config, ["rsi"], [30, 70]);
}

function priceOverlays(keys: string[]): Overlay[] {
  const overlays: Overlay[] = [];
  /** A single-line overlay; a higher-timeframe series reads dashed and stepped. */
  const single = (key: string, color: string): Overlay => {
    const htf = tfOf(key) !== "";
    const label = seriesLabel(key);
    return {
      key,
      label,
      color,
      dashed: htf,
      parts: [{ key, label, color, style: htf ? LineStyle.Dashed : LineStyle.Solid, stepped: htf }],
    };
  };
  // "ema_slope_*" shares the "ema_" stem but is a % change per bar, not a price: it has its own pane.
  keysWith(keys, "ema_")
    .filter((key) => !baseOf(key).startsWith("ema_slope_"))
    .forEach((key, i) => overlays.push(single(key, emaColor(baseOf(key), i))));
  keysWith(keys, "sma_").forEach((key, i) => overlays.push(single(key, smaColor(i))));
  keysWith(keys, "hma_").forEach((key, i) => overlays.push(single(key, hmaColor(i))));
  keysWith(keys, "vwap_").forEach((key) => overlays.push(single(key, CHART.vwap)));
  keysWith(keys, "supertrend_")
    .filter((key) => !baseOf(key).startsWith("supertrend_dir_"))
    .forEach((key) => overlays.push(single(key, CHART.supertrend)));
  keysWith(keys, "ichimoku_tenkan_").forEach((key) => overlays.push(single(key, CHART.ichimokuTenkan)));
  keysWith(keys, "ichimoku_kijun_").forEach((key) => overlays.push(single(key, CHART.ichimokuKijun)));
  // An MTF price rule's own series ("close@1d"): the exact level the rule compared against.
  keysWith(keys, "close").forEach((key) => {
    if (tfOf(key) !== "") overlays.push(single(key, CHART.bbMiddle));
  });
  // Bollinger Bands: one chip per period toggles the upper, middle and lower lines together.
  for (const { period, tf } of bandGroups(keys, ["bb_upper_", "bb_middle_", "bb_lower_"])) {
    const sfx = tf ? `@${tf}` : "";
    const parts: OverlayPart[] = [
      { key: `bb_upper_${period}${sfx}`, label: "Upper", color: CHART.bbUpper, style: LineStyle.Dashed, stepped: !!tf },
      { key: `bb_middle_${period}${sfx}`, label: "Mid", color: CHART.bbMiddle, style: LineStyle.Dotted, stepped: !!tf },
      { key: `bb_lower_${period}${sfx}`, label: "Lower", color: CHART.bbLower, style: LineStyle.Dashed, stepped: !!tf },
    ].filter((part) => keys.includes(part.key));
    overlays.push({
      key: `bb:${period}${sfx}`,
      label: `BB ${period}${tf ? ` (${tf.toUpperCase()})` : ""}`,
      color: CHART.bbUpper,
      dashed: true,
      parts,
    });
  }
  for (const { period, tf } of bandGroups(keys, ["keltner_upper_", "keltner_lower_"])) {
    const sfx = tf ? `@${tf}` : "";
    const parts: OverlayPart[] = [
      { key: `keltner_upper_${period}${sfx}`, label: "Upper", color: CHART.keltner, style: LineStyle.Dashed, stepped: !!tf },
      { key: `keltner_lower_${period}${sfx}`, label: "Lower", color: CHART.keltner, style: LineStyle.Dashed, stepped: !!tf },
    ].filter((part) => keys.includes(part.key));
    overlays.push({
      key: `keltner:${period}${sfx}`,
      label: `Keltner ${period}${tf ? ` (${tf.toUpperCase()})` : ""}`,
      color: CHART.keltner,
      dashed: true,
      parts,
    });
  }
  for (const { period, tf } of bandGroups(keys, ["donchian_high_", "donchian_low_"])) {
    const sfx = tf ? `@${tf}` : "";
    const parts: OverlayPart[] = [
      { key: `donchian_high_${period}${sfx}`, label: "High", color: CHART.donchianHigh, style: LineStyle.Dashed, stepped: !!tf },
      { key: `donchian_low_${period}${sfx}`, label: "Low", color: CHART.donchianLow, style: LineStyle.Dashed, stepped: !!tf },
    ].filter((part) => keys.includes(part.key));
    overlays.push({
      key: `donchian:${period}${sfx}`,
      label: `Donchian ${period}${tf ? ` (${tf.toUpperCase()})` : ""}`,
      color: CHART.donchianHigh,
      dashed: true,
      parts,
    });
  }
  return overlays;
}

function subPanes(data: BacktestResponse, config: StrategyConfig): PaneSpec[] {
  const keys = Object.keys(data.indicators);
  const used = ruleColumns(config);
  const panes: PaneSpec[] = [];

  const rsiKeys = keysWith(keys, "rsi_");
  if (rsiKeys.length) {
    panes.push({
      id: "rsi",
      kind: "lines",
      series: rsiKeys.map((key, i) => ({ key, label: seriesLabel(key), color: CHART.rsi[i % CHART.rsi.length] })),
      levels: rsiLevels(config),
      range: [0, 100],
      precision: 1,
      format: decimals(1),
    });
  }

  // One MACD pane per timeframe: the base one plus any "@tf" variant an MTF rule asked for.
  for (const macdKey of keysNamed(keys, "macd")) {
    const tf = tfOf(macdKey);
    const sfx = tf ? `@${tf}` : "";
    if (!keys.includes(`macd_signal${sfx}`)) continue;
    const sample = data.candles.close[data.candles.close.length - 1] ?? 100;
    const macdPrec = sample > 0 && sample < 1 ? 5 : 2;
    panes.push({
      id: `macd${sfx}`,
      kind: "macd",
      series: [
        { key: macdKey, label: seriesLabel(macdKey), color: CHART.macd },
        { key: `macd_signal${sfx}`, label: seriesLabel(`macd_signal${sfx}`), color: CHART.signal },
      ],
      histKey: `macd_hist${sfx}`,
      levels: [],
      precision: macdPrec,
      format: decimals(macdPrec),
    });
  }

  // ATR is also computed for ATR stops, so it only gets a pane when a rule refers to it.
  // Exclude "atr_pct_*" which shares the "atr_" prefix and has its own percentage pane below.
  const atrKeys = keysWith(keys, "atr_").filter((key) => !baseOf(key).startsWith("atr_pct_") && used.has(key));
  if (atrKeys.length) {
    panes.push({
      id: "atr",
      kind: "lines",
      series: atrKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.atr })),
      levels: [],
      precision: 2,
      money: true,
      format: formatPrice,
    });
  }

  const atrPctKeys = keysWith(keys, "atr_pct_");
  if (atrPctKeys.length) {
    panes.push({
      id: "atr_pct",
      kind: "lines",
      series: atrPctKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.atrPct })),
      levels: ruleLevels(config, ["atr_pct"], []),
      precision: 2,
      format: (v) => `${v.toFixed(2)}%`,
    });
  }

  const stDirKeys = keysWith(keys, "supertrend_dir_");
  if (stDirKeys.length) {
    panes.push({
      id: "supertrend_dir",
      kind: "lines",
      series: stDirKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.supertrendDir })),
      levels: [0],
      range: [-1.2, 1.2],
      precision: 0,
      format: (v) => (v > 0 ? "+1 Bull" : v < 0 ? "−1 Bear" : "0"),
    });
  }

  const cciKeys = keysWith(keys, "cci_");
  if (cciKeys.length) {
    panes.push({
      id: "cci",
      kind: "lines",
      series: cciKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.cci })),
      levels: ruleLevels(config, ["cci"], [-100, 100], [0]),
      precision: 1,
      format: decimals(1),
    });
  }

  const williamsKeys = keysWith(keys, "williams_r_");
  if (williamsKeys.length) {
    panes.push({
      id: "williams_r",
      kind: "lines",
      series: williamsKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.williamsR })),
      levels: ruleLevels(config, ["williams_r"], [-80, -20]),
      range: [-100, 0],
      precision: 1,
      format: decimals(1),
    });
  }

  const mfiKeys = keysWith(keys, "mfi_");
  if (mfiKeys.length) {
    panes.push({
      id: "mfi",
      kind: "lines",
      series: mfiKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.mfi })),
      levels: ruleLevels(config, ["mfi"], [20, 80]),
      range: [0, 100],
      precision: 1,
      format: decimals(1),
    });
  }

  const cmfKeys = keysWith(keys, "cmf_");
  if (cmfKeys.length) {
    panes.push({
      id: "cmf",
      kind: "lines",
      series: cmfKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.cmf })),
      levels: ruleLevels(config, ["cmf"], [0], [0]),
      range: [-1, 1],
      precision: 2,
      format: decimals(2),
    });
  }

  // Bollinger and Keltner width share one pane: both are % of their own midline, so a TTM-style
  // squeeze (Bollinger width under Keltner width) reads as one line dipping below the other.
  const bandWidthSeries: PaneSeries[] = [
    ...keysWith(keys, "bb_width_").map((key) => ({ key, label: seriesLabel(key), color: CHART.bbWidth })),
    ...keysWith(keys, "keltner_width_").map((key) => ({ key, label: seriesLabel(key), color: CHART.keltnerWidth })),
  ];
  if (bandWidthSeries.length) {
    panes.push({
      id: "band_width",
      kind: "lines",
      series: bandWidthSeries,
      levels: ruleLevels(config, ["bb_width", "keltner_width"], []),
      precision: 2,
      format: (v) => `${v.toFixed(2)}%`,
    });
  }

  const emaSlopeKeys = keysWith(keys, "ema_slope_");
  if (emaSlopeKeys.length) {
    panes.push({
      id: "ema_slope",
      kind: "lines",
      series: emaSlopeKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.emaSlope })),
      // The zero line is the whole point: above it the EMA is rising, below it falling.
      levels: ruleLevels(config, ["ema_slope"], [0], [0]),
      precision: 3,
      format: signedPct(3),
    });
  }

  const bbPctBKeys = keysWith(keys, "bb_pct_b_");
  if (bbPctBKeys.length) {
    panes.push({
      id: "bb_pct_b",
      kind: "lines",
      series: bbPctBKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.bbPctB })),
      levels: ruleLevels(config, ["bb_pct_b"], [0, 100]),
      precision: 1,
      format: (v) => `${v.toFixed(1)}%`,
    });
  }

  const zscoreKeys = keysWith(keys, "zscore_");
  if (zscoreKeys.length) {
    panes.push({
      id: "zscore",
      kind: "lines",
      series: zscoreKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.zscore })),
      levels: ruleLevels(config, ["zscore"], [-2, 0, 2], [0]),
      precision: 2,
      format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}σ`,
    });
  }

  const fundingKeys = keysNamed(keys, "funding_rate");
  if (fundingKeys.length) {
    panes.push({
      id: "funding_rate",
      kind: "lines",
      series: fundingKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.fundingRate })),
      levels: ruleLevels(config, ["funding_rate"], [0], [0]),
      precision: 4,
      format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(4)}%/8h`,
    });
  }

  const newsSentKeys = keysNamed(keys, "news_sentiment");
  if (newsSentKeys.length) {
    const guardLevels = [
      ...(config.news_block_long_below != null ? [config.news_block_long_below] : []),
      ...(config.news_block_short_above != null ? [config.news_block_short_above] : []),
    ];
    panes.push({
      id: "news_sentiment",
      kind: "lines",
      series: newsSentKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.newsSentiment })),
      levels: ruleLevels(config, ["news_sentiment"], [-50, 0, 50], [0, ...guardLevels]),
      range: [-100, 100],
      precision: 0,
      format: (v) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(0)}`,
    });
  }

  const newsShockKeys = keysNamed(keys, "news_shock");
  if (newsShockKeys.length) {
    const shockLevels = config.news_emergency_exit_score
      ? [-config.news_emergency_exit_score, 0, config.news_emergency_exit_score]
      : [-60, 0, 60];
    panes.push({
      id: "news_shock",
      kind: "lines",
      series: newsShockKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.newsShock })),
      levels: ruleLevels(config, ["news_shock"], shockLevels, [0]),
      range: [-100, 100],
      precision: 0,
      format: (v) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(0)}`,
    });
  }

  const newsVolKeys = keysNamed(keys, "news_volume");
  if (newsVolKeys.length) {
    panes.push({
      id: "news_volume",
      kind: "lines",
      series: newsVolKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.newsVolume })),
      levels: ruleLevels(config, ["news_volume"], [1, 2], [1]),
      precision: 2,
      format: (v) => `${v.toFixed(2)}×`,
    });
  }

  const fearGreedKeys = keysNamed(keys, "fear_greed");
  if (fearGreedKeys.length) {
    panes.push({
      id: "fear_greed",
      kind: "lines",
      series: fearGreedKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.fearGreed })),
      levels: [25, 75],
      range: [0, 100],
      precision: 0,
      format: (v) => `${v.toFixed(0)} · ${fearGreedZone(v)}`,
    });
  }

  const stochKeys = [...keysWith(keys, "stoch_k_"), ...keysWith(keys, "stoch_d_")];
  if (stochKeys.length) {
    panes.push({
      id: "stoch",
      kind: "lines",
      series: stochKeys.map((key) => ({ key, label: seriesLabel(key), color: key.startsWith("stoch_k_") ? CHART.stochK : CHART.stochD })),
      levels: [20, 80],
      range: [0, 100],
      precision: 1,
      format: decimals(1),
    });
  }

  const adxKeys = keysWith(keys, "adx_");
  if (adxKeys.length) {
    panes.push({
      id: "adx",
      kind: "lines",
      series: adxKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.adx })),
      levels: [25],
      range: [0, 100],
      precision: 1,
      format: decimals(1),
    });
  }

  const rocKeys = keysWith(keys, "roc_");
  if (rocKeys.length) {
    panes.push({
      id: "roc",
      kind: "lines",
      series: rocKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.roc })),
      levels: [0],
      precision: 2,
      format: (v) => formatPct(v),
    });
  }

  // OBV and its EMA share one pane, so the crossovers the rules trade on are visible as crossings.
  const obvSeries: PaneSeries[] = [
    ...keysNamed(keys, "obv").map((key) => ({ key, label: seriesLabel(key), color: CHART.obv })),
    ...keysWith(keys, "obv_ema_").map((key) => ({ key, label: seriesLabel(key), color: CHART.obvEma })),
  ];
  if (obvSeries.length) {
    panes.push({
      id: "obv",
      kind: "lines",
      series: obvSeries,
      levels: ruleLevels(config, ["obv", "obv_ema"], []),
      precision: 0,
      volume: true,
      format: compact,
    });
  }

  const volumeRatioKeys = keysWith(keys, "volume_ratio_");
  if (volumeRatioKeys.length) {
    panes.push({
      id: "volume_ratio",
      kind: "lines",
      series: volumeRatioKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.volumeRatio })),
      levels: [1],
      precision: 2,
      format: (v) => `${v.toFixed(2)}×`,
    });
  }

  const drawdownKeys = keysWith(keys, "drawdown_");
  if (drawdownKeys.length) {
    panes.push({
      id: "drawdown",
      kind: "lines",
      series: drawdownKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.drawdown })),
      levels: [],
      precision: 1,
      format: (v) => `${v.toFixed(1)}%`,
    });
  }

  const halvingKeys = keysNamed(keys, "halving_days");
  if (halvingKeys.length) {
    panes.push({
      id: "halving_days",
      kind: "lines",
      series: halvingKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.halving })),
      levels: ruleLevels(config, ["halving_days"], [-180, 0, 365, 730], [0]),
      precision: 0,
      format: (v) => {
        const d = Math.round(v);
        return `${d > 0 ? "+" : ""}${d}d`;
      },
    });
  }

  const halvingDistanceSeries: PaneSeries[] = [
    ...keysNamed(keys, "days_since_halving").map((key) => ({ key, label: seriesLabel(key), color: CHART.halving })),
    ...keysNamed(keys, "days_to_halving").map((key) => ({ key, label: seriesLabel(key), color: CHART.halvingTo })),
  ];
  if (halvingDistanceSeries.length) {
    panes.push({
      id: "halving_distance",
      kind: "lines",
      series: halvingDistanceSeries,
      levels: ruleLevels(config, ["days_since_halving", "days_to_halving"], []),
      precision: 0,
      format: (v) => `${Math.round(v)}d`,
    });
  }

  const monthKeys = keysNamed(keys, "month_of_year");
  if (monthKeys.length) {
    panes.push({
      id: "month_of_year",
      kind: "lines",
      series: monthKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.calendar })),
      levels: ruleLevels(config, ["month_of_year"], []),
      range: [1, 12],
      precision: 0,
      format: (v) => `${Math.round(v)} · ${monthName(v)}`,
    });
  }

  const dayOfWeekKeys = keysNamed(keys, "day_of_week");
  if (dayOfWeekKeys.length) {
    panes.push({
      id: "day_of_week",
      kind: "lines",
      series: dayOfWeekKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.calendar })),
      levels: ruleLevels(config, ["day_of_week"], []),
      range: [1, 7],
      precision: 0,
      format: (v) => `${Math.round(v)} · ${dayOfWeekName(v)}`,
    });
  }

  const dayOfMonthKeys = keysNamed(keys, "day_of_month");
  if (dayOfMonthKeys.length) {
    panes.push({
      id: "day_of_month",
      kind: "lines",
      series: dayOfMonthKeys.map((key) => ({ key, label: seriesLabel(key), color: CHART.calendar })),
      levels: ruleLevels(config, ["day_of_month"], []),
      range: [1, 31],
      precision: 0,
      format: (v) => `Day ${Math.round(v)}`,
    });
  }

  return panes;
}

function buildModel(data: BacktestResponse, config: StrategyConfig): Model {
  const levels: LevelLine[] = [];
  if (data.trailing_stop) levels.push({ key: "stop", label: "Trailing stop", color: CHART.stop, values: data.trailing_stop });
  if (data.stop_loss) levels.push({ key: "stop_loss", label: "Stop loss", color: CHART.stopLoss, values: data.stop_loss });
  if (data.take_profit) levels.push({ key: "take_profit", label: "Take profit", color: CHART.takeProfit, values: data.take_profit });
  if (data.breakeven_stop) levels.push({ key: "breakeven_stop", label: "Profit lock", color: CHART.breakevenStop, values: data.breakeven_stop });
  if (data.partial_tp) levels.push({ key: "partial_tp", label: "Partial TP", color: CHART.partialTp, values: data.partial_tp });
  const panes = subPanes(data, config);
  return {
    intraday: isIntraday(config.timeframe),
    overlays: priceOverlays(Object.keys(data.indicators)),
    levels,
    panes,
    spans: tradeSpans(data.candles.time, data.result.trades),
    subPanes: Math.min(panes.length, MAX_SIZED_PANES),
    hasShorts: data.result.trades.some((t) => t.side === "short"),
  };
}

interface ChartHandle {
  applyVisibility(hidden: ReadonlySet<string>): void;
  setLogScale(on: boolean): void;
  setMagnet(on: boolean): void;
  setPanEnabled(on: boolean): void;
  setTooltipEnabled(on: boolean): void;
  setDrawingState(drawings: readonly Drawing[], selectedId: string | null, visible: boolean): void;
  setDrawingDraft(draft: Drawing | null): void;
  setDrawingHovered(hoveredId: string | null): void;
  getPlotBounds(): { width: number; height: number };
  pixelToAnchor(x: number, y: number, magnet: boolean): AnchorPoint | null;
  anchorToPixel(anchor: AnchorPoint): ScreenPoint | null;
  priceToY(price: number): number | null;
  timeToX(timeSec: number): number | null;
  stepSeconds(): number;
  focusTrade(index: number): void;
  fit(): void;
  destroy(): void;
}

function mountChart(
  host: HTMLElement,
  legend: HTMLElement,
  tooltip: HTMLElement,
  data: BacktestResponse,
  config: StrategyConfig,
  model: Model,
): ChartHandle {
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
    minMove: priceMinMove(peak, data.coin ?? config.coin),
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

  const step = medianStepSeconds(c.time);
  const drawingLayer = new DrawingLayer(c, model.intraday, priceFormat.formatter);
  candles.attachPrimitive(drawingLayer);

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

  // Every toggleable price-pane layer, keyed by its chip.
  const toggleable = new Map<string, ISeriesApi<"Line">[]>();
  for (const overlay of model.overlays) {
    const series = overlay.parts.map((part) => {
      const line = chart.addSeries(LineSeries, {
        ...lineBase,
        color: part.color,
        lineStyle: part.style,
        // A higher-timeframe series holds its value until its own candle closes; drawing it
        // stepped shows exactly that, instead of interpolating a level that never existed.
        ...(part.stepped ? { lineType: LineType.WithSteps } : {}),
        priceFormat,
        title: seriesLabel(part.key),
        lastValueVisible: overlay.parts.length === 1,
      });
      line.setData(lineData(c.time, indicators[part.key]));
      return line;
    });
    toggleable.set(overlay.key, series);
  }

  for (const level of model.levels) {
    const line = chart.addSeries(LineSeries, {
      ...lineBase,
      color: level.color,
      lineStyle: LineStyle.Dashed,
      lineType: LineType.WithSteps,
      lastValueVisible: false,
      priceFormat,
      title: level.label,
    });
    line.setData(lineData(c.time, level.values));
    toggleable.set(level.key, [line]);
  }

  // ── Trades: markers outside the candles + vertical lines on every pane ─────
  const { entry, exit } = model.spans;
  const markers = createSeriesMarkers(candles, []);
  let showTrades = true;
  const labelLimit = () => Math.min(LABEL_LIMIT, Math.floor(host.clientWidth / 64));
  let labelled = trades.length <= labelLimit();
  // A short opens by selling (above the bar, fuchsia) and closes by buying it back (below the
  // bar, teal) — the mirror image of a long, so the two sides never read the same.
  // A partial take profit (engine v7) closes a slice of a position that stays open: it shares the
  // runner's entry (drawn once, by the runner) and marks its own exit in the partial-TP colour.
  const buildMarkers = (): SeriesMarker<Time>[] => {
    const out: SeriesMarker<Time>[] = [];
    for (let i = 0; i < trades.length; i++) {
      const short = trades[i].side === "short";
      const partial = model.spans.partial[i] === 1;
      if (!partial) {
        out.push({
          time: time(entry[i]),
          position: short ? "aboveBar" : "belowBar",
          shape: "circle",
          color: short ? CHART.short : CHART.buy,
          text: labelled ? `$${formatPrice(trades[i].entry_price)}` : undefined,
        });
      }
      out.push({
        time: time(exit[i]),
        position: short ? "belowBar" : "aboveBar",
        shape: "circle",
        color: partial ? CHART.partialTpMarker : short ? CHART.cover : CHART.sell,
        text: labelled ? `$${formatPrice(trades[i].exit_price)}` : undefined,
      });
    }
    // The markers plugin binary-searches by time. A partial exit lands before its runner's entry
    // in trade order, so restore time order (stable: same-candle reversals keep exit -> entry).
    return out.sort((a, b) => (a.time as number) - (b.time as number));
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
  model.panes.forEach((spec, index) => {
    const pane = index + 1;
    const format = spec.money
      ? priceFormat
      : spec.volume
        ? { type: "volume" as const, precision: 2 }
        : { type: "price" as const, precision: spec.precision, minMove: 1 / 10 ** spec.precision };
    const autoscale = spec.range
      ? () => ({ priceRange: { minValue: spec.range![0], maxValue: spec.range![1] } })
      : undefined;

    if (spec.kind === "macd") {
      const hist = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, priceFormat: format }, pane);
      const h = indicators[spec.histKey ?? "macd_hist"] ?? [];
      const histData = new Array<HistogramData<Time> | WhitespaceData<Time>>(n);
      for (let i = 0; i < n; i++) {
        const v = h[i];
        histData[i] = v == null ? { time: time(i) } : { time: time(i), value: v, color: v >= 0 ? CHART.histUp : CHART.histDown };
      }
      hist.setData(histData);
    }

    spec.series.forEach((item, i) => {
      const series = chart.addSeries(
        LineSeries,
        { ...lineBase, color: item.color, title: item.label, priceFormat: format, autoscaleInfoProvider: autoscale },
        pane,
      );
      series.setData(lineData(c.time, indicators[item.key]));
      if (i > 0) return;
      // Just enough room for the line width, instead of the default 20%/10% (0–100 -> 0–120).
      if (spec.range) series.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.06 } });
      for (const level of spec.levels) {
        series.createPriceLine({
          price: level,
          color: CHART.level,
          lineWidth: THIN,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: "",
        });
      }
    });
    addTradeLines(pane, false);
  });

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
    for (const overlay of model.overlays) {
      for (const part of overlay.parts) set(part.key, value(indicators[part.key], i, formatPrice));
    }
    for (const level of model.levels) set(level.key, value(level.values, i, formatPrice));
    for (const spec of model.panes) {
      for (const item of spec.series) set(item.key, value(indicators[item.key], i, spec.format));
    }
  };
  let painted = -1;
  let tooltipEnabled = true;
  let renderedTooltipKey = "";
  const hideTooltip = () => {
    if (tooltip.style.display !== "none") tooltip.style.display = "none";
    renderedTooltipKey = "";
  };
  const onMove = (param: MouseEventParams<Time>) => {
    if (!n) return;
    const i = param.logical == null ? n - 1 : Math.min(n - 1, Math.max(0, Math.round(param.logical)));
    if (i !== painted) {
      painted = i;
      paint(i);
    }

    // Active-trade one-liner in the legend while hovering inside an open trade span.
    const activeEl = fields.get("active-trade");
    if (activeEl) {
      const idx = showTrades && param.logical != null ? activeTradeAt(model.spans, i) : -1;
      const text = idx >= 0 ? describeActiveTradeLine(trades[idx], idx, config) : "";
      if (activeEl.textContent !== text) activeEl.textContent = text;
      activeEl.style.display = text ? "" : "none";
    }

    // Floating trigger tooltip when hovering over/near any trade entry or exit point.
    if (!showTrades || !tooltipEnabled || !trades.length || !param.point || param.logical == null) {
      hideTooltip();
      return;
    }
    const rightW = chart.priceScale("right").width();
    const plotW = Math.max(0, host.clientWidth - rightW);
    const plotH = host.clientHeight;
    if (param.point.x < 0 || param.point.x > plotW || param.point.y < 0 || param.point.y > plotH) {
      hideTooltip();
      return;
    }
    const hit = findTradeEventsNearX(chart, model.spans, trades, param.point.x);
    if (!hit) {
      hideTooltip();
      return;
    }
    if (hit.key !== renderedTooltipKey) {
      renderTradeTooltip(tooltip, hit, config, model.intraday);
      renderedTooltipKey = hit.key;
    }
    tooltip.style.display = "block";
    positionTradeTooltip(tooltip, hit.anchorX, param.point.y, plotW, plotH);
  };
  chart.subscribeCrosshairMove(onMove);
  if (n) paint(n - 1);
  chart.timeScale().fitContent();

  return {
    setLogScale(on) {
      candles.priceScale().applyOptions({ mode: on ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal });
    },
    setMagnet(on) {
      chart.applyOptions({ crosshair: { mode: on ? CrosshairMode.MagnetOHLC : CrosshairMode.Normal } });
    },
    setPanEnabled(on) {
      chart.applyOptions({ handleScroll: { pressedMouseMove: on } });
    },
    setTooltipEnabled(on) {
      tooltipEnabled = on;
      if (!on) hideTooltip();
    },
    setDrawingState(drawings, selectedId, visible) {
      drawingLayer.setState(drawings, selectedId, visible);
    },
    setDrawingDraft(draft) {
      drawingLayer.setDraft(draft);
    },
    setDrawingHovered(hoveredId) {
      drawingLayer.setHovered(hoveredId);
    },
    getPlotBounds() {
      const rightW = chart.priceScale("right").width();
      const pane0 = chart.panes()[0];
      return {
        width: Math.max(0, host.clientWidth - rightW),
        height: pane0 ? pane0.getHeight() : host.clientHeight,
      };
    },
    pixelToAnchor(x, y, magnet) {
      return pixelToAnchor(x, y, chart, candles, c, step, magnet);
    },
    anchorToPixel(anchor) {
      return anchorToPixel(anchor, chart, candles, c.time, step);
    },
    priceToY(price) {
      const y = candles.priceToCoordinate(price);
      return y !== null && Number.isFinite(y) ? y : null;
    },
    timeToX(timeSec) {
      return timeToX(timeSec, chart, c.time, step);
    },
    stepSeconds() {
      return step;
    },
    applyVisibility(hidden) {
      for (const [key, series] of toggleable) {
        const visible = !hidden.has(key);
        for (const line of series) line.applyOptions({ visible });
      }
      volume.applyOptions({ visible: !hidden.has("volume") });
      const show = !hidden.has("trades");
      if (show !== showTrades) {
        showTrades = show;
        refreshMarkers();
        for (const layer of layers) layer.setVisible(show);
        if (!show) hideTooltip();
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
      hideTooltip();
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRange);
      chart.unsubscribeCrosshairMove(onMove);
      chart.remove();
    },
  };
}

/** A line sample in the legend / on a chip: solid or dashed, in the layer's colour. */
function Swatch({ color, dashed }: { color: string; dashed?: boolean }) {
  if (dashed) return <span className="w-3 border-t border-dashed" style={{ borderColor: color }} />;
  return <span className="h-0.5 w-3 rounded-full" style={{ backgroundColor: color }} />;
}

const HISTORY_LIMIT = 50;

type DragInteraction =
  | { kind: "two_point"; draft: Drawing; startPx: ScreenPoint; dragged: boolean }
  | { kind: "position"; draft: PositionDrawing; startPx: ScreenPoint; dragged: boolean }
  | { kind: "brush"; draft: Extract<Drawing, { type: "brush" }>; lastPx: ScreenPoint }
  | { kind: "handle"; original: Drawing; handleId: string; current: Drawing }
  | { kind: "move"; original: Drawing; startAnchor: AnchorPoint; current: Drawing; moved: boolean };

interface TextPromptState {
  anchor: AnchorPoint;
  x: number;
  y: number;
  value: string;
  editingId: string | null;
}

const KEY_TO_TOOL: Record<string, ToolType> = {
  v: "select",
  t: "trendline",
  r: "ray",
  h: "hline",
  i: "vline",
  b: "rect",
  f: "fib",
  g: "measure",
  p: "position",
  d: "brush",
  x: "text",
};

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export default function BacktestChart({ data, config, focus, storageKey = "default" }: Props) {
  const frameRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const legendRef = useRef<HTMLDivElement>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ChartHandle | null>(null);
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set(["volume"]));
  const hiddenRef = useRef(hidden);
  const [logScale, setLogScale] = useState(false);
  const logRef = useRef(logScale);
  const [fullscreen, setFullscreen] = useState(false);
  const model = useMemo(() => buildModel(data, config), [data, config]);

  // ── Drawing state ───────────────────────────────────────────────────────────
  const [activeKey, setActiveKey] = useState(storageKey);
  const [drawings, setDrawings] = useState<Drawing[]>(() => loadDrawings(storageKey));
  const [past, setPast] = useState<Drawing[][]>([]);
  const [future, setFuture] = useState<Drawing[][]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tool, setTool] = useState<ToolType>("select");
  const [style, setStyle] = useState<DrawingStyle>(DEFAULT_DRAWING_STYLE);
  const [magnet, setMagnet] = useState(false);
  const [stayInMode, setStayInMode] = useState(false);
  const [drawingsVisible, setDrawingsVisible] = useState(true);
  const [textPrompt, setTextPrompt] = useState<TextPromptState | null>(null);

  if (activeKey !== storageKey) {
    setActiveKey(storageKey);
    setDrawings(loadDrawings(storageKey));
    setPast([]);
    setFuture([]);
    setSelectedId(null);
    setTextPrompt(null);
  }

  const drawingsRef = useRef(drawings);
  const selectedIdRef = useRef(selectedId);
  const toolRef = useRef(tool);
  const styleRef = useRef(style);
  const magnetRef = useRef(magnet);
  const stayInModeRef = useRef(stayInMode);
  const visibleRef = useRef(drawingsVisible);
  const interactionRef = useRef<DragInteraction | null>(null);

  const commitDrawings = useCallback(
    (next: Drawing[], nextSelected?: string | null) => {
      setPast((prev) => [...prev.slice(-(HISTORY_LIMIT - 1)), drawingsRef.current]);
      setFuture([]);
      setDrawings(next);
      saveDrawings(storageKey, next);
      if (nextSelected !== undefined) setSelectedId(nextSelected);
    },
    [storageKey],
  );

  const cancelInteraction = useCallback(() => {
    interactionRef.current = null;
    chartRef.current?.setDrawingDraft(null);
    chartRef.current?.setPanEnabled(toolRef.current === "select");
    setTextPrompt(null);
  }, []);

  const selectTool = useCallback((next: ToolType) => {
    interactionRef.current = null;
    chartRef.current?.setDrawingDraft(null);
    setTextPrompt(null);
    setTool(next);
    if (next !== "select") setSelectedId(null);
  }, []);

  const undo = useCallback(() => {
    if (!past.length) return;
    const previous = past[past.length - 1];
    setPast((p) => p.slice(0, -1));
    setFuture((f) => [drawingsRef.current, ...f.slice(0, HISTORY_LIMIT - 1)]);
    setDrawings(previous);
    saveDrawings(storageKey, previous);
    setSelectedId((id) => (id && previous.some((d) => d.id === id) ? id : null));
  }, [past, storageKey]);

  const redo = useCallback(() => {
    if (!future.length) return;
    const [next, ...rest] = future;
    setFuture(rest);
    setPast((p) => [...p.slice(-(HISTORY_LIMIT - 1)), drawingsRef.current]);
    setDrawings(next);
    saveDrawings(storageKey, next);
    setSelectedId((id) => (id && next.some((d) => d.id === id) ? id : null));
  }, [future, storageKey]);

  const deleteSelected = useCallback(() => {
    const id = selectedIdRef.current;
    if (!id) return;
    commitDrawings(
      drawingsRef.current.filter((d) => d.id !== id),
      null,
    );
  }, [commitDrawings]);

  const clearAllDrawings = useCallback(() => {
    if (!drawingsRef.current.length) return;
    cancelInteraction();
    commitDrawings([], null);
  }, [cancelInteraction, commitDrawings]);

  const changeStyle = useCallback(
    (patch: Partial<DrawingStyle>) => {
      setStyle((prev) => ({ ...prev, ...patch }));
      const id = selectedIdRef.current;
      if (!id) return;
      const next = drawingsRef.current.map((d) => (d.id === id ? { ...d, style: { ...d.style, ...patch } } : d));
      commitDrawings(next);
    },
    [commitDrawings],
  );

  const flipSelectedPosition = useCallback(() => {
    const id = selectedIdRef.current;
    if (!id) return;
    const next = drawingsRef.current.map((d) => {
      if (d.id !== id || d.type !== "position") return d;
      const side: "long" | "short" = d.side === "long" ? "short" : "long";
      return { ...d, side, targetPrice: d.stopPrice, stopPrice: d.targetPrice };
    });
    commitDrawings(next);
  }, [commitDrawings]);

  const openEditSelectedText = useCallback(() => {
    const id = selectedIdRef.current;
    if (!id) return;
    const target = drawingsRef.current.find((d) => d.id === id);
    if (!target || target.type !== "text") return;
    const px = chartRef.current?.anchorToPixel(target.point);
    setTextPrompt({
      anchor: target.point,
      x: px?.x ?? 80,
      y: px?.y ?? 80,
      value: target.text,
      editingId: target.id,
    });
  }, []);

  const submitTextPrompt = useCallback(() => {
    if (!textPrompt) return;
    const trimmed = textPrompt.value.trim();
    if (!trimmed) {
      setTextPrompt(null);
      return;
    }
    if (textPrompt.editingId) {
      const next = drawingsRef.current.map((d) =>
        d.id === textPrompt.editingId && d.type === "text" ? { ...d, text: trimmed } : d,
      );
      commitDrawings(next, textPrompt.editingId);
    } else {
      const created: Drawing = {
        id: newDrawingId(),
        type: "text",
        point: textPrompt.anchor,
        text: trimmed,
        style: { ...styleRef.current },
      };
      commitDrawings([...drawingsRef.current, created], created.id);
      if (!stayInModeRef.current) setTool("select");
    }
    setTextPrompt(null);
  }, [commitDrawings, textPrompt]);

  useEffect(() => {
    const host = hostRef.current;
    const legend = legendRef.current;
    const tooltip = tooltipRef.current;
    if (!host || !legend || !tooltip) return;
    const handle = mountChart(host, legend, tooltip, data, config, model);
    handle.applyVisibility(hiddenRef.current);
    handle.setLogScale(logRef.current);
    handle.setMagnet(magnetRef.current);
    handle.setPanEnabled(toolRef.current === "select");
    handle.setTooltipEnabled(toolRef.current === "select");
    handle.setDrawingState(drawingsRef.current, selectedIdRef.current, visibleRef.current);
    chartRef.current = handle;
    return () => {
      interactionRef.current = null;
      handle.destroy();
      chartRef.current = null;
    };
  }, [data, config, model]);

  useEffect(() => {
    hiddenRef.current = hidden;
    chartRef.current?.applyVisibility(hidden);
  }, [hidden]);

  useEffect(() => {
    logRef.current = logScale;
    chartRef.current?.setLogScale(logScale);
  }, [logScale]);

  useEffect(() => {
    drawingsRef.current = drawings;
    selectedIdRef.current = selectedId;
    visibleRef.current = drawingsVisible;
    chartRef.current?.setDrawingState(drawings, selectedId, drawingsVisible);
  }, [drawings, selectedId, drawingsVisible]);

  useEffect(() => {
    toolRef.current = tool;
    chartRef.current?.setPanEnabled(tool === "select");
    chartRef.current?.setTooltipEnabled(tool === "select");
    const host = hostRef.current;
    if (host) host.style.cursor = tool === "select" ? "" : "crosshair";
  }, [tool]);

  useEffect(() => {
    styleRef.current = style;
  }, [style]);

  useEffect(() => {
    magnetRef.current = magnet;
    chartRef.current?.setMagnet(magnet);
  }, [magnet]);

  useEffect(() => {
    stayInModeRef.current = stayInMode;
  }, [stayInMode]);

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

  // ── Keyboard shortcuts ──────────────────────────────────────────────────────
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target)) return;
      const key = e.key.toLowerCase();
      if ((e.ctrlKey || e.metaKey) && key === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && key === "y") {
        e.preventDefault();
        redo();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape") {
        if (interactionRef.current || textPrompt) {
          e.preventDefault();
          cancelInteraction();
        } else if (toolRef.current !== "select") {
          e.preventDefault();
          selectTool("select");
        } else if (selectedIdRef.current) {
          setSelectedId(null);
        }
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && selectedIdRef.current) {
        e.preventDefault();
        deleteSelected();
        return;
      }
      if (key === "m") {
        setMagnet((v) => !v);
        return;
      }
      if (key === "k") {
        setStayInMode((v) => !v);
        return;
      }
      const mapped = KEY_TO_TOOL[key];
      if (mapped) selectTool(mapped);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cancelInteraction, deleteSelected, redo, selectTool, textPrompt, undo]);

  // ── Pointer interaction for drawing, selecting, moving & resizing ───────────
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const coords = (e: PointerEvent | MouseEvent) => {
      const rect = host.getBoundingClientRect();
      return { x: e.clientX - rect.left, y: e.clientY - rect.top };
    };

    const inPlot = (x: number, y: number) => {
      const bounds = chartRef.current?.getPlotBounds();
      if (!bounds) return false;
      return x >= 0 && x <= bounds.width && y >= 0 && y <= bounds.height;
    };

    const makeTwoPoint = (kind: "trendline" | "ray" | "rect" | "fib" | "measure", p1: AnchorPoint, p2: AnchorPoint): Drawing => ({
      id: newDrawingId(),
      type: kind,
      p1,
      p2,
      style: { ...styleRef.current },
    });

    const finalizeCreation = (created: Drawing) => {
      interactionRef.current = null;
      chartRef.current?.setDrawingDraft(null);
      if (!visibleRef.current) setDrawingsVisible(true);
      commitDrawings([...drawingsRef.current, created], created.id);
      if (!stayInModeRef.current) setTool("select");
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const chart = chartRef.current;
      if (!chart) return;
      const { x, y } = coords(e);
      if (!inPlot(x, y)) return;

      const currentTool = toolRef.current;

      // Second click finishes a click-move-click two-point drawing.
      const existing = interactionRef.current;
      if (existing && existing.kind === "two_point") {
        const anchor = chart.pixelToAnchor(x, y, magnetRef.current);
        if (!anchor) return;
        const done = { ...existing.draft, p2: anchor } as Drawing;
        finalizeCreation(done);
        e.stopPropagation();
        return;
      }

      if (currentTool === "select") {
        if (!visibleRef.current) return;
        const bounds = chart.getPlotBounds();
        const toPx = (a: AnchorPoint) => chart.anchorToPixel(a);
        const priceToY = (p: number) => chart.priceToY(p);
        const timeToXFn = (t: number) => chart.timeToX(t);

        const sel = selectedIdRef.current ? drawingsRef.current.find((d) => d.id === selectedIdRef.current) : null;
        if (sel) {
          const handle = hitTestHandle(x, y, sel, toPx, priceToY, timeToXFn, bounds.width, bounds.height);
          if (handle) {
            if (sel.type === "brush") {
              const startAnchor = chart.pixelToAnchor(x, y, false);
              if (startAnchor) {
                chart.setPanEnabled(false);
                interactionRef.current = { kind: "move", original: sel, startAnchor, current: sel, moved: false };
                host.setPointerCapture(e.pointerId);
              }
              return;
            }
            chart.setPanEnabled(false);
            interactionRef.current = { kind: "handle", original: sel, handleId: handle.id, current: sel };
            host.setPointerCapture(e.pointerId);
            return;
          }
        }

        const hit = hitTestDrawing(x, y, drawingsRef.current, toPx, priceToY, timeToXFn, bounds.width, bounds.height);
        if (hit) {
          setSelectedId(hit.id);
          const startAnchor = chart.pixelToAnchor(x, y, false);
          if (startAnchor) {
            chart.setPanEnabled(false);
            interactionRef.current = { kind: "move", original: hit, startAnchor, current: hit, moved: false };
            host.setPointerCapture(e.pointerId);
          }
        } else {
          setSelectedId(null);
        }
        return;
      }

      // Active drawing tool
      const anchor = chart.pixelToAnchor(x, y, magnetRef.current);
      if (!anchor) return;

      if (currentTool === "hline") {
        finalizeCreation({ id: newDrawingId(), type: "hline", price: anchor.price, style: { ...styleRef.current } });
        return;
      }
      if (currentTool === "vline") {
        finalizeCreation({ id: newDrawingId(), type: "vline", time: anchor.time, style: { ...styleRef.current } });
        return;
      }
      if (currentTool === "text") {
        setTextPrompt({ anchor, x, y, value: "", editingId: null });
        return;
      }
      if (currentTool === "position") {
        const defaultStop = Math.max(0.01, anchor.price * 0.98);
        const defaultTarget = anchor.price * 1.04;
        const draft: PositionDrawing = {
          id: newDrawingId(),
          type: "position",
          side: "long",
          entry: anchor,
          endTime: anchor.time + chart.stepSeconds() * 18,
          stopPrice: defaultStop,
          targetPrice: defaultTarget,
          style: { ...styleRef.current },
        };
        interactionRef.current = { kind: "position", draft, startPx: { x, y }, dragged: false };
        chart.setDrawingDraft(draft);
        host.setPointerCapture(e.pointerId);
        return;
      }
      if (currentTool === "brush") {
        const draft: Extract<Drawing, { type: "brush" }> = {
          id: newDrawingId(),
          type: "brush",
          points: [anchor],
          style: { ...styleRef.current },
        };
        interactionRef.current = { kind: "brush", draft, lastPx: { x, y } };
        chart.setDrawingDraft(draft);
        host.setPointerCapture(e.pointerId);
        return;
      }
      // Two-point tools: trendline, ray, rect, fib, measure
      const draft = makeTwoPoint(currentTool, anchor, anchor);
      interactionRef.current = { kind: "two_point", draft, startPx: { x, y }, dragged: false };
      chart.setDrawingDraft(draft);
    };

    const onPointerMove = (e: PointerEvent) => {
      const chart = chartRef.current;
      if (!chart) return;
      const { x, y } = coords(e);
      const active = interactionRef.current;

      if (!active) {
        if (toolRef.current !== "select" || !visibleRef.current) return;
        if (!inPlot(x, y)) {
          host.style.cursor = "";
          chart.setDrawingHovered(null);
          return;
        }
        const bounds = chart.getPlotBounds();
        const toPx = (a: AnchorPoint) => chart.anchorToPixel(a);
        const priceToY = (p: number) => chart.priceToY(p);
        const timeToXFn = (t: number) => chart.timeToX(t);
        const sel = selectedIdRef.current ? drawingsRef.current.find((d) => d.id === selectedIdRef.current) : null;
        if (sel) {
          const h = hitTestHandle(x, y, sel, toPx, priceToY, timeToXFn, bounds.width, bounds.height);
          if (h) {
            host.style.cursor = h.cursor ?? "move";
            chart.setDrawingHovered(sel.id);
            return;
          }
        }
        const hit = hitTestDrawing(x, y, drawingsRef.current, toPx, priceToY, timeToXFn, bounds.width, bounds.height);
        host.style.cursor = hit ? "grab" : "";
        chart.setDrawingHovered(hit?.id ?? null);
        return;
      }

      if (active.kind === "two_point") {
        const anchor = chart.pixelToAnchor(x, y, magnetRef.current);
        if (!anchor) return;
        if (e.buttons === 1 && Math.hypot(x - active.startPx.x, y - active.startPx.y) > 8) {
          active.dragged = true;
        }
        active.draft = { ...active.draft, p2: anchor } as Drawing;
        chart.setDrawingDraft(active.draft);
        return;
      }

      if (active.kind === "position") {
        const anchor = chart.pixelToAnchor(x, y, magnetRef.current);
        if (!anchor) return;
        if (Math.hypot(x - active.startPx.x, y - active.startPx.y) > 8) {
          active.dragged = true;
          const isShort = anchor.price < active.draft.entry.price;
          const dist = Math.max(Math.abs(anchor.price - active.draft.entry.price), active.draft.entry.price * 0.005);
          const endTime =
            Math.abs(anchor.time - active.draft.entry.time) >= chart.stepSeconds() * 3
              ? anchor.time
              : active.draft.entry.time + chart.stepSeconds() * 18;
          active.draft = {
            ...active.draft,
            side: isShort ? "short" : "long",
            endTime,
            targetPrice: Math.max(0.01, isShort ? active.draft.entry.price - dist : active.draft.entry.price + dist),
            stopPrice: Math.max(0.01, isShort ? active.draft.entry.price + dist / 2 : active.draft.entry.price - dist / 2),
          };
          chart.setDrawingDraft(active.draft);
        }
        return;
      }

      if (active.kind === "brush") {
        if (Math.hypot(x - active.lastPx.x, y - active.lastPx.y) < 3) return;
        const anchor = chart.pixelToAnchor(x, y, false);
        if (!anchor) return;
        active.lastPx = { x, y };
        active.draft = { ...active.draft, points: [...active.draft.points, anchor] };
        chart.setDrawingDraft(active.draft);
        return;
      }

      if (active.kind === "handle") {
        const anchor = chart.pixelToAnchor(x, y, magnetRef.current);
        if (!anchor) return;
        active.current = moveDrawingHandle(active.original, active.handleId, anchor);
        const live = drawingsRef.current.map((d) => (d.id === active.original.id ? active.current : d));
        chart.setDrawingState(live, active.original.id, visibleRef.current);
        return;
      }

      if (active.kind === "move") {
        const anchor = chart.pixelToAnchor(x, y, false);
        if (!anchor) return;
        active.moved = true;
        active.current = translateDrawing(active.original, active.startAnchor, anchor, logRef.current);
        const live = drawingsRef.current.map((d) => (d.id === active.original.id ? active.current : d));
        chart.setDrawingState(live, active.original.id, visibleRef.current);
      }
    };

    const onPointerUp = (e: PointerEvent) => {
      const chart = chartRef.current;
      const active = interactionRef.current;
      if (!chart || !active) return;

      if (host.hasPointerCapture(e.pointerId)) host.releasePointerCapture(e.pointerId);

      if (active.kind === "two_point") {
        if (active.dragged) finalizeCreation(active.draft);
        return;
      }
      if (active.kind === "position") {
        finalizeCreation(active.draft);
        return;
      }
      if (active.kind === "brush") {
        if (active.draft.points.length >= 2) finalizeCreation(active.draft);
        else {
          interactionRef.current = null;
          chart.setDrawingDraft(null);
        }
        return;
      }
      if (active.kind === "handle") {
        interactionRef.current = null;
        chart.setPanEnabled(toolRef.current === "select");
        if (active.current !== active.original) {
          commitDrawings(
            drawingsRef.current.map((d) => (d.id === active.original.id ? active.current : d)),
            active.original.id,
          );
        }
        return;
      }
      if (active.kind === "move") {
        interactionRef.current = null;
        chart.setPanEnabled(toolRef.current === "select");
        if (active.moved) {
          commitDrawings(
            drawingsRef.current.map((d) => (d.id === active.original.id ? active.current : d)),
            active.original.id,
          );
        }
      }
    };

    const onDoubleClick = (e: MouseEvent) => {
      const chart = chartRef.current;
      if (!chart || toolRef.current !== "select" || !visibleRef.current) return;
      const { x, y } = coords(e);
      if (!inPlot(x, y)) return;
      const bounds = chart.getPlotBounds();
      const hit = hitTestDrawing(
        x,
        y,
        drawingsRef.current,
        (a) => chart.anchorToPixel(a),
        (p) => chart.priceToY(p),
        (t) => chart.timeToX(t),
        bounds.width,
        bounds.height,
      );
      if (hit && hit.type === "text") {
        setSelectedId(hit.id);
        setTextPrompt({ anchor: hit.point, x, y, value: hit.text, editingId: hit.id });
      }
    };

    host.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    host.addEventListener("dblclick", onDoubleClick);
    return () => {
      host.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      host.removeEventListener("dblclick", onDoubleClick);
    };
  }, [commitDrawings]);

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
  const selectedDrawing = useMemo(() => drawings.find((d) => d.id === selectedId) ?? null, [drawings, selectedId]);

  return (
    <div ref={frameRef} className="chart-frame flex flex-col overflow-hidden rounded-lg border border-line bg-panel">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-line px-3 py-2">
        {model.overlays.map((overlay) => (
          <ToggleChip
            key={overlay.key}
            pressed={!hidden.has(overlay.key)}
            onClick={() => toggle(overlay.key)}
            swatch={<Swatch color={overlay.color} dashed={overlay.dashed} />}
          >
            {overlay.label}
          </ToggleChip>
        ))}
        {hasTrades && (
          <ToggleChip
            pressed={!hidden.has("trades")}
            onClick={() => toggle("trades")}
            swatch={
              <span className="flex gap-0.5">
                <span className="h-2 w-2 rounded-full bg-buy" />
                {model.hasShorts && <span className="h-2 w-2 rounded-full bg-short" />}
                <span className="h-2 w-2 rounded-full bg-sell" />
              </span>
            }
          >
            Trades
          </ToggleChip>
        )}
        {model.levels.map((level) => (
          <ToggleChip
            key={level.key}
            pressed={!hidden.has(level.key)}
            onClick={() => toggle(level.key)}
            swatch={<Swatch color={level.color} dashed />}
          >
            {level.label}
          </ToggleChip>
        ))}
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
                <span className="h-2 w-2 rounded-full bg-buy" /> {model.hasShorts ? "Long" : "Buy"}
              </span>
              {model.hasShorts && (
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full bg-short" /> Short
                </span>
              )}
              <span className="inline-flex items-center gap-1">
                <span className="flex gap-0.5">
                  <span className="h-2 w-2 rounded-full bg-sell" />
                  {model.hasShorts && <span className="h-2 w-2 rounded-full bg-short-exit" />}
                </span>
                {model.hasShorts ? "Exit" : "Sell"}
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

      <div className={cn("flex min-w-0", fullscreen && "min-h-0 flex-1")}>
        <DrawingRail
          tool={tool}
          onSelectTool={selectTool}
          magnet={magnet}
          onToggleMagnet={() => setMagnet((v) => !v)}
          stayInMode={stayInMode}
          onToggleStayInMode={() => setStayInMode((v) => !v)}
          visible={drawingsVisible}
          onToggleVisible={() => setDrawingsVisible((v) => !v)}
          canUndo={past.length > 0}
          canRedo={future.length > 0}
          onUndo={undo}
          onRedo={redo}
          drawingCount={drawings.length}
          onClearAll={clearAllDrawings}
        />

        <div className={cn("relative min-w-0 flex-1", fullscreen && "min-h-0")}>
          <div
            ref={legendRef}
            className="pointer-events-none absolute left-3 top-2 z-10 flex max-w-[calc(100%-7rem)] flex-col gap-0.5 text-[11px] leading-4 text-muted tabular-nums"
          >
            <div className="flex flex-wrap items-center gap-x-2.5">
              <span className="font-semibold text-fg">
                {coinMeta(data.coin ?? config.coin).pair} · {timeframeLabel(config.timeframe)}
              </span>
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
            {(model.overlays.length > 0 || model.levels.length > 0) && (
              <div className="flex flex-wrap items-center gap-x-2.5">
                {model.overlays.map((overlay) => (
                  <span key={overlay.key} className={cn("inline-flex items-center gap-1", hidden.has(overlay.key) && "opacity-40")}>
                    <Swatch color={overlay.color} dashed={overlay.dashed} />
                    {overlay.label}
                    {overlay.parts.map((part, i) => (
                      <span key={part.key}>
                        {i > 0 && <span className="text-faint">· </span>}
                        <span data-k={part.key} className="text-fg" />
                      </span>
                    ))}
                  </span>
                ))}
                {model.levels.map((level) => (
                  <span key={level.key} className={cn("inline-flex items-center gap-1", hidden.has(level.key) && "opacity-40")}>
                    <Swatch color={level.color} dashed />
                    {level.label} <span data-k={level.key} className="text-fg" />
                  </span>
                ))}
              </div>
            )}
            {model.panes.length > 0 && (
              <div className="flex flex-wrap items-center gap-x-2.5">
                {model.panes.flatMap((spec) =>
                  spec.series.map((item) => (
                    <span key={item.key} className="inline-flex items-center gap-1">
                      <Swatch color={item.color} />
                      {item.label} <span data-k={item.key} className="text-fg" />
                    </span>
                  )),
                )}
              </div>
            )}
            <div
              data-k="active-trade"
              style={{ display: "none" }}
              className="mt-0.5 max-w-full truncate text-[11px] font-medium text-brand/90"
            />
          </div>

          <div
            ref={tooltipRef}
            role="status"
            aria-live="polite"
            style={{ display: "none" }}
            className="pointer-events-none absolute left-0 top-0 z-20 min-w-[235px] max-w-[340px] rounded-lg border border-line-strong/80 bg-panel/95 px-3 py-2.5 text-xs shadow-xl shadow-black/60 backdrop-blur-md"
          />

          {textPrompt && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                submitTextPrompt();
              }}
              style={{
                left: `clamp(8px, ${Math.round(textPrompt.x)}px, calc(100% - 236px))`,
                top: `clamp(8px, ${Math.round(textPrompt.y - 18)}px, calc(100% - 48px))`,
              }}
              className="absolute z-20 flex items-center gap-1.5 rounded-lg border border-brand/60 bg-panel/95 p-1.5 shadow-lg shadow-black/60 backdrop-blur"
            >
              <input
                type="text"
                autoFocus
                value={textPrompt.value}
                maxLength={80}
                placeholder="Type note…"
                onChange={(e) => setTextPrompt((prev) => (prev ? { ...prev, value: e.target.value } : null))}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.stopPropagation();
                    setTextPrompt(null);
                  }
                }}
                className="h-7 w-40 rounded border border-line bg-canvas px-2 text-xs text-fg placeholder:text-faint focus:border-brand focus:outline-none"
              />
              <Button size="xs" variant="primary" type="submit">
                Save
              </Button>
              <Button size="xs" variant="ghost" onClick={() => setTextPrompt(null)}>
                Cancel
              </Button>
            </form>
          )}

          <div
            ref={hostRef}
            className={cn(fullscreen ? "absolute inset-0" : "h-[calc(330px+var(--sub)*105px)] sm:h-[calc(450px+var(--sub)*135px)]")}
            style={{ "--sub": model.subPanes } as CSSProperties}
          />
        </div>
      </div>

      <DrawingStatusBar
        tool={tool}
        selected={selectedDrawing}
        activeStyle={style}
        drawingCount={drawings.length}
        visible={drawingsVisible}
        onChangeStyle={changeStyle}
        onFlipPosition={flipSelectedPosition}
        onEditText={openEditSelectedText}
        onDeleteSelected={deleteSelected}
      />
    </div>
  );
}
