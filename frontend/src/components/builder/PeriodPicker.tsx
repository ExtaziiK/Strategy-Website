"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select, TextInput } from "@/components/ui/field";
import { Segmented } from "@/components/ui/segmented";
import { cn, formatLongDate } from "@/lib/format";
import {
  DAY_SPANS,
  FIRST_DAY_EPOCH,
  FIRST_MONTH_INDEX,
  FIRST_WEEK_INDEX,
  FIRST_YEAR,
  MONTH_LABELS,
  MONTH_SPANS,
  WEEK_SPANS,
  YEAR_SPANS,
  calendarMonthGrid,
  currentDayEpochUTC,
  currentMonthIndexUTC,
  currentWeekIndexUTC,
  currentYearUTC,
  dayWindowDates,
  defaultDayStart,
  defaultMonthStart,
  defaultWeekStart,
  defaultYearStart,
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
  type DaySpan,
  type MonthSpan,
  type PeriodMode,
  type Quarter,
  type WeekSpan,
  type YearSpan,
} from "@/lib/period-windows";
import { FIRST_CANDLE_DATE, LOOKBACK_OPTIONS } from "@/lib/types";

/** The part of a draft this picker owns; everything else is left untouched. */
export interface PeriodPatch {
  periodMode?: PeriodMode;
  lookback_days?: number;
  start_date?: string | null;
  end_date?: string | null;
}

const PERIOD_MODES: { value: PeriodMode; label: string }[] = [
  { value: "lookback", label: "Recent" },
  { value: "years", label: "Years" },
  { value: "months", label: "Months" },
  { value: "weeks", label: "Weeks" },
  { value: "days", label: "Days" },
  { value: "custom", label: "Dates" },
];

const QUARTERS: Quarter[] = [1, 2, 3, 4];
const WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(min, value), Math.max(min, max));

const shortYear = (year: number) => `'${String(year).slice(2)}`;

/** One cell of a year/month/week/day grid: unselected, inside the window, or the window's start. */
function cellClass(inWindow: boolean, isStart: boolean, extra?: string) {
  return cn(
    "rounded-md border transition-colors focus-visible:outline-2 focus-visible:outline-brand disabled:pointer-events-none disabled:opacity-35",
    inWindow
      ? isStart
        ? "border-brand bg-brand/25 font-semibold text-fg"
        : "border-brand/50 bg-brand/15 font-medium text-fg"
      : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
    extra,
  );
}

/** ← label → control that slides a window one unit at a time. */
function WindowStepper({
  unit,
  label,
  width,
  onPrev,
  onNext,
  prevDisabled,
  nextDisabled,
}: {
  unit: string;
  label: string;
  width: string;
  onPrev: () => void;
  onNext: () => void;
  prevDisabled: boolean;
  nextDisabled: boolean;
}) {
  return (
    <div className="flex items-center gap-1">
      <Button
        size="xs"
        variant="secondary"
        icon="arrowLeft"
        aria-label={`Slide window 1 ${unit} earlier`}
        title={`Previous ${unit}`}
        disabled={prevDisabled}
        onClick={onPrev}
      />
      <span className={cn("text-center text-xs font-semibold tabular-nums text-fg", width)}>{label}</span>
      <Button
        size="xs"
        variant="secondary"
        icon="arrowRight"
        aria-label={`Slide window 1 ${unit} later`}
        title={`Next ${unit}`}
        disabled={nextDisabled}
        onClick={onNext}
      />
    </div>
  );
}

/** The date range a panel resolves to, or the validation error that replaces it. */
function RangeSummary({ start, end, upToToday, error }: { start: string; end: string; upToToday: boolean; error?: string }) {
  const range = start === end ? formatLongDate(start) : `${formatLongDate(start)} – ${formatLongDate(end)}`;
  return (
    <p className={cn("text-xs", error ? "text-down" : "text-faint")}>
      {error ?? `${range}${upToToday ? " (up to today)" : ""}`}
    </p>
  );
}

/**
 * Browsing state that follows the window.
 *
 * The grid stays on the page the user navigated to, but any change to the window's start (sliding
 * it, loading a template) re-anchors it. Adjusting state during render instead of in an effect
 * means there is never a committed frame showing the wrong page.
 */
