import assert from "node:assert/strict";
import test from "node:test";
import { periodLabel } from "./format";
import {
  DAY_SPANS,
  FIRST_DAY_EPOCH,
  FIRST_MONTH_INDEX,
  FIRST_WEEK_INDEX,
  FIRST_YEAR,
  MONTH_SPANS,
  WEEK_ORIGIN_DAY,
  WEEK_SPANS,
  YEAR_SPANS,
  calendarMonthGrid,
  currentDayEpochUTC,
  currentMonthIndexUTC,
  currentWeekIndexUTC,
  currentYearUTC,
  dayWindowDates,
  daysInMonthUTC,
  defaultDayStart,
  defaultMonthStart,
  defaultWeekStart,
  defaultYearStart,
  detectPeriodMode,
  epochDayToIso,
  epochDayToWeekIndex,
  isoToEpochDay,
  isoWeekNumber,
  monthIndexToYearMonth,
  monthWindowDates,
  parseDayWindow,
  parseIsoDate,
  parseMonthWindow,
  parseWeekWindow,
  parseYearWindow,
  quarterOfEpochDay,
  todayUTC,
  weekIndexToMondayEpoch,
  weekWindowDates,
  weeksInQuarter,
  yearMonthToIndex,
  yearWindowDates,
  type Quarter,
} from "./period-windows";

const FIRST_CANDLE_DATE = "2017-08-17";
/** A Tuesday, mid-week and mid-month, so no "today is a boundary" case hides a bug. */
const NOW = new Date("2026-12-22T11:30:00Z");

// ── UTC date utilities ────────────────────────────────────────────────────────

test("todayUTC takes the UTC day, not the local one", () => {
  assert.equal(todayUTC(NOW), "2026-12-22");
  // 23:30 UTC on the 21st is already the 22nd in parts of Asia and still the 21st in the US.
  assert.equal(todayUTC(new Date("2026-12-21T23:30:00Z")), "2026-12-21");
  assert.equal(todayUTC(new Date("2026-12-22T00:00:00Z")), "2026-12-22");
});

test("daysInMonthUTC covers leap years and century rules", () => {
  assert.equal(daysInMonthUTC(2025, 2), 28);
  assert.equal(daysInMonthUTC(2024, 2), 29);
  assert.equal(daysInMonthUTC(2000, 2), 29);
  assert.equal(daysInMonthUTC(1900, 2), 28);
  assert.equal(daysInMonthUTC(2026, 1), 31);
  assert.equal(daysInMonthUTC(2026, 4), 30);
  assert.equal(daysInMonthUTC(2026, 12), 31);
});

test("parseIsoDate rejects malformed and impossible dates", () => {
  assert.deepEqual(parseIsoDate("2026-12-22"), { year: 2026, month: 12, day: 22 });
  assert.equal(parseIsoDate("2025-02-29"), null);
  assert.deepEqual(parseIsoDate("2024-02-29"), { year: 2024, month: 2, day: 29 });
  assert.equal(parseIsoDate("2025-13-01"), null);
  assert.equal(parseIsoDate("2025-00-10"), null);
  assert.equal(parseIsoDate("2025-04-31"), null);
  assert.equal(parseIsoDate("2025-1-01"), null);
  assert.equal(parseIsoDate("2025-01-01T00:00:00Z"), null);
  assert.equal(parseIsoDate(""), null);
  assert.equal(parseIsoDate(null), null);
  assert.equal(parseIsoDate(undefined), null);
});

