export interface StrategyRule {
  indicator: string; // price | ema | rsi | atr | macd | macd_signal | macd_hist
  params: Record<string, number>; // { period } for ema / rsi / atr
  comparator: string; // > | < | crosses_above | crosses_below
  value: number | string; // a number, or a series: price, ema_50, rsi_14, macd_signal, ...
  delta_pct: number; // offset applied to a series value, in %
}

export interface StrategyConfig {
  buy_rules: StrategyRule[];
  sell_rules: StrategyRule[];
  filters: StrategyRule[];
  timeframe: string;
  initial_balance: number;
  exchange: string;
  position_size_pct: number;
  lookback_days: number;
  start_date: string | null;
  end_date: string | null;
  trailing_stop_atr: number | null;
  trailing_stop_atr_period: number;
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
  created_at?: string | null;
  last_result?: StrategySummary | null;
}

export type ExitReason = "sell_rule" | "trailing_stop" | "end_of_data";

export interface TradeRecord {
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  pnl: number;
  pnl_pct: number;
  exit_reason?: ExitReason | string | null;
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
  result: BacktestResult;
  candles: Candles;
  /** ema_N, rsi_N, atr_N, macd, macd_signal, macd_hist; aligned with candles.time. */
  indicators: Record<string, (number | null)[]>;
  /** Mark-to-market equity at each candle close. */
  equity: number[];
  /** Trailing stop level while in a position (only when the stop is enabled). */
  trailing_stop?: (number | null)[];
}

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
    timeframe: "1h",
    initial_balance: 10000,
    exchange: "binance",
    position_size_pct: 100,
    lookback_days: 365,
    start_date: null,
    end_date: null,
    trailing_stop_atr: null,
    trailing_stop_atr_period: 14,
  };
}