function useBrowseAnchor<T>(anchor: number, derive: (anchor: number) => T): [T, (value: T) => void] {
  const [state, setState] = useState(() => ({ anchor, value: derive(anchor) }));
  if (state.anchor !== anchor) setState({ anchor, value: derive(anchor) });
  const value = state.anchor === anchor ? state.value : derive(anchor);
  return [value, (next: T) => setState({ anchor, value: next })];
}

export function PeriodPicker({
  periodMode,
  lookbackDays,
  startDate,
  endDate,
  error,
  onChange,
}: {
  periodMode: PeriodMode;
  lookbackDays: number;
  startDate: string | null;
  endDate: string | null;
  error?: string;
  onChange: (patch: PeriodPatch) => void;
}) {
  const now = new Date();
  const today = todayUTC(now);
  const maxYear = currentYearUTC(now);
  const maxMonthIndex = currentMonthIndexUTC(now);
  const maxWeekIndex = currentWeekIndexUTC(now);
  const maxDayEpoch = currentDayEpochUTC(now);

  // Each panel reads the saved dates when they describe one of its windows, and falls back to a
  // sensible recent window when they do not (so switching modes always lands somewhere valid).
  const yearWin = parseYearWindow(startDate, endDate, maxYear) ?? {
    startYear: defaultYearStart(1, now),
    span: 1 as YearSpan,
  };
  const monthWin = parseMonthWindow(startDate, endDate, maxMonthIndex) ?? {
    startMonthIndex: defaultMonthStart(1, now),
    span: 1 as MonthSpan,
  };
  const weekWin = parseWeekWindow(startDate, endDate, maxWeekIndex) ?? {
    startWeekIndex: defaultWeekStart(1, now),
    span: 1 as WeekSpan,
  };
  const dayWin = parseDayWindow(startDate, endDate, maxDayEpoch) ?? {
    startDayEpoch: defaultDayStart(1, now),
    span: 1 as DaySpan,
  };

  const [browseYear, setBrowseYear] = useBrowseAnchor(
    monthWin.startMonthIndex,
    (anchor) => monthIndexToYearMonth(anchor).year,
  );
  const [browseQuarter, setBrowseQuarter] = useBrowseAnchor(weekWin.startWeekIndex, (anchor) =>
    quarterOfEpochDay(weekIndexToMondayEpoch(anchor)),
  );
  const [browseMonth, setBrowseMonth] = useBrowseAnchor(dayWin.startDayEpoch, (anchor) => {
    const parts = parseIsoDate(epochDayToIso(anchor))!;
    return yearMonthToIndex(parts.year, parts.month);
  });

  const setYearWindow = (startYear: number, span: YearSpan) => {
    onChange({ periodMode: "years", ...yearWindowDates(clamp(startYear, FIRST_YEAR, maxYear - span + 1), span) });
  };
  const setMonthWindow = (startMonthIndex: number, span: MonthSpan) => {
    const start = clamp(startMonthIndex, FIRST_MONTH_INDEX, maxMonthIndex - span + 1);
    onChange({ periodMode: "months", ...monthWindowDates(start, span) });
  };
  const setWeekWindow = (startWeekIndex: number, span: WeekSpan) => {
    const start = clamp(startWeekIndex, FIRST_WEEK_INDEX, maxWeekIndex - span + 1);
    onChange({ periodMode: "weeks", ...weekWindowDates(start, span) });
  };
  const setDayWindow = (startDayEpoch: number, span: DaySpan) => {
    const start = clamp(startDayEpoch, FIRST_DAY_EPOCH, maxDayEpoch - span + 1);
    onChange({ periodMode: "days", ...dayWindowDates(start, span) });
  };

  /** Switching mode keeps the current range when it already fits, else anchors near it. */
  const changePeriodMode = (next: PeriodMode) => {
    const parts = parseIsoDate(startDate);
    const startEpoch = startDate ? isoToEpochDay(startDate) : null;
    if (next === "years") {
      if (parseYearWindow(startDate, endDate, maxYear)) onChange({ periodMode: next });
      else setYearWindow(parts ? clamp(parts.year, FIRST_YEAR, maxYear) : defaultYearStart(1, now), 1);
    } else if (next === "months") {
      if (parseMonthWindow(startDate, endDate, maxMonthIndex)) onChange({ periodMode: next });
      else {
        const anchor = parts
          ? clamp(yearMonthToIndex(parts.year, parts.month), FIRST_MONTH_INDEX, maxMonthIndex)
          : defaultMonthStart(1, now);
        setMonthWindow(anchor, 1);
      }
    } else if (next === "weeks") {
      if (parseWeekWindow(startDate, endDate, maxWeekIndex)) onChange({ periodMode: next });
      else {
        const anchor =
          startEpoch === null
            ? defaultWeekStart(1, now)
            : clamp(epochDayToWeekIndex(startEpoch), FIRST_WEEK_INDEX, maxWeekIndex);
        setWeekWindow(anchor, 1);
      }
    } else if (next === "days") {
      if (parseDayWindow(startDate, endDate, maxDayEpoch)) onChange({ periodMode: next });
      else setDayWindow(startEpoch === null ? defaultDayStart(1, now) : clamp(startEpoch, FIRST_DAY_EPOCH, maxDayEpoch), 1);
    } else {
      onChange({ periodMode: next });
    }
  };

  const years = Array.from({ length: maxYear - FIRST_YEAR + 1 }, (_, i) => FIRST_YEAR + i);
  const lookbackKnown = LOOKBACK_OPTIONS.some((o) => o.days === lookbackDays);

  return (
    <div className="space-y-2.5">
      <Segmented
        label="Period type"
        value={periodMode}
        onChange={changePeriodMode}
        options={PERIOD_MODES}
        className="w-full [&>button]:flex-1 [&>button]:justify-center [&>button]:px-1 [&>button]:text-[11px]"
      />

      {periodMode === "lookback" && (
        <Select
          aria-label="Lookback period"
          value={lookbackDays}
          onChange={(e) => onChange({ lookback_days: Number(e.target.value) })}
        >
          {!lookbackKnown && <option value={lookbackDays}>Last {lookbackDays} days</option>}
          {LOOKBACK_OPTIONS.map((o) => (
            <option key={o.days} value={o.days}>
              {o.label}
            </option>
          ))}
        </Select>
      )}

      {periodMode === "years" && <YearsPanel {...{ yearWin, years, maxYear, today, setYearWindow, error }} />}

      {periodMode === "months" && (
        <MonthsPanel
          {...{ monthWin, years, maxYear, maxMonthIndex, today, browseYear, setBrowseYear, setMonthWindow, error }}
        />
      )}

      {periodMode === "weeks" && (
        <WeeksPanel {...{ weekWin, years, maxWeekIndex, today, browseQuarter, setBrowseQuarter, setWeekWindow, error }} />
      )}

      {periodMode === "days" && (
        <DaysPanel
          {...{ dayWin, years, maxMonthIndex, maxDayEpoch, today, browseMonth, setBrowseMonth, setDayWindow, error }}
        />
      )}

      {periodMode === "custom" && (
        <div>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Start">
              <TextInput
                type="date"
                min={FIRST_CANDLE_DATE}
                max={today}
                value={startDate ?? ""}
                onChange={(e) => onChange({ start_date: e.target.value || null })}
                aria-invalid={error ? true : undefined}
              />
            </Field>
            <Field label="End (inclusive)">
              <TextInput
                type="date"
                min={startDate ?? FIRST_CANDLE_DATE}
                max={today}
                value={endDate ?? ""}
                onChange={(e) => onChange({ end_date: e.target.value || null })}
              />
            </Field>
          </div>
          <p className={cn("mt-1.5 text-xs", error ? "text-down" : "text-faint")}>
            {error ?? "Leave the end empty to run up to now. Data starts Aug 17, 2017."}
          </p>
        </div>
      )}
    </div>
  );
}