test("isoToEpochDay and epochDayToIso round-trip", () => {
  assert.equal(isoToEpochDay("1970-01-01"), 0);
  assert.equal(isoToEpochDay("1970-01-05"), WEEK_ORIGIN_DAY);
  assert.equal(isoToEpochDay(FIRST_CANDLE_DATE), 17395);
  assert.equal(isoToEpochDay("2026-12-22"), 20809);
  assert.equal(isoToEpochDay("2025-02-29"), null);
  assert.equal(isoToEpochDay("nonsense"), null);
  assert.equal(epochDayToIso(0), "1970-01-01");
  assert.equal(epochDayToIso(17395), FIRST_CANDLE_DATE);
  for (const iso of ["2017-08-17", "2020-02-29", "2024-12-31", "2026-01-01", "2026-12-22"]) {
    assert.equal(epochDayToIso(isoToEpochDay(iso)!), iso);
  }
});

test("FIRST_DAY_EPOCH is the first Binance candle", () => {
  assert.equal(epochDayToIso(FIRST_DAY_EPOCH), FIRST_CANDLE_DATE);
});

// ── Years ─────────────────────────────────────────────────────────────────────

test("yearWindowDates clamps the first year to the first candle", () => {
  assert.deepEqual(yearWindowDates(2024, 1), { start_date: "2024-01-01", end_date: "2024-12-31" });
  assert.deepEqual(yearWindowDates(2024, 3), { start_date: "2024-01-01", end_date: "2026-12-31" });
  assert.deepEqual(yearWindowDates(2017, 1), { start_date: FIRST_CANDLE_DATE, end_date: "2017-12-31" });
});

test("parseYearWindow round-trips every span and rejects the rest", () => {
  for (const span of YEAR_SPANS) {
    const { start_date, end_date } = yearWindowDates(2020, span);
    assert.deepEqual(parseYearWindow(start_date, end_date, 2026), { startYear: 2020, span });
  }
  const first = yearWindowDates(2017, 2);
  assert.deepEqual(parseYearWindow(first.start_date, first.end_date, 2026), { startYear: 2017, span: 2 });
  assert.equal(parseYearWindow("2020-01-01", "2024-12-31", 2026), null, "5Y is not a span");
  assert.equal(parseYearWindow("2020-02-01", "2020-12-31", 2026), null, "must start on Jan 1");
  assert.equal(parseYearWindow("2020-01-01", "2020-12-30", 2026), null, "must end on Dec 31");
  assert.equal(parseYearWindow("2016-01-01", "2016-12-31", 2026), null, "before the first candle");
  assert.equal(parseYearWindow("2027-01-01", "2027-12-31", 2026), null, "after today");
  assert.equal(parseYearWindow(null, "2020-12-31", 2026), null);
  assert.equal(parseYearWindow("2020-01-01", null, 2026), null);
});

test("defaultYearStart backs off during the first half of January", () => {
  assert.equal(defaultYearStart(1, NOW), 2026);
  assert.equal(defaultYearStart(4, NOW), 2023);
  assert.equal(defaultYearStart(1, new Date("2026-01-03T00:00:00Z")), 2025);
  assert.equal(defaultYearStart(1, new Date("2026-01-20T00:00:00Z")), 2026);
  assert.equal(defaultYearStart(4, new Date("2018-01-02T00:00:00Z")), FIRST_YEAR);
});

// ── Months ────────────────────────────────────────────────────────────────────

test("month indices are reversible and start at Aug 2017", () => {
  assert.equal(yearMonthToIndex(2017, 8), FIRST_MONTH_INDEX);
  assert.deepEqual(monthIndexToYearMonth(FIRST_MONTH_INDEX), { year: 2017, month: 8 });
  assert.deepEqual(monthIndexToYearMonth(yearMonthToIndex(2026, 12)), { year: 2026, month: 12 });
  assert.deepEqual(monthIndexToYearMonth(yearMonthToIndex(2026, 1)), { year: 2026, month: 1 });
  // One step past December rolls into the next January.
  assert.deepEqual(monthIndexToYearMonth(yearMonthToIndex(2025, 12) + 1), { year: 2026, month: 1 });
  assert.equal(currentMonthIndexUTC(NOW), yearMonthToIndex(2026, 12));
});

