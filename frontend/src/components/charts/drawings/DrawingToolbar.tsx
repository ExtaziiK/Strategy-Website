"use client";
import { cn } from "@/lib/format";
import { DRAWING_COLORS, type Drawing, type DrawingStyle, type LineDash, type ToolType } from "./types";

interface ToolDef {
  id: ToolType;
  label: string;
  shortcut: string;
  hint: string;
  icon: string;
}

export const DRAWING_TOOLS: readonly ToolDef[] = [
  {
    id: "select",
    label: "Cursor / Select",
    shortcut: "Esc",
    hint: "Pan, zoom, or click a drawing to move or resize",
    icon: "M5 3l6.5 16 2.5-5.5L19.5 11 5 3z",
  },
  {
    id: "trendline",
    label: "Trend Line",
    shortcut: "T",
    hint: "Click two points (or drag) to draw a trend line",
    icon: "M4 19L20 5M4 19a1.5 1.5 0 1 0 0 .01M20 5a1.5 1.5 0 1 0 0 .01",
  },
  {
    id: "ray",
    label: "Ray",
    shortcut: "R",
    hint: "Click anchor then direction to extend a ray across the chart",
    icon: "M4 18L21 5M15 5h6v6M4 18a1.5 1.5 0 1 0 0 .01",
  },
  {
    id: "hline",
    label: "Horizontal Line",
    shortcut: "H",
    hint: "Click anywhere to mark a price level",
    icon: "M3 12h18M12 12a1.5 1.5 0 1 0 0 .01",
  },
  {
    id: "vline",
    label: "Vertical Line",
    shortcut: "I",
    hint: "Click anywhere to mark a timestamp",
    icon: "M12 3v18M12 12a1.5 1.5 0 1 0 0 .01",
  },
  {
    id: "rect",
    label: "Rectangle / Zone",
    shortcut: "B",
    hint: "Click two corners (or drag) to mark a support or resistance zone",
    icon: "M4 6h16v12H4z",
  },
  {
    id: "fib",
    label: "Fib Retracement",
    shortcut: "F",
    hint: "Click swing high/low then the opposite point for Fibonacci levels",
    icon: "M3 5h18M3 10h18M3 15h18M3 19h18M6 5l12 14",
  },
  {
    id: "measure",
    label: "Price & Bar Measure",
    shortcut: "G",
    hint: "Click two points (or drag) to measure price change, % move, and bars",
    icon: "M4 15l11-11 5 5-11 11H4v-5zM9 10l2 2M12 7l2 2",
  },
  {
    id: "position",
    label: "Long / Short Position (R:R)",
    shortcut: "P",
    hint: "Click entry (or drag to target) to plot Risk/Reward zones",
    icon: "M4 5h16v6H4zM4 13h16v6H4zM4 12h16",
  },
  {
    id: "brush",
    label: "Brush",
    shortcut: "D",
    hint: "Click and drag to sketch freehand on the chart",
    icon: "M4 18c2-5 5-7 7-4s4 1 9-9",
  },
  {
    id: "text",
    label: "Text Note",
    shortcut: "X",
    hint: "Click anywhere on the chart to attach a note",
    icon: "M5 6h14M12 6v13M9 19h6",
  },
];

function ToolIcon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={path} />
    </svg>
  );
}

interface RailProps {
  tool: ToolType;
  onSelectTool: (tool: ToolType) => void;
  magnet: boolean;
  onToggleMagnet: () => void;
  stayInMode: boolean;
  onToggleStayInMode: () => void;
  visible: boolean;
  onToggleVisible: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  drawingCount: number;
  onClearAll: () => void;
}