// ── Years ─────────────────────────────────────────────────────────────────────

function YearsPanel({
  yearWin,
  years,
  maxYear,
  today,
  setYearWindow,
  error,
}: {
  yearWin: { startYear: number; span: YearSpan };
  years: number[];
  maxYear: number;
  today: string;
  setYearWindow: (startYear: number, span: YearSpan) => void;
  error?: string;
}) {
  const endYear = yearWin.startYear + yearWin.span - 1;
  const range = yearWindowDates(yearWin.startYear, yearWin.span);
  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <Segmented
          label="Window size in years"
          value={String(yearWin.span)}
          onChange={(v) => setYearWindow(yearWin.startYear, Number(v) as YearSpan)}
          options={YEAR_SPANS.map((span) => ({ value: String(span), label: `${span}Y` }))}
        />
        <WindowStepper
          unit="year"
          width="min-w-[4.5rem]"
          label={yearWin.span === 1 ? String(yearWin.startYear) : `${yearWin.startYear}–${endYear}`}
          prevDisabled={yearWin.startYear <= FIRST_YEAR}
          nextDisabled={endYear >= maxYear}
          onPrev={() => setYearWindow(yearWin.startYear - 1, yearWin.span)}
          onNext={() => setYearWindow(yearWin.startYear + 1, yearWin.span)}
        />
      </div>
      <div className="grid grid-cols-5 gap-1" role="group" aria-label="Select starting year">
        {years.map((year) => {
          const inWindow = year >= yearWin.startYear && year <= endYear;
          return (
            <button
              key={year}
              type="button"
              aria-pressed={inWindow}
              onClick={() => setYearWindow(year, yearWin.span)}
              className={cellClass(inWindow, year === yearWin.startYear, "h-7 text-xs tabular-nums")}
            >
              {year}
            </button>
          );
        })}
      </div>
      <RangeSummary start={range.start_date} end={range.end_date} upToToday={range.end_date > today} error={error} />
    </div>
  );
}

