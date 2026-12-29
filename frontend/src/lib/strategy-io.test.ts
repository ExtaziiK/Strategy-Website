import assert from "node:assert/strict";
import test from "node:test";
import { fromDraft, toDraft } from "./rules";
import {
  MAX_IMPORT_CHARS,
  MAX_NAME_LENGTH,
  MAX_RULES_PER_LIST,
  STRATEGY_SCHEMA,
  normalizeConfig,
  parseStrategyJson,
  parseStrategyValue,
  readImportHandoff,
  resetImportHandoffForTests,
  ruleCounts,
  serializeStrategy,
  stashImportHandoff,
  strategyFilename,
  toStrategyExport,
  type ImportResult,
  type ImportedStrategy,
} from "./strategy-io";
import { TEMPLATES } from "./templates";
import { defaultConfig, type StrategyConfig } from "./types";

function ok(result: ImportResult): ImportedStrategy {
  if (result.ok === true) return result.strategy;
  throw new assert.AssertionError({ message: `expected the import to succeed, got: ${result.error}` });
}

function error(result: ImportResult): string {
  if (result.ok === false) return result.error;
  throw new assert.AssertionError({ message: "expected the import to fail" });
}

const rsi = (comparator: string, value: number | string) => ({ indicator: "rsi", params: { period: 14 }, comparator, value, delta_pct: 0 });

// ── Export ──────────────────────────────────────────────────────────────────────

test("the export envelope is versioned and carries the trimmed name", () => {
  const config = defaultConfig();
  const envelope = toStrategyExport("  My strategy  ", config);
  assert.equal(envelope.schema, "hyperbacktest.strategy.v1");
  assert.equal(envelope.schema, STRATEGY_SCHEMA);
  assert.equal(envelope.name, "My strategy");
  assert.equal(envelope.config, config);
  assert.deepEqual(Object.keys(envelope), ["schema", "name", "config"]);

  const text = serializeStrategy("My strategy", config);
  assert.ok(text.endsWith("}\n"), "pretty-printed with a trailing newline");
  assert.deepEqual(JSON.parse(text), { schema: STRATEGY_SCHEMA, name: "My strategy", config });
});

test("filenames are slugged, bounded and never empty", () => {
  assert.equal(strategyFilename("RSI mean reversion"), "rsi-mean-reversion.strategy.json");
  assert.equal(strategyFilename("  EMA 50/200 regime trend (L+S) "), "ema-50-200-regime-trend-l-s.strategy.json");
  assert.equal(strategyFilename(""), "strategy.strategy.json");
  assert.equal(strategyFilename("!!!"), "strategy.strategy.json");
  const long = strategyFilename("a".repeat(30) + " " + "b".repeat(80));
  assert.ok(long.length <= 60 + ".strategy.json".length);
  assert.ok(!long.includes("-.strategy"), "no dangling hyphen after truncation");
});

// ── Round trips ─────────────────────────────────────────────────────────────────

test("every template survives export -> import unchanged (after builder normalisation)", () => {
  for (const template of TEMPLATES) {
    const imported = ok(parseStrategyJson(serializeStrategy(template.name, template.config)));
    assert.equal(imported.format, "envelope", template.key);
    assert.equal(imported.name, template.name, template.key);
    assert.deepEqual(imported.config, normalizeConfig(template.config), template.key);
    assert.deepEqual(imported.warnings, [], template.key);
  }
});

test("normalisation is idempotent, so re-exporting an import is stable", () => {
  for (const template of TEMPLATES) {
    const once = normalizeConfig(template.config);
    assert.deepEqual(normalizeConfig(once), once, template.key);
    const again = ok(parseStrategyJson(serializeStrategy(template.name, once)));
    assert.deepEqual(again.config, once, template.key);
  }
});

test("what the builder exports is exactly what it would save", () => {
  const draft = toDraft("Dated", { ...defaultConfig(), start_date: "2022-01-01", end_date: "2023-06-30", leverage: 3, direction: "both" });
  const saved = fromDraft(draft);
  const imported = ok(parseStrategyJson(serializeStrategy(draft.name, saved)));
  assert.deepEqual(imported.config, saved);
  assert.equal(imported.config.start_date, "2022-01-01");
  assert.equal(imported.config.end_date, "2023-06-30");
});

// ── Accepted shapes ─────────────────────────────────────────────────────────────

test("a bare StrategyConfig imports without a name", () => {
  const imported = ok(parseStrategyJson(JSON.stringify(defaultConfig())));
  assert.equal(imported.format, "config");
  assert.equal(imported.name, "");
  assert.deepEqual(imported.config, normalizeConfig(defaultConfig()));
});

test("a { name, config } record from the API imports, ignoring its other fields", () => {
  const record = {
    id: "8f8c3d2e-0000-0000-0000-000000000000",
    user_id: null,
    created_at: "2026-01-01T00:00:00Z",
    name: "From the API",
    config: defaultConfig(),
    last_result: { roi_pct: 12 },
  };
  const imported = ok(parseStrategyValue(record));
  assert.equal(imported.format, "record");
  assert.equal(imported.name, "From the API");
  assert.deepEqual(imported.warnings, []);
});

