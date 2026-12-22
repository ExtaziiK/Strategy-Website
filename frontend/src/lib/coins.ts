/** Supported trading & backtesting assets — kept in sync with backend `app/coins.py`. */

export type CoinSymbol = "BTC" | "ETH" | "SOL" | "DOGE" | "HYPE" | "XMR";

export interface CoinMeta {
  symbol: CoinSymbol;
  name: string;
  pair: string;
  sourceLabel: string;
  listingDate: string;
  priceDecimals: number;
  szDecimals: number;
  hlMaxLeverage: number;
  /** Distinct subtle badge accent colour (matches the obsidian-emerald terminal theme). */
  color: string;
}

export const COINS: readonly CoinMeta[] = [
  {
    symbol: "BTC",
    name: "Bitcoin",
    pair: "BTC/USDT",
    sourceLabel: "Binance Spot",
    listingDate: "2017-08-17",
    priceDecimals: 2,
    szDecimals: 5,
    hlMaxLeverage: 20,
    color: "#f7931a",
  },
  {
    symbol: "ETH",
    name: "Ethereum",
    pair: "ETH/USDT",
    sourceLabel: "Binance Spot",
    listingDate: "2017-08-17",
    priceDecimals: 2,
    szDecimals: 4,
    hlMaxLeverage: 20,
    color: "#818cf8",
  },
  {
    symbol: "SOL",
    name: "Solana",
    pair: "SOL/USDT",
    sourceLabel: "Binance Spot",
    listingDate: "2020-08-11",
    priceDecimals: 3,
    szDecimals: 2,
    hlMaxLeverage: 20,
    color: "#34d399",
  },
  {
    symbol: "DOGE",
    name: "Dogecoin",
    pair: "DOGE/USDT",
    sourceLabel: "Binance Spot",
    listingDate: "2019-07-05",
    priceDecimals: 6,
    szDecimals: 0,
    hlMaxLeverage: 10,
    color: "#facc15",
  },
  {
    symbol: "HYPE",
    name: "Hyperliquid",
    pair: "HYPE/USD",
    sourceLabel: "Hyperliquid",
    listingDate: "2024-12-05",
    priceDecimals: 4,
    szDecimals: 2,
    hlMaxLeverage: 10,
    color: "#97fce4",
  },
  {
    symbol: "XMR",
    name: "Monero",
    pair: "XMR/USDT",
    sourceLabel: "Binance Futures",
    listingDate: "2020-02-03",
    priceDecimals: 2,
    szDecimals: 3,
    hlMaxLeverage: 5,
    color: "#fb923c",
  },
] as const;

const BY_SYMBOL = new Map<string, CoinMeta>(COINS.map((c) => [c.symbol, c]));

export function normalizeCoin(coin?: string | null): CoinSymbol {
  const key = (coin ?? "BTC").trim().toUpperCase();
  return (BY_SYMBOL.has(key) ? key : "BTC") as CoinSymbol;
}

export function coinMeta(coin?: string | null): CoinMeta {
  return BY_SYMBOL.get(normalizeCoin(coin)) ?? COINS[0];
}

export function coinOf(config?: { coin?: string | null } | null): CoinSymbol {
  return normalizeCoin(config?.coin);
}

/** Price step for lightweight-charts axes so sub-dollar assets like DOGE scale cleanly. */
export function priceMinMove(samplePrice: number, coin?: string | null): number {
  const meta = coinMeta(coin);
  const decimals =
    samplePrice > 0 && samplePrice < 0.1
      ? Math.max(5, meta.priceDecimals)
      : samplePrice > 0 && samplePrice < 1
        ? Math.max(4, meta.priceDecimals)
        : samplePrice > 0 && samplePrice < 10
          ? Math.max(3, meta.priceDecimals)
          : Math.min(2, meta.priceDecimals);
  return Number((1 / 10 ** decimals).toFixed(decimals));
}