// ── Months ────────────────────────────────────────────────────────────────────

function monthRangeLabel(startMonthIndex: number, span: number): string {
  const start = monthIndexToYearMonth(startMonthIndex);
  const end = monthIndexToYearMonth(startMonthIndex + span - 1);
  if (span === 1) return `${MONTH_LABELS[start.month - 1]} ${start.year}`;
  if (start.year === end.year) return `${MONTH_LABELS[start.month - 1]}–${MONTH_LABELS[end.month - 1]} ${start.year}`;
  return `${MONTH_LABELS[start.month - 1]} ${shortYear(start.year)}–${MONTH_LABELS[end.month - 1]} ${shortYear(end.year)}`;
}

function MonthsPanel({
  monthWin,
  years,
  maxYear,
  maxMonthIndex,
  today,
  browseYear,
  setBrowseYear,
  setMonthWindow,
  error,
}: {
  monthWin: { startMonthIndex: number; span: MonthSpan };
  years: number[];
  maxYear: number;
  maxMonthIndex: number;
  today: string;
  browseYear: number;
  setBrowseYear: (year: number) => void;
  setMonthWindow: (startMonthIndex: number, span: MonthSpan) => void;
  error?: string;
}) {
  const endMonthIndex = monthWin.startMonthIndex + monthWin.span - 1;
  const range = monthWindowDates(monthWin.startMonthIndex, monthWin.span);
  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <Segmented
          label="Window size in months"
          value={String(monthWin.span)}
          onChange={(v) => setMonthWindow(monthWin.startMonthIndex, Number(v) as MonthSpan)}
          options={MONTH_SPANS.map((span) => ({ value: String(span), label: `${span}M` }))}
        />
        <WindowStepper
          unit="month"
          width="min-w-[6.5rem]"
          label={monthRangeLabel(monthWin.startMonthIndex, monthWin.span)}
          prevDisabled={monthWin.startMonthIndex <= FIRST_MONTH_INDEX}
          nextDisabled={endMonthIndex >= maxMonthIndex}
          onPrev={() => setMonthWindow(monthWin.startMonthIndex - 1, monthWin.span)}
          onNext={() => setMonthWindow(monthWin.startMonthIndex + 1, monthWin.span)}
        />
      </div>

      <div className="flex items-center justify-between gap-1.5">
        <Button
          size="xs"
          variant="secondary"
          icon="arrowLeft"
          aria-label="Browse previous year"
          title="Previous year"
          disabled={browseYear <= FIRST_YEAR}
          onClick={() => setBrowseYear(browseYear - 1)}
        />
        <Select
          size="sm"
          aria-label="Browse year for months"
          value={browseYear}
          onChange={(e) => setBrowseYear(Number(e.target.value))}
          className="h-7 w-24 text-xs"
        >
          {years.map((year) => (
            <option key={year} value={year}>
              {year}
            </option>
          ))}
        </Select>
        <Button
          size="xs"
          variant="secondary"
          icon="arrowRight"
          aria-label="Browse next year"
          title="Next year"
          disabled={browseYear >= maxYear}
          onClick={() => setBrowseYear(browseYear + 1)}
        />
      </div>

      <div className="grid grid-cols-4 gap-1" role="group" aria-label="Select starting month">
        {MONTH_LABELS.map((label, i) => {
          const monthIdx = yearMonthToIndex(browseYear, i + 1);
          const inWindow = monthIdx >= monthWin.startMonthIndex && monthIdx <= endMonthIndex;
          return (
            <button
              key={label}
              type="button"
              aria-pressed={inWindow}
              disabled={monthIdx < FIRST_MONTH_INDEX || monthIdx > maxMonthIndex}
              onClick={() => setMonthWindow(monthIdx, monthWin.span)}
              className={cellClass(inWindow, monthIdx === monthWin.startMonthIndex, "h-7 text-xs")}
            >
              {label}
            </button>
          );
        })}
      </div>

      <RangeSummary start={range.start_date} end={range.end_date} upToToday={range.end_date > today} error={error} />
    </div>
  );
}