test("missing settings take the defaults, but missing rule lists stay empty", () => {
  const imported = ok(
    parseStrategyValue({
      direction: "short",
      timeframe: "4h",
      short_rules: [rsi(">", 70)],
      cover_rules: [rsi("<", 30)],
    }),
  );
  const c = imported.config;
  assert.equal(c.direction, "short");
  assert.equal(c.timeframe, "4h");
  assert.deepEqual(c.buy_rules, [], "a short-only import must not gain the default RSI long entry");
  assert.deepEqual(c.sell_rules, []);
  assert.equal(c.short_rules?.length, 1);
  assert.equal(c.initial_balance, defaultConfig().initial_balance);
  assert.equal(c.exchange, "binance");
  assert.equal(c.coin, "BTC");
});

test("case-insensitive coin, exchange and timeframe are accepted and normalised", () => {
  const imported = ok(parseStrategyValue({ ...defaultConfig(), coin: "eth", exchange: "Hyperliquid", timeframe: "4H" }));
  assert.equal(imported.config.coin, "ETH");
  assert.equal(imported.config.exchange, "hyperliquid");
  assert.equal(imported.config.timeframe, "4h");
});

test("numeric-string rule values become numbers; series references are kept", () => {
  const imported = ok(
    parseStrategyValue({
      ...defaultConfig(),
      buy_rules: [rsi("<", " 30 "), { indicator: "price", params: {}, comparator: "crosses_above", value: "EMA_200", delta_pct: 1 }],
    }),
  );
  assert.equal(imported.config.buy_rules[0].value, 30);
  assert.equal(imported.config.buy_rules[1].value, "ema_200");
  assert.equal(imported.config.buy_rules[1].delta_pct, 1);
});

test("a UTF-8 byte order mark and surrounding whitespace are tolerated", () => {
  ok(parseStrategyJson(`\uFEFF  \n${serializeStrategy("BOM", defaultConfig())}\n  `));
});

// ── Warnings ────────────────────────────────────────────────────────────────────

test("unknown settings and rule fields are dropped with a warning", () => {
  const imported = ok(
    parseStrategyValue({
      schema: STRATEGY_SCHEMA,
      name: "Extra",
      config: { ...defaultConfig(), mystery_knob: 3, another: true, buy_rules: [{ ...rsi("<", 30), note: "hi" }] },
    }),
  );
  assert.ok(!("mystery_knob" in imported.config));
  assert.ok(!("note" in imported.config.buy_rules[0]));
  assert.deepEqual(imported.warnings, ["Ignored unknown settings: mystery_knob, another.", "Ignored unknown rule field: note."]);
});

test("a name that is too long is shortened; a non-text name is ignored", () => {
  const long = ok(parseStrategyValue({ schema: STRATEGY_SCHEMA, name: "x".repeat(150), config: defaultConfig() }));
  assert.equal(long.name.length, MAX_NAME_LENGTH);
  assert.deepEqual(long.warnings, [`Shortened the name to ${MAX_NAME_LENGTH} characters.`]);

  const odd = ok(parseStrategyValue({ schema: STRATEGY_SCHEMA, name: 42, config: defaultConfig() }));
  assert.equal(odd.name, "");
  assert.deepEqual(odd.warnings, ["Ignored a name that isn't text."]);
});

test("a __proto__ key is treated as an unknown setting, never as a prototype", () => {
  const text = `{"__proto__": {"polluted": true}, "timeframe": "1d", "buy_rules": [], "sell_rules": []}`;
  const imported = ok(parseStrategyJson(text));
  assert.equal(({} as Record<string, unknown>).polluted, undefined);
  assert.equal((imported.config as unknown as Record<string, unknown>).polluted, undefined);
  assert.deepEqual(imported.warnings, ["Ignored an unknown setting: __proto__."]);
});

// ── Rejections ──────────────────────────────────────────────────────────────────

