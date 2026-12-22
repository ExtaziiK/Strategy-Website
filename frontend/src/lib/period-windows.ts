import { FIRST_CANDLE_DATE } from "./types";

/**
 * Sliding backtest windows (years, months, weeks, days) in strictly UTC date math.
 *
 * Everything here works on plain "YYYY-MM-DD" strings and integer indices (epoch days, month
 * indices, Monday-based week indices), so the picker never disagrees with the engine because the
 * browser happens to sit in a different timezone. Local-timezone `Date` getters are never used.
 */

const MS_PER_DAY = 86_400_000;
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

const pad2 = (n: number) => String(n).padStart(2, "0");

/** Today in UTC, as "YYYY-MM-DD". */
export function todayUTC(now = new Date()): string {
  return now.toISOString().slice(0, 10);
}

/** Days in a month; `month` is 1–12. */
export function daysInMonthUTC(year: number, month: number): number {
  // Day 0 of the next month is the last day of this one.
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/** Strictly parse "YYYY-MM-DD", rejecting impossible dates like "2025-02-29" or "2025-13-01". */
export function parseIsoDate(iso: string | null | undefined): { year: number; month: number; day: number } | null {
  if (!iso) return null;
  const match = ISO_DATE_RE.exec(iso);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12) return null;
  if (day < 1 || day > daysInMonthUTC(year, month)) return null;
  return { year, month, day };
}

/** "YYYY-MM-DD" -> whole days since 1970-01-01 UTC; `null` for anything that is not a real date. */
export function isoToEpochDay(iso: string): number | null {
  const parts = parseIsoDate(iso);
  if (!parts) return null;
  return Math.round(Date.UTC(parts.year, parts.month - 1, parts.day) / MS_PER_DAY);
}

/** Whole days since 1970-01-01 UTC -> "YYYY-MM-DD". */
export function epochDayToIso(day: number): string {
  const d = new Date(Date.UTC(1970, 0, 1 + day));
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
}

/** The first candle Binance has for BTC/USDT, as an epoch day. */
export const FIRST_DAY_EPOCH = isoToEpochDay(FIRST_CANDLE_DATE)!;

export const MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;

// ── Years ─────────────────────────────────────────────────────────────────────

export const FIRST_YEAR = 2017;
export const YEAR_SPANS = [1, 2, 3, 4] as const;
export type YearSpan = (typeof YEAR_SPANS)[number];

export function currentYearUTC(now = new Date()): number {
  return now.getUTCFullYear();
}

/** Date range for a calendar-year window (e.g. 2024, 1Y -> 2024-01-01..2024-12-31). */
export function yearWindowDates(startYear: number, span: number): { start_date: string; end_date: string } {
  const endYear = startYear + span - 1;
  return {
    start_date: startYear <= FIRST_YEAR ? FIRST_CANDLE_DATE : `${startYear}-01-01`,
    end_date: `${endYear}-12-31`,
  };
}

/** Recognize a saved calendar-year window (1–4 full years) so the editor opens in Years mode. */
export function parseYearWindow(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  maxYear = currentYearUTC(),
): { startYear: number; span: YearSpan } | null {
  if (!startDate || !endDate) return null;
  const startMatch = /^(\d{4})-01-01$/.exec(startDate);
  const startYear = startDate === FIRST_CANDLE_DATE ? FIRST_YEAR : startMatch ? Number(startMatch[1]) : NaN;
  const endMatch = /^(\d{4})-12-31$/.exec(endDate);
  const endYear = endMatch ? Number(endMatch[1]) : NaN;
  if (!Number.isInteger(startYear) || !Number.isInteger(endYear)) return null;
  if (startYear < FIRST_YEAR || endYear > maxYear) return null;
  const span = endYear - startYear + 1;
  if (!(YEAR_SPANS as readonly number[]).includes(span)) return null;
  return { startYear, span: span as YearSpan };
}

