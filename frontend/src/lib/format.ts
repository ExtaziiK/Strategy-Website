import { MONTH_LABELS, daysInMonthUTC, parseIsoDate } from "./period-windows";
import { EXCHANGES, FIRST_CANDLE_DATE, LOOKBACK_OPTIONS, type StrategyConfig } from "./types";

export function cn(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

const MINUS = "\u2212";

const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const usd2 = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const plain = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const price0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const price2 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const price3 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const price4 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 4, maximumFractionDigits: 4 });
const price5 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 5, maximumFractionDigits: 5 });

/** $12,345.67 (or $12,346 with digits = 0); negatives use a true minus sign. */
export function formatUsd(value: number, digits: 0 | 2 = 2): string {
  const text = (digits === 0 ? usd0 : usd2).format(Math.abs(value));
  return value < 0 ? `${MINUS}${text}` : text;
}

export function formatSignedUsd(value: number, digits: 0 | 2 = 2): string {
  return `${value > 0 ? "+" : ""}${formatUsd(value, digits)}`;
}

export function formatPct(value: number, { signed = true, digits = 2 } = {}): string {
  const text = `${Math.abs(value).toFixed(digits)}%`;
  if (value < 0 && Number(text.slice(0, -1)) !== 0) return `${MINUS}${text}`;
  return signed && value > 0 ? `+${text}` : text;
}

export function formatNumber(value: number): string {
  const text = plain.format(Math.abs(value));
  return value < 0 ? `${MINUS}${text}` : text;
}

/** Adaptive crypto price formatting: whole dollars >= $10k, cents >= $10, up to 5 decimals for DOGE. */
export function formatPrice(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 10_000) return price0.format(value);
  if (abs >= 10 || abs === 0) return price2.format(value);
  if (abs >= 1) return price3.format(value);
  if (abs >= 0.1) return price4.format(value);
  return price5.format(value);
}

/** Format an asset quantity cleanly across BTC (0.0125), SOL (12.4), DOGE (1,920). */
export function formatAssetSize(size: number, coin = "BTC"): string {
  const abs = Math.abs(size);
  const digits = abs >= 100 ? 0 : abs >= 1 ? 3 : 5;
  const text = new Intl.NumberFormat("en-US", { maximumFractionDigits: digits }).format(size);
  return `${text} ${coin}`;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** "2024-03-01 14:00" (UTC); input is an ISO string or epoch milliseconds. */
export function formatDateUTC(input: string | number, withTime = true): string {
  const d = new Date(input);
  if (Number.isNaN(d.getTime())) return "—";
  const day = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
  return withTime ? `${day} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}` : day;
}

const longDate = new Intl.DateTimeFormat("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

export function formatLongDate(input: string): string {
  const d = new Date(input.length === 10 ? `${input}T00:00:00Z` : input);
  return Number.isNaN(d.getTime()) ? input : longDate.format(d);
}

/** Compact duration: "45m", "6h", "3d 4h", "5w 2d". */
export function formatDuration(ms: number): string {
  if (ms <= 0) return "same candle";
  const hours = Math.round(ms / 3_600_000);
  if (hours < 1) return `${Math.max(0, Math.round(ms / 60_000))}m`;
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  const restHours = hours % 24;
  if (days < 14) return restHours ? `${days}d ${restHours}h` : `${days}d`;
  const weeks = Math.floor(days / 7);
  const restDays = days % 7;
  return restDays ? `${weeks}w ${restDays}d` : `${weeks}w`;
}

const relative = new Intl.RelativeTimeFormat("en-US", { numeric: "auto" });

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const seconds = Math.round((then - Date.now()) / 1000);
  const steps: [Intl.RelativeTimeFormatUnit, number][] = [
    ["year", 31_536_000],
    ["month", 2_592_000],
    ["week", 604_800],
    ["day", 86_400],
    ["hour", 3_600],
    ["minute", 60],
  ];
  for (const [unit, size] of steps) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit);
  }
  return "just now";
}

export function splitTimeframe(tf: string): [number, "h" | "d" | "w"] {
  const match = /^(\d+)\s*([hdw])$/i.exec(tf.trim());
  if (!match) return [1, "h"];
  return [Number(match[1]), match[2].toLowerCase() as "h" | "d" | "w"];
}

export function timeframeLabel(tf: string): string {
  const [amount, unit] = splitTimeframe(tf);
  return `${amount}${unit.toUpperCase()}`;
}

export function isIntraday(tf: string): boolean {
  return splitTimeframe(tf)[1] === "h";
}

/** "Dec 14": a date without its year, for ranges that already end with one. */
const monthDay = (parts: { month: number; day: number }) => `${MONTH_LABELS[parts.month - 1]} ${parts.day}`;

const monthYear = (parts: { year: number; month: number }) => `${MONTH_LABELS[parts.month - 1]} ${parts.year}`;

/**
 * The shortest honest name for a backtest window: whole years and whole months read as
 * calendar labels, everything else as a date range with the year stated once.
 */
export function periodLabel(config: Pick<StrategyConfig, "lookback_days" | "start_date" | "end_date">): string {
  const { start_date: startDate, end_date: endDate } = config;
  if (startDate) {
    if (!endDate) return `Since ${formatLongDate(startDate)}`;
    const start = parseIsoDate(startDate);
    const end = parseIsoDate(endDate);
    if (start && end) {
      // The first candle lands mid-August, so it still opens a whole-year or whole-month window.
      const fromFirstCandle = startDate === FIRST_CANDLE_DATE;
      const wholeYears =
        (fromFirstCandle || (start.month === 1 && start.day === 1)) && end.month === 12 && end.day === 31;
      if (wholeYears && end.year >= start.year) {
        if (start.year === end.year) return start.year === 2017 ? "2017 (Aug–Dec)" : String(start.year);
        return `${start.year}–${end.year}`;
      }
      const startMonths = start.year * 12 + start.month;
      const endMonths = end.year * 12 + end.month;
      const wholeMonths = (fromFirstCandle || start.day === 1) && end.day === daysInMonthUTC(end.year, end.month);
      if (wholeMonths && endMonths >= startMonths) {
        if (startMonths === endMonths) return monthYear(start);
        if (start.year === end.year) return `${MONTH_LABELS[start.month - 1]}–${monthYear(end)}`;
        return `${monthYear(start)}–${monthYear(end)}`;
      }
      if (startDate === endDate) return formatLongDate(startDate);
      if (start.year === end.year) return `${monthDay(start)} – ${formatLongDate(endDate)}`;
    }
    return `${formatLongDate(startDate)} – ${formatLongDate(endDate)}`;
  }
  const preset = LOOKBACK_OPTIONS.find((o) => o.days === config.lookback_days);
  if (preset) return preset.days === 3650 ? "All history" : preset.label;
  return `Last ${config.lookback_days} days`;
}

export function exchangeLabel(value: string): string {
  const ex = EXCHANGES.find((e) => e.value === value);
  return ex ? `${ex.label} · ${ex.fee}% fee` : value;
}

export function errorMessage(err: unknown, fallback = "Something went wrong"): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}
