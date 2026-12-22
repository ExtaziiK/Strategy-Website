import { defaultConfig, type StrategyConfig, type StrategyRule } from "./types";

export interface Template {
  key: string;
  name: string;
  description: string;
  config: StrategyConfig;
}

const rule = (
  indicator: string,
  comparator: string,
  value: number | string,
  period?: number,
  delta_pct = 0,
): StrategyRule => ({ indicator, params: period ? { period } : {}, comparator, value, delta_pct });

const base = defaultConfig();

export const TEMPLATES: Template[] = [
  {
    key: "rsi-reversion",
    name: "RSI mean reversion",
    description: "Buy oversold dips, sell when overbought.",
    config: { ...base },
  },
  {
    key: "ema-regime-ls",
    name: "EMA 50/200 regime trend (L+S)",
    description: "Long above EMA 50 in bull regimes, short below EMA 50 in bear regimes, cash in chop.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 1095,
      exchange: "hyperliquid",
      direction: "both",
      leverage: 1,
      buy_rules: [rule("price", ">", "ema_50")],
      sell_rules: [rule("price", "<", "ema_50")],
      filters: [rule("ema", ">", "ema_200", 50)],
      short_rules: [rule("price", "<", "ema_50")],
      cover_rules: [rule("price", ">", "ema_50")],
      short_filters: [rule("ema", "<", "ema_200", 50)],
    },
  },
  {
    key: "btc-halving-cycle",
    name: "BTC halving cycle (L+S)",
    description: "Long 6 months before each BTC halving, flip short 1 year after until 2 years after, then sit in cash.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 2920,
      exchange: "hyperliquid",
      direction: "both",
      leverage: 1,
      buy_rules: [rule("halving_days", ">", -180), rule("halving_days", "<", 365)],
      buy_logic: "and",
      sell_rules: [rule("halving_days", ">", 365)],
      sell_logic: "and",
      short_rules: [rule("halving_days", ">", 365), rule("halving_days", "<", 730)],
      short_logic: "and",
      cover_rules: [rule("halving_days", ">", 730), rule("halving_days", "<", 365)],
      cover_logic: "or",
    },
  },
  {
    key: "btc-halving-ema-hybrid",
    name: "Halving cycle + EMA 20/50 trend (L+S)",
    description: "Combine event timeframes with technicals: trade EMA 20/50 long in the halving bull window and short in the post-halving bear window.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 3650,
      exchange: "hyperliquid",
      direction: "both",
      leverage: 1,
      buy_rules: [rule("ema", ">", "ema_50", 20)],
      sell_rules: [rule("ema", "<", "ema_50", 20), rule("halving_days", ">", 365)],
      sell_logic: "or",
      filters: [rule("halving_days", ">", -180), rule("halving_days", "<", 365)],
      short_rules: [rule("ema", "<", "ema_50", 20)],
      cover_rules: [rule("ema", ">", "ema_50", 20), rule("halving_days", ">", 730), rule("halving_days", "<", 365)],
      cover_logic: "or",
      short_filters: [rule("halving_days", ">", 365), rule("halving_days", "<", 730)],
    },
  },
  {
    key: "ema-crossover",
    name: "EMA 20/50 crossover",
    description: "Ride trends when the fast EMA crosses the slow one.",
    config: {
      ...base,
      timeframe: "4h",
      lookback_days: 1095,
      buy_rules: [rule("ema", "crosses_above", "ema_50", 20)],
      sell_rules: [rule("ema", "crosses_below", "ema_50", 20)],
    },
  },
  {
    key: "trend-pullback",
    name: "Trend pullback + ATR stop",
    description: "Buy RSI pullbacks above the 200 EMA, exit on a 3× ATR trailing stop.",
    config: {
      ...base,
      timeframe: "4h",
      lookback_days: 1460,
      buy_rules: [rule("rsi", "<", 40, 14)],
      sell_rules: [],
      filters: [rule("price", ">", "ema_200")],
      trailing_stop_atr: 3,
      trailing_stop_atr_period: 14,
    },
  },
  {
    key: "macd-momentum",
    name: "MACD momentum",
    description: "Enter on bullish MACD crosses, exit on bearish ones.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 2190,
      buy_rules: [rule("macd", "crosses_above", "macd_signal")],
      sell_rules: [rule("macd", "crosses_below", "macd_signal")],
    },
  },
  {
    key: "golden-cross",
    name: "Golden cross",
    description: "The classic long-term trend signal: EMA 50 vs EMA 200.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 3650,
      buy_rules: [rule("ema", "crosses_above", "ema_200", 50)],
      sell_rules: [rule("ema", "crosses_below", "ema_200", 50)],
    },
  },
  {
    key: "fear-greed-contrarian",
    name: "Fear & Greed contrarian",
    description: "Buy the market when sentiment is fearful, sell it into extreme greed.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 2190,
      buy_rules: [rule("fear_greed", "<", 25), rule("rsi", "<", 45, 14)],
      sell_rules: [rule("fear_greed", ">", 75), rule("rsi", ">", 75, 14)],
      sell_logic: "or",
      stop_loss_pct: 12,
      max_drawdown_pct: 25,
    },
  },
  {
    key: "drawdown-dip-buyer",
    name: "BTC drawdown dip buyer",
    description: "Buy deep drawdowns from the 180-day high while sentiment is fearful.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 2190,
      buy_rules: [rule("drawdown", ">", 25, 180), rule("fear_greed", "<", 30)],
      sell_rules: [rule("rsi", ">", 70, 14)],
      take_profit_pct: 40,
      trailing_stop_pct: 12,
      cooldown_candles: 5,
    },
  },
  {
    key: "bollinger-reversion",
    name: "Bollinger mean reversion",
    description: "Fade moves outside the bands while ADX says the market is ranging.",
    config: {
      ...base,
      timeframe: "4h",
      lookback_days: 1095,
      buy_rules: [rule("price", "crosses_below", "bb_lower_20")],
      sell_rules: [rule("price", "crosses_above", "bb_upper_20")],
      filters: [rule("adx", "<", 25, 14)],
      stop_loss_pct: 6,
      take_profit_pct: 12,
    },
  },
  {
    key: "ema50-trend-long",
    name: "Price vs EMA 50 trend",
    description: "Stay long above the daily 50 EMA and move to cash below it.",
    config: {
      ...base,
      timeframe: "1d",
      lookback_days: 1095,
      direction: "long",
      leverage: 1,
      buy_rules: [rule("price", ">", "ema_50")],
      sell_rules: [rule("price", "<", "ema_50")],
    },
  },
  {
    key: "ema-4h-regime-ls",
    name: "4H EMA 20/50/400 regime (L+S)",
    description: "Ride 4-hour trend expansions both long and short above/below the 400 EMA with 0.5% buffer and 4% stop.",
    config: {
      ...base,
      timeframe: "4h",
      lookback_days: 1095,
      exchange: "hyperliquid",
      direction: "both",
      leverage: 1,
      buy_rules: [rule("ema", ">", "ema_50", 20, 0.5)],
      sell_rules: [rule("ema", "<", "ema_50", 20, 0.5)],
      filters: [rule("ema", ">", "ema_400", 50)],
      short_rules: [rule("ema", "<", "ema_50", 20, 0.5)],
      cover_rules: [rule("ema", ">", "ema_50", 20, 0.5)],
      short_filters: [rule("ema", "<", "ema_400", 50)],
      stop_loss_pct: 4,
    },
  },
  {
    key: "donchian-breakout",
    name: "Donchian breakout + volume",
    description: "Trade 20-candle breakouts confirmed by above-average volume.",
    config: {
      ...base,
      timeframe: "4h",
      lookback_days: 1460,
      buy_rules: [rule("price", "crosses_above", "donchian_high_20"), rule("volume_ratio", ">", 1.3, 20)],
      sell_rules: [rule("price", "crosses_below", "donchian_low_10")],
      trailing_stop_atr: 3,
      trailing_stop_atr_period: 14,
      max_drawdown_pct: 20,
    },
  },
];

export function findTemplate(key: string | null | undefined): Template | undefined {
  return key ? TEMPLATES.find((t) => t.key === key) : undefined;
}