test("monthWindowDates ends on the last calendar day", () => {
  assert.deepEqual(monthWindowDates(yearMonthToIndex(2026, 12), 1), {
    start_date: "2026-12-01",
    end_date: "2026-12-31",
  });
  assert.deepEqual(monthWindowDates(yearMonthToIndex(2026, 2), 1), {
    start_date: "2026-02-01",
    end_date: "2026-02-28",
  });
  assert.deepEqual(monthWindowDates(yearMonthToIndex(2024, 1), 2), {
    start_date: "2024-01-01",
    end_date: "2024-02-29",
  });
  assert.deepEqual(monthWindowDates(yearMonthToIndex(2025, 11), 3), {
    start_date: "2025-11-01",
    end_date: "2026-01-31",
  });
  assert.deepEqual(monthWindowDates(FIRST_MONTH_INDEX, 1), {
    start_date: FIRST_CANDLE_DATE,
    end_date: "2017-08-31",
  });
});

test("parseMonthWindow round-trips every span and rejects the rest", () => {
  const max = yearMonthToIndex(2026, 12);
  for (const span of MONTH_SPANS) {
    const start = yearMonthToIndex(2025, 7);
    const { start_date, end_date } = monthWindowDates(start, span);
    assert.deepEqual(parseMonthWindow(start_date, end_date, max), { startMonthIndex: start, span });
  }
  const first = monthWindowDates(FIRST_MONTH_INDEX, 2);
  assert.deepEqual(parseMonthWindow(first.start_date, first.end_date, max), {
    startMonthIndex: FIRST_MONTH_INDEX,
    span: 2,
  });
  assert.equal(parseMonthWindow("2026-12-02", "2026-12-31", max), null, "must start on the 1st");
  assert.equal(parseMonthWindow("2026-12-01", "2026-12-30", max), null, "must end on the last day");
  assert.equal(parseMonthWindow("2026-02-01", "2026-02-29", max), null, "2026 is not a leap year");
  assert.equal(parseMonthWindow("2026-08-01", "2026-12-31", max), null, "5M is not a span");
  assert.equal(parseMonthWindow("2017-07-01", "2017-07-31", max), null, "before the first candle");
  assert.equal(parseMonthWindow("2027-01-01", "2027-01-31", max), null, "after today");
  assert.equal(parseMonthWindow("2026-12-31", "2026-12-01", max), null, "end before start");
});

test("defaultMonthStart ends on the latest month with data", () => {
  assert.equal(defaultMonthStart(1, NOW), yearMonthToIndex(2026, 12));
  assert.equal(defaultMonthStart(6, NOW), yearMonthToIndex(2026, 7));
  // On the 1st the current month has no candles yet, so end on the month before.
  assert.equal(defaultMonthStart(1, new Date("2026-12-01T06:00:00Z")), yearMonthToIndex(2026, 11));
  assert.equal(defaultMonthStart(3, new Date("2026-01-01T06:00:00Z")), yearMonthToIndex(2025, 10));
  assert.equal(defaultMonthStart(6, new Date("2017-09-10T00:00:00Z")), FIRST_MONTH_INDEX);
});

// ── Weeks ─────────────────────────────────────────────────────────────────────

test("week indices are Monday-aligned on the Binance weekly origin", () => {
  assert.equal(epochDayToIso(WEEK_ORIGIN_DAY), "1970-01-05");
  assert.equal(epochDayToWeekIndex(WEEK_ORIGIN_DAY), 0);
  assert.equal(weekIndexToMondayEpoch(0), WEEK_ORIGIN_DAY);
  assert.equal(epochDayToIso(weekIndexToMondayEpoch(FIRST_WEEK_INDEX)), "2017-08-14");
  // Every day of a week maps to the same index, and that week's Monday.
  for (const iso of ["2026-12-21", "2026-12-22", "2026-12-25", "2026-12-27"]) {
    const index = epochDayToWeekIndex(isoToEpochDay(iso)!);
    assert.equal(epochDayToIso(weekIndexToMondayEpoch(index)), "2026-12-21");
  }
  assert.equal(epochDayToWeekIndex(isoToEpochDay("2026-12-28")!), epochDayToWeekIndex(isoToEpochDay("2026-12-21")!) + 1);
  assert.equal(currentWeekIndexUTC(NOW), epochDayToWeekIndex(isoToEpochDay("2026-12-21")!));
});