/** TradingView-style vertical left drawing rail docked inside the chart frame. */
export function DrawingRail({
  tool,
  onSelectTool,
  magnet,
  onToggleMagnet,
  stayInMode,
  onToggleStayInMode,
  visible,
  onToggleVisible,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  drawingCount,
  onClearAll,
}: RailProps) {
  const btn = (active: boolean, disabled = false) =>
    cn(
      "flex h-7 w-7 items-center justify-center rounded-md transition-colors focus-visible:outline-2 focus-visible:outline-brand",
      active ? "bg-brand/20 text-brand-soft ring-1 ring-brand/40" : "text-muted hover:bg-raised hover:text-fg",
      disabled && "pointer-events-none opacity-35",
    );

  return (
    <aside
      aria-label="Chart drawing tools"
      className="flex w-10 shrink-0 flex-col items-center gap-0.5 border-r border-line bg-canvas/60 py-1.5 select-none"
    >
      {DRAWING_TOOLS.map((t) => (
        <button
          key={t.id}
          type="button"
          aria-label={t.label}
          aria-pressed={tool === t.id}
          title={`${t.label} (${t.shortcut})`}
          onClick={() => onSelectTool(t.id)}
          className={btn(tool === t.id)}
        >
          <ToolIcon path={t.icon} />
        </button>
      ))}

      <div className="my-1 h-px w-5 bg-line" role="separator" />

      <button
        type="button"
        aria-label="Magnet mode (snap to OHLC)"
        aria-pressed={magnet}
        title="Magnet mode: snap to candle OHLC (M)"
        onClick={onToggleMagnet}
        className={btn(magnet)}
      >
        <ToolIcon path="M6 4v8a6 6 0 0 0 12 0V4M6 8h3M15 8h3" />
      </button>

      <button
        type="button"
        aria-label="Stay in drawing mode"
        aria-pressed={stayInMode}
        title={stayInMode ? "Stay in drawing mode: ON (K)" : "Stay in drawing mode: OFF (K)"}
        onClick={onToggleStayInMode}
        className={btn(stayInMode)}
      >
        <ToolIcon path="M7 11V7a5 5 0 0 1 10 0v4M5 11h14v9H5z" />
      </button>

      <button
        type="button"
        aria-label={visible ? "Hide drawings" : "Show drawings"}
        aria-pressed={!visible}
        title={visible ? "Hide all drawings" : "Show all drawings"}
        onClick={onToggleVisible}
        className={btn(!visible)}
      >
        <ToolIcon
          path={
            visible
              ? "M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6zM12 12a2.5 2.5 0 1 0 0 .01"
              : "M3 3l18 18M10.6 10.6A2.5 2.5 0 0 0 13.4 13.4M9.9 5.2A10.6 10.6 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.2 4.1M6.2 6.2C3.7 8 2 12 2 12s3.5 7 10 7c1.6 0 3-.4 4.3-1"
          }
        />
      </button>

      <div className="my-1 h-px w-5 bg-line" role="separator" />

      <button
        type="button"
        aria-label="Undo drawing"
        title="Undo (Ctrl+Z)"
        disabled={!canUndo}
        onClick={onUndo}
        className={btn(false, !canUndo)}
      >
        <ToolIcon path="M9 14L4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
      </button>

      <button
        type="button"
        aria-label="Redo drawing"
        title="Redo (Ctrl+Y)"
        disabled={!canRedo}
        onClick={onRedo}
        className={btn(false, !canRedo)}
      >
        <ToolIcon path="M15 14l5-5-5-5M20 9H9.5a5.5 5.5 0 0 0 0 11H13" />
      </button>

      <button
        type="button"
        aria-label="Clear all drawings"
        title={drawingCount ? `Clear all ${drawingCount} drawing${drawingCount === 1 ? "" : "s"} (undoable)` : "No drawings to clear"}
        disabled={drawingCount === 0}
        onClick={onClearAll}
        className={cn(
          "mt-auto flex h-7 w-7 items-center justify-center rounded-md text-muted transition-colors hover:bg-down/15 hover:text-down focus-visible:outline-2 focus-visible:outline-brand",
          drawingCount === 0 && "pointer-events-none opacity-35",
        )}
      >
        <ToolIcon path="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" />
      </button>
    </aside>
  );
}

interface StatusBarProps {
  tool: ToolType;
  selected: Drawing | null;
  activeStyle: DrawingStyle;
  drawingCount: number;
  visible: boolean;
  onChangeStyle: (patch: Partial<DrawingStyle>) => void;
  onFlipPosition?: () => void;
  onEditText?: () => void;
  onDeleteSelected: () => void;
}

const LINE_STYLES: { value: LineDash; label: string; dash: string }[] = [
  { value: "solid", label: "Solid", dash: "border-solid" },
  { value: "dashed", label: "Dashed", dash: "border-dashed" },
  { value: "dotted", label: "Dotted", dash: "border-dotted" },
];

const WIDTHS: (1 | 2 | 3)[] = [1, 2, 3];

const DRAWING_TYPE_LABEL: Record<Drawing["type"], string> = {
  trendline: "Trend Line",
  ray: "Ray",
  hline: "Horizontal Line",
  vline: "Vertical Line",
  rect: "Rectangle",
  fib: "Fib Retracement",
  measure: "Measure",
  position: "Position (R:R)",
  brush: "Brush",
  text: "Text Note",
};

