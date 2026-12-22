"""The coins this app can backtest and trade, and everything that differs between them.

Single source of truth. Every module that needs to know where a coin's candles come from, when its
history starts, how many decimals its price needs or how much leverage its Hyperliquid perpetual
allows reads it from here — so adding a seventh coin is one :data:`COIN_SPECS` entry, not a grep.

Two facts drive most of the code that imports this module:

- **Data source.** Binance spot is the deepest history for BTC/ETH/SOL/DOGE, but XMR was delisted
  from Binance spot in February 2024 (so its candles come from Binance *futures*) and HYPE has
  never traded on Binance spot at all (so its candles come from Hyperliquid itself).
- **Price magnitude.** DOGE trades around $0.05. A hardcoded ``round(x, 2)`` — which is correct for
  BTC and was everywhere in this codebase — truncates a DOGE entry price to two meaningless
  decimals and silently destroys every P&L derived from it. :func:`round_price` and
  :func:`format_price_usd` replace those, and they never round a price to fewer decimals than its
  own magnitude needs, whatever the coin's configured default is.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

SUPPORTED_COINS = ("BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR")
DEFAULT_COIN = "BTC"

# Where a coin's candles are fetched from.
PrimarySource = str  # "binance_spot" | "binance_futures" | "hyperliquid"


@dataclass(frozen=True)
class CoinSpec:
    """Everything that is coin-specific about fetching, pricing and trading one asset."""

    symbol: str                   # "BTC"
    name: str                     # "Bitcoin"
    pair: str                     # "BTC/USDT" — used in user-facing messages
    binance_spot_symbol: str | None
    binance_futures_symbol: str | None
    hl_coin: str                  # Hyperliquid perpetual name
    primary_source: PrimarySource
    listing_ms: int               # open time of the first candle the primary source has
    listing_date: str             # the same date, for error messages
    default_sz_decimals: int      # Hyperliquid lot precision when info.meta() is unavailable
    price_decimals: int           # minimum decimals a price of this coin must keep
    hl_max_leverage: int          # the venue's own cap (the app caps at MAX_LEVERAGE on top)


COIN_SPECS: dict[str, CoinSpec] = {
    "BTC": CoinSpec(
        symbol="BTC", name="Bitcoin", pair="BTC/USDT",
        binance_spot_symbol="BTCUSDT", binance_futures_symbol="BTCUSDT", hl_coin="BTC",
        primary_source="binance_spot",
        listing_ms=1_502_942_400_000, listing_date="2017-08-17",
        default_sz_decimals=5, price_decimals=2, hl_max_leverage=40,
    ),
    "ETH": CoinSpec(
        symbol="ETH", name="Ethereum", pair="ETH/USDT",
        binance_spot_symbol="ETHUSDT", binance_futures_symbol="ETHUSDT", hl_coin="ETH",
        primary_source="binance_spot",
        listing_ms=1_502_942_400_000, listing_date="2017-08-17",
        default_sz_decimals=4, price_decimals=2, hl_max_leverage=25,
    ),
    "SOL": CoinSpec(
        symbol="SOL", name="Solana", pair="SOL/USDT",
        binance_spot_symbol="SOLUSDT", binance_futures_symbol="SOLUSDT", hl_coin="SOL",
        primary_source="binance_spot",
        listing_ms=1_597_104_000_000, listing_date="2020-08-11",
        default_sz_decimals=2, price_decimals=3, hl_max_leverage=20,
    ),
    "DOGE": CoinSpec(
        symbol="DOGE", name="Dogecoin", pair="DOGE/USDT",
        binance_spot_symbol="DOGEUSDT", binance_futures_symbol="DOGEUSDT", hl_coin="DOGE",
        primary_source="binance_spot",
        listing_ms=1_562_284_800_000, listing_date="2019-07-05",
        default_sz_decimals=0, price_decimals=6, hl_max_leverage=10,
    ),
    "HYPE": CoinSpec(
        # Never listed on Binance spot: Hyperliquid is both the venue and the data source.
        symbol="HYPE", name="Hyperliquid", pair="HYPE/USD",
        binance_spot_symbol=None, binance_futures_symbol="HYPEUSDT", hl_coin="HYPE",
        primary_source="hyperliquid",
        listing_ms=1_733_356_800_000, listing_date="2024-12-05",
        default_sz_decimals=2, price_decimals=4, hl_max_leverage=10,
    ),
    "XMR": CoinSpec(
        # Delisted from Binance spot in Feb 2024, so spot history simply stops; futures continues.
        symbol="XMR", name="Monero", pair="XMR/USDT",
        binance_spot_symbol=None, binance_futures_symbol="XMRUSDT", hl_coin="XMR",
        primary_source="binance_futures",
        listing_ms=1_580_688_000_000, listing_date="2020-02-03",
        default_sz_decimals=3, price_decimals=2, hl_max_leverage=5,
    ),
}

# Secondary source per primary, used when the primary is unreachable or has no history.
FALLBACK_SOURCE: dict[PrimarySource, PrimarySource] = {
    "binance_spot": "hyperliquid",
    "binance_futures": "hyperliquid",
    "hyperliquid": "binance_futures",
}


# ── Normalisation ────────────────────────────────────────────────────────────

def normalize_coin(coin: str | None) -> str:
    """``" eth "`` -> ``"ETH"``. ``None`` / empty defaults to BTC (every legacy record)."""
    if coin is None:
        return DEFAULT_COIN
    text = str(coin).strip().upper()
    if not text:
        return DEFAULT_COIN
    if text not in COIN_SPECS:
        raise ValueError(
            f"Unsupported coin '{coin}'. Choose one of: {', '.join(SUPPORTED_COINS)}"
        )
    return text


def get_coin_spec(coin: str | None) -> CoinSpec:
    return COIN_SPECS[normalize_coin(coin)]


# ── Price precision ──────────────────────────────────────────────────────────

def price_decimals_for_value(value: float) -> int:
    """Decimals a price of this *magnitude* needs, regardless of which coin it belongs to.

    A coin's configured ``price_decimals`` is a floor, not a ceiling: ETH at $3,800 needs 2, but a
    hypothetical $0.80 print of the same asset still needs 6 to survive a round-trip.
    """
    try:
        magnitude = abs(float(value))
    except (TypeError, ValueError):
        return 2
    if not math.isfinite(magnitude) or magnitude == 0:
        return 2
    if magnitude >= 10:
        return 2
    if magnitude >= 1:
        return 4
    return 6


def round_price(value: float | None, coin: str | None = None) -> float | None:
    """Round a price without ever flattening a sub-dollar coin to cents.

    ``round_price(0.051661, "DOGE") == 0.051661``, while ``round_price(48_755.123, "BTC")`` is
    ``48755.12``. ``None`` and non-finite values pass through untouched.
    """
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    decimals = price_decimals_for_value(number)
    if coin is not None:
        decimals = max(get_coin_spec(coin).price_decimals, decimals)
    return round(number, decimals)


def format_price_usd(value: float) -> str:
    """A price as an operator reads it: ``$48,755``, ``$387.53``, ``$1.234``, ``$0.05166``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "n/a"
    if not math.isfinite(number):
        return "n/a"
    magnitude = abs(number)
    if magnitude >= 1000:
        return f"${number:,.0f}"
    if magnitude >= 10:
        return f"${number:,.2f}"
    if magnitude >= 1:
        return f"${number:,.3f}"
    if magnitude >= 0.1:
        return f"${number:,.4f}"
    return f"${number:,.5f}"


# ── Metadata for the API / frontend ──────────────────────────────────────────

def coin_metadata(coin: str | None = None) -> dict:
    """Serialisable description of one coin (``GET /coins``)."""
    spec = get_coin_spec(coin)
    return {
        "symbol": spec.symbol,
        "name": spec.name,
        "pair": spec.pair,
        "primary_source": spec.primary_source,
        "listing_date": spec.listing_date,
        "listing_ms": spec.listing_ms,
        "price_decimals": spec.price_decimals,
        "sz_decimals": spec.default_sz_decimals,
        "hl_max_leverage": spec.hl_max_leverage,
    }


def all_coin_metadata() -> list[dict]:
    return [coin_metadata(symbol) for symbol in SUPPORTED_COINS]
