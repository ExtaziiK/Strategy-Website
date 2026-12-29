"use client";
/**
 * Small building blocks for the hand-drawn SVG research charts (Monte Carlo fan, histograms,
 * excursion scatter). They are light enough to ship in the main bundle, unlike the canvas charting
 * library, and draw with the app's design tokens directly.
 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { linearScale, niceLinear, roundedTopBar } from "@/lib/chart-math";
import { cn } from "@/lib/format";

/** Token colours as CSS variables, so SVG marks follow the theme instead of copying hex values. */
export const TOKENS = {
  brand: "var(--color-brand)",
  brandSoft: "var(--color-brand-soft)",
  up: "var(--color-up)",
  down: "var(--color-down)",
  fg: "var(--color-fg)",
  muted: "var(--color-muted)",
  faint: "var(--color-faint)",
  line: "var(--color-line)",
  lineStrong: "var(--color-line-strong)",
  surface: "var(--color-panel)",
} as const;

export const TICK_TEXT = "fill-faint text-[10px] tabular-nums";

/** Width of an element, tracked with a ResizeObserver; 0 until it has been measured. */
export function useElementWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver((entries) => {
      const next = Math.floor(entries[0]?.contentRect.width ?? 0);
      setWidth((prev) => (prev === next ? prev : next));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Arrow / Home / End stepping through `count` positions, for keyboard access to a hover readout. */
export function stepKey(e: KeyboardEvent, current: number | null, count: number): number | null {
  if (count <= 0) return null;
  const at = current ?? count - 1;
  const jump = Math.max(1, Math.round(count / 10));
  const next =
    e.key === "ArrowRight" ? at + 1
    : e.key === "ArrowLeft" ? at - 1
    : e.key === "PageUp" ? at + jump
    : e.key === "PageDown" ? at - jump
    : e.key === "Home" ? 0
    : e.key === "End" ? count - 1
    : null;
  if (next === null) return null;
  e.preventDefault();
  return Math.min(count - 1, Math.max(0, next));
}

/**
 * Hover / focus readout. Sits beside the anchor point and flips to its left past the middle of the
 * chart, so it never runs off the edge.
 */
export function ChartTooltip({
  x,
  y,
  width,
  title,
  children,
}: {
  x: number;
  y: number;
  /** Width of the positioned container, to decide which side of the anchor to sit on. */
  width: number;
  title: ReactNode;
  children: ReactNode;
}) {
  const flip = x > width / 2;
  return (
    <div
      aria-live="polite"
      className="pointer-events-none absolute z-20 min-w-40 rounded-md border border-line-strong bg-raised px-2.5 py-2 text-xs shadow-md shadow-black/40"
      style={{ left: x, top: y, transform: `translate(${flip ? "calc(-100% - 12px)" : "12px"}, -50%)` }}
    >
      <div className="mb-1.5 font-medium text-muted">{title}</div>
      <div className="space-y-1">{children}</div>
    </div>
  );
}

/** One tooltip line: a key mark, the series name, and the value, which leads visually. */
export function TooltipRow({ swatch, label, value }: { swatch?: ReactNode; label: ReactNode; value: ReactNode }) {
  return (
    <div className="flex items-center gap-2 whitespace-nowrap">
      {swatch ?? <span className="w-3" />}
      <span className="text-muted">{label}</span>
      <span className="ml-auto pl-3 font-mono font-semibold tabular-nums text-fg">{value}</span>
    </div>
  );
}

/** Legend / tooltip key for a line series. */
export function LineKey({ color, dashed = false, width = 2 }: { color: string; dashed?: boolean; width?: number }) {
  return (
    <svg width="14" height="6" aria-hidden="true" className="shrink-0">
      <line
        x1="1"
        x2="13"
        y1="3"
        y2="3"
        stroke={color}
        strokeWidth={width}
        strokeLinecap="round"
        strokeDasharray={dashed ? "3 2.5" : undefined}
      />
    </svg>
  );
}

/** Legend key for an area or bar fill. */
export function FillKey({ color, opacity = 1 }: { color: string; opacity?: number }) {
  return (
    <span aria-hidden="true" className="h-2.5 w-3 shrink-0 rounded-sm" style={{ backgroundColor: color, opacity }} />
  );
}

/** Legend key for a scatter marker shape. */
export function ShapeKey({ shape, color }: { shape: "circle" | "diamond"; color: string }) {
  return (
    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className="shrink-0">
      {shape === "circle" ? <circle cx="5" cy="5" r="4" fill={color} /> : <path d="M5 0.6 9.4 5 5 9.4 0.6 5Z" fill={color} />}
    </svg>
  );
}

// ── Histogram ────────────────────────────────────────────────────────────────

export interface HistogramBar {
  min: number;
  max: number;
  count: number;
}

export interface HistogramMarker {
  value: number;
  label: string;
  /** `strong`: the headline value (solid, bright). `reference`: context such as break-even or a mean. */
  tone: "strong" | "reference";
}

const H_MARGIN = { top: 34, right: 14, bottom: 24, left: 40 };

const sentenceCase = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/**
 * A distribution of values on a continuous axis. Bins left of break-even are red, right of it green
 * (a bin that straddles 0 stays neutral), and position against the break-even marker carries the
 * sign too, so the colour is never the only cue.
 */
export function HistogramChart({
  bins,
  markers = [],
  formatValue,
  unit,
  height = 220,
  ariaLabel,
}: {
  bins: HistogramBar[];
  markers?: HistogramMarker[];
  formatValue: (value: number) => string;
  unit: { one: string; many: string };
  height?: number;
  ariaLabel: string;
}) {
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const total = bins.reduce((acc, b) => acc + b.count, 0);

  const geometry = useMemo(() => {
    if (!width || !bins.length) return null;
    const innerW = Math.max(10, width - H_MARGIN.left - H_MARGIN.right);
    const innerH = Math.max(10, height - H_MARGIN.top - H_MARGIN.bottom);
    const values = [bins[0].min, bins[bins.length - 1].max, ...markers.map((m) => m.value)];
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const x = linearScale(lo, hi === lo ? lo + 1 : hi, H_MARGIN.left, H_MARGIN.left + innerW);
    const maxCount = Math.max(1, ...bins.map((b) => b.count));
    const yAxis = niceLinear(0, maxCount, 4);
    const y = linearScale(0, yAxis.domain[1], H_MARGIN.top + innerH, H_MARGIN.top);
    const xTicks = niceLinear(lo, hi, Math.max(2, Math.floor(innerW / 90))).ticks.filter(
      (v) => v >= lo - 1e-9 && v <= hi + 1e-9,
    );
    // Marker labels on two rows, so two close markers (mean and median) never print over each other.
    let lastX = -Infinity;
    let lastRow = 1;
    const placed = [...markers]
      .sort((a, b) => a.value - b.value)
      .map((m) => {
        const mx = x(m.value);
        const row = mx - lastX < 96 && lastRow === 0 ? 1 : 0;
        lastX = mx;
        lastRow = row;
        const anchor: "start" | "middle" | "end" =
          mx < H_MARGIN.left + 40 ? "start" : mx > H_MARGIN.left + innerW - 40 ? "end" : "middle";
        return { ...m, x: mx, row, anchor };
      });
    // A top-row marker's line runs down through the second row of labels, so a second-row label
    // beside one turns away from it instead of being drawn across it.
    placed.forEach((m, i) => {
      if (m.row !== 1 || m.anchor !== "middle") return;
      const prev = placed[i - 1];
      const next = placed[i + 1];
      const prevNear = prev?.row === 0 && m.x - prev.x < 96;
      const nextNear = next?.row === 0 && next.x - m.x < 96;
      if (prevNear && !nextNear) m.anchor = "start";
      else if (nextNear && !prevNear) m.anchor = "end";
    });
    return { innerW, innerH, x, y, yTicks: yAxis.ticks, xTicks, placed, base: H_MARGIN.top + innerH };
  }, [bins, markers, width, height]);

  const hovered = hover != null ? bins[hover] : undefined;

  return (
    <div
      ref={ref}
      className="relative rounded focus-visible:outline-2 focus-visible:outline-brand"
      style={{ height }}
      tabIndex={0}
      role="group"
      aria-label={`${ariaLabel}. Use the arrow keys to read each bin.`}
      onKeyDown={(e) => {
        const next = stepKey(e, hover, bins.length);
        if (next !== null) setHover(next);
      }}
      onBlur={() => setHover(null)}
      onPointerLeave={() => setHover(null)}
    >
      {geometry && (
        <svg width={width} height={height} aria-hidden="true" className="block overflow-visible">
          {geometry.yTicks.map((t) => (
            <g key={`y${t}`}>
              <line
                x1={H_MARGIN.left}
                x2={H_MARGIN.left + geometry.innerW}
                y1={geometry.y(t)}
                y2={geometry.y(t)}
                stroke={t === 0 ? TOKENS.lineStrong : TOKENS.line}
                strokeWidth={1}
              />
              <text x={H_MARGIN.left - 8} y={geometry.y(t)} dy="0.32em" textAnchor="end" className={TICK_TEXT}>
                {t.toLocaleString("en-US")}
              </text>
            </g>
          ))}
          {geometry.xTicks.map((t) => (
            <text key={`x${t}`} x={geometry.x(t)} y={geometry.base + 16} textAnchor="middle" className={TICK_TEXT}>
              {formatValue(t)}
            </text>
          ))}
          {bins.map((bin, i) => {
            const x0 = geometry.x(bin.min) + 1;
            const x1 = geometry.x(bin.max) - 1;
            const top = geometry.y(bin.count);
            const color = bin.max <= 0 ? TOKENS.down : bin.min >= 0 ? TOKENS.up : TOKENS.faint;
            return (
              <path
                key={i}
                d={roundedTopBar(x0, top, Math.max(1, x1 - x0), geometry.base - top)}
                fill={color}
                fillOpacity={hover === i ? 0.95 : 0.6}
              />
            );
          })}
          {geometry.placed.map((m) => (
            <g key={`m${m.label}`}>
              <line
                x1={m.x}
                x2={m.x}
                y1={H_MARGIN.top - (m.row ? 2 : 14)}
                y2={geometry.base}
                stroke={m.tone === "strong" ? TOKENS.fg : TOKENS.muted}
                strokeWidth={m.tone === "strong" ? 2 : 1.5}
                strokeDasharray={m.tone === "strong" ? undefined : "6 4"}
              />
              <text
                x={m.x + (m.anchor === "start" ? 4 : m.anchor === "end" ? -4 : 0)}
                y={m.row ? 26 : 12}
                textAnchor={m.anchor}
                className={cn("text-[11px] tabular-nums", m.tone === "strong" ? "fill-fg font-medium" : "fill-muted")}
              >
                {m.label}
              </text>
            </g>
          ))}
          {bins.map((bin, i) => (
            <rect
              key={`hit${i}`}
              x={geometry.x(bin.min)}
              y={H_MARGIN.top}
              width={Math.max(1, geometry.x(bin.max) - geometry.x(bin.min))}
              height={geometry.innerH}
              fill="transparent"
              onPointerEnter={() => setHover(i)}
            />
          ))}
        </svg>
      )}
      {geometry && hovered && hover != null && (
        <ChartTooltip
          x={geometry.x((hovered.min + hovered.max) / 2)}
          y={Math.max(H_MARGIN.top + 24, geometry.y(hovered.count))}
          width={width}
          title={`${formatValue(hovered.min)} to ${formatValue(hovered.max)}`}
        >
          <TooltipRow label={sentenceCase(hovered.count === 1 ? unit.one : unit.many)} value={hovered.count.toLocaleString("en-US")} />
          <TooltipRow label="Share" value={`${total ? ((hovered.count / total) * 100).toFixed(1) : "0.0"}%`} />
        </ChartTooltip>
      )}
    </div>
  );
}
