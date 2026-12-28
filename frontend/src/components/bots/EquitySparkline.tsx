"use client";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { MonitorEquityPoint } from "@/lib/bot-types";
import { cn, formatDateUTC, formatSignedUsd, formatUsd } from "@/lib/format";

const PAD_X = 3;
const PAD_Y = 7;

interface Marker {
  x: number;
  y: number;
  point: MonitorEquityPoint;
}

/**
 * Pure-SVG equity curve. Deliberately dependency-free: one of these renders per bot card, so the
 * charting library used on the results page would be far too heavy here.
 */
export function EquitySparkline({
  points,
  baseline,
  height = 68,
  className,
}: {
  points: MonitorEquityPoint[];
  baseline: number;
  height?: number;
  className?: string;
}) {
  const gradientId = useId();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  const [hovered, setHovered] = useState<number | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const measure = () => setWidth(host.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(host);
    return () => observer.disconnect();
  }, []);

  const geometry = useMemo(() => {
    if (width <= 0 || points.length === 0) return null;

    const values = points.map((p) => p.equity);
    let min = Math.min(baseline, ...values);
    let max = Math.max(baseline, ...values);
    if (!(max > min)) {
      // A brand-new bot sits exactly on its starting capital: give the flat line room to breathe.
      const pad = Math.max(Math.abs(max) * 0.005, 1);
      min -= pad;
      max += pad;
    }

    const innerW = Math.max(1, width - PAD_X * 2);
    const innerH = Math.max(1, height - PAD_Y * 2);
    const toY = (value: number) => PAD_Y + (1 - (value - min) / (max - min)) * innerH;
    const toX = (index: number) =>
      points.length === 1 ? width - PAD_X : PAD_X + (index / (points.length - 1)) * innerW;

    const markers: Marker[] = points.map((point, index) => ({
      x: toX(index),
      y: toY(point.equity),
      point,
    }));

    // One point still deserves a readable line rather than a lone pixel.
    const line =
      markers.length === 1
        ? `${PAD_X},${markers[0].y} ${width - PAD_X},${markers[0].y}`
        : markers.map((m) => `${m.x},${m.y}`).join(" ");
    const firstX = markers.length === 1 ? PAD_X : markers[0].x;
    const lastX = markers[markers.length - 1].x;

    return {
      markers,
      line,
      area: `${firstX},${height - 1} ${line} ${lastX},${height - 1}`,
      baselineY: toY(baseline),
      last: markers[markers.length - 1],
    };
  }, [points, baseline, width, height]);

  const final = points.length > 0 ? points[points.length - 1].equity : baseline;
  const positive = final >= baseline;
  const stroke = positive ? "var(--color-up)" : "var(--color-down)";
  const active = hovered !== null && geometry ? geometry.markers[hovered] : null;

  const handleMove = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!geometry) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    let nearest = 0;
    let best = Infinity;
    geometry.markers.forEach((marker, index) => {
      const distance = Math.abs(marker.x - x);
      if (distance < best) {
        best = distance;
        nearest = index;
      }
    });
    setHovered(nearest);
  };

  return (
    <div ref={hostRef} className={cn("relative w-full", className)} style={{ height }}>
      {geometry && (
        <svg
          width={width}
          height={height}
          className="block"
          role="img"
          aria-label={`Equity curve, latest ${formatUsd(final)}`}
          onMouseMove={handleMove}
          onMouseLeave={() => setHovered(null)}
        >
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={stroke} stopOpacity="0.16" />
              <stop offset="100%" stopColor={stroke} stopOpacity="0" />
            </linearGradient>
          </defs>

          <polygon points={geometry.area} fill={`url(#${gradientId})`} />
          <line
            x1={PAD_X}
            x2={width - PAD_X}
            y1={geometry.baselineY}
            y2={geometry.baselineY}
            stroke="var(--color-line-strong)"
            strokeWidth="1"
            strokeDasharray="3 3"
          />
          <polyline
            points={geometry.line}
            fill="none"
            stroke={stroke}
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
          />

          {active && (
            <line
              x1={active.x}
              x2={active.x}
              y1={PAD_Y - 3}
              y2={height - 1}
              stroke="var(--color-line-strong)"
              strokeWidth="1"
            />
          )}

          {/* Latest mark-to-market equity: a solid dot ringed in the panel colour, so the live end reads instantly. */}
          <circle
            cx={geometry.last.x}
            cy={geometry.last.y}
            r="3"
            fill={stroke}
            stroke="var(--color-panel)"
            strokeWidth="1.5"
          />
          {active && active !== geometry.last && (
            <circle cx={active.x} cy={active.y} r="2.25" fill={stroke} />
          )}
        </svg>
      )}

      {active && (
        <div
          className="pointer-events-none absolute top-0 z-10 -translate-x-1/2 whitespace-nowrap rounded-md border border-line-strong bg-raised px-2 py-1 text-[11px] tabular-nums shadow-md shadow-black/40"
          style={{ left: Math.min(Math.max(active.x, 56), Math.max(width - 56, 56)) }}
        >
          <span className="font-medium text-fg">{formatUsd(active.point.equity)}</span>
          <span className={cn("ml-1.5", active.point.equity >= baseline ? "text-up" : "text-down")}>
            {formatSignedUsd(active.point.equity - baseline)}
          </span>
          <span className="ml-1.5 text-faint">{formatDateUTC(active.point.timestamp, true)} UTC</span>
        </div>
      )}
    </div>
  );
}
