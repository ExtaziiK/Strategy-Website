/**
 * Strategy JSON export and import.
 *
 * Export writes a small versioned envelope, `{ schema, name, config }`. Import accepts that
 * envelope, a `{ name, config }` record (a strategy copied out of the API, say) or a bare
 * `StrategyConfig`, and rebuilds the config from a whitelist of known keys. Nothing unexpected
 * reaches the builder or the backend, and every type is checked here so the builder never has to
 * represent a shape it cannot edit. Ranges (leverage, stop distances and so on) are *not* checked
 * here: the builder's own validation points at those next to the control that sets them.
 *
 * Everything in this module is pure apart from the tab-scoped handoff at the bottom, which only
 * touches `sessionStorage` behind a guard.
 */
import { COINS } from "./coins";
import { COMPARATORS, INDICATORS, activeRules, directionOf, fromDraft, parseValue, toDraft } from "./rules";
import { DIRECTIONS, EXCHANGES, defaultConfig, type StrategyConfig, type StrategyRule } from "./types";

export const STRATEGY_SCHEMA = "hyperbacktest.strategy.v1";
/** A real strategy is a few KB; anything this large is the wrong file. */
export const MAX_IMPORT_CHARS = 256_000;
/** models.StrategyCreate.name */
export const MAX_NAME_LENGTH = 100;
/** models.MAX_RULES, per rule list. */
export const MAX_RULES_PER_LIST = 20;

// ── Export ──────────────────────────────────────────────────────────────────────

export interface StrategyExport {
  schema: typeof STRATEGY_SCHEMA;
  name: string;
  config: StrategyConfig;
}

export function toStrategyExport(name: string, config: StrategyConfig): StrategyExport {
  return { schema: STRATEGY_SCHEMA, name: name.trim(), config };
}

/** Pretty-printed, with a trailing newline, so the file diffs and reads cleanly. */
export function serializeStrategy(name: string, config: StrategyConfig): string {
  return `${JSON.stringify(toStrategyExport(name, config), null, 2)}\n`;
}

/** `"RSI mean reversion"` -> `"rsi-mean-reversion.strategy.json"`. */
export function strategyFilename(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60)
    .replace(/-+$/, "");
  return `${slug || "strategy"}.strategy.json`;
}

// ── Import ──────────────────────────────────────────────────────────────────────

export type ImportFormat = "envelope" | "record" | "config";

export interface ImportedStrategy {
  /** Trimmed; `""` when the JSON carried no name (a bare config). */
  name: string;
  /** Complete and normalised exactly as the builder would save it. */
  config: StrategyConfig;
  format: ImportFormat;
  /** Things that were dropped or adjusted on the way in. Never blocks the import. */
  warnings: string[];
}

export type ImportResult = { ok: true; strategy: ImportedStrategy } | { ok: false; error: string };

type Json = Record<string, unknown>;

const isObject = (value: unknown): value is Json => typeof value === "object" && value !== null && !Array.isArray(value);
const has = (object: object, key: string) => Object.prototype.hasOwnProperty.call(object, key);
const fail = (error: string): ImportResult => ({ ok: false, error });

/** Thrown inside the parser to stop at the first structural problem; never escapes this module. */
class ImportError extends Error {}

const RULE_LISTS = ["buy_rules", "sell_rules", "filters", "short_rules", "cover_rules", "short_filters"] as const;
type RuleList = (typeof RULE_LISTS)[number];

const RULE_LIST_LABELS: Record<RuleList, string> = {
  buy_rules: "Long entry",
  sell_rules: "Long exit",
  filters: "Long filter",
  short_rules: "Short entry",
  cover_rules: "Short cover",
  short_filters: "Short filter",
};

const LOGIC = ["and", "or"] as const;
const ENUMS: Partial<Record<keyof StrategyConfig, readonly string[]>> = {
  direction: DIRECTIONS.map((d) => d.value),
  exchange: EXCHANGES.map((e) => e.value),
  coin: COINS.map((c) => c.symbol),
  buy_logic: LOGIC,
  sell_logic: LOGIC,
  short_logic: LOGIC,
  cover_logic: LOGIC,
  funding_mode: ["off", "fixed", "historical"],
  sizing_mode: ["fixed_pct", "volatility_target", "risk_per_trade"],
};
/** Compared case-insensitively, because `"eth"` or `"Binance"` is an obvious intent. */
const CASE_INSENSITIVE = new Set<keyof StrategyConfig>(["coin", "exchange"]);
const UPPERCASE = new Set<keyof StrategyConfig>(["coin"]);