/** Docked bottom drawing bar: shows quick guidance when idle, and style/edit controls when drawing or selected. */
export function DrawingStatusBar({
  tool,
  selected,
  activeStyle,
  drawingCount,
  visible,
  onChangeStyle,
  onFlipPosition,
  onEditText,
  onDeleteSelected,
}: StatusBarProps) {
  const showControls = selected !== null || tool !== "select";
  const style = selected ? selected.style : activeStyle;
  const activeType = selected ? selected.type : tool;
  const supportsColor = activeType !== "fib" && activeType !== "measure" && activeType !== "position";
  const supportsStroke =
    activeType !== "fib" && activeType !== "measure" && activeType !== "position" && activeType !== "text";
  const toolDef = DRAWING_TOOLS.find((t) => t.id === tool);

  return (
    <div className="flex min-h-9 flex-wrap items-center gap-x-2.5 gap-y-1.5 border-t border-line bg-canvas/50 px-3 py-1 text-xs text-muted">
      {!showControls ? (
        <>
          <span className="text-[11px] text-faint">
            {drawingCount > 0
              ? `${drawingCount} drawing${drawingCount === 1 ? "" : "s"}${visible ? "" : " (hidden)"} · Click a drawing to move, resize, or style · Del to remove`
              : "Pick a drawing tool on the left · M magnet snap · Esc cursor"}
          </span>
        </>
      ) : (
        <>
          <span className="font-medium text-fg">
            {selected ? DRAWING_TYPE_LABEL[selected.type] : toolDef?.label}
          </span>

          {supportsColor && (
            <div className="flex items-center gap-1" role="group" aria-label="Drawing color">
              {DRAWING_COLORS.map((c) => (
                <button
                  key={c.value}
                  type="button"
                  title={c.label}
                  aria-label={`Color ${c.label}`}
                  aria-pressed={style.color === c.value}
                  onClick={() => onChangeStyle({ color: c.value })}
                  className={cn(
                    "h-4 w-4 rounded-full border transition-transform hover:scale-110 focus-visible:outline-2 focus-visible:outline-brand",
                    style.color === c.value ? "scale-110 border-white ring-1 ring-white/50" : "border-white/15",
                  )}
                  style={{ backgroundColor: c.value }}
                />
              ))}
            </div>
          )}

          {supportsStroke && (
            <>
              <div className="h-3.5 w-px bg-line" />
              <div className="flex items-center gap-0.5" role="group" aria-label="Line width">
                {WIDTHS.map((w) => (
                  <button
                    key={w}
                    type="button"
                    aria-label={`${w}px width`}
                    aria-pressed={style.lineWidth === w}
                    onClick={() => onChangeStyle({ lineWidth: w })}
                    className={cn(
                      "flex h-6 w-6 items-center justify-center rounded text-[11px] transition-colors",
                      style.lineWidth === w ? "bg-raised text-fg ring-1 ring-line-strong" : "text-faint hover:text-fg",
                    )}
                  >
                    <span className="w-3 rounded-full bg-current" style={{ height: `${w}px` }} />
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-0.5" role="group" aria-label="Line style">
                {LINE_STYLES.map((ls) => (
                  <button
                    key={ls.value}
                    type="button"
                    title={ls.label}
                    aria-label={ls.label}
                    aria-pressed={style.lineStyle === ls.value}
                    onClick={() => onChangeStyle({ lineStyle: ls.value })}
                    className={cn(
                      "flex h-6 w-7 items-center justify-center rounded transition-colors",
                      style.lineStyle === ls.value ? "bg-raised text-fg ring-1 ring-line-strong" : "text-faint hover:text-fg",
                    )}
                  >
                    <span className={cn("w-4 border-t-[1.5px] border-current", ls.dash)} />
                  </button>
                ))}
              </div>
            </>
          )}

          {selected?.type === "position" && onFlipPosition && (
            <>
              <div className="h-3.5 w-px bg-line" />
              <button
                type="button"
                onClick={onFlipPosition}
                className="inline-flex h-6 items-center gap-1 rounded border border-line bg-raised px-2 text-[11px] font-medium text-fg transition-colors hover:border-line-strong"
              >
                Switch to {selected.side === "long" ? "Short" : "Long"}
              </button>
            </>
          )}

          {selected?.type === "text" && onEditText && (
            <>
              <div className="h-3.5 w-px bg-line" />
              <button
                type="button"
                onClick={onEditText}
                className="inline-flex h-6 items-center gap-1 rounded border border-line bg-raised px-2 text-[11px] font-medium text-fg transition-colors hover:border-line-strong"
              >
                Edit text
              </button>
            </>
          )}

          {!selected && toolDef && <span className="hidden text-[11px] text-faint md:inline">{toolDef.hint}</span>}

          {selected && (
            <button
              type="button"
              onClick={onDeleteSelected}
              className="ml-auto inline-flex h-6 items-center gap-1 rounded border border-down/30 bg-down/10 px-2 text-[11px] font-medium text-down transition-colors hover:bg-down/20"
            >
              Delete
            </button>
          )}
        </>
      )}
    </div>
  );
}