test("weekWindowDates runs Monday to Sunday", () => {
  const dec21 = epochDayToWeekIndex(isoToEpochDay("2026-12-21")!);
  assert.deepEqual(weekWindowDates(dec21, 1), { start_date: "2026-12-21", end_date: "2026-12-27" });
  assert.deepEqual(weekWindowDates(dec21, 2), { start_date: "2026-12-21", end_date: "2027-01-03" });
  assert.deepEqual(weekWindowDates(dec21, 8), { start_date: "2026-12-21", end_date: "2027-02-14" });
  // The first week starts before the first candle, so the start is clamped.
  assert.deepEqual(weekWindowDates(FIRST_WEEK_INDEX, 1), { start_date: FIRST_CANDLE_DATE, end_date: "2017-08-20" });
});

test("parseWeekWindow round-trips every span and rejects the rest", () => {
  const max = currentWeekIndexUTC(NOW);
  const start = epochDayToWeekIndex(isoToEpochDay("2026-10-05")!);
  for (const span of WEEK_SPANS) {
    const { start_date, end_date } = weekWindowDates(start, span);
    assert.deepEqual(parseWeekWindow(start_date, end_date, max), { startWeekIndex: start, span });
  }
  const first = weekWindowDates(FIRST_WEEK_INDEX, 2);
  assert.deepEqual(parseWeekWindow(first.start_date, first.end_date, max), {
    startWeekIndex: FIRST_WEEK_INDEX,
    span: 2,
  });
  assert.equal(parseWeekWindow("2026-12-22", "2026-12-28", max), null, "must start on a Monday");
  assert.equal(parseWeekWindow("2026-12-21", "2026-12-26", max), null, "must end on a Sunday");
  assert.equal(parseWeekWindow("2026-12-21", "2027-01-10", max), null, "3W is not a span");
  assert.equal(parseWeekWindow("2017-08-07", "2017-08-13", max), null, "before the first candle");
  assert.equal(parseWeekWindow("2026-12-28", "2027-01-03", max), null, "after the current week");
  assert.equal(parseWeekWindow("2026-12-21", "2026-02-29", max), null, "impossible end date");
});

test("defaultWeekStart ends with the week in progress", () => {
  const current = currentWeekIndexUTC(NOW);
  assert.equal(defaultWeekStart(1, NOW), current);
  assert.equal(defaultWeekStart(8, NOW), current - 7);
  assert.equal(defaultWeekStart(8, new Date("2017-09-01T00:00:00Z")), FIRST_WEEK_INDEX);
});

test("isoWeekNumber matches ISO 8601, including year boundaries", () => {
  const week = (iso: string) => isoWeekNumber(isoToEpochDay(iso)!);
  assert.deepEqual(week("2017-08-14"), { isoYear: 2017, week: 33 });
  assert.deepEqual(week("2026-12-21"), { isoYear: 2026, week: 52 });
  assert.deepEqual(week("2021-01-04"), { isoYear: 2021, week: 1 });
  // 2020 is a 53-week ISO year; the Monday of 2025-12-29 already belongs to ISO 2026.
  assert.deepEqual(week("2020-12-28"), { isoYear: 2020, week: 53 });
  assert.deepEqual(week("2025-12-29"), { isoYear: 2026, week: 1 });
  assert.deepEqual(week("2026-01-05"), { isoYear: 2026, week: 2 });
});

