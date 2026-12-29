import type { CoinSymbol } from "./coins";
import type { MonthlyReturn, StrategyConfig } from "./types";

/**
 * The research suite: parameter optimization, walk-forward validation and multi-coin portfolios.
 * Mirrors `backend/app/models_research.py` exactly.
 */

/** Objective metrics a sweep can be scored on. Higher is better for every one of them. */
export type ObjectiveMetric =
  | "sharpe_ratio"
  | "roi_pct"
  | "calmar_ratio"
  | "sortino_ratio"
  | "profit_factor"
  | "expectancy_pct"
  | "win_rate";

/** What a sweep varies. */
export type ParamKind = "config" | "rule_period" | "rule_rhs_period" | "rule_value" | "rule_delta_pct";

export type RuleListName = "buy_rules" | "sell_rules" | "filters" | "short_rules" | "cover_rules" | "short_filters";

/** Risk settings a sweep may touch; must stay in sync with models_research.ALLOWED_CONFIG_PARAMS. */
export const ALLOWED_CONFIG_PARAMS = [
  "stop_loss_pct",
  "take_profit_pct",
  "stop_loss_atr",
  "take_profit_atr",
  "time_stop_candles",
  "trailing_stop_atr",
  "trailing_stop_atr_period",
  "trailing_stop_pct",
  "breakeven_trigger_pct",
  "breakeven_offset_pct",
  "cooldown_candles",
  "leverage",
  "max_drawdown_pct",
  "position_size_pct",
  // Engine v7. A sizing knob only moves the result while its `sizing_mode` is selected.
  "partial_tp_pct",
  "partial_tp_size_pct",
  "target_vol_pct",
  "vol_lookback_bars",
  "risk_per_trade_pct",
  "max_consecutive_losses_pause",
  "loss_pause_candles",
] as const;

export type ConfigParamField = (typeof ALLOWED_CONFIG_PARAMS)[number];

/** Server-side caps, enforced in the UI so a doomed request is never sent. */
export const MAX_OPTIMIZE_COMBINATIONS = 100;
export const MAX_WF_EVALUATIONS = 250;
export const MAX_WF_GRID = 50;
export const MAX_PARAM_VALUES = 50;

export interface OptimizeParamSpec {
  kind: ParamKind;
  /** `kind === "config"`: which risk setting. */
  field?: string | null;
  /** `kind !== "config"`: which rule, in which list. */
  rule_list?: RuleListName | null;
  rule_index?: number | null;
  /** Keep mirrored rules (the same indicator on the buy/sell/short/cover sides) in step. */
  sync_matching?: boolean;
  label?: string | null;
  values: number[];
}

export interface OptimizeRequest {
  config: StrategyConfig;
  params: OptimizeParamSpec[];
  metric: ObjectiveMetric;
  min_trades: number;
}

/** One parameter combination and how it performed. */
export interface OptimizeCell {
  x: number;
  y?: number | null;
  /** `false` when the combination is not a valid strategy at all (and was never run). */
  valid: boolean;
  skipped_reason?: string | null;
  meets_min_trades: boolean;
  /** The objective metric, repeated so the heatmap colours one field. */
  score?: number | null;
  roi_pct?: number | null;
  buy_hold_roi_pct?: number | null;
  max_drawdown?: number | null;
  sharpe_ratio?: number | null;
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  win_rate?: number | null;
  profit_factor?: number | null;
  expectancy_pct?: number | null;
  total_trades: number;
  total_fees: number;
  total_funding: number;
}

export interface OptimizeResponse {
  metric: ObjectiveMetric;
  x_label: string;
  y_label?: string | null;
  x_values: number[];
  y_values: number[];
  baseline: OptimizeCell;
  best?: OptimizeCell | null;
  best_config?: StrategyConfig | null;
  cells: OptimizeCell[];
  total_combinations: number;
  valid_combinations: number;
  elapsed_ms: number;
}

export interface WalkForwardRequest {
  config: StrategyConfig;
  n_folds: number;
  in_sample_pct: number;
  /** `false` = rolling in-sample window, `true` = anchored to the first candle. */
  anchored: boolean;
  /** Empty = fixed stability; non-empty = re-optimize on every fold's in-sample slice. */
  params: OptimizeParamSpec[];
  metric: ObjectiveMetric;
  min_trades: number;
}

