/**
 * Display helpers for a live bot's Engine v7 state (dynamic sizing, partial take profit and the
 * loss-streak pause), shared by the bot card and its execution monitor so both say the same thing.
 */
import type { EngineV7State } from "./bot-types";
import type { StrategyConfig } from "./types";

type SizingConfig = Pick<StrategyConfig, "position_size_pct" | "sizing_mode" | "target_vol_pct" | "risk_per_trade_pct">;

/** `1.5` → "1.5%", `2` → "2%": at most two decimals, no trailing zeros. */
const trimPct = (value: number) => `${Number(value.toFixed(2))}%`;

const positive = (value: number | null | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value) && value > 0;

/** "42%" for a sizable allocation, "4.5%" below 10% where the decimal still matters. */
export function formatSizePct(pct: number): string {
  if (!Number.isFinite(pct)) return "—";
  const rounded = Math.abs(pct) >= 10 ? Math.round(pct) : Math.round(pct * 10) / 10;
  return `${rounded}%`;
}

/** "1 candle left" / "3 candles left". */
export function candlesLeft(count: number): string {
  const n = Math.max(0, Math.trunc(count));
  return `${n} candle${n === 1 ? "" : "s"} left`;
}

/**
 * The dynamic sizing mode actually in effect: `"volatility_target"`, `"risk_per_trade"` or null.
 * A dynamic mode without its target sizes exactly like fixed (the engine falls back to
 * `position_size_pct`), so it is reported as null too.
 */
export function dynamicSizingMode(
  mode: string | null | undefined,
  config: SizingConfig,
): "volatility_target" | "risk_per_trade" | null {
  const active = mode ?? config.sizing_mode ?? "fixed_pct";
  if (active === "volatility_target" && positive(config.target_vol_pct)) return "volatility_target";
  if (active === "risk_per_trade" && positive(config.risk_per_trade_pct)) return "risk_per_trade";
  return null;
}

/** The bot card's sizing badge, e.g. "Vol target · 42% size" or "Risk 1% · 35% size"; null for fixed sizing. */
export function sizingBadge(engine: EngineV7State | null | undefined, config: SizingConfig): string | null {
  if (!engine || typeof engine.effective_size_pct !== "number" || !Number.isFinite(engine.effective_size_pct)) {
    return null;
  }
  const mode = dynamicSizingMode(engine.sizing_mode, config);
  if (!mode) return null;
  const label = mode === "volatility_target" ? "Vol target" : `Risk ${trimPct(config.risk_per_trade_pct as number)}`;
  return `${label} · ${formatSizePct(engine.effective_size_pct)} size`;
}

/** How the allocation is chosen, for the execution monitor: "Risk 1% per trade · cap 100%". */
export function sizingDetail(mode: string | null | undefined, config: SizingConfig): string {
  const cap = trimPct(config.position_size_pct);
  switch (dynamicSizingMode(mode, config)) {
    case "volatility_target":
      return `Vol target ${trimPct(config.target_vol_pct as number)} annualised · cap ${cap}`;
    case "risk_per_trade":
      return `Risk ${trimPct(config.risk_per_trade_pct as number)} per trade · cap ${cap}`;
    default:
      return `Fixed ${cap} of capital`;
  }
}
