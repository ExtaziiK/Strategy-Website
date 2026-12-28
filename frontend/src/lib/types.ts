import type { CoinSymbol } from "./coins";

export type { CoinSymbol };

export interface StrategyRule {
  indicator: string;
  params: Record<string, number>; // { period } for the indicators that take one
  comparator: string; // > | < | crosses_above | crosses_below
  value: number | string; // a number, or a series: price, ema_50, vwap_20, supertrend_10, rsi_14, ...
  delta_pct: number; // offset applied to a series value, in %
  /**
   * Evaluate this rule on a *higher* timeframe than the strategy's (engine v5), e.g. a 1d EMA
   * filter on a 4h strategy. Absent/`null` means the strategy's own timeframe.
   */
  timeframe?: string | null;
  /**
   * Consecutive closed candles a `>` / `<` condition must hold before firing (engine v6).
   * `1` (or omitted) means fire immediately on the first bar; ignored for crossing comparators.
   */
  confirm_bars?: number;
}

/** Which sides of the market a strategy is allowed to trade. */
export type Direction = "long" | "short" | "both";

/** How a backtest books perpetual funding (engine v5). */
export type FundingMode = "off" | "fixed" | "historical";

/**
 * How much of the balance a new position commits (engine v7). "fixed_pct" is `position_size_pct`
 * exactly; the other two only ever scale *down* from it, so `position_size_pct` is their cap.
 */
export type SizingMode = "fixed_pct" | "volatility_target" | "risk_per_trade";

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
  /** % adverse offset applied to every market fill (engine v5); 0 = perfect fills. */
  slippage_pct?: number;
  /** Perpetual funding model (engine v5); "off" on everything saved before it. */
  funding_mode?: FundingMode;
  /** % per 8h interval charged to longs when `funding_mode` is "fixed" (negative = longs earn). */
  funding_rate_8h?: number;
  /** Fixed ATR-multiple stop loss anchored to entry ATR (engine v6); `null` = off. */
  stop_loss_atr?: number | null;
  /** Fixed ATR-multiple take profit anchored to entry ATR (engine v6); `null` = off. */
  take_profit_atr?: number | null;
  /** Exit open positions at candle close after holding this many bars (engine v6); 0 = off. */
  time_stop_candles?: number;
  /** News Reactor: block new longs while news_sentiment is below this score (-100..100). */
  news_block_long_below?: number | null;
  /** News Reactor: block new shorts while news_sentiment is above this score (-100..100). */
  news_block_short_above?: number | null;
  /** News Reactor: emergency-close open positions when adverse news score reaches ±this level (1..100). */
  news_emergency_exit_score?: number | null;
  /** Dynamic position sizing (engine v7); absent (= "fixed_pct") on everything saved before it. */
  sizing_mode?: SizingMode;
  /** Annualised volatility target in % (`sizing_mode` "volatility_target"); `null` = off. */
  target_vol_pct?: number | null;
  /** Closed candles of log returns behind the realised volatility (2..500). */
  vol_lookback_bars?: number;
  /** % of equity lost if the tightest initial stop is hit (`sizing_mode` "risk_per_trade"); `null` = off. */
  risk_per_trade_pct?: number | null;
  /** % favourable move from entry that scales out a slice, once (engine v7); `null` = off. */
  partial_tp_pct?: number | null;
  /** % of the position closed by the partial take profit (5..95). */
  partial_tp_size_pct?: number;
  /** Arm the breakeven / profit-lock stop (at `breakeven_offset_pct`) on the runner once the partial fills. */
  partial_tp_move_sl_to_be?: boolean;
  /** Losing positions in a row that trigger the loss-streak pause (engine v7); 0 = off. */
  max_consecutive_losses_pause?: number;
  /** Candles new entries stay blocked once the loss-streak pause triggers; 0 = off. */
  loss_pause_candles?: number;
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
  | "time_stop"
  | "news_shock"
  | "max_drawdown"
  | "liquidation"
  | "partial_tp"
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
  /**
   * "partial_tp" (engine v7) is one scaled-out slice of a position that stayed open: its pnl /
   * pnl_pct / funding_pnl cover that slice only, and the runner is a record of its own.
   */
  exit_reason?: ExitReason | string | null;
  /** Entry signal type and human-readable trigger descriptions for chart hover tooltips. */
  entry_reason?: string | null;
  entry_detail?: string | null;
  exit_detail?: string | null;
  /** Net funding earned (+) or paid (−) in USD while the position was open (engine v5). */
  funding_pnl?: number;
  /** Maximum Adverse Excursion: worst leveraged return against the entry while open; `<= 0`. */
  mae_pct?: number | null;
  /** Maximum Favorable Excursion: best leveraged return in favour while open; `>= 0`. */
  mfe_pct?: number | null;
  /** Holding time from the entry fill to the exit fill, in hours. */
  duration_hours?: number | null;
}