test("quarterOfEpochDay splits the year into three-month blocks", () => {
  const quarter = (iso: string) => quarterOfEpochDay(isoToEpochDay(iso)!);
  assert.deepEqual(quarter("2026-01-01"), { year: 2026, quarter: 1 });
  assert.deepEqual(quarter("2026-03-31"), { year: 2026, quarter: 1 });
  assert.deepEqual(quarter("2026-04-01"), { year: 2026, quarter: 2 });
  assert.deepEqual(quarter("2026-09-30"), { year: 2026, quarter: 3 });
  assert.deepEqual(quarter("2026-10-01"), { year: 2026, quarter: 4 });
  assert.deepEqual(quarter("2017-08-14"), { year: 2017, quarter: 3 });
});

test("weeksInQuarter partitions every Monday into exactly one quarter", () => {
  const q4 = weeksInQuarter(2026, 4);
  assert.equal(q4[0].mondayIso, "2026-10-05");
  assert.equal(q4[q4.length - 1].mondayIso, "2026-12-28");
  assert.deepEqual(
    q4.map((item) => item.label).slice(0, 3),
    ["Oct 5", "Oct 12", "Oct 19"],
  );
  for (const item of q4) {
    assert.equal(item.sundayEpoch - item.mondayEpoch, 6);
    assert.equal(epochDayToIso(item.mondayEpoch), item.mondayIso);
    assert.equal(epochDayToIso(item.sundayEpoch), item.sundayIso);
    assert.equal(item.weekIndex, epochDayToWeekIndex(item.mondayEpoch));
    assert.deepEqual(quarterOfEpochDay(item.mondayEpoch), { year: 2026, quarter: 4 });
  }
  // Across 2017-2026 every Monday appears once and only once, in order.
  const seen: number[] = [];
  for (let year = 2017; year <= 2026; year += 1) {
    for (const quarter of [1, 2, 3, 4] as Quarter[]) {
      for (const item of weeksInQuarter(year, quarter)) seen.push(item.weekIndex);
    }
  }
  assert.equal(new Set(seen).size, seen.length, "no Monday is listed twice");
  assert.deepEqual(seen, [...seen].sort((a, b) => a - b), "Mondays come out in order");
  assert.deepEqual(
    seen,
    Array.from({ length: seen.length }, (_, i) => seen[0] + i),
    "no Monday is skipped between quarters",
  );
});

// ── Days ──────────────────────────────────────────────────────────────────────

test("dayWindowDates clamps the start to the first candle", () => {
  const dec22 = isoToEpochDay("2026-12-22")!;
  assert.deepEqual(dayWindowDates(dec22, 1), { start_date: "2026-12-22", end_date: "2026-12-22" });
  assert.deepEqual(dayWindowDates(dec22, 14), { start_date: "2026-12-22", end_date: "2027-01-04" });
  assert.deepEqual(dayWindowDates(FIRST_DAY_EPOCH - 5, 3), { start_date: FIRST_CANDLE_DATE, end_date: "2017-08-19" });
});

test("parseDayWindow round-trips every span and rejects the rest", () => {
  const max = currentDayEpochUTC(NOW);
  const start = isoToEpochDay("2026-12-01")!;
  for (const span of DAY_SPANS) {
    const { start_date, end_date } = dayWindowDates(start, span);
    assert.deepEqual(parseDayWindow(start_date, end_date, max), { startDayEpoch: start, span });
  }
  assert.deepEqual(parseDayWindow(FIRST_CANDLE_DATE, "2017-08-17", max), {
    startDayEpoch: FIRST_DAY_EPOCH,
    span: 1,
  });
  assert.equal(parseDayWindow("2026-12-01", "2026-12-05", max), null, "5D is not a span");
  assert.equal(parseDayWindow("2017-08-16", "2017-08-16", max), null, "before the first candle");
  assert.equal(parseDayWindow("2026-12-23", "2026-12-23", max), null, "in the future");
  assert.equal(parseDayWindow("2026-12-22", "2026-12-21", max), null, "end before start");
  assert.equal(parseDayWindow("2026-12-22", "", max), null);
});

