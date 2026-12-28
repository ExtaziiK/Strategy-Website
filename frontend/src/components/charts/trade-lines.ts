import type {
  IChartApiBase,
  IPanePrimitive,
  IPanePrimitivePaneView,
  IPrimitivePaneRenderer,
  Logical,
  PaneAttachedParameter,
  Time,
} from "lightweight-charts";
import { CHART, lowerBound } from "./theme";

type Target = Parameters<IPrimitivePaneRenderer["draw"]>[0];

/**
 * Trades as candle indices (sorted, non-overlapping), plus whether each one made money and
 * whether it was a short.
 *
 * A partial take profit (engine v7) is the one exception to "non-overlapping": the slice it closed
 * is a record of its own, sharing the entry of the runner that follows it and exiting before it.
 * `partial` flags those slices, so the entry, the zone and the hover are left to the runner.
 */
export interface TradeSpans {
  entry: Int32Array;
  exit: Int32Array;
  win: Uint8Array;
  short: Uint8Array;
  partial: Uint8Array;
}

interface Placed {
  x1: number | null;
  x2: number | null;
  win: boolean;
  short: boolean;
  partial: boolean;
}

/**
 * Pane primitive drawing a vertical line at every entry (cyan long / fuchsia short) and exit
 * (orange sell / teal cover), optionally shading the holding period. Drawn behind the series;
 * only trades in view are laid out.
 */
export class TradeLines implements IPanePrimitive<Time> {
  private chart: IChartApiBase<Time> | null = null;
  private requestUpdate: (() => void) | null = null;
  private visible = true;
  private placed: Placed[] = [];
  private readonly views: readonly IPanePrimitivePaneView[];

  constructor(
    private readonly spans: TradeSpans,
    private readonly shadeZones: boolean,
  ) {
    const renderer: IPrimitivePaneRenderer = {
      draw: () => {},
      drawBackground: (target) => this.paint(target),
    };
    this.views = [{ zOrder: () => "bottom", renderer: () => (this.visible && this.placed.length ? renderer : null) }];
  }

  attached({ chart, requestUpdate }: PaneAttachedParameter<Time>): void {
    this.chart = chart;
    this.requestUpdate = requestUpdate;
  }

  detached(): void {
    this.chart = null;
    this.requestUpdate = null;
  }

  paneViews(): readonly IPanePrimitivePaneView[] {
    return this.views;
  }

  setVisible(visible: boolean): void {
    if (visible === this.visible) return;
    this.visible = visible;
    this.requestUpdate?.();
  }

  updateAllViews(): void {
    this.placed = [];
    const chart = this.chart;
    if (!chart || !this.visible) return;
    const timeScale = chart.timeScale();
    const range = timeScale.getVisibleLogicalRange();
    if (!range) return;
    const { entry, exit, win, short, partial } = this.spans;
    const last = Math.ceil(range.to) + 1;
    for (let i = lowerBound(exit, Math.floor(range.from) - 1); i < entry.length && entry[i] <= last; i++) {
      this.placed.push({
        x1: timeScale.logicalToCoordinate(entry[i] as Logical),
        x2: timeScale.logicalToCoordinate(exit[i] as Logical),
        win: win[i] === 1,
        short: short[i] === 1,
        partial: partial[i] === 1,
      });
    }
  }

  private paint(target: Target): void {
    const placed = this.placed;
    target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: ratio }) => {
      const height = bitmapSize.height;
      const width = Math.max(1, Math.floor(ratio));
      const half = width >> 1;
      if (this.shadeZones) {
        for (const t of placed) {
          // The runner's zone already covers a scaled-out slice; shading it again would double up.
          if (t.partial || t.x1 === null || t.x2 === null) continue;
          const left = Math.round(t.x1 * ratio);
          const span = Math.round(t.x2 * ratio) - left;
          if (span < 3) continue;
          ctx.fillStyle = t.win ? CHART.zoneWin : CHART.zoneLoss;
          ctx.fillRect(left, 0, span, height);
        }
      }
      // One pass per colour: five fillStyle changes instead of one per trade. A scaled-out slice
      // draws no entry (the runner's is the same line) and its own softer exit line.
      const stripe = (color: string, short: boolean, atExit: boolean) => {
        ctx.fillStyle = color;
        for (const t of placed) {
          if (t.short !== short || t.partial) continue;
          const x = atExit ? t.x2 : t.x1;
          if (x !== null) ctx.fillRect(Math.round(x * ratio) - half, 0, width, height);
        }
      };
      stripe(CHART.buyLine, false, false);
      stripe(CHART.sellLine, false, true);
      stripe(CHART.shortLine, true, false);
      stripe(CHART.coverLine, true, true);
      ctx.fillStyle = CHART.partialTpLine;
      for (const t of placed) {
        if (t.partial && t.x2 !== null) ctx.fillRect(Math.round(t.x2 * ratio) - half, 0, width, height);
      }
    });
  }
}