/** Fields the backend reads as `int`; a fractional value would only come back as a 422. */
const INTEGER_KEYS = new Set<keyof StrategyConfig>([
  "lookback_days",
  "trailing_stop_atr_period",
  "cooldown_candles",
  "time_stop_candles",
  "vol_lookback_bars",
  "max_consecutive_losses_pause",
  "loss_pause_candles",
]);
const DATE_KEYS = new Set<keyof StrategyConfig>(["start_date", "end_date"]);

const INDICATOR_SET: ReadonlySet<string> = new Set(INDICATORS.map((i) => i.value));
const COMPARATOR_SET: ReadonlySet<string> = new Set(COMPARATORS.map((c) => c.value));
const RULE_KEYS: ReadonlySet<string> = new Set(["indicator", "params", "comparator", "value", "delta_pct", "timeframe", "confirm_bars"]);

const TIMEFRAME_RE = /^([1-9]\d*)([hdw])$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const quote = (value: unknown) => JSON.stringify(value) ?? String(value);
const isFiniteNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);

function listOf(names: string[], max = 5): string {
  const shown = names.slice(0, max).join(", ");
  return names.length > max ? `${shown} and ${names.length - max} more` : shown;
}

function parseTimeframe(value: unknown, where: string): string {
  const text = typeof value === "string" ? value.trim().toLowerCase() : "";
  if (!TIMEFRAME_RE.test(text)) {
    throw new ImportError(`${where} ${quote(value)} isn't supported. Use hours, days or weeks, such as 1h, 4h, 1d or 1w.`);
  }
  return text;
}

function isRealDate(text: string): boolean {
  if (!DATE_RE.test(text)) return false;
  const time = Date.parse(`${text}T00:00:00Z`);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === text;
}

/** A rule value is a number, a numeric string, or a series the rule editor knows (`ema_200`, `price`). */
function parseRuleValue(value: unknown, where: string): number | string {
  if (isFiniteNumber(value)) return value;
  if (typeof value === "string") {
    const text = value.trim().toLowerCase();
    const asNumber = Number(text);
    if (text !== "" && Number.isFinite(asNumber)) return asNumber;
    // `parseValue` reads anything it does not recognise as the number 0, so "not a number" here
    // means it matched a real series.
    if (text !== "" && parseValue(text).kind !== "number") return text;
  }
  throw new ImportError(`${where} compares with ${quote(value)}, which isn't a number or a known indicator.`);
}

function parseRule(raw: unknown, where: string, unknownKeys: Set<string>): StrategyRule {
  if (!isObject(raw)) throw new ImportError(`${where} isn't a rule object.`);
  for (const key of Object.keys(raw)) if (!RULE_KEYS.has(key)) unknownKeys.add(key);

  const indicator = typeof raw.indicator === "string" ? raw.indicator.trim().toLowerCase() : raw.indicator;
  if (typeof indicator !== "string" || !INDICATOR_SET.has(indicator)) {
    throw new ImportError(`${where} uses an unknown indicator ${quote(raw.indicator)}.`);
  }
  if (typeof raw.comparator !== "string" || !COMPARATOR_SET.has(raw.comparator)) {
    throw new ImportError(`${where} has an unknown comparison ${quote(raw.comparator)}. Use >, <, crosses_above or crosses_below.`);
  }
  const value = parseRuleValue(raw.value, where);

  const params: Record<string, number> = {};
  if (has(raw, "params") && raw.params != null) {
    if (!isObject(raw.params)) throw new ImportError(`${where} has params that aren't an object.`);
    for (const [key, param] of Object.entries(raw.params)) {
      if (!isFiniteNumber(param)) throw new ImportError(`${where} has a non-numeric ${quote(key)} parameter.`);
      params[key] = param;
    }
  }

  let delta_pct = 0;
  if (has(raw, "delta_pct") && raw.delta_pct != null) {
    if (!isFiniteNumber(raw.delta_pct)) throw new ImportError(`${where} has an offset (delta_pct) that isn't a number.`);
    delta_pct = raw.delta_pct;
  }

  const rule: StrategyRule = { indicator, params, comparator: raw.comparator, value, delta_pct };
  if (has(raw, "timeframe")) {
    rule.timeframe = raw.timeframe == null || raw.timeframe === "" ? null : parseTimeframe(raw.timeframe, `${where} timeframe`);
  }
  if (has(raw, "confirm_bars") && raw.confirm_bars != null) {
    if (!isFiniteNumber(raw.confirm_bars)) throw new ImportError(`${where} has confirmation bars that aren't a number.`);
    rule.confirm_bars = raw.confirm_bars;
  }
  return rule;
}

function parseRuleList(raw: unknown, list: RuleList, unknownKeys: Set<string>): StrategyRule[] {
  if (raw == null) return [];
  if (!Array.isArray(raw)) throw new ImportError(`"${list}" must be a list of rules.`);
  if (raw.length > MAX_RULES_PER_LIST) {
    throw new ImportError(`"${list}" has ${raw.length} rules; the limit is ${MAX_RULES_PER_LIST}.`);
  }
  return raw.map((rule, i) => parseRule(rule, `${RULE_LIST_LABELS[list]} rule #${i + 1}`, unknownKeys));
}