test("defaultDayStart ends today", () => {
  const today = currentDayEpochUTC(NOW);
  assert.equal(defaultDayStart(1, NOW), today);
  assert.equal(defaultDayStart(14, NOW), today - 13);
  assert.equal(defaultDayStart(14, new Date("2017-08-20T00:00:00Z")), FIRST_DAY_EPOCH);
});

test("calendarMonthGrid lays months out Monday-first", () => {
  const dec = calendarMonthGrid(2026, 12);
  assert.equal(dec.days.length, 31);
  assert.equal(dec.days[0].iso, "2026-12-01");
  assert.equal(dec.days[30].iso, "2026-12-31");
  // 2026-12-01 is a Tuesday, so one blank leads the grid.
  assert.equal(dec.leadingBlanks, 1);
  assert.equal(calendarMonthGrid(2027, 2).leadingBlanks, 0, "2027-02-01 is a Monday");
  assert.equal(calendarMonthGrid(2026, 3).leadingBlanks, 6, "2026-03-01 is a Sunday");
  assert.equal(calendarMonthGrid(2024, 2).days.length, 29);
  assert.equal(calendarMonthGrid(2026, 2).days.length, 28);
  for (const cell of dec.days) {
    assert.equal(cell.epochDay, isoToEpochDay(cell.iso));
    assert.equal(Number(cell.iso.slice(8)), cell.day);
  }
});

// ── Mode detection ────────────────────────────────────────────────────────────

test("detectPeriodMode reopens a saved range in the picker that made it", () => {
  const mode = (start: string | null, end: string | null) => detectPeriodMode(start, end, NOW);
  assert.equal(mode(null, null), "lookback");
  assert.equal(mode(null, "2026-12-31"), "lookback");
  assert.equal(mode("2026-01-01", "2026-12-31"), "years");
  assert.equal(mode(FIRST_CANDLE_DATE, "2017-12-31"), "years");
  assert.equal(mode("2026-10-01", "2026-12-31"), "months");
  assert.equal(mode(FIRST_CANDLE_DATE, "2017-08-31"), "months");
  assert.equal(mode("2026-12-21", "2026-12-27"), "weeks");
  assert.equal(mode("2026-11-30", "2026-12-27"), "weeks", "the week in progress may end in the future");
  assert.equal(mode("2026-12-07", "2027-01-03"), "custom", "but a window may not run past it");
  assert.equal(mode("2026-12-22", "2026-12-22"), "days");
  assert.equal(mode("2026-12-15", "2026-12-21"), "days", "7 days that are not Monday-aligned");
  assert.equal(mode("2026-12-22", null), "custom");
  assert.equal(mode("2026-05-04", "2026-09-09"), "custom");
  assert.equal(mode("2020-01-01", "2024-12-31"), "custom", "5 years is no window");
});

test("every window a picker can build is detected as its own mode", () => {
  for (const span of YEAR_SPANS) {
    const { start_date, end_date } = yearWindowDates(defaultYearStart(span, NOW), span);
    assert.equal(detectPeriodMode(start_date, end_date, NOW), "years", `${span}Y`);
  }
  for (const span of MONTH_SPANS) {
    const { start_date, end_date } = monthWindowDates(defaultMonthStart(span, NOW), span);
    assert.equal(detectPeriodMode(start_date, end_date, NOW), "months", `${span}M`);
  }
  for (const span of WEEK_SPANS) {
    const { start_date, end_date } = weekWindowDates(defaultWeekStart(span, NOW), span);
    assert.equal(detectPeriodMode(start_date, end_date, NOW), "weeks", `${span}W`);
  }
  for (const span of DAY_SPANS) {
    const start = defaultDayStart(span, NOW);
    const { start_date, end_date } = dayWindowDates(start, span);
    // A Monday-aligned 7D/14D window is the same range as 1W/2W, and reads as the wider one.
    const sameAsWeeks = span % 7 === 0 && (start - WEEK_ORIGIN_DAY) % 7 === 0;
    assert.equal(detectPeriodMode(start_date, end_date, NOW), sameAsWeeks ? "weeks" : "days", `${span}D`);
  }
  // Aligning the same 7-day window to a Monday does flip it to Weeks.
  const monday = weekIndexToMondayEpoch(defaultWeekStart(1, NOW));
  const aligned = dayWindowDates(monday, 7);
  assert.equal(detectPeriodMode(aligned.start_date, aligned.end_date, NOW), "weeks");
});

