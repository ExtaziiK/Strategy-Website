export type ToolType =
  | "select"
  | "trendline"
  | "ray"
  | "hline"
  | "vline"
  | "rect"
  | "fib"
  | "measure"
  | "position"
  | "brush"
  | "text";

export type LineDash = "solid" | "dashed" | "dotted";

export interface DrawingStyle {
  color: string;
  lineWidth: 1 | 2 | 3;
  lineStyle: LineDash;
}

/** Price + time anchor (unix seconds) so drawings stay locked to bars across pan, zoom and log scale. */
export interface AnchorPoint {
  time: number;
  price: number;
}

interface BaseDrawing {
  id: string;
  style: DrawingStyle;
}

export interface TrendLineDrawing extends BaseDrawing {
  type: "trendline";
  p1: AnchorPoint;
  p2: AnchorPoint;
}

export interface RayDrawing extends BaseDrawing {
  type: "ray";
  p1: AnchorPoint;
  p2: AnchorPoint;
}

export interface HLineDrawing extends BaseDrawing {
  type: "hline";
  price: number;
}

export interface VLineDrawing extends BaseDrawing {
  type: "vline";
  time: number;
}

export interface RectDrawing extends BaseDrawing {
  type: "rect";
  p1: AnchorPoint;
  p2: AnchorPoint;
}

export interface FibDrawing extends BaseDrawing {
  type: "fib";
  p1: AnchorPoint;
  p2: AnchorPoint;
}

export interface MeasureDrawing extends BaseDrawing {
  type: "measure";
  p1: AnchorPoint;
  p2: AnchorPoint;
}

export interface PositionDrawing extends BaseDrawing {
  type: "position";
  side: "long" | "short";
  entry: AnchorPoint;
  endTime: number;
  stopPrice: number;
  targetPrice: number;
}

export interface BrushDrawing extends BaseDrawing {
  type: "brush";
  points: AnchorPoint[];
}

export interface TextDrawing extends BaseDrawing {
  type: "text";
  point: AnchorPoint;
  text: string;
}

export type Drawing =
  | TrendLineDrawing
  | RayDrawing
  | HLineDrawing
  | VLineDrawing
  | RectDrawing
  | FibDrawing
  | MeasureDrawing
  | PositionDrawing
  | BrushDrawing
  | TextDrawing;

export const DRAWING_COLORS = [
  { value: "#38bdf8", label: "Sky" },
  { value: "#f59e0b", label: "Amber" },
  { value: "#22c55e", label: "Green" },
  { value: "#f0525a", label: "Red" },
  { value: "#a78bfa", label: "Purple" },
  { value: "#f97316", label: "Orange" },
  { value: "#e6e9ef", label: "White" },
  { value: "#94a3b8", label: "Slate" },
] as const;

export const DEFAULT_DRAWING_STYLE: DrawingStyle = {
  color: "#38bdf8",
  lineWidth: 2,
  lineStyle: "solid",
};

/** TradingView classic retracement levels & subtle tint colours. */
export const FIB_LEVELS: readonly { ratio: number; color: string; fill: string }[] = [
  { ratio: 0, color: "#94a3b8", fill: "rgba(148,163,184,0.06)" },
  { ratio: 0.236, color: "#f87171", fill: "rgba(248,113,113,0.06)" },
  { ratio: 0.382, color: "#fbbf24", fill: "rgba(251,191,36,0.06)" },
  { ratio: 0.5, color: "#34d399", fill: "rgba(52,211,153,0.07)" },
  { ratio: 0.618, color: "#38bdf8", fill: "rgba(56,189,248,0.08)" },
  { ratio: 0.786, color: "#a78bfa", fill: "rgba(167,139,250,0.06)" },
  { ratio: 1, color: "#94a3b8", fill: "rgba(148,163,184,0.05)" },
];

export function newDrawingId(): string {
  return `drw-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}
