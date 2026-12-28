import type { IChartApiBase, Logical, Time } from "lightweight-charts";
import { formatDateUTC, formatDuration, formatPct, formatPrice, formatSignedUsd } from "@/lib/format";
import { describeRules } from "@/lib/rules";
import type { StrategyConfig, TradeRecord } from "@/lib/types";
import { CHART, lowerBound } from "./theme";
import type { TradeSpans } from "./trade-lines";

/** Horizontal snap radius (px) around a trade entry/exit marker or vertical line. */
const SNAP_PX = 18;

export interface HoveredTradeEvent {
  tradeIndex: number;
  kind: "entry" | "exit";
  candleIndex: number;
  trade: TradeRecord;
}

export interface TradeHoverHit {
  anchorX: number;
  candleIndex: number;
  events: HoveredTradeEvent[];
  key: string;
}

const EXIT_REASON_LABELS: Record<string, { label: string; color: string }> = {
  sell_rule: { label: "Exit rule", color: CHART.sell },
  cover_rule: { label: "Cover rule", color: CHART.cover },
  trailing_stop: { label: "Trailing stop", color: CHART.stop },
  stop_loss: { label: "Stop loss", color: CHART.stopLoss },
  take_profit: { label: "Take profit", color: CHART.takeProfit },
  breakeven_stop: { label: "Profit lock", color: CHART.breakevenStop },
  time_stop: { label: "Time stop", color: CHART.signal },
  news_shock: { label: "News shock", color: CHART.stopLoss },
  max_drawdown: { label: "Max drawdown", color: CHART.stop },
  liquidation: { label: "Liquidation", color: CHART.stopLoss },
  partial_tp: { label: "Partial TP", color: CHART.partialTpMarker },
  end_of_data: { label: "End of data", color: CHART.text },
};

/** Fallback entry description for historical stored runs recorded before trigger details existed. */
function fallbackEntryDetail(trade: TradeRecord, config: StrategyConfig): string {
  const short = trade.side === "short";
  const rules = short ? (config.short_rules ?? []) : config.buy_rules;
  const logic = short ? (config.short_logic ?? "and") : (config.buy_logic ?? "and");
  const filters = short ? (config.short_filters ?? []) : (config.filters ?? []);
  const primary = rules.length ? describeRules(rules, logic) : short ? "Short entry rule" : "Buy entry rule";
  return filters.length ? `${primary}\nFilter: ${describeRules(filters, "and")}` : primary;
}

/** Fallback exit description for historical stored runs recorded before trigger details existed. */
function fallbackExitDetail(trade: TradeRecord, config: StrategyConfig): string {
  const reason = trade.exit_reason ?? "";
  if (reason === "sell_rule") {
    return config.sell_rules.length ? describeRules(config.sell_rules, config.sell_logic ?? "and") : "Exit rule triggered";
  }
  if (reason === "cover_rule") {
    const cover = config.cover_rules ?? [];
    return cover.length ? describeRules(cover, config.cover_logic ?? "and") : "Cover rule triggered";
  }
  if (reason === "stop_loss" && config.stop_loss_pct) return `Stop loss (${config.stop_loss_pct}% from entry)`;
  if (reason === "take_profit" && config.take_profit_pct) return `Take profit (${config.take_profit_pct}% from entry)`;
  if (reason === "trailing_stop") {
    if (config.trailing_stop_pct) return `Trailing stop (${config.trailing_stop_pct}% from extreme)`;
    if (config.trailing_stop_atr) return `Trailing stop (${config.trailing_stop_atr}× ATR(${config.trailing_stop_atr_period}))`;
    return "Trailing stop triggered";
  }
  if (reason === "breakeven_stop" && config.breakeven_trigger_pct) {
    return config.breakeven_offset_pct
      ? `Profit-lock stop (+${config.breakeven_offset_pct}% from entry; armed at +${config.breakeven_trigger_pct}%)`
      : `Breakeven stop (entry price; armed at +${config.breakeven_trigger_pct}%)`;
  }
  if (reason === "time_stop" && config.time_stop_candles) {
    return `Time stop (${config.time_stop_candles} candles held)`;
  }
  if (reason === "news_shock") return "Emergency exit on breaking news shock";
  if (reason === "max_drawdown" && config.max_drawdown_pct) return `Max drawdown limit (-${config.max_drawdown_pct}%)`;
  if (reason === "liquidation") return "Isolated margin liquidation";
  if (reason === "partial_tp" && config.partial_tp_pct) {
    return `Partial take profit (${config.partial_tp_size_pct ?? 50}% scaled out at +${config.partial_tp_pct}%)`;
  }
  if (reason === "end_of_data") return "Closed at end of backtest period";
  return EXIT_REASON_LABELS[reason]?.label ?? "Exit triggered";
}

