import type { CoinSymbol } from "./coins";

export type { CoinSymbol };

export interface StrategyRule {
  indicator: string; // price | ema | sma | rsi | atr | macd* | bb_* | donchian_* | stoch_* | adx | roc | volume_ratio | drawdown | fear_greed | halving_days | days_since_halving | days_to_halving | month_of_year | day_of_week | day_of_month
  params: Record<string, number>; // { period } for the indicators that take one
  comparator: string; // > | < | crosses_above | crosses_below
  value: number | string; // a number, or a series: price, ema_50, rsi_14, macd_signal, fear_greed, ...
  delta_pct: number; // offset applied to a series value, in %
}

/** Which sides of the market a strategy is allowed to trade. */
export type Direction = "long" | "short" | "both";

/**
 * Everything added after the first release is optional, so strategies saved by an older version
 * (which simply omit those keys) still load and edit cleanly.
 */
export interface StrategyConfig {
  buy_rules: StrategyRule[];
  sell_rules: StrategyRule[];
  filters: StrategyRule[];
  /** "long", "short" or "both" (engine v3); absent from everything saved before it. */
  direction?: Direction;
  /** Short entry conditions. */
  short_rules?: StrategyRule[];
  /** Short exit (cover) conditions. */
  cover_rules?: StrategyRule[];
  /** Gate short entries only. */
  short_filters?: StrategyRule[];
  short_logic?: "and" | "or";
  cover_logic?: "and" | "or";
  /** Isolated margin multiplier; 1 = spot. */
  leverage?: number;
  /** Asset traded by this strategy (defaults to "BTC" for legacy configs). */
  coin?: CoinSymbol;
  timeframe: string;
  initial_balance: number;
  exchange: string;
  position_size_pct: number;
  lookback_days: number;
  start_date: string | null;
  end_date: string | null;
  trailing_stop_atr: number | null;
  trailing_stop_atr_period: number;
  /** "and" = every rule must hold, "or" = any one of them. */
  buy_logic?: "and" | "or";
  sell_logic?: "and" | "or";
  /** % below the entry price. */
  stop_loss_pct?: number | null;
  /** % above the entry price. */
  take_profit_pct?: number | null;
  /** % below the high watermark since entry. */
  trailing_stop_pct?: number | null;
  /** Portfolio circuit breaker: liquidate and stop trading below this drawdown from peak equity. */
  max_drawdown_pct?: number | null;
  /** Candles to wait after closing a trade before re-entering. */
  cooldown_candles?: number;
  /** % move in favour that arms the profit-lock stop (engine v4); `null` = off. */
  breakeven_trigger_pct?: number | null;
  /** % profit from entry the armed stop sits at; 0 = plain breakeven. */
  breakeven_offset_pct?: number;
}

export interface StrategySummary {
  final_balance: number | null;
  roi_pct: number | null;
  win_rate: number | null;
  total_trades: number | null;
  max_drawdown: number | null;
  total_fees: number | null;
  created_at: string | null;
}

export interface Strategy {
  id: string;
  name: string;
  config: StrategyConfig;
  /** Owner, or `null` for a legacy/unowned strategy that stays visible to everyone. */
  user_id?: string | null;
  created_at?: string | null;
  last_result?: StrategySummary | null;
}

export type ExitReason =
  | "sell_rule"
  | "cover_rule"
  | "trailing_stop"
  | "stop_loss"
  | "take_profit"
  | "breakeven_stop"
  | "max_drawdown"
  | "liquidation"
  | "end_of_data";

export interface TradeRecord {
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  pnl: number;
  pnl_pct: number;
  /** Absent on results produced before engine v3; those runs are long-only. */
  side?: "long" | "short";
  exit_reason?: ExitReason | string | null;
  /** Entry signal type and human-readable trigger descriptions for chart hover tooltips. */
  entry_reason?: string | null;
  entry_detail?: string | null;
  exit_detail?: string | null;
}