/** One calendar month (UTC) of the equity curve, compounded from the previous month's close. */
export interface MonthlyReturn {
  year: number;
  month: number; // 1-12
  return_pct: number;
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
  /** Times the partial take profit scaled out of a position (engine v7). */
  partial_exits?: number;
  /** Times the consecutive-loss circuit breaker paused new entries (engine v7). */
  loss_pauses?: number;
  /** The max-drawdown circuit breaker liquidated the position and stopped the run. */
  halted_by_drawdown?: boolean;
  drawdown_halt_date?: string | null;
  /** Net funding P&L across the run in USD (engine v5); positive = earned, negative = paid. */
  total_funding?: number;
  /** Estimated total slippage drag in USD across every fill (engine v5); always >= 0. */
  total_slippage?: number;
  /**
   * Deeper quant analytics. Every field is optional: a result stored by an older backend simply
   * omits them, and the UI hides whatever is missing rather than rendering a hole.
   */
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  /** `null` for windows shorter than 30 days, where annualising says nothing. */
  cagr_pct?: number | null;
  expectancy_pct?: number | null;
  avg_win_pct?: number | null;
  avg_loss_pct?: number | null;
  best_trade_pct?: number | null;
  worst_trade_pct?: number | null;
  max_consecutive_wins?: number;
  max_consecutive_losses?: number;
  avg_trade_duration_hours?: number | null;
  avg_mae_pct?: number | null;
  avg_mfe_pct?: number | null;
  monthly_returns?: MonthlyReturn[];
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

export type NewsImpact = "low" | "medium" | "high" | "critical";

export interface NewsEventRecord {
  id: string;
  timestamp: string;
  title: string;
  source: string;
  url: string;
  coins: string[];
  sentiment: number;
  impact: NewsImpact;
  category: string;
}

export interface LiveNewsResponse {
  coin: string;
  updated_at: string;
  sentiment_24h: number;
  shock_24h: number;
  volume_24h: number;
  regime: "euphoria" | "bullish" | "neutral" | "bearish" | "panic";
  headline_count_24h: number;
  bullish_count: number;
  bearish_count: number;
  neutral_count: number;
  headlines: NewsEventRecord[];
}

export interface BacktestResponse {
  /**
   * Backend engine schema version: >= 2 supports intrabar stops, % trail, SL/TP, max DD, cooldown
   * and OR logic, >= 3 adds Long/Short and leverage, >= 4 adds the breakeven / profit-lock stop,
   * >= 5 adds slippage, funding rates, and multi-timeframe rules, >= 6 adds pro indicators,
   * confirm bars, ATR SL/TP, time stops, and the news reactor, >= 7 adds HMA / EMA slope /
   * Keltner width / OBV, dynamic position sizing, the partial take profit and the loss-streak pause.
   */
  engine_version?: number;
  coin?: CoinSymbol;
  result: BacktestResult;
  candles: Candles;
  /** ema_N, sma_N, rsi_N, bb_upper_N, stoch_k_N, adx_N, macd, fear_greed, news_sentiment, …; aligned with candles.time. */
  indicators: Record<string, (number | null)[]>;
  /** Mark-to-market equity at each candle close. */
  equity: number[];
  /** Exit levels while in a position; each is only present when that exit is enabled. */
  trailing_stop?: (number | null)[];
  stop_loss?: (number | null)[];
  take_profit?: (number | null)[];
  breakeven_stop?: (number | null)[];
  /** Pending partial take-profit level (engine v7), up to and including the candle it fills on. */
  partial_tp?: (number | null)[];
  /** Notable crypto/macro news events inside the backtest window when news indicators/guardrails are used. */
  news_events?: NewsEventRecord[];
}

export const SIZING_MODES = [
  { value: "fixed_pct", label: "Fixed %" },
  { value: "volatility_target", label: "Volatility target" },
  { value: "risk_per_trade", label: "Risk per trade" },
] as const;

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
    slippage_pct: 0,
    funding_mode: "off",
    funding_rate_8h: 0.01,
    stop_loss_atr: null,
    take_profit_atr: null,
    time_stop_candles: 0,
    news_block_long_below: null,
    news_block_short_above: null,
    news_emergency_exit_score: null,
    sizing_mode: "fixed_pct",
    target_vol_pct: null,
    vol_lookback_bars: 20,
    risk_per_trade_pct: null,
    partial_tp_pct: null,
    partial_tp_size_pct: 50,
    partial_tp_move_sl_to_be: false,
    max_consecutive_losses_pause: 0,
    loss_pause_candles: 0,
  };
}
