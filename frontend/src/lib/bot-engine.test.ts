import assert from "node:assert/strict";
import test from "node:test";
import { candlesLeft, dynamicSizingMode, formatSizePct, sizingBadge, sizingDetail } from "./bot-engine";
import type { EngineV7State } from "./bot-types";
import type { StrategyConfig } from "./types";

function engine(overrides: Partial<EngineV7State> = {}): EngineV7State {
  return {
    sizing_mode: "fixed_pct",
    effective_size_pct: 100,
    partial_tp_enabled: false,
    partial_tp_pct: null,
    partial_tp_size_pct: null,
    partial_tp_move_sl_to_be: false,
    partial_tp_price: null,
    partial_tp_taken: false,
    position_realized_pnl_usd: 0,
    consecutive_losses: 0,
    max_consecutive_losses_pause: 0,
    loss_pause_candles: 0,
    loss_pause_active: false,
    loss_pause_remaining_candles: 0,
    loss_pause_until_candle_ms: null,
    loss_pauses: 0,
    ...overrides,
  };
}

const config = (overrides: Partial<StrategyConfig> = {}) => ({
  position_size_pct: 100,
  sizing_mode: "fixed_pct" as StrategyConfig["sizing_mode"],
  target_vol_pct: null,
  risk_per_trade_pct: null,
  ...overrides,
});

test("formatSizePct rounds big allocations and keeps one decimal below 10%", () => {
  assert.equal(formatSizePct(41.8734), "42%");
  assert.equal(formatSizePct(100), "100%");
  assert.equal(formatSizePct(4.56), "4.6%");
  assert.equal(formatSizePct(1), "1%");
  assert.equal(formatSizePct(Number.NaN), "—");
});

test("candlesLeft pluralises and never goes negative", () => {
  assert.equal(candlesLeft(1), "1 candle left");
  assert.equal(candlesLeft(3), "3 candles left");
  assert.equal(candlesLeft(0), "0 candles left");
  assert.equal(candlesLeft(-2), "0 candles left");
});

test("dynamicSizingMode needs both the mode and its target", () => {
  assert.equal(dynamicSizingMode("volatility_target", config({ target_vol_pct: 40 })), "volatility_target");
  assert.equal(dynamicSizingMode("risk_per_trade", config({ risk_per_trade_pct: 1 })), "risk_per_trade");
  // Without a target the engine sizes exactly like fixed.
  assert.equal(dynamicSizingMode("volatility_target", config()), null);
  assert.equal(dynamicSizingMode("risk_per_trade", config({ risk_per_trade_pct: 0 })), null);
  assert.equal(dynamicSizingMode("fixed_pct", config({ target_vol_pct: 40 })), null);
});

test("dynamicSizingMode falls back to the strategy's mode when the engine reports none", () => {
  assert.equal(dynamicSizingMode(undefined, config({ sizing_mode: "risk_per_trade", risk_per_trade_pct: 2 })), "risk_per_trade");
  assert.equal(dynamicSizingMode(undefined, { position_size_pct: 100 }), null);
});

test("sizingBadge labels each dynamic mode with the allocation it commits", () => {
  assert.equal(
    sizingBadge(engine({ sizing_mode: "volatility_target", effective_size_pct: 41.9 }), config({ target_vol_pct: 40 })),
    "Vol target · 42% size",
  );
  assert.equal(
    sizingBadge(engine({ sizing_mode: "risk_per_trade", effective_size_pct: 35.2 }), config({ risk_per_trade_pct: 1 })),
    "Risk 1% · 35% size",
  );
  assert.equal(
    sizingBadge(engine({ sizing_mode: "risk_per_trade", effective_size_pct: 4.25 }), config({ risk_per_trade_pct: 0.5 })),
    "Risk 0.5% · 4.3% size",
  );
});

test("sizingBadge stays quiet for fixed sizing, a pre-v7 backend or a missing preview", () => {
  assert.equal(sizingBadge(engine(), config()), null);
  assert.equal(sizingBadge(undefined, config({ sizing_mode: "volatility_target", target_vol_pct: 40 })), null);
  assert.equal(
    sizingBadge(engine({ sizing_mode: "volatility_target", effective_size_pct: null }), config({ target_vol_pct: 40 })),
    null,
  );
});

test("sizingDetail explains how the allocation is chosen", () => {
  assert.equal(sizingDetail("fixed_pct", config({ position_size_pct: 50 })), "Fixed 50% of capital");
  assert.equal(
    sizingDetail("volatility_target", config({ target_vol_pct: 40, position_size_pct: 80 })),
    "Vol target 40% annualised · cap 80%",
  );
  assert.equal(sizingDetail("risk_per_trade", config({ risk_per_trade_pct: 1.25 })), "Risk 1.25% per trade · cap 100%");
  assert.equal(sizingDetail("risk_per_trade", config()), "Fixed 100% of capital");
});