// ── Weeks ─────────────────────────────────────────────────────────────────────

function weekRangeLabel(startWeekIndex: number, span: number): string {
  const start = isoWeekNumber(weekIndexToMondayEpoch(startWeekIndex));
  if (span === 1) return `W${start.week} · ${start.isoYear}`;
  return `W${start.week}–W${isoWeekNumber(weekIndexToMondayEpoch(startWeekIndex + span - 1)).week}`;
}

const quarterIndex = (year: number, quarter: Quarter) => year * 4 + quarter - 1;

function WeeksPanel({
  weekWin,
  years,
  maxWeekIndex,
  today,
  browseQuarter,
  setBrowseQuarter,
  setWeekWindow,
  error,
}: {
  weekWin: { startWeekIndex: number; span: WeekSpan };
  years: number[];
  maxWeekIndex: number;
  today: string;
  browseQuarter: { year: number; quarter: Quarter };
  setBrowseQuarter: (value: { year: number; quarter: Quarter }) => void;
  setWeekWindow: (startWeekIndex: number, span: WeekSpan) => void;
  error?: string;
}) {
  const endWeekIndex = weekWin.startWeekIndex + weekWin.span - 1;
  const range = weekWindowDates(weekWin.startWeekIndex, weekWin.span);
  const firstQuarter = quarterOfEpochDay(weekIndexToMondayEpoch(FIRST_WEEK_INDEX));
  const lastQuarter = quarterOfEpochDay(weekIndexToMondayEpoch(maxWeekIndex));
  const minIndex = quarterIndex(firstQuarter.year, firstQuarter.quarter);
  const maxIndex = quarterIndex(lastQuarter.year, lastQuarter.quarter);
  const current = quarterIndex(browseQuarter.year, browseQuarter.quarter);
  const goToQuarter = (index: number) =>
    setBrowseQuarter({ year: Math.floor(index / 4), quarter: ((index % 4) + 1) as Quarter });

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <Segmented
          label="Window size in weeks"
          value={String(weekWin.span)}
          onChange={(v) => setWeekWindow(weekWin.startWeekIndex, Number(v) as WeekSpan)}
          options={WEEK_SPANS.map((span) => ({ value: String(span), label: `${span}W` }))}
        />
        <WindowStepper
          unit="week"
          width="min-w-[4.75rem]"
          label={weekRangeLabel(weekWin.startWeekIndex, weekWin.span)}
          prevDisabled={weekWin.startWeekIndex <= FIRST_WEEK_INDEX}
          nextDisabled={endWeekIndex >= maxWeekIndex}
          onPrev={() => setWeekWindow(weekWin.startWeekIndex - 1, weekWin.span)}
          onNext={() => setWeekWindow(weekWin.startWeekIndex + 1, weekWin.span)}
        />
      </div>

      <div className="flex items-center gap-1.5">
        <Button
          size="xs"
          variant="secondary"
          icon="arrowLeft"
          aria-label="Browse previous quarter"
          title="Previous quarter"
          disabled={current <= minIndex}
          onClick={() => goToQuarter(current - 1)}
        />
        <Select
          size="sm"
          aria-label="Browse year for weeks"
          value={browseQuarter.year}
          onChange={(e) => {
            const year = Number(e.target.value);
            goToQuarter(clamp(quarterIndex(year, browseQuarter.quarter), minIndex, maxIndex));
          }}
          className="h-7 w-20 text-xs"
        >
          {years
            .filter((y) => y <= lastQuarter.year)
            .map((year) => (
              <option key={year} value={year}>
                {year}
              </option>
            ))}
        </Select>
        <div className="flex flex-1 justify-between gap-1" role="group" aria-label="Browse quarter for weeks">
          {QUARTERS.map((quarter) => {
            const index = quarterIndex(browseQuarter.year, quarter);
            const active = quarter === browseQuarter.quarter;
            return (
              <button
                key={quarter}
                type="button"
                aria-pressed={active}
                disabled={index < minIndex || index > maxIndex}
                onClick={() => goToQuarter(index)}
                className={cn(
                  "h-7 flex-1 rounded-md border text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-brand disabled:pointer-events-none disabled:opacity-35",
                  active
                    ? "border-line-strong bg-raised font-medium text-fg"
                    : "border-line bg-canvas/50 text-muted hover:border-line-strong hover:text-fg",
                )}
              >
                Q{quarter}
              </button>
            );
          })}
        </div>
        <Button
          size="xs"
          variant="secondary"
          icon="arrowRight"
          aria-label="Browse next quarter"
          title="Next quarter"
          disabled={current >= maxIndex}
          onClick={() => goToQuarter(current + 1)}
        />
      </div>

      <div className="grid grid-cols-4 gap-1" role="group" aria-label="Select starting week">
        {weeksInQuarter(browseQuarter.year, browseQuarter.quarter).map((item) => {
          const inWindow = item.weekIndex >= weekWin.startWeekIndex && item.weekIndex <= endWeekIndex;
          return (
            <button
              key={item.weekIndex}
              type="button"
              aria-pressed={inWindow}
              disabled={item.weekIndex < FIRST_WEEK_INDEX || item.weekIndex > maxWeekIndex}
              title={`${formatLongDate(item.mondayIso)} – ${formatLongDate(item.sundayIso)}`}
              onClick={() => setWeekWindow(item.weekIndex, weekWin.span)}
              className={cellClass(
                inWindow,
                item.weekIndex === weekWin.startWeekIndex,
                "flex h-10 flex-col items-center justify-center text-xs leading-tight tabular-nums",
              )}
            >
              <span className="text-[11px]">{item.label}</span>
              <span className="text-[10px] opacity-70">W{item.isoWeek}</span>
            </button>
          );
        })}
      </div>

      <RangeSummary start={range.start_date} end={range.end_date} upToToday={range.end_date > today} error={error} />
    </div>
  );
}