export interface BacktestResult {
  id?: string | null;
  strategy_id?: string | null;
  final_balance: number;
  roi_pct: number;
  win_rate: number;
  total_trades: number;
  max_drawdown: number;
  total_fees: number;
  buy_hold_roi_pct: number;
  profit_factor: number | null;
  avg_trade_pct: number;
  exposure_pct: number;
  sharpe_ratio: number | null;
  winning_trades: number;
  losing_trades: number;
  /** Split of `total_trades` by side (engine v3); absent on older results. */
  long_trades?: number;
  short_trades?: number;
  /** Positions wiped out by the isolated-margin liquidation. */
  liquidations?: number;
  /** The max-drawdown circuit breaker liquidated the position and stopped the run. */
  halted_by_drawdown?: boolean;
  drawdown_halt_date?: string | null;
  trades: TradeRecord[];
}

/** Columnar candles: every array is aligned with `time` (unix seconds, candle open). */
export interface Candles {
  time: number[];
  open: number[];
  high: number[];
  low: number[];
  close: number[];
  volume: number[];
}

export interface BacktestResponse {
  /**
   * Backend engine schema version: >= 2 supports intrabar stops, % trail, SL/TP, max DD, cooldown
   * and OR logic, >= 3 adds Long/Short and leverage, >= 4 adds the breakeven / profit-lock stop.
   */
  engine_version?: number;
  coin?: CoinSymbol;
  result: BacktestResult;
  candles: Candles;
  /** ema_N, sma_N, rsi_N, bb_upper_N, stoch_k_N, adx_N, macd, fear_greed, …; aligned with candles.time. */
  indicators: Record<string, (number | null)[]>;
  /** Mark-to-market equity at each candle close. */
  equity: number[];
  /** Exit levels while in a position; each is only present when that exit is enabled. */
  trailing_stop?: (number | null)[];
  stop_loss?: (number | null)[];
  take_profit?: (number | null)[];
  breakeven_stop?: (number | null)[];
}

export const DIRECTIONS = [
  { value: "long", label: "Long only" },
  { value: "short", label: "Short only" },
  { value: "both", label: "Long & Short" },
] as const;

/** Isolated margin cap; must stay in sync with models.MAX_LEVERAGE. */
export const MAX_LEVERAGE = 20;

export const EXCHANGES = [
  { value: "binance", label: "Binance", fee: 0.1 },
  { value: "kraken", label: "Kraken", fee: 0.26 },
  { value: "hyperliquid", label: "Hyperliquid", fee: 0.035 },
] as const;

export const TIMEFRAME_UNITS = [
  { value: "h", label: "Hours" },
  { value: "d", label: "Days" },
  { value: "w", label: "Weeks" },
] as const;

export const LOOKBACK_OPTIONS = [
  { days: 30, label: "Last month" },
  { days: 90, label: "Last 3 months" },
  { days: 182, label: "Last 6 months" },
  { days: 365, label: "Last year" },
  { days: 730, label: "Last 2 years" },
  { days: 1095, label: "Last 3 years" },
  { days: 1460, label: "Last 4 years" },
  { days: 1825, label: "Last 5 years" },
  { days: 2190, label: "Last 6 years" },
  { days: 2555, label: "Last 7 years" },
  { days: 2920, label: "Last 8 years" },
  { days: 3650, label: "All history (since Aug 2017)" },
] as const;

export const FIRST_CANDLE_DATE = "2017-08-17";

export function defaultConfig(): StrategyConfig {
  return {
    buy_rules: [{ indicator: "rsi", params: { period: 14 }, comparator: "<", value: 30, delta_pct: 0 }],
    sell_rules: [{ indicator: "rsi", params: { period: 14 }, comparator: ">", value: 70, delta_pct: 0 }],
    filters: [],
    direction: "long",
    short_rules: [],
    cover_rules: [],
    short_filters: [],
    short_logic: "and",
    cover_logic: "and",
    leverage: 1,
    coin: "BTC",
    timeframe: "1h",
    initial_balance: 10000,
    exchange: "binance",
    position_size_pct: 100,
    lookback_days: 365,
    start_date: null,
    end_date: null,
    trailing_stop_atr: null,
    trailing_stop_atr_period: 14,
    buy_logic: "and",
    sell_logic: "and",
    stop_loss_pct: null,
    take_profit_pct: null,
    trailing_stop_pct: null,
    max_drawdown_pct: null,
    cooldown_candles: 0,
    breakeven_trigger_pct: null,
    breakeven_offset_pct: 0,
  };
}
