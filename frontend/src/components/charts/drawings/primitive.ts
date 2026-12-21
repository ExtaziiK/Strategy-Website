import type {
  IChartApiBase,
  IPrimitivePaneRenderer,
  IPrimitivePaneView,
  ISeriesApi,
  ISeriesPrimitive,
  ISeriesPrimitiveAxisView,
  SeriesAttachedParameter,
  Time,
} from "lightweight-charts";
import { formatDateUTC, formatDuration, formatPct, formatPrice, formatSignedUsd } from "@/lib/format";
import type { Candles } from "@/lib/types";
import { anchorToPixel, barCountBetween, extendRayToBounds, handlesOf, medianStepSeconds, timeToX, type ScreenPoint } from "./geometry";
import { FIB_LEVELS, type Drawing, type DrawingStyle, type LineDash, type PositionDrawing } from "./types";

type Target = Parameters<IPrimitivePaneRenderer["draw"]>[0];

function hexToRgba(hex: string, alpha: number): string {
  const clean = hex.replace("#", "");
  if (clean.length !== 6) return `rgba(56,189,248,${alpha})`;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function dashPattern(style: LineDash, ratio: number): number[] {
  if (style === "dashed") return [6 * ratio, 4 * ratio];
  if (style === "dotted") return [2 * ratio, 3 * ratio];
  return [];
}

function drawRoundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

function makeAxisView(y: number, text: string, backColor: string): ISeriesPrimitiveAxisView {
  return {
    coordinate: () => y,
    text: () => text,
    textColor: () => "#ffffff",
    backColor: () => backColor,
    visible: () => Number.isFinite(y),
  };
}

/**
 * Series primitive attached to the main candlestick series. Renders all user drawings,
 * the live in-progress preview, selection handles, and right-axis price tags at HiDPI.
 */
export class DrawingLayer implements ISeriesPrimitive<Time> {
  private chart: IChartApiBase<Time> | null = null;
  private series: ISeriesApi<"Candlestick"> | null = null;
  private requestUpdate: (() => void) | null = null;

  private drawings: readonly Drawing[] = [];
  private draft: Drawing | null = null;
  private selectedId: string | null = null;
  private hoveredId: string | null = null;
  private visible = true;
  private axisViews: readonly ISeriesPrimitiveAxisView[] = [];
  private readonly views: readonly IPrimitivePaneView[];
  private readonly step: number;

  constructor(
    private readonly candles: Candles,
    private readonly intraday: boolean,
    private readonly formatAxisPrice: (price: number) => string,
  ) {
    this.step = medianStepSeconds(candles.time);
    const renderer: IPrimitivePaneRenderer = {
      draw: (target) => this.paint(target),
    };
    this.views = [
      {
        zOrder: () => "top",
        renderer: () => (this.visible && (this.drawings.length > 0 || this.draft !== null) ? renderer : null),
      },
    ];
  }

  attached({ chart, series, requestUpdate }: SeriesAttachedParameter<Time>): void {
    this.chart = chart;
    this.series = series as ISeriesApi<"Candlestick">;
    this.requestUpdate = requestUpdate;
    this.rebuildAxisViews();
  }

  detached(): void {
    this.chart = null;
    this.series = null;
    this.requestUpdate = null;
  }

  paneViews(): readonly IPrimitivePaneView[] {
    return this.views;
  }

  priceAxisViews(): readonly ISeriesPrimitiveAxisView[] {
    return this.axisViews;
  }

  updateAllViews(): void {
    this.rebuildAxisViews();
  }

  setState(drawings: readonly Drawing[], selectedId: string | null, visible: boolean): void {
    this.drawings = drawings;
    this.selectedId = selectedId;
    this.visible = visible;
    this.rebuildAxisViews();
    this.requestUpdate?.();
  }

  setDraft(draft: Drawing | null): void {
    this.draft = draft;
    this.rebuildAxisViews();
    this.requestUpdate?.();
  }

  setHovered(hoveredId: string | null): void {
    if (hoveredId === this.hoveredId) return;
    this.hoveredId = hoveredId;
    this.requestUpdate?.();
  }

  private rebuildAxisViews(): void {
    if (!this.visible || !this.series) {
      this.axisViews = [];
      return;
    }
    const views: ISeriesPrimitiveAxisView[] = [];
    const list = this.draft ? [...this.drawings, this.draft] : this.drawings;
    for (const d of list) {
      if (d.type === "hline") {
        const y = this.series.priceToCoordinate(d.price);
        if (y !== null) views.push(makeAxisView(y, this.formatAxisPrice(d.price), d.style.color));
      } else if (d.type === "position" && (d.id === this.selectedId || d === this.draft)) {
        const ey = this.series.priceToCoordinate(d.entry.price);
        const ty = this.series.priceToCoordinate(d.targetPrice);
        const sy = this.series.priceToCoordinate(d.stopPrice);
        if (ey !== null) views.push(makeAxisView(ey, this.formatAxisPrice(d.entry.price), "#64748b"));
        if (ty !== null) views.push(makeAxisView(ty, this.formatAxisPrice(d.targetPrice), "#16a34a"));
        if (sy !== null) views.push(makeAxisView(sy, this.formatAxisPrice(d.stopPrice), "#dc2626"));
      }
    }
    this.axisViews = views;
  }

  private toPx = (anchor: { time: number; price: number }): ScreenPoint | null => {
    if (!this.chart || !this.series) return null;
    return anchorToPixel(anchor, this.chart, this.series, this.candles.time, this.step);
  };

  private priceToY = (price: number): number | null => {
    if (!this.series) return null;
    const y = this.series.priceToCoordinate(price);
    return y !== null && Number.isFinite(y) ? y : null;
  };

  private timeToX = (timeSec: number): number | null => {
    if (!this.chart) return null;
    return timeToX(timeSec, this.chart, this.candles.time, this.step);
  };

  private paint(target: Target): void {
    if (!this.visible || !this.chart || !this.series) return;
    target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: hpr, verticalPixelRatio: vpr }) => {
      const cssW = bitmapSize.width / hpr;
      const cssH = bitmapSize.height / vpr;
      const scaleX = (x: number) => Math.round(x * hpr) + 0.5;
      const scaleY = (y: number) => Math.round(y * vpr) + 0.5;

      const applyStroke = (style: DrawingStyle, highlight: boolean) => {
        ctx.strokeStyle = style.color;
        ctx.lineWidth = Math.max(1, (style.lineWidth + (highlight ? 0.6 : 0)) * hpr);
        ctx.setLineDash(dashPattern(style.lineStyle, hpr));
      };

      const drawItem = (d: Drawing, isDraft: boolean) => {
        const selected = !isDraft && d.id === this.selectedId;
        const hovered = !isDraft && d.id === this.hoveredId;
        ctx.save();
        ctx.lineCap = "round";
        ctx.lineJoin = "round";

        switch (d.type) {
          case "trendline": {
            const a = this.toPx(d.p1);
            const b = this.toPx(d.p2);
            if (!a || !b) break;
            applyStroke(d.style, selected || hovered);
            ctx.beginPath();
            ctx.moveTo(scaleX(a.x), scaleY(a.y));
            ctx.lineTo(scaleX(b.x), scaleY(b.y));
            ctx.stroke();
            break;
          }
          case "ray": {
            const a = this.toPx(d.p1);
            const b = this.toPx(d.p2);
            if (!a || !b) break;
            const far = extendRayToBounds(a, b, cssW, cssH);
            applyStroke(d.style, selected || hovered);
            ctx.beginPath();
            ctx.moveTo(scaleX(a.x), scaleY(a.y));
            ctx.lineTo(scaleX(far.x), scaleY(far.y));
            ctx.stroke();
            break;
          }
          case "hline": {
            const y = this.priceToY(d.price);
            if (y === null) break;
            const sy = scaleY(y);
            applyStroke(d.style, selected || hovered);
            ctx.beginPath();
            ctx.moveTo(0, sy);
            ctx.lineTo(bitmapSize.width, sy);
            ctx.stroke();
            ctx.setLineDash([]);
            // Compact left-side level readout
            const label = `$${formatPrice(d.price)}`;
            ctx.font = `600 ${Math.round(10.5 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            const tw = ctx.measureText(label).width;
            const padX = 5 * hpr;
            const boxH = 16 * vpr;
            const bx = 8 * hpr;
            const by = sy - boxH - 3 * vpr;
            ctx.fillStyle = "rgba(16,20,27,0.88)";
            drawRoundedRect(ctx, bx, by, tw + padX * 2, boxH, 3 * hpr);
            ctx.fill();
            ctx.strokeStyle = hexToRgba(d.style.color, 0.7);
            ctx.lineWidth = Math.max(1, hpr);
            ctx.stroke();
            ctx.fillStyle = d.style.color;
            ctx.textBaseline = "middle";
            ctx.fillText(label, bx + padX, by + boxH / 2);
            break;
          }
          case "vline": {
            const x = this.timeToX(d.time);
            if (x === null) break;
            const sx = scaleX(x);
            applyStroke(d.style, selected || hovered);
            ctx.beginPath();
            ctx.moveTo(sx, 0);
            ctx.lineTo(sx, bitmapSize.height);
            ctx.stroke();
            ctx.setLineDash([]);
            const label = formatDateUTC(d.time * 1000, this.intraday);
            ctx.font = `600 ${Math.round(10 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            const tw = ctx.measureText(label).width;
            const padX = 5 * hpr;
            const boxH = 16 * vpr;
            const bx = Math.max(4 * hpr, Math.min(bitmapSize.width - tw - padX * 2 - 4 * hpr, sx - (tw + padX * 2) / 2));
            const by = bitmapSize.height - boxH - 6 * vpr;
            ctx.fillStyle = "rgba(16,20,27,0.9)";
            drawRoundedRect(ctx, bx, by, tw + padX * 2, boxH, 3 * hpr);
            ctx.fill();
            ctx.strokeStyle = hexToRgba(d.style.color, 0.7);
            ctx.lineWidth = Math.max(1, hpr);
            ctx.stroke();
            ctx.fillStyle = d.style.color;
            ctx.textBaseline = "middle";
            ctx.fillText(label, bx + padX, by + boxH / 2);
            break;
          }
          case "rect": {
            const a = this.toPx(d.p1);
            const b = this.toPx(d.p2);
            if (!a || !b) break;
            const x = Math.min(a.x, b.x) * hpr;
            const y = Math.min(a.y, b.y) * vpr;
            const w = Math.abs(b.x - a.x) * hpr;
            const h = Math.abs(b.y - a.y) * vpr;
            ctx.fillStyle = hexToRgba(d.style.color, selected ? 0.19 : 0.13);
            ctx.fillRect(x, y, w, h);
            applyStroke(d.style, selected || hovered);
            ctx.strokeRect(x, y, w, h);
            break;
          }
          case "fib": {
            const a = this.toPx(d.p1);
            const b = this.toPx(d.p2);
            if (!a || !b) break;
            const left = Math.min(a.x, b.x) * hpr;
            const right = Math.max(a.x, b.x) * hpr;
            const width = Math.max(right - left, 1);
            const span = d.p2.price - d.p1.price;

            const ys: (number | null)[] = FIB_LEVELS.map((lvl) => {
              const p = d.p2.price - span * lvl.ratio;
              const cy = this.priceToY(p);
              return cy === null ? null : cy * vpr;
            });

            // Shaded horizontal retracement bands
            for (let i = 0; i < FIB_LEVELS.length - 1; i++) {
              const y1 = ys[i];
              const y2 = ys[i + 1];
              if (y1 === null || y2 === null) continue;
              ctx.fillStyle = FIB_LEVELS[i + 1].fill;
              ctx.fillRect(left, Math.min(y1, y2), width, Math.abs(y2 - y1));
            }

            // Diagonal anchor guide
            ctx.strokeStyle = "rgba(148,163,184,0.45)";
            ctx.lineWidth = Math.max(1, hpr);
            ctx.setLineDash([4 * hpr, 4 * hpr]);
            ctx.beginPath();
            ctx.moveTo(scaleX(a.x), scaleY(a.y));
            ctx.lineTo(scaleX(b.x), scaleY(b.y));
            ctx.stroke();

            // Level lines + price labels
            ctx.setLineDash([]);
            ctx.font = `500 ${Math.round(10.5 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            ctx.textBaseline = "bottom";
            for (let i = 0; i < FIB_LEVELS.length; i++) {
              const y = ys[i];
              if (y === null) continue;
              const lvl = FIB_LEVELS[i];
              const price = d.p2.price - span * lvl.ratio;
              const sy = Math.round(y) + 0.5;
              ctx.strokeStyle = lvl.color;
              ctx.lineWidth = Math.max(1, (i === 0 || i === FIB_LEVELS.length - 1 || lvl.ratio === 0.618 ? 1.5 : 1) * hpr);
              ctx.beginPath();
              ctx.moveTo(left, sy);
              ctx.lineTo(right, sy);
              ctx.stroke();
              ctx.fillStyle = lvl.color;
              ctx.fillText(`${lvl.ratio}  ($${formatPrice(price)})`, left + 4 * hpr, sy - 2 * vpr);
            }
            break;
          }
          case "measure": {
            const a = this.toPx(d.p1);
            const b = this.toPx(d.p2);
            if (!a || !b) break;
            const up = d.p2.price >= d.p1.price;
            const accent = up ? "#38bdf8" : "#f0525a";
            const x = Math.min(a.x, b.x) * hpr;
            const y = Math.min(a.y, b.y) * vpr;
            const w = Math.abs(b.x - a.x) * hpr;
            const h = Math.abs(b.y - a.y) * vpr;

            ctx.fillStyle = hexToRgba(accent, 0.16);
            ctx.fillRect(x, y, w, h);
            ctx.strokeStyle = hexToRgba(accent, 0.85);
            ctx.lineWidth = Math.max(1, 1.2 * hpr);
            ctx.strokeRect(x, y, w, h);

            // Center vertical & horizontal arrows
            const midX = x + w / 2;
            const midY = y + h / 2;
            ctx.setLineDash([3 * hpr, 3 * hpr]);
            ctx.beginPath();
            ctx.moveTo(midX, y);
            ctx.lineTo(midX, y + h);
            ctx.moveTo(x, midY);
            ctx.lineTo(x + w, midY);
            ctx.stroke();
            ctx.setLineDash([]);

            // Summary callout pill (TradingView style)
            const deltaPrice = d.p2.price - d.p1.price;
            const deltaPct = d.p1.price > 0 ? (deltaPrice / d.p1.price) * 100 : 0;
            const bars = barCountBetween(d.p1.time, d.p2.time, this.candles.time, this.step);
            const durMs = Math.abs(d.p2.time - d.p1.time) * 1000;
            const line1 = `${formatSignedUsd(deltaPrice, Math.abs(deltaPrice) >= 100 ? 0 : 2)} (${formatPct(deltaPct)})`;
            const line2 = `${bars} ${bars === 1 ? "bar" : "bars"} · ${formatDuration(durMs)}`;

            ctx.font = `600 ${Math.round(11 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            const w1 = ctx.measureText(line1).width;
            ctx.font = `500 ${Math.round(10 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            const w2 = ctx.measureText(line2).width;
            const padX = 8 * hpr;
            const padY = 5 * vpr;
            const pillW = Math.max(w1, w2) + padX * 2;
            const pillH = 34 * vpr;
            const px = Math.max(4 * hpr, Math.min(bitmapSize.width - pillW - 4 * hpr, midX - pillW / 2));
            const above = y > pillH + 10 * vpr;
            const py = up
              ? above
                ? y - pillH - 6 * vpr
                : y + h + 6 * vpr
              : y + h + pillH + 10 * vpr < bitmapSize.height
                ? y + h + 6 * vpr
                : Math.max(4 * vpr, y - pillH - 6 * vpr);

            ctx.fillStyle = hexToRgba(accent, 0.94);
            drawRoundedRect(ctx, px, py, pillW, pillH, 5 * hpr);
            ctx.fill();
            ctx.fillStyle = "#081018";
            ctx.textAlign = "center";
            ctx.textBaseline = "top";
            ctx.font = `700 ${Math.round(11 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            ctx.fillText(line1, px + pillW / 2, py + padY);
            ctx.font = `600 ${Math.round(10 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            ctx.fillText(line2, px + pillW / 2, py + padY + 14 * vpr);
            ctx.textAlign = "left";
            break;
          }
          case "position": {
            this.paintPosition(ctx, d, hpr, vpr, bitmapSize.width);
            break;
          }
          case "brush": {
            if (d.points.length < 2) break;
            applyStroke(d.style, selected || hovered);
            ctx.beginPath();
            let started = false;
            for (const pt of d.points) {
              const p = this.toPx(pt);
              if (!p) continue;
              if (!started) {
                ctx.moveTo(p.x * hpr, p.y * vpr);
                started = true;
              } else {
                ctx.lineTo(p.x * hpr, p.y * vpr);
              }
            }
            ctx.stroke();
            break;
          }
          case "text": {
            const p = this.toPx(d.point);
            if (!p) break;
            ctx.font = `600 ${Math.round(12 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
            const tw = ctx.measureText(d.text).width;
            const padX = 8 * hpr;
            const boxH = 24 * vpr;
            const bx = p.x * hpr;
            const by = p.y * vpr - boxH / 2;
            ctx.fillStyle = "rgba(16,20,27,0.92)";
            drawRoundedRect(ctx, bx, by, tw + padX * 2, boxH, 5 * hpr);
            ctx.fill();
            ctx.strokeStyle = selected || hovered ? d.style.color : hexToRgba(d.style.color, 0.65);
            ctx.lineWidth = Math.max(1, (selected ? 1.8 : 1) * hpr);
            ctx.stroke();
            ctx.fillStyle = d.style.color;
            ctx.textBaseline = "middle";
            ctx.fillText(d.text, bx + padX, by + boxH / 2);
            break;
          }
        }

        // Control handles on selected or hovered drawings
        if ((selected || hovered) && !isDraft) {
          const handles = handlesOf(d, this.toPx, this.priceToY, this.timeToX, cssW, cssH);
          const r = 4.5 * hpr;
          ctx.setLineDash([]);
          for (const h of handles) {
            ctx.beginPath();
            ctx.arc(h.x * hpr, h.y * vpr, r, 0, Math.PI * 2);
            ctx.fillStyle = "#10141b";
            ctx.fill();
            ctx.lineWidth = 2 * hpr;
            ctx.strokeStyle = d.type === "position" ? (h.id === "target" ? "#22c55e" : h.id === "stop" ? "#f0525a" : "#e6e9ef") : d.style.color;
            ctx.stroke();
          }
        }

        ctx.restore();
      };

      for (const d of this.drawings) drawItem(d, false);
      if (this.draft) drawItem(this.draft, true);
    });
  }

  private paintPosition(
    ctx: CanvasRenderingContext2D,
    d: PositionDrawing,
    hpr: number,
    vpr: number,
    bitmapWidth: number,
  ): void {
    const entry = this.toPx(d.entry);
    const endX = this.timeToX(d.endTime);
    const stopY = this.priceToY(d.stopPrice);
    const targetY = this.priceToY(d.targetPrice);
    if (!entry || endX === null || stopY === null || targetY === null) return;

    const left = Math.min(entry.x, endX) * hpr;
    const right = Math.max(entry.x, endX) * hpr;
    const width = Math.max(right - left, 12 * hpr);
    const ey = entry.y * vpr;
    const ty = targetY * vpr;
    const sy = stopY * vpr;

    // Profit (target) zone
    ctx.fillStyle = "rgba(34,197,94,0.18)";
    ctx.fillRect(left, Math.min(ey, ty), width, Math.abs(ty - ey));
    ctx.strokeStyle = "rgba(34,197,94,0.85)";
    ctx.lineWidth = Math.max(1, 1.2 * hpr);
    ctx.strokeRect(left, Math.min(ey, ty), width, Math.abs(ty - ey));

    // Risk (stop) zone
    ctx.fillStyle = "rgba(240,82,90,0.18)";
    ctx.fillRect(left, Math.min(ey, sy), width, Math.abs(sy - ey));
    ctx.strokeStyle = "rgba(240,82,90,0.85)";
    ctx.strokeRect(left, Math.min(ey, sy), width, Math.abs(sy - ey));

    // Entry divider
    ctx.strokeStyle = "#e6e9ef";
    ctx.lineWidth = Math.max(1, 1.5 * hpr);
    ctx.beginPath();
    ctx.moveTo(left, Math.round(ey) + 0.5);
    ctx.lineTo(left + width, Math.round(ey) + 0.5);
    ctx.stroke();

    // Risk/Reward metrics
    const reward = Math.abs(d.targetPrice - d.entry.price);
    const risk = Math.abs(d.entry.price - d.stopPrice);
    const rr = risk > 0 ? reward / risk : 0;
    const targetPct = d.entry.price > 0 ? ((d.targetPrice - d.entry.price) / d.entry.price) * 100 : 0;
    const stopPct = d.entry.price > 0 ? ((d.stopPrice - d.entry.price) / d.entry.price) * 100 : 0;

    const tag = (text: string, yCenter: number, bg: string, fg: string) => {
      ctx.font = `600 ${Math.round(10 * vpr)}px ui-sans-serif, system-ui, sans-serif`;
      const tw = ctx.measureText(text).width;
      const padX = 6 * hpr;
      const bh = 16 * vpr;
      const bw = tw + padX * 2;
      const bx = Math.max(4 * hpr, Math.min(bitmapWidth - bw - 4 * hpr, left + (width - bw) / 2));
      const by = yCenter - bh / 2;
      ctx.fillStyle = bg;
      drawRoundedRect(ctx, bx, by, bw, bh, 3 * hpr);
      ctx.fill();
      ctx.fillStyle = fg;
      ctx.textBaseline = "middle";
      ctx.fillText(text, bx + padX, yCenter);
    };

    const sideLabel = d.side === "long" ? "Long" : "Short";
    tag(`${sideLabel} · R:R ${rr.toFixed(2)}`, ey, "rgba(30,41,59,0.95)", "#e6e9ef");
    tag(`TP $${formatPrice(d.targetPrice)} (${formatPct(targetPct)})`, ty < ey ? ty - 10 * vpr : ty + 10 * vpr, "rgba(22,163,74,0.92)", "#ffffff");
    tag(`SL $${formatPrice(d.stopPrice)} (${formatPct(stopPct)})`, sy > ey ? sy + 10 * vpr : sy - 10 * vpr, "rgba(220,38,38,0.92)", "#ffffff");
  }
}