// ── Days ──────────────────────────────────────────────────────────────────────

function dayRangeLabel(startDayEpoch: number, span: number): string {
  const start = parseIsoDate(epochDayToIso(startDayEpoch))!;
  if (span === 1) return `${MONTH_LABELS[start.month - 1]} ${start.day}`;
  const end = parseIsoDate(epochDayToIso(startDayEpoch + span - 1))!;
  const tail = end.month === start.month ? String(end.day) : `${MONTH_LABELS[end.month - 1]} ${end.day}`;
  return `${MONTH_LABELS[start.month - 1]} ${start.day}–${tail}`;
}

function DaysPanel({
  dayWin,
  years,
  maxMonthIndex,
  maxDayEpoch,
  today,
  browseMonth,
  setBrowseMonth,
  setDayWindow,
  error,
}: {
  dayWin: { startDayEpoch: number; span: DaySpan };
  years: number[];
  maxMonthIndex: number;
  maxDayEpoch: number;
  today: string;
  browseMonth: number;
  setBrowseMonth: (monthIndex: number) => void;
  setDayWindow: (startDayEpoch: number, span: DaySpan) => void;
  error?: string;
}) {
  const endDayEpoch = dayWin.startDayEpoch + dayWin.span - 1;
  const range = dayWindowDates(dayWin.startDayEpoch, dayWin.span);
  const browsed = monthIndexToYearMonth(browseMonth);
  const grid = calendarMonthGrid(browsed.year, browsed.month);

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <Segmented
          label="Window size in days"
          value={String(dayWin.span)}
          onChange={(v) => setDayWindow(dayWin.startDayEpoch, Number(v) as DaySpan)}
          options={DAY_SPANS.map((span) => ({ value: String(span), label: `${span}D` }))}
        />
        <WindowStepper
          unit="day"
          width="min-w-[5.5rem]"
          label={dayRangeLabel(dayWin.startDayEpoch, dayWin.span)}
          prevDisabled={dayWin.startDayEpoch <= FIRST_DAY_EPOCH}
          nextDisabled={endDayEpoch >= maxDayEpoch}
          onPrev={() => setDayWindow(dayWin.startDayEpoch - 1, dayWin.span)}
          onNext={() => setDayWindow(dayWin.startDayEpoch + 1, dayWin.span)}
        />
      </div>

      <div className="flex items-center gap-1.5">
        <Button
          size="xs"
          variant="secondary"
          icon="arrowLeft"
          aria-label="Browse previous month"
          title="Previous month"
          disabled={browseMonth <= FIRST_MONTH_INDEX}
          onClick={() => setBrowseMonth(browseMonth - 1)}
        />
        <Select
          size="sm"
          aria-label="Browse month for days"
          value={browsed.month}
          onChange={(e) =>
            setBrowseMonth(clamp(yearMonthToIndex(browsed.year, Number(e.target.value)), FIRST_MONTH_INDEX, maxMonthIndex))
          }
          className="h-7 flex-1 text-xs"
        >
          {MONTH_LABELS.map((label, i) => {
            const monthIdx = yearMonthToIndex(browsed.year, i + 1);
            return (
              <option key={label} value={i + 1} disabled={monthIdx < FIRST_MONTH_INDEX || monthIdx > maxMonthIndex}>
                {label}
              </option>
            );
          })}
        </Select>
        <Select
          size="sm"
          aria-label="Browse year for days"
          value={browsed.year}
          onChange={(e) =>
            setBrowseMonth(clamp(yearMonthToIndex(Number(e.target.value), browsed.month), FIRST_MONTH_INDEX, maxMonthIndex))
          }
          className="h-7 w-[4.5rem] text-xs"
        >
          {years.map((year) => (
            <option key={year} value={year}>
              {year}
            </option>
          ))}
        </Select>
        <Button
          size="xs"
          variant="secondary"
          icon="arrowRight"
          aria-label="Browse next month"
          title="Next month"
          disabled={browseMonth >= maxMonthIndex}
          onClick={() => setBrowseMonth(browseMonth + 1)}
        />
      </div>

      <div>
        <div className="grid grid-cols-7 gap-1 text-center text-[10px] font-medium text-faint">
          {WEEKDAYS.map((day) => (
            <span key={day}>{day}</span>
          ))}
        </div>
        <div className="mt-1 grid grid-cols-7 gap-1" role="group" aria-label="Select starting day">
          {Array.from({ length: grid.leadingBlanks }, (_, i) => <span key={`blank-${i}`} aria-hidden="true" />)}
          {grid.days.map((cell) => {
            const inWindow = cell.epochDay >= dayWin.startDayEpoch && cell.epochDay <= endDayEpoch;
            return (
              <button
                key={cell.iso}
                type="button"
                aria-pressed={inWindow}
                disabled={cell.epochDay < FIRST_DAY_EPOCH || cell.epochDay > maxDayEpoch}
                title={formatLongDate(cell.iso)}
                onClick={() => setDayWindow(cell.epochDay, dayWin.span)}
                className={cellClass(
                  inWindow,
                  cell.epochDay === dayWin.startDayEpoch,
                  cn("h-7 text-xs tabular-nums", !inWindow && cell.epochDay === maxDayEpoch && "ring-1 ring-brand/40"),
                )}
              >
                {cell.day}
              </button>
            );
          })}
        </div>
      </div>

      <RangeSummary start={range.start_date} end={range.end_date} upToToday={range.end_date > today} error={error} />
    </div>
  );
}