/** Default start year for a span: latest year (or previous year during the first two weeks of Jan). */
export function defaultYearStart(span: YearSpan, now = new Date()): number {
  const yr = now.getUTCFullYear();
  const latestEnd = now.getUTCMonth() === 0 && now.getUTCDate() < 15 ? Math.max(FIRST_YEAR, yr - 1) : yr;
  return Math.max(FIRST_YEAR, latestEnd - span + 1);
}

// ── Months ────────────────────────────────────────────────────────────────────

/** `year * 12 + (month - 1)`, so a window can span the Dec/Jan boundary with plain arithmetic. */
export function yearMonthToIndex(year: number, month: number): number {
  return year * 12 + (month - 1);
}

export function monthIndexToYearMonth(index: number): { year: number; month: number } {
  return { year: Math.floor(index / 12), month: (index % 12) + 1 };
}

/** August 2017: the month the first candle falls in. */
export const FIRST_MONTH_INDEX = 2017 * 12 + 7;

export const MONTH_SPANS = [1, 2, 3, 6] as const;
export type MonthSpan = (typeof MONTH_SPANS)[number];

export function currentMonthIndexUTC(now = new Date()): number {
  return yearMonthToIndex(now.getUTCFullYear(), now.getUTCMonth() + 1);
}

/** Date range for a calendar-month window (e.g. Oct 2026, 3M -> 2026-10-01..2026-12-31). */
export function monthWindowDates(startMonthIndex: number, span: number): { start_date: string; end_date: string } {
  const { year, month } = monthIndexToYearMonth(startMonthIndex);
  const end = monthIndexToYearMonth(startMonthIndex + span - 1);
  return {
    start_date: startMonthIndex <= FIRST_MONTH_INDEX ? FIRST_CANDLE_DATE : `${year}-${pad2(month)}-01`,
    end_date: `${end.year}-${pad2(end.month)}-${pad2(daysInMonthUTC(end.year, end.month))}`,
  };
}

/** Recognize a saved calendar-month window (1, 2, 3 or 6 full months). */
export function parseMonthWindow(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  maxMonthIndex = currentMonthIndexUTC(),
): { startMonthIndex: number; span: MonthSpan } | null {
  if (!startDate || !endDate) return null;
  let startMonthIndex: number;
  if (startDate === FIRST_CANDLE_DATE) {
    startMonthIndex = FIRST_MONTH_INDEX;
  } else {
    const start = parseIsoDate(startDate);
    if (!start || start.day !== 1) return null;
    startMonthIndex = yearMonthToIndex(start.year, start.month);
  }
  const end = parseIsoDate(endDate);
  if (!end || end.day !== daysInMonthUTC(end.year, end.month)) return null;
  const endMonthIndex = yearMonthToIndex(end.year, end.month);
  if (startMonthIndex < FIRST_MONTH_INDEX || endMonthIndex > maxMonthIndex) return null;
  const span = endMonthIndex - startMonthIndex + 1;
  if (!(MONTH_SPANS as readonly number[]).includes(span)) return null;
  return { startMonthIndex, span: span as MonthSpan };
}

/** Default start month for a span: the window ending with the latest month that has any data. */
export function defaultMonthStart(span: MonthSpan, now = new Date()): number {
  const cur = currentMonthIndexUTC(now);
  // On the 1st the current month is still empty, so end on the month before it.
  const latestEnd = now.getUTCDate() === 1 ? Math.max(FIRST_MONTH_INDEX, cur - 1) : cur;
  return Math.max(FIRST_MONTH_INDEX, latestEnd - span + 1);
}

// ── Weeks (Monday–Sunday UTC, matching Binance weekly candles) ─────────────────

/** 1970-01-05, the first Monday of the epoch; Binance anchors its weekly candles the same way. */
export const WEEK_ORIGIN_DAY = 4;

export const WEEK_SPANS = [1, 2, 4, 8] as const;
export type WeekSpan = (typeof WEEK_SPANS)[number];

export function epochDayToWeekIndex(day: number): number {
  return Math.floor((day - WEEK_ORIGIN_DAY) / 7);
}

export function weekIndexToMondayEpoch(weekIndex: number): number {
  return WEEK_ORIGIN_DAY + weekIndex * 7;
}