/**
 * Rebuilds a complete config from known keys only. Missing keys take the app defaults (the same
 * defaults the backend applies), except rule lists, which default to empty: a short-only import
 * must not quietly gain the default RSI long entry.
 */
function parseConfig(raw: Json, warnings: string[]): StrategyConfig {
  const defaults = defaultConfig();
  const out: Record<string, unknown> = {};
  const unknownRuleKeys = new Set<string>();

  const unknown = Object.keys(raw).filter((key) => !has(defaults, key));
  if (unknown.length) warnings.push(`Ignored ${unknown.length === 1 ? "an unknown setting" : "unknown settings"}: ${listOf(unknown)}.`);

  for (const key of Object.keys(defaults) as (keyof StrategyConfig)[]) {
    const fallback = defaults[key];
    const present = has(raw, key);
    const value = raw[key];

    if ((RULE_LISTS as readonly string[]).includes(key)) {
      out[key] = parseRuleList(value, key as RuleList, unknownRuleKeys);
      continue;
    }
    if (!present) {
      out[key] = fallback;
      continue;
    }
    const allowed = ENUMS[key];
    if (key === "timeframe") {
      out[key] = parseTimeframe(value, "Timeframe");
    } else if (DATE_KEYS.has(key)) {
      if (value == null || value === "") out[key] = null;
      else if (typeof value === "string" && isRealDate(value.trim())) out[key] = value.trim();
      else throw new ImportError(`"${key}" must be a date like 2024-01-31, or null.`);
    } else if (allowed) {
      let text = typeof value === "string" ? value.trim() : value;
      if (typeof text === "string" && CASE_INSENSITIVE.has(key)) text = UPPERCASE.has(key) ? text.toUpperCase() : text.toLowerCase();
      if (typeof text !== "string" || !allowed.includes(text)) {
        throw new ImportError(
          key === "coin"
            ? `Unsupported coin ${quote(value)}. Supported: ${allowed.join(", ")}.`
            : `"${key}" is ${quote(value)}; expected one of ${allowed.join(", ")}.`,
        );
      }
      out[key] = text;
    } else if (typeof fallback === "boolean") {
      if (typeof value !== "boolean") throw new ImportError(`"${key}" must be true or false.`);
      out[key] = value;
    } else if (fallback === null) {
      // Optional numbers: `null` means "off".
      if (value !== null && !isFiniteNumber(value)) throw new ImportError(`"${key}" must be a number or null.`);
      out[key] = value;
    } else if (typeof fallback === "number") {
      if (!isFiniteNumber(value)) throw new ImportError(`"${key}" must be a number.`);
      if (INTEGER_KEYS.has(key) && !Number.isInteger(value)) throw new ImportError(`"${key}" must be a whole number.`);
      out[key] = value;
    } else {
      // A plain string setting without an enum (none today); kept as text.
      if (typeof value !== "string") throw new ImportError(`"${key}" must be text.`);
      out[key] = value;
    }
  }

  if (unknownRuleKeys.size) {
    warnings.push(`Ignored unknown rule ${unknownRuleKeys.size === 1 ? "field" : "fields"}: ${listOf([...unknownRuleKeys])}.`);
  }
  return out as unknown as StrategyConfig;
}

/** The same round trip the builder makes: what you import is exactly what Save would store. */
export function normalizeConfig(config: StrategyConfig, name = ""): StrategyConfig {
  return fromDraft(toDraft(name, config));
}

const looksLikeConfig = (value: Json) => RULE_LISTS.some((key) => has(value, key)) || has(value, "timeframe");

