import { EXCHANGES, LOOKBACK_OPTIONS, type StrategyConfig } from "./types";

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

/** BTC prices: whole dollars above $10k, cents below. */
export function formatPrice(value: number): string {
  return (Math.abs(value) >= 10_000 ? price0 : price2).format(value);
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

export function periodLabel(config: Pick<StrategyConfig, "lookback_days" | "start_date" | "end_date">): string {
  if (config.start_date) {
    if (config.end_date) {
      const startYear =
        config.start_date === "2017-08-17"
          ? 2017
          : /^(\d{4})-01-01$/.test(config.start_date)
            ? Number(config.start_date.slice(0, 4))
            : NaN;
      const endYear = /^(\d{4})-12-31$/.test(config.end_date) ? Number(config.end_date.slice(0, 4)) : NaN;
      if (Number.isInteger(startYear) && Number.isInteger(endYear) && endYear >= startYear) {
        if (startYear === endYear) return startYear === 2017 ? "2017 (Aug–Dec)" : String(startYear);
        return `${startYear}–${endYear}`;
      }
    }
    const start = formatLongDate(config.start_date);
    return config.end_date ? `${start} – ${formatLongDate(config.end_date)}` : `Since ${start}`;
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