/** The week of the first candle: the Monday of 2017-08-14. */
export const FIRST_WEEK_INDEX = epochDayToWeekIndex(FIRST_DAY_EPOCH);

export function currentWeekIndexUTC(now = new Date()): number {
  return epochDayToWeekIndex(currentDayEpochUTC(now));
}

/** Date range for a Monday-aligned week window, clamped to the first candle. */
export function weekWindowDates(startWeekIndex: number, span: number): { start_date: string; end_date: string } {
  const mon = weekIndexToMondayEpoch(startWeekIndex);
  const sun = mon + span * 7 - 1;
  return {
    start_date: mon < FIRST_DAY_EPOCH ? FIRST_CANDLE_DATE : epochDayToIso(mon),
    end_date: epochDayToIso(sun),
  };
}

/** Recognize a saved Monday–Sunday window (1, 2, 4 or 8 whole weeks). */
export function parseWeekWindow(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  maxWeekIndex = currentWeekIndexUTC(),
): { startWeekIndex: number; span: WeekSpan } | null {
  if (!startDate || !endDate) return null;
  let startWeekIndex: number;
  if (startDate === FIRST_CANDLE_DATE) {
    startWeekIndex = FIRST_WEEK_INDEX;
  } else {
    const startEpoch = isoToEpochDay(startDate);
    if (startEpoch === null) return null;
    if ((((startEpoch - WEEK_ORIGIN_DAY) % 7) + 7) % 7 !== 0) return null;
    startWeekIndex = epochDayToWeekIndex(startEpoch);
  }
  const endEpoch = isoToEpochDay(endDate);
  if (endEpoch === null) return null;
  const days = endEpoch - weekIndexToMondayEpoch(startWeekIndex) + 1;
  const span = WEEK_SPANS.find((w) => w * 7 === days);
  if (span === undefined) return null;
  if (startWeekIndex < FIRST_WEEK_INDEX || startWeekIndex + span - 1 > maxWeekIndex) return null;
  return { startWeekIndex, span };
}

/** Default start week for a span: the window ending with the week in progress. */
export function defaultWeekStart(span: WeekSpan, now = new Date()): number {
  return Math.max(FIRST_WEEK_INDEX, currentWeekIndexUTC(now) - span + 1);
}

/** ISO 8601 week number of a Monday, taken from the Thursday in the same week. */
export function isoWeekNumber(mondayEpochDay: number): { isoYear: number; week: number } {
  const thursday = mondayEpochDay + 3;
  const isoYear = Number(epochDayToIso(thursday).slice(0, 4));
  const jan1 = isoToEpochDay(`${isoYear}-01-01`)!;
  return { isoYear, week: Math.floor((thursday - jan1) / 7) + 1 };
}

export type Quarter = 1 | 2 | 3 | 4;

export interface WeekButtonItem {
  weekIndex: number;
  mondayEpoch: number;
  sundayEpoch: number;
  mondayIso: string;
  sundayIso: string;
  isoWeek: number;
  /** "Dec 21": the Monday the week starts on. */
  label: string;
}

export function quarterOfEpochDay(epochDay: number): { year: number; quarter: Quarter } {
  const { year, month } = parseIsoDate(epochDayToIso(epochDay))!;
  return { year, quarter: (Math.floor((month - 1) / 3) + 1) as Quarter };
}

/**
 * Every Monday whose own date falls in `(year, quarter)`, chronologically.
 * Grouping by the Monday (not the ISO week) means each week belongs to exactly one quarter.
 */