/** Validates an already-parsed JSON value. */
export function parseStrategyValue(value: unknown): ImportResult {
  if (Array.isArray(value)) return fail("This JSON is a list. Import one strategy at a time.");
  if (!isObject(value)) return fail("Expected a strategy object, like the one Export JSON produces.");

  let format: ImportFormat;
  let rawConfig: Json;
  let rawName: unknown;
  if (has(value, "schema")) {
    const schema = value.schema;
    if (schema !== STRATEGY_SCHEMA) {
      const version = typeof schema === "string" ? /^hyperbacktest\.strategy\.v(\d+)$/.exec(schema) : null;
      if (version && Number(version[1]) > 1) {
        return fail(`This file uses a newer format (${schema}). Update HyperBacktest to import it.`);
      }
      return fail(`Unrecognised schema ${quote(schema)}. Expected "${STRATEGY_SCHEMA}".`);
    }
    if (!isObject(value.config)) return fail('The file has no "config" object.');
    format = "envelope";
    rawConfig = value.config;
    rawName = value.name;
  } else if (isObject(value.config)) {
    format = "record";
    rawConfig = value.config;
    rawName = value.name;
  } else if (looksLikeConfig(value)) {
    format = "config";
    rawConfig = value;
  } else {
    return fail('This doesn\'t look like a strategy. Expected a "config" object, or rule lists such as "buy_rules".');
  }

  const warnings: string[] = [];
  let name = "";
  if (rawName != null) {
    if (typeof rawName !== "string") {
      warnings.push("Ignored a name that isn't text.");
    } else {
      name = rawName.trim().replace(/\s+/g, " ");
      if (name.length > MAX_NAME_LENGTH) {
        name = name.slice(0, MAX_NAME_LENGTH).trim();
        warnings.push(`Shortened the name to ${MAX_NAME_LENGTH} characters.`);
      }
    }
  }

  try {
    const config = normalizeConfig(parseConfig(rawConfig, warnings), name);
    return { ok: true, strategy: { name, config, format, warnings } };
  } catch (err) {
    if (err instanceof ImportError) return fail(err.message);
    throw err;
  }
}

/** Parses pasted text or a file's contents. Never throws. */
export function parseStrategyJson(text: string): ImportResult {
  const trimmed = text.replace(/^\uFEFF/, "").trim();
  if (!trimmed) return fail("Paste a strategy's JSON, or choose a .json file.");
  if (trimmed.length > MAX_IMPORT_CHARS) {
    return fail(`That's too large to be a strategy (over ${Math.round(MAX_IMPORT_CHARS / 1000)} KB).`);
  }
  let value: unknown;
  try {
    value = JSON.parse(trimmed);
  } catch (err) {
    const detail = err instanceof Error ? err.message.replace(/^JSON\.parse: /, "") : "";
    return fail(detail ? `This isn't valid JSON: ${detail}` : "This isn't valid JSON.");
  }
  return parseStrategyValue(value);
}

// ── Preview helpers ─────────────────────────────────────────────────────────────

export interface RuleCounts {
  entry: number;
  exit: number;
  filter: number;
  total: number;
}

/** Rules the engine will actually evaluate, split by role (a long-only config's short lists don't count). */
export function ruleCounts(config: StrategyConfig): RuleCounts {
  const dir = directionOf(config);
  const long = dir !== "short";
  const short = dir !== "long";
  const entry = (long ? config.buy_rules.length : 0) + (short ? (config.short_rules ?? []).length : 0);
  const exit = (long ? config.sell_rules.length : 0) + (short ? (config.cover_rules ?? []).length : 0);
  const filter = (long ? (config.filters ?? []).length : 0) + (short ? (config.short_filters ?? []).length : 0);
  return { entry, exit, filter, total: activeRules(config).length };
}

// ── Tab-scoped handoff: Import modal -> /strategy/new?import=<id> ──────────────────
// Session storage keeps the imported strategy across a reload of the builder tab without leaking
// into other tabs; the in-memory copy covers browsers where storage is blocked.

export const IMPORT_HANDOFF_KEY = "hyperbacktest.strategy-import";

export interface ImportHandoff {
  id: string;
  name: string;
  config: StrategyConfig;
}

let memoryHandoff: ImportHandoff | null = null;

function sessionStore(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null; // storage disabled
  }
}

/** Remember an import for the builder and return the id to put in its URL. */
export function stashImportHandoff(name: string, config: StrategyConfig): string {
  const id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  memoryHandoff = { id, name, config };
  try {
    sessionStore()?.setItem(IMPORT_HANDOFF_KEY, JSON.stringify({ id, ...toStrategyExport(name, config) }));
  } catch {
    // Quota or privacy mode: the in-memory copy still covers this navigation.
  }
  return id;
}

/**
 * The import stashed under `id`, or `null` when this tab doesn't have it (a new tab, or a newer
 * import replaced it). Re-validated on the way out, since storage is user-editable. Returns the
 * same object for the same id, so it is safe as a `useSyncExternalStore` snapshot.
 */
export function readImportHandoff(id: string): ImportHandoff | null {
  if (memoryHandoff?.id === id) return memoryHandoff;
  try {
    const raw = sessionStore()?.getItem(IMPORT_HANDOFF_KEY);
    if (!raw) return null;
    const stored: unknown = JSON.parse(raw);
    if (!isObject(stored) || stored.id !== id) return null;
    const envelope: Json = { ...stored };
    delete envelope.id;
    const result = parseStrategyValue(envelope);
    if (!result.ok) return null;
    memoryHandoff = { id, name: result.strategy.name, config: result.strategy.config };
    return memoryHandoff;
  } catch {
    return null;
  }
}

/** Test hook: forget the in-memory copy. */
export function resetImportHandoffForTests(): void {
  memoryHandoff = null;
}