test("currentYearUTC follows UTC", () => {
  assert.equal(currentYearUTC(NOW), 2026);
  assert.equal(currentYearUTC(new Date("2026-12-31T23:59:59Z")), 2026);
  assert.equal(currentYearUTC(new Date("2027-01-01T00:00:00Z")), 2027);
});

// ── periodLabel ───────────────────────────────────────────────────────────────

test("periodLabel names whole-year windows", () => {
  const label = (start: string | null, end: string | null) =>
    periodLabel({ lookback_days: 365, start_date: start, end_date: end });
  assert.equal(label("2026-01-01", "2026-12-31"), "2026");
  assert.equal(label("2024-01-01", "2026-12-31"), "2024–2026");
  assert.equal(label(FIRST_CANDLE_DATE, "2017-12-31"), "2017 (Aug–Dec)");
  assert.equal(label(FIRST_CANDLE_DATE, "2018-12-31"), "2017–2018");
});

test("periodLabel names whole-month windows", () => {
  const label = (start: string, end: string) => periodLabel({ lookback_days: 365, start_date: start, end_date: end });
  assert.equal(label("2026-12-01", "2026-12-31"), "Dec 2026");
  assert.equal(label("2026-02-01", "2026-02-28"), "Feb 2026");
  assert.equal(label("2026-10-01", "2026-12-31"), "Oct–Dec 2026");
  assert.equal(label("2025-11-01", "2026-01-31"), "Nov 2025–Jan 2026");
  assert.equal(label(FIRST_CANDLE_DATE, "2017-08-31"), "Aug 2017");
  assert.equal(label(FIRST_CANDLE_DATE, "2017-09-30"), "Aug–Sep 2017");
});

test("periodLabel states a single day once", () => {
  const label = (start: string, end: string) => periodLabel({ lookback_days: 365, start_date: start, end_date: end });
  assert.equal(label("2026-12-22", "2026-12-22"), "Dec 22, 2026");
  assert.equal(label("2026-12-31", "2026-12-31"), "Dec 31, 2026");
  assert.equal(label("2026-12-01", "2026-12-01"), "Dec 1, 2026");
});

test("periodLabel states the year once in a same-year range", () => {
  const label = (start: string, end: string) => periodLabel({ lookback_days: 365, start_date: start, end_date: end });
  assert.equal(label("2026-12-14", "2026-12-20"), "Dec 14 – Dec 20, 2026");
  assert.equal(label("2026-12-28", "2027-01-03"), "Dec 28, 2026 – Jan 3, 2027");
  assert.equal(label("2026-05-04", "2026-09-09"), "May 4 – Sep 9, 2026");
});

test("periodLabel falls back to open ranges and lookbacks", () => {
  assert.equal(
    periodLabel({ lookback_days: 365, start_date: "2026-12-14", end_date: null }),
    "Since Dec 14, 2026",
  );
  assert.equal(periodLabel({ lookback_days: 365, start_date: null, end_date: null }), "Last year");
  assert.equal(periodLabel({ lookback_days: 3650, start_date: null, end_date: null }), "All history");
  assert.equal(periodLabel({ lookback_days: 42, start_date: null, end_date: null }), "Last 42 days");
  // Junk dates still produce something readable rather than throwing.
  assert.equal(periodLabel({ lookback_days: 365, start_date: "not-a-date", end_date: "2026-12-31" }), "not-a-date – Dec 31, 2026");
});
