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
];

export function findTemplate(key: string | null | undefined): Template | undefined {
  return key ? TEMPLATES.find((t) => t.key === key) : undefined;
}