test("empty, oversized and malformed text is rejected with a readable message", () => {
  assert.match(error(parseStrategyJson("   ")), /Paste a strategy's JSON/);
  assert.match(error(parseStrategyJson(" ".repeat(10) + "x".repeat(MAX_IMPORT_CHARS + 1))), /too large/);
  assert.match(error(parseStrategyJson("{ not json")), /^This isn't valid JSON/);
});

test("lists, primitives and unrelated objects are rejected", () => {
  assert.match(error(parseStrategyJson("[]")), /list/);
  assert.match(error(parseStrategyJson("42")), /Expected a strategy object/);
  assert.match(error(parseStrategyJson("null")), /Expected a strategy object/);
  assert.match(error(parseStrategyJson('{"hello": "world"}')), /doesn't look like a strategy/);
});

test("schemas are checked: a newer version asks for an update, a foreign one is refused", () => {
  assert.match(error(parseStrategyValue({ schema: "hyperbacktest.strategy.v2", config: {} })), /newer format/);
  assert.match(error(parseStrategyValue({ schema: "someone-else.v1", config: {} })), /Unrecognised schema/);
  assert.match(error(parseStrategyValue({ schema: STRATEGY_SCHEMA, name: "No config" })), /no "config" object/);
});

test("rule problems name the list and the rule number", () => {
  const withRule = (list: string, rule: unknown) => parseStrategyValue({ ...defaultConfig(), [list]: [rsi("<", 30), rule] });
  assert.equal(
    error(withRule("buy_rules", { ...rsi("<", 30), indicator: "astrology" })),
    'Long entry rule #2 uses an unknown indicator "astrology".',
  );
  assert.match(error(withRule("short_rules", { ...rsi("<", 30), comparator: ">=" })), /^Short entry rule #2 has an unknown comparison ">="/);
  assert.match(error(withRule("filters", { ...rsi("<", 30), value: "moon_phase" })), /^Long filter rule #2 compares with "moon_phase"/);
  assert.match(error(withRule("sell_rules", { ...rsi("<", 30), params: { period: "14" } })), /^Long exit rule #2 has a non-numeric "period"/);
  assert.match(error(withRule("cover_rules", { ...rsi("<", 30), timeframe: "15m" })), /^Short cover rule #2 timeframe "15m" isn't supported/);
  assert.match(error(withRule("buy_rules", "rsi < 30")), /^Long entry rule #2 isn't a rule object/);
  assert.match(error(parseStrategyValue({ ...defaultConfig(), buy_rules: "rsi < 30" })), /"buy_rules" must be a list/);
});

test("more rules than the backend accepts are refused", () => {
  const many = Array.from({ length: MAX_RULES_PER_LIST + 1 }, () => rsi("<", 30));
  assert.match(error(parseStrategyValue({ ...defaultConfig(), buy_rules: many })), new RegExp(`limit is ${MAX_RULES_PER_LIST}`));
});

test("settings of the wrong type are refused instead of reaching the builder", () => {
  const bad = (patch: Record<string, unknown>) => error(parseStrategyValue({ ...defaultConfig(), ...patch }));
  assert.match(bad({ coin: "PEPE" }), /^Unsupported coin "PEPE"\. Supported: BTC, ETH, SOL, DOGE, HYPE, XMR\./);
  assert.match(bad({ direction: "sideways" }), /"direction" is "sideways"; expected one of long, short, both/);
  assert.match(bad({ timeframe: "5m" }), /^Timeframe "5m" isn't supported/);
  assert.match(bad({ timeframe: "0h" }), /^Timeframe "0h" isn't supported/);
  assert.match(bad({ leverage: "3" }), /"leverage" must be a number\./);
  assert.match(bad({ leverage: null }), /"leverage" must be a number\./);
  assert.match(bad({ lookback_days: 365.5 }), /"lookback_days" must be a whole number/);
  assert.match(bad({ stop_loss_pct: "5%" }), /"stop_loss_pct" must be a number or null/);
  assert.match(bad({ partial_tp_move_sl_to_be: "yes" }), /must be true or false/);
  assert.match(bad({ start_date: "2024-02-30" }), /"start_date" must be a date/);
  assert.match(bad({ end_date: 20240101 }), /"end_date" must be a date/);
});

test("out-of-range values are kept for the builder to flag, not rejected here", () => {
  const imported = ok(parseStrategyValue({ ...defaultConfig(), leverage: 50 }));
  assert.equal(imported.config.leverage, 50);
});

// ── Preview helpers ─────────────────────────────────────────────────────────────

test("rule counts only include the sides the strategy trades", () => {
  const config: StrategyConfig = {
    ...defaultConfig(),
    buy_rules: [rsi("<", 30), rsi("<", 25)],
    sell_rules: [rsi(">", 70)],
    filters: [rsi(">", 10)],
    short_rules: [rsi(">", 80)],
    cover_rules: [rsi("<", 50)],
    short_filters: [],
  };
  assert.deepEqual(ruleCounts({ ...config, direction: "long" }), { entry: 2, exit: 1, filter: 1, total: 4 });
  assert.deepEqual(ruleCounts({ ...config, direction: "short" }), { entry: 1, exit: 1, filter: 0, total: 2 });
  assert.deepEqual(ruleCounts({ ...config, direction: "both" }), { entry: 3, exit: 2, filter: 1, total: 6 });
});

// ── Handoff ─────────────────────────────────────────────────────────────────────

test("the builder handoff returns the stashed strategy by id, and only the latest one", () => {
  resetImportHandoffForTests();
  const config = normalizeConfig(defaultConfig());
  const first = stashImportHandoff("First", config);
  const snapshot = readImportHandoff(first);
  assert.ok(snapshot);
  assert.equal(snapshot.name, "First");
  assert.equal(snapshot.config, config);
  assert.equal(readImportHandoff(first), snapshot, "stable identity, safe as a useSyncExternalStore snapshot");

  const second = stashImportHandoff("Second", config);
  assert.notEqual(second, first);
  assert.equal(readImportHandoff(first), null, "a newer import replaces the older one");
  assert.equal(readImportHandoff(second)?.name, "Second");
  assert.equal(readImportHandoff("missing"), null);

  resetImportHandoffForTests();
  assert.equal(readImportHandoff(second), null, "no storage under node: nothing survives a reset");
});