export interface WalkForwardFold {
  fold: number;
  is_start: string;
  is_end: string;
  oos_start: string;
  oos_end: string;
  /** Axis label -> chosen value; empty in fixed mode. */
  chosen_params: Record<string, number>;
  is_roi_pct: number;
  is_sharpe?: number | null;
  is_max_drawdown: number;
  is_trades: number;
  oos_roi_pct: number;
  oos_buy_hold_roi_pct: number;
  oos_sharpe?: number | null;
  oos_sortino?: number | null;
  oos_max_drawdown: number;
  oos_win_rate: number;
  oos_trades: number;
  oos_profit_factor?: number | null;
}

export type WalkForwardVerdict = "robust" | "moderate" | "weak" | "overfit";

export interface WalkForwardResponse {
  mode: "fixed" | "optimized";
  anchored: boolean;
  metric: ObjectiveMetric;
  n_folds: number;
  folds: WalkForwardFold[];
  /** Everything below is measured on the stitched out-of-sample curve. */
  oos_roi_pct: number;
  oos_buy_hold_roi_pct: number;
  oos_max_drawdown: number;
  oos_sharpe?: number | null;
  oos_sortino?: number | null;
  oos_total_trades: number;
  profitable_folds: number;
  beat_bh_folds: number;
  avg_is_roi_pct: number;
  avg_oos_roi_pct: number;
  /** Out-of-sample return as a % of in-sample return, per day; `null` when in-sample was flat. */
  wfe_pct?: number | null;
  verdict: WalkForwardVerdict;
  /** Unix seconds, chronological across every fold. */
  oos_times: number[];
  oos_equity: number[];
  /** Stitched buy & hold; `oos_benchmark[0]` is exactly the initial balance. */
  oos_benchmark: number[];
  elapsed_ms: number;
}

// ── Cross-coin portfolio ─────────────────────────────────────────────────────

/** `equal` splits the account evenly across the coins that ran; `custom` uses your own weights. */
export type AllocationMode = "equal" | "custom";

export interface PortfolioRequest {
  config: StrategyConfig;
  coins: CoinSymbol[];
  allocation: AllocationMode;
  /** Relative, not percentages: `{BTC: 3, ETH: 1}` is the same portfolio as `{BTC: 75, ETH: 25}`. */
  weights?: Record<string, number> | null;
}

/** How the strategy did on one coin, and what share of the portfolio that coin carried. */
export interface CoinBacktestRow {
  coin: CoinSymbol;
  status: "ok" | "unavailable";
  error?: string | null;
  /** Normalised share of the portfolio, in percent. 0 when the coin had no data. */
  weight_pct: number;
  /** This coin's history starts after the requested window: it sat in cash until it launched. */
  listing_clamped: boolean;
  actual_start_date?: string | null;
  actual_end_date?: string | null;
  final_balance?: number | null;
  roi_pct?: number | null;
  buy_hold_roi_pct?: number | null;
  /** `roi_pct - buy_hold_roi_pct`. */
  alpha_pct?: number | null;
  max_drawdown?: number | null;
  sharpe_ratio?: number | null;
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  win_rate?: number | null;
  profit_factor?: number | null;
  expectancy_pct?: number | null;
  total_trades: number;
  total_fees: number;
  total_funding: number;
  /** Downsampled unix seconds; empty for an unavailable coin. */
  times: number[];
  equity: number[];
}

export interface PortfolioResponse {
  allocation: AllocationMode;
  initial_balance: number;
  final_balance: number;
  roi_pct: number;
  buy_hold_roi_pct: number;
  max_drawdown: number;
  avg_single_coin_max_drawdown: number;
  /** Points of drawdown diversification saved; positive means the blend fell less than the average coin. */
  diversification_dd_reduction: number;
  sharpe_ratio?: number | null;
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  cagr_pct?: number | null;
  total_trades: number;
  total_fees: number;
  total_funding: number;
  profitable_coins: number;
  beat_bh_coins: number;
  available_coins: number;
  times: number[];
  equity: number[];
  benchmark: number[];
  monthly_returns: MonthlyReturn[];
  coins: CoinBacktestRow[];
  /** Only the coins that ran, in the order they were requested. */
  correlation_coins: string[];
  /** Pairwise correlation of per-candle equity returns; `null` where the pair barely overlaps. */
  correlation_matrix: (number | null)[][];
  elapsed_ms: number;
}