/** Find the trade whose holding span contains `candleIndex` (entry <= i <= exit), or -1. */
export function activeTradeAt(spans: TradeSpans, candleIndex: number): number {
  const { entry, exit, partial } = spans;
  if (!entry.length) return -1;
  // First trade whose exit >= candleIndex.
  let idx = lowerBound(exit, candleIndex);
  // A scaled-out slice shares its entry with the runner right after it: report the position.
  if (idx + 1 < entry.length && partial[idx] === 1 && entry[idx + 1] === entry[idx]) idx += 1;
  if (idx < entry.length && entry[idx] <= candleIndex && candleIndex <= exit[idx]) return idx;
  return -1;
}

/**
 * Find the nearest trade entry/exit point within `SNAP_PX` horizontally of `cursorX`.
 * Groups all events sharing that exact candle (e.g., same-candle Long exit -> Short entry reversal).
 */
export function findTradeEventsNearX(
  chart: IChartApiBase<Time>,
  spans: TradeSpans,
  trades: TradeRecord[],
  cursorX: number,
): TradeHoverHit | null {
  if (!trades.length) return null;
  const timeScale = chart.timeScale();
  const range = timeScale.getVisibleLogicalRange();
  if (!range) return null;

  const { entry, exit } = spans;
  const from = Math.floor(range.from) - 2;
  const to = Math.ceil(range.to) + 2;
  const start = lowerBound(exit, from);

  let bestDx = SNAP_PX + 1;
  let bestCandle = -1;
  let bestX = 0;

  for (let i = start; i < entry.length && entry[i] <= to; i++) {
    const x1 = timeScale.logicalToCoordinate(entry[i] as Logical);
    if (x1 !== null) {
      const dx = Math.abs(cursorX - x1);
      if (dx <= SNAP_PX && dx < bestDx) {
        bestDx = dx;
        bestCandle = entry[i];
        bestX = x1;
      }
    }
    const x2 = timeScale.logicalToCoordinate(exit[i] as Logical);
    if (x2 !== null) {
      const dx = Math.abs(cursorX - x2);
      if (dx <= SNAP_PX && dx < bestDx) {
        bestDx = dx;
        bestCandle = exit[i];
        bestX = x2;
      }
    }
  }

  if (bestCandle < 0) return null;

  const events: HoveredTradeEvent[] = [];
  for (let i = start; i < entry.length && entry[i] <= to; i++) {
    // A scaled-out slice opened with its runner: one entry block for the position, not two.
    if (entry[i] === bestCandle && spans.partial[i] !== 1) {
      events.push({ tradeIndex: i, kind: "entry", candleIndex: bestCandle, trade: trades[i] });
    }
    if (exit[i] === bestCandle) {
      events.push({ tradeIndex: i, kind: "exit", candleIndex: bestCandle, trade: trades[i] });
    }
  }
  // Chronological order on the same candle:
  // - Reversal: closing trade (#k exit) precedes opening trade (#k+1 entry)
  // - Same-candle round-trip: trade #k entry precedes trade #k exit
  events.sort((a, b) => a.tradeIndex - b.tradeIndex || (a.kind === "entry" ? 0 : 1) - (b.kind === "entry" ? 0 : 1));

  const key = events.map((e) => `${e.tradeIndex}:${e.kind}`).join("|");
  return { anchorX: bestX, candleIndex: bestCandle, events, key };
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** Populate the floating tooltip DOM element safely (no innerHTML). */
export function renderTradeTooltip(
  container: HTMLElement,
  hit: TradeHoverHit,
  config: StrategyConfig,
  intraday: boolean,
): void {
  container.replaceChildren();

  hit.events.forEach((ev, idx) => {
    const t = ev.trade;
    const isShort = t.side === "short";
    const isEntry = ev.kind === "entry";
    const block = el("div", idx > 0 ? "mt-2.5 border-t border-line/80 pt-2.5" : "");

    // Header row: colored dot + action label + #N + reason pill
    const header = el("div", "flex items-center gap-1.5");
    const partial = t.exit_reason === "partial_tp";
    const dotColor = isEntry
      ? isShort
        ? CHART.short
        : CHART.buy
      : partial
        ? CHART.partialTpMarker
        : isShort
          ? CHART.cover
          : CHART.sell;
    const dot = el("span", "h-2 w-2 shrink-0 rounded-full");
    dot.style.backgroundColor = dotColor;
    header.appendChild(dot);

    const actionLabel = isEntry
      ? isShort
        ? "Short Entry"
        : "Long Entry"
      : isShort
        ? partial
          ? "Short Partial Cover"
          : "Short Cover"
        : partial
          ? "Long Partial Exit"
          : "Long Exit";
    header.appendChild(el("span", "font-semibold text-fg", actionLabel));
    header.appendChild(el("span", "text-[11px] text-faint tabular-nums", `#${ev.tradeIndex + 1}`));

    const badgeText = isEntry
      ? isShort
        ? "Short rule"
        : "Buy rule"
      : (EXIT_REASON_LABELS[t.exit_reason ?? ""]?.label ?? "Exit");
    const pill = el(
      "span",
      "ml-auto rounded border border-line-strong/70 bg-raised/90 px-1.5 py-0.5 text-[10px] font-medium leading-none text-fg/90",
      badgeText,
    );
    if (!isEntry && t.exit_reason) {
      const meta = EXIT_REASON_LABELS[t.exit_reason];
      if (meta) pill.style.color = meta.color;
    }
    header.appendChild(pill);
    block.appendChild(header);

    // Price + Timestamp row
    const ts = isEntry ? t.entry_date : t.exit_date;
    const showTime = intraday || !ts.endsWith("T00:00:00Z");
    const fillPx = isEntry ? t.entry_price : t.exit_price;
    const metaRow = el("div", "mt-1 flex items-baseline justify-between gap-3 text-[11px] tabular-nums");
    metaRow.appendChild(el("span", "font-medium text-fg", `$${formatPrice(fillPx)}`));
    metaRow.appendChild(el("span", "text-faint", formatDateUTC(ts, showTime)));
    block.appendChild(metaRow);

    // Trigger box
    const rawDetail = isEntry
      ? t.entry_detail || fallbackEntryDetail(t, config)
      : t.exit_detail || fallbackExitDetail(t, config);
    const lines = rawDetail.split("\n").filter(Boolean);

    const triggerBox = el("div", "mt-1.5 rounded-md border border-line/70 bg-canvas/85 px-2 py-1.5");
    triggerBox.appendChild(
      el("div", "text-[10px] font-medium text-faint", "Triggered by"),
    );
    lines.forEach((line, li) => {
      const isFilter = line.startsWith("Filter:");
      triggerBox.appendChild(
        el(
          "div",
          li === 0
            ? "mt-0.5 break-words text-[11px] leading-snug text-fg/95"
            : isFilter
              ? "mt-1 border-t border-line/50 pt-1 break-words text-[10.5px] leading-snug text-muted"
              : "mt-0.5 break-words text-[11px] leading-snug text-fg/90",
          line,
        ),
      );
    });
    block.appendChild(triggerBox);

    // Outcome footer row (P&L + duration / paired price)
    const pnlTone = t.pnl > 0 ? "text-up" : t.pnl < 0 ? "text-down" : "text-muted";
    const dur = Math.max(0, Date.parse(t.exit_date) - Date.parse(t.entry_date));
    const footer = el("div", "mt-1.5 flex items-center justify-between gap-2 text-[11px] tabular-nums");
    const pnlSpan = el("span", `font-medium ${pnlTone}`, `${formatSignedUsd(t.pnl)} (${formatPct(t.pnl_pct)})`);
    const secondary = isEntry
      ? `Exit $${formatPrice(t.exit_price)} · ${formatDuration(dur)}`
      : `Entry $${formatPrice(t.entry_price)} · ${formatDuration(dur)}`;
    footer.appendChild(pnlSpan);
    footer.appendChild(el("span", "text-faint", secondary));
    block.appendChild(footer);

    container.appendChild(block);
  });
}

/** Position the floating tooltip cleanly inside the chart plot without clipping. */
export function positionTradeTooltip(
  container: HTMLElement,
  anchorX: number,
  cursorY: number,
  plotWidth: number,
  plotHeight: number,
): void {
  const pad = 10;
  const gap = 16;
  const w = container.offsetWidth || 280;
  const h = container.offsetHeight || 140;

  let left = anchorX + gap;
  if (left + w > plotWidth - pad) {
    left = anchorX - w - gap;
  }
  left = Math.max(pad, Math.min(left, Math.max(pad, plotWidth - w - pad)));

  const top = Math.max(pad, Math.min(cursorY - h * 0.4, Math.max(pad, plotHeight - h - pad)));
  container.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
}

/** One-line active-trade status shown in the legend while hovering inside a trade span. */
export function describeActiveTradeLine(trade: TradeRecord, index: number, config: StrategyConfig): string {
  const side = trade.side === "short" ? "Short" : "Long";
  const detail = (trade.entry_detail || fallbackEntryDetail(trade, config)).split("\n")[0];
  return `${side} #${index + 1} (${formatPct(trade.pnl_pct)}) · Entry: ${detail}`;
}