export function weeksInQuarter(year: number, quarter: Quarter): WeekButtonItem[] {
  const firstMonth = (quarter - 1) * 3 + 1;
  const lastMonth = quarter * 3;
  const from = isoToEpochDay(`${year}-${pad2(firstMonth)}-01`)!;
  const to = isoToEpochDay(`${year}-${pad2(lastMonth)}-${pad2(daysInMonthUTC(year, lastMonth))}`)!;
  const items: WeekButtonItem[] = [];
  for (let weekIndex = Math.ceil((from - WEEK_ORIGIN_DAY) / 7); ; weekIndex += 1) {
    const mondayEpoch = weekIndexToMondayEpoch(weekIndex);
    if (mondayEpoch > to) break;
    const mondayIso = epochDayToIso(mondayEpoch);
    items.push({
      weekIndex,
      mondayEpoch,
      sundayEpoch: mondayEpoch + 6,
      mondayIso,
      sundayIso: epochDayToIso(mondayEpoch + 6),
      isoWeek: isoWeekNumber(mondayEpoch).week,
      label: `${MONTH_LABELS[Number(mondayIso.slice(5, 7)) - 1]} ${Number(mondayIso.slice(8, 10))}`,
    });
  }
  return items;
}

// ── Days ──────────────────────────────────────────────────────────────────────

export const DAY_SPANS = [1, 3, 7, 14] as const;
export type DaySpan = (typeof DAY_SPANS)[number];

export function currentDayEpochUTC(now = new Date()): number {
  return isoToEpochDay(todayUTC(now))!;
}

/** Date range for a day window, clamped to the first candle. */
export function dayWindowDates(startDayEpoch: number, span: number): { start_date: string; end_date: string } {
  const clampedStart = Math.max(FIRST_DAY_EPOCH, startDayEpoch);
  return {
    start_date: epochDayToIso(clampedStart),
    end_date: epochDayToIso(clampedStart + span - 1),
  };
}

/** Recognize a saved day window (1, 3, 7 or 14 days). */
export function parseDayWindow(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  maxDayEpoch = currentDayEpochUTC(),
): { startDayEpoch: number; span: DaySpan } | null {
  if (!startDate || !endDate) return null;
  const startDayEpoch = isoToEpochDay(startDate);
  const end = isoToEpochDay(endDate);
  if (startDayEpoch === null || end === null) return null;
  if (startDayEpoch < FIRST_DAY_EPOCH || end > maxDayEpoch) return null;
  const span = end - startDayEpoch + 1;
  if (!(DAY_SPANS as readonly number[]).includes(span)) return null;
  return { startDayEpoch, span: span as DaySpan };
}

/** Default start day for a span: the window ending today. */
export function defaultDayStart(span: DaySpan, now = new Date()): number {
  return Math.max(FIRST_DAY_EPOCH, currentDayEpochUTC(now) - span + 1);
}

export interface CalendarDayCell {
  day: number;
  epochDay: number;
  iso: string;
}

/** A Monday-first month grid; `leadingBlanks` is 0 when the 1st is a Monday and 6 when it is a Sunday. */
export function calendarMonthGrid(year: number, month: number): { leadingBlanks: number; days: CalendarDayCell[] } {
  const first = isoToEpochDay(`${year}-${pad2(month)}-01`)!;
  const total = daysInMonthUTC(year, month);
  const days: CalendarDayCell[] = [];
  for (let day = 1; day <= total; day += 1) {
    const epochDay = first + day - 1;
    days.push({ day, epochDay, iso: epochDayToIso(epochDay) });
  }
  return { leadingBlanks: (((first - WEEK_ORIGIN_DAY) % 7) + 7) % 7, days };
}

// ── Mode detection ────────────────────────────────────────────────────────────

export type PeriodMode = "lookback" | "years" | "months" | "weeks" | "days" | "custom";

/**
 * Which picker a saved date range reopens in.
 * Checked widest-first, so a Monday-aligned 7-day range reads as one week rather than seven days.
 */
export function detectPeriodMode(
  startDate: string | null | undefined,
  endDate: string | null | undefined,
  now = new Date(),
): PeriodMode {
  if (!startDate) return "lookback";
  if (parseYearWindow(startDate, endDate, currentYearUTC(now))) return "years";
  if (parseMonthWindow(startDate, endDate, currentMonthIndexUTC(now))) return "months";
  if (parseWeekWindow(startDate, endDate, currentWeekIndexUTC(now))) return "weeks";
  if (parseDayWindow(startDate, endDate, currentDayEpochUTC(now))) return "days";
  return "custom";
}