export const OBJECTIVE_METRICS: { value: ObjectiveMetric; label: string; hint: string }[] = [
  { value: "sharpe_ratio", label: "Sharpe ratio", hint: "Return per unit of volatility" },
  { value: "roi_pct", label: "Total return", hint: "Raw profit, volatility ignored" },
  { value: "calmar_ratio", label: "Calmar ratio", hint: "Annual return per unit of max drawdown" },
  { value: "sortino_ratio", label: "Sortino ratio", hint: "Return per unit of downside volatility" },
  { value: "profit_factor", label: "Profit factor", hint: "Gross profit over gross loss" },
  { value: "expectancy_pct", label: "Expectancy", hint: "Average return per trade" },
  { value: "win_rate", label: "Win rate", hint: "Share of trades that closed up" },
];

export const METRIC_LABELS: Record<ObjectiveMetric, string> = {
  sharpe_ratio: "Sharpe ratio",
  roi_pct: "Total return",
  calmar_ratio: "Calmar ratio",
  sortino_ratio: "Sortino ratio",
  profit_factor: "Profit factor",
  expectancy_pct: "Expectancy",
  win_rate: "Win rate",
};

/** Metrics measured in percent, so a score reads "+12.40%" rather than "12.40". */
export const PERCENT_METRICS: ReadonlySet<ObjectiveMetric> = new Set<ObjectiveMetric>([
  "roi_pct",
  "expectancy_pct",
  "win_rate",
]);

/** Format a score the way its metric is measured. */
export function formatScore(value: number | null | undefined, metric: ObjectiveMetric): string {
  if (value == null) return "—";
  if (metric === "profit_factor" && value >= 9999) return "∞";
  if (metric === "win_rate") return `${value.toFixed(1)}%`;
  if (PERCENT_METRICS.has(metric)) return `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(2)}%`;
  return value.toFixed(2);
}

// ── Monte Carlo stress test ──────────────────────────────────────────────────

/**
 * How the backtest's realised trades are re-sequenced:
 * - `shuffle`: a random permutation of the same trades. Every path ends at the real final balance,
 *   so only the *path* (drawdown) varies.
 * - `bootstrap`: sampling with replacement, so the final balance varies too.
 */
export type MonteCarloMethod = "shuffle" | "bootstrap";

/** Server-side bounds of `MonteCarloRequest`, enforced in the UI so a doomed request is never sent. */
export const MC_MIN_SIMULATIONS = 50;
export const MC_MAX_SIMULATIONS = 2000;
export const MC_MIN_RUIN_PCT = 5;
export const MC_MAX_RUIN_PCT = 99;
export const MC_MAX_SEED = 2_147_483_647;

export interface MonteCarloRequest {
  config: StrategyConfig;
  /** 50–2000. */
  simulations: number;
  method: MonteCarloMethod;
  /** A path counts towards the risk of ruin once its peak-to-trough drawdown reaches this. 5–99. */
  ruin_drawdown_pct: number;
  /** 0–2147483647. The same seed always draws the same paths. */
  seed: number;
}

/** The distribution of account equity after `trade_index` trades (0 = the initial balance). */
export interface MonteCarloPercentileBand {
  trade_index: number;
  p5: number;
  p25: number;
  p50: number;
  p75: number;
  p95: number;
  /** The real, chronological backtest's equity at this trade index. */
  actual: number;
}

export interface HistogramBin {
  bin_min: number;
  bin_max: number;
  count: number;
}

export interface MonteCarloSummary {
  simulations: number;
  trade_count: number;
  method: MonteCarloMethod;
  initial_balance: number;
  actual_final_balance: number;
  actual_roi_pct: number;
  /**
   * Measured on the closed-trade equity path, like the simulated drawdowns, so it is <= the
   * backtest's own candle-level `max_drawdown` (which also counts open-trade dips).
   */
  actual_max_drawdown_pct: number;
  median_final_balance: number;
  p5_final_balance: number;
  p95_final_balance: number;
  median_roi_pct: number;
  p5_roi_pct: number;
  p95_roi_pct: number;
  median_max_drawdown_pct: number;
  p95_max_drawdown_pct: number;
  worst_max_drawdown_pct: number;
  /** % of paths that end above `initial_balance`. */
  prob_profit_pct: number;
  /** % of paths whose max drawdown reaches `ruin_drawdown_pct`. */
  prob_ruin_pct: number;
  ruin_drawdown_pct: number;
  /** Every trade index up to 250 trades, evenly thinned beyond that (always keeps 0 and N). */
  bands: MonteCarloPercentileBand[];
  /** Up to 15 simulated equity paths, on the same x-axis as `bands`. */
  sample_paths: number[][];
  final_roi_histogram: HistogramBin[];
  elapsed_ms: number;
}
