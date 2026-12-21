import { DEFAULT_DRAWING_STYLE, type AnchorPoint, type Drawing, type DrawingStyle } from "./types";

const PREFIX = "btc-backtester:drawings:v1:";

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const isAnchor = (v: unknown): v is AnchorPoint =>
  Boolean(v && typeof v === "object" && isNum((v as AnchorPoint).time) && isNum((v as AnchorPoint).price));

function cleanStyle(raw: unknown): DrawingStyle {
  if (!raw || typeof raw !== "object") return { ...DEFAULT_DRAWING_STYLE };
  const s = raw as Partial<DrawingStyle>;
  const color = typeof s.color === "string" && s.color.length > 0 ? s.color : DEFAULT_DRAWING_STYLE.color;
  const lineWidth = s.lineWidth === 1 || s.lineWidth === 2 || s.lineWidth === 3 ? s.lineWidth : DEFAULT_DRAWING_STYLE.lineWidth;
  const lineStyle = s.lineStyle === "solid" || s.lineStyle === "dashed" || s.lineStyle === "dotted" ? s.lineStyle : DEFAULT_DRAWING_STYLE.lineStyle;
  return { color, lineWidth, lineStyle };
}

function isValidDrawing(raw: unknown): raw is Drawing {
  if (!raw || typeof raw !== "object") return false;
  const d = raw as Record<string, unknown>;
  if (typeof d.id !== "string" || typeof d.type !== "string") return false;
  switch (d.type) {
    case "trendline":
    case "ray":
    case "rect":
    case "fib":
    case "measure":
      return isAnchor(d.p1) && isAnchor(d.p2);
    case "hline":
      return isNum(d.price);
    case "vline":
      return isNum(d.time);
    case "position":
      return (
        (d.side === "long" || d.side === "short") &&
        isAnchor(d.entry) &&
        isNum(d.endTime) &&
        isNum(d.stopPrice) &&
        isNum(d.targetPrice)
      );
    case "brush":
      return Array.isArray(d.points) && d.points.length >= 2 && d.points.every(isAnchor);
    case "text":
      return isAnchor(d.point) && typeof d.text === "string" && d.text.trim().length > 0;
    default:
      return false;
  }
}

export function loadDrawings(storageKey: string): Drawing[] {
  if (typeof window === "undefined") return [];
  try {
    const text = window.localStorage.getItem(`${PREFIX}${storageKey}`);
    if (!text) return [];
    const parsed: unknown = JSON.parse(text);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(isValidDrawing).map((d) => ({ ...d, style: cleanStyle(d.style) }));
  } catch {
    return [];
  }
}

export function saveDrawings(storageKey: string, drawings: readonly Drawing[]): void {
  if (typeof window === "undefined") return;
  try {
    const key = `${PREFIX}${storageKey}`;
    if (drawings.length === 0) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, JSON.stringify(drawings));
  } catch {
    // Ignore private-mode / quota storage errors; drawings remain active in memory.
  }
}
