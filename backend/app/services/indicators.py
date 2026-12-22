"""Technical indicators, computed with vectorised pandas/numpy.

Every indicator covers the full range (min_periods=1, RSI seeds with a neutral 50), so chart
overlays start at the first candle.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

import numpy as np
import pandas as pd

from app.services.sentiment_fetcher import get_fear_greed_series

MACD_COLUMNS = ("macd", "macd_signal", "macd_hist")
SENTIMENT_COLUMNS = ("fear_greed",)
EVENT_COLUMNS = (
    "halving_days",
    "days_since_halving",
    "days_to_halving",
    "month_of_year",
    "day_of_week",
    "day_of_month",
)
PLAIN_COLUMNS = MACD_COLUMNS + SENTIMENT_COLUMNS + EVENT_COLUMNS  # indicators without a period suffix

# Canonical Bitcoin halving dates (UTC) plus projected future halvings (~1,458 days / 210,000 blocks)
# so both historical backtests and live Hyperliquid bots transition across cycles cleanly.
BTC_HALVING_DATES = (
    "2012-11-28",  # block 210,000
    "2016-07-09",  # block 420,000
    "2020-05-11",  # block 630,000
    "2024-04-20",  # block 840,000
    "2028-04-17",  # projected block 1,050,000
    "2032-04-14",  # projected block 1,260,000
    "2036-04-11",  # projected block 1,470,000
)
_HALVING_EPOCH_DAYS = np.array(BTC_HALVING_DATES, dtype="datetime64[D]").astype(np.int64)
_HALVING_CYCLE_STARTS = _HALVING_EPOCH_DAYS - 365

DEFAULT_PERIODS = {
    "ema": 20,
    "sma": 50,
    "rsi": 14,
    "atr": 14,
    "bb_upper": 20,
    "bb_middle": 20,
    "bb_lower": 20,
    "donchian_high": 20,
    "donchian_low": 20,
    "stoch_k": 14,
    "stoch_d": 14,
    "adx": 14,
    "roc": 14,
    "volume_ratio": 20,
    "drawdown": 90,
}
# Longest name first so the alternation never settles for a shorter prefix.
_PERIOD_REF_RE = re.compile(
    r"^(" + "|".join(sorted(DEFAULT_PERIODS, key=lambda k: (-len(k), k))) + r")_(\d+)$"
)


# ── Column naming ────────────────────────────────────────────────────────────

def indicator_column(indicator: str, params: dict | None) -> str | None:
    """Column holding a rule's left-hand side ("close" for price)."""
    ind = indicator.lower()
    if ind == "price":
        return "close"
    if ind in DEFAULT_PERIODS:
        return f"{ind}_{int((params or {}).get('period', DEFAULT_PERIODS[ind]))}"
    if ind in PLAIN_COLUMNS:
        return ind
    return None


def value_column(value) -> str | None:
    """Column referenced by a rule's comparison value, or None for plain numbers."""
    if not isinstance(value, str):
        return None
    ref = value.strip().lower()
    if ref == "price":
        return "close"
    if ref in PLAIN_COLUMNS or _PERIOD_REF_RE.match(ref):
        return ref
    return None


def required_columns(rules: Iterable) -> set[str]:
    """All indicator columns the given rules read (excluding raw OHLCV)."""
    cols: set[str] = set()
    for rule in rules:
        for col in (indicator_column(rule.indicator, rule.params), value_column(rule.value)):
            if col and col != "close":
                cols.add(col)
    return cols


# ── Indicators ───────────────────────────────────────────────────────────────

def add_ema(df: pd.DataFrame, period: int) -> pd.DataFrame:
    """Add an ``ema_{period}`` column."""
    df[f"ema_{period}"] = df["close"].ewm(span=period, min_periods=1, adjust=False).mean()
    return df


def add_rsi(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add an ``rsi_{period}`` column using Wilder smoothing.

    The averages are seeded with the simple mean of the first ``period`` changes, then smoothed
    with alpha = 1/period. Rows before the seed (and series too short to seed) read 50.
    """
    close = df["close"].to_numpy(dtype=np.float64)
    n = len(close)
    rsi = np.full(n, 50.0)
    if n > period:
        delta = np.diff(close)
        gain = np.where(delta > 0, delta, 0.0)
        loss = np.where(delta < 0, -delta, 0.0)
        seeded_gain = np.concatenate(([gain[:period].mean()], gain[period:]))
        seeded_loss = np.concatenate(([loss[:period].mean()], loss[period:]))
        alpha = 1.0 / period
        avg_gain = pd.Series(seeded_gain).ewm(alpha=alpha, adjust=False).mean().to_numpy()
        avg_loss = pd.Series(seeded_loss).ewm(alpha=alpha, adjust=False).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            values = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        # 0/0 (a perfectly flat stretch) is neutral; x/0 already resolves to 100.
        rsi[period:] = np.where(np.isnan(values), 50.0, values)
    df[f"rsi_{period}"] = rsi
    return df


def add_atr(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add an ``atr_{period}`` column (EMA of the true range)."""
    prev_close = df["close"].shift()
    true_range = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    df[f"atr_{period}"] = true_range.ewm(span=period, min_periods=1, adjust=False).mean()
    return df


def add_macd(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``macd``, ``macd_signal`` and ``macd_hist`` columns (12/26/9)."""
    ema12 = df["close"].ewm(span=12, min_periods=1, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, min_periods=1, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, min_periods=1, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]
    return df


def add_sma(df: pd.DataFrame, period: int = 50) -> pd.DataFrame:
    """Add an ``sma_{period}`` column."""
    df[f"sma_{period}"] = df["close"].rolling(period, min_periods=1).mean()
    return df


def add_bollinger_bands(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``bb_middle_{period}`` plus the two bands at +/- 2 population standard deviations."""
    middle = df["close"].rolling(period, min_periods=1).mean()
    std = df["close"].rolling(period, min_periods=1).std(ddof=0).fillna(0.0)
    df[f"bb_middle_{period}"] = middle
    df[f"bb_upper_{period}"] = middle + 2.0 * std
    df[f"bb_lower_{period}"] = middle - 2.0 * std
    return df


def add_donchian(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``donchian_high_{period}`` / ``donchian_low_{period}`` from the *prior* bars.

    The channel is shifted by one candle, so "price crosses above the channel high" compares
    the current candle against a level that was already known when it opened.
    """
    df[f"donchian_high_{period}"] = (
        df["high"].shift(1).rolling(period, min_periods=1).max().fillna(df["high"])
    )
    df[f"donchian_low_{period}"] = (
        df["low"].shift(1).rolling(period, min_periods=1).min().fillna(df["low"])
    )
    return df


def add_stochastic(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add ``stoch_k_{period}`` (%K) and ``stoch_d_{period}`` (its 3-candle average)."""
    low_n = df["low"].rolling(period, min_periods=1).min()
    high_n = df["high"].rolling(period, min_periods=1).max()
    span = high_n - low_n
    # A flat range has no position to report: 50 is the neutral middle.
    k = np.where(span > 0, (df["close"] - low_n) / span.where(span > 0, 1.0) * 100.0, 50.0)
    df[f"stoch_k_{period}"] = k
    df[f"stoch_d_{period}"] = pd.Series(k, index=df.index).rolling(3, min_periods=1).mean()
    return df


def add_adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add an ``adx_{period}`` column (Wilder's ADX, 0-100, 0 on flat or too-short series)."""
    high = df["high"].to_numpy(dtype=np.float64)
    low = df["low"].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    n = len(close)
    adx = np.zeros(n)
    if n > 1:
        up, down = np.diff(high), -np.diff(low)
        plus_dm = np.where((up > down) & (up > 0), up, 0.0)
        minus_dm = np.where((down > up) & (down > 0), down, 0.0)
        true_range = np.maximum.reduce([
            high[1:] - low[1:],
            np.abs(high[1:] - close[:-1]),
            np.abs(low[1:] - close[:-1]),
        ])
        def smooth(x: np.ndarray) -> np.ndarray:
            return pd.Series(x).ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean().to_numpy()

        atr, plus, minus = smooth(true_range), smooth(plus_dm), smooth(minus_dm)
        with np.errstate(divide="ignore", invalid="ignore"):
            plus_di = np.where(atr > 0, plus / np.where(atr > 0, atr, 1.0) * 100.0, 0.0)
            minus_di = np.where(atr > 0, minus / np.where(atr > 0, atr, 1.0) * 100.0, 0.0)
            total = plus_di + minus_di
            dx = np.where(total > 0, np.abs(plus_di - minus_di) / np.where(total > 0, total, 1.0) * 100.0, 0.0)
        adx[1:] = smooth(dx)
    df[f"adx_{period}"] = np.clip(adx, 0.0, 100.0)
    return df


def add_roc(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add a ``roc_{period}`` column: % change over ``period`` candles (NaN until it is defined)."""
    close = df["close"].to_numpy(dtype=np.float64)
    n = len(close)
    roc = np.full(n, np.nan)
    if n > period:
        past = close[:-period]
        with np.errstate(divide="ignore", invalid="ignore"):
            roc[period:] = np.where(past != 0, (close[period:] / np.where(past != 0, past, 1.0) - 1.0) * 100.0,
                                    np.nan)
    df[f"roc_{period}"] = roc
    return df


def add_volume_ratio(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add a ``volume_ratio_{period}`` column: volume over its rolling average (1.0 = average)."""
    avg = df["volume"].rolling(period, min_periods=1).mean()
    df[f"volume_ratio_{period}"] = np.where(avg > 0, df["volume"] / avg.where(avg > 0, 1.0), 1.0)
    return df


def add_drawdown(df: pd.DataFrame, period: int = 90) -> pd.DataFrame:
    """Add a ``drawdown_{period}`` column: % below the highest high of the last ``period`` candles.

    0 means the price is at that high, 25 means it is 25% below it.
    """
    rolling_high = df["high"].rolling(period, min_periods=1).max()
    df[f"drawdown_{period}"] = np.where(
        rolling_high > 0,
        np.maximum(0.0, (rolling_high - df["close"]) / rolling_high.where(rolling_high > 0, 1.0) * 100.0),
        0.0,
    )
    return df


def add_fear_greed(df: pd.DataFrame) -> pd.DataFrame:
    """Add a ``fear_greed`` column with the Crypto Fear & Greed Index for each candle."""
    if "fear_greed" not in df.columns:
        df["fear_greed"] = get_fear_greed_series(df["timestamp"])
    return df


def _utc_timestamps(df: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(df["timestamp"], utc=True)


def _utc_epoch_days(df: pd.DataFrame) -> np.ndarray:
    """UTC calendar day ordinal (integer days since 1970-01-01) for every candle."""
    if len(df) == 0:
        return np.empty(0, dtype=np.int64)
    ts = _utc_timestamps(df)
    return ts.dt.floor("D").dt.tz_localize(None).to_numpy(dtype="datetime64[D]").astype(np.int64)


def add_halving_days(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``halving_days``: signed UTC calendar days relative to the active BTC halving cycle.

    Each cycle starts 365 days before its halving date, placing values in ``[-365, ~1095)``:
    ``-180`` is 6 months prior, ``0`` is halving day, ``+365`` is 1 year after, ``+730`` is 2 years after.
    """
    days = _utc_epoch_days(df)
    idx = np.clip(
        np.searchsorted(_HALVING_CYCLE_STARTS, days, side="right") - 1,
        0,
        len(_HALVING_EPOCH_DAYS) - 1,
    )
    df["halving_days"] = (days - _HALVING_EPOCH_DAYS[idx]).astype(np.float64)
    return df


def add_days_since_halving(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``days_since_halving``: UTC calendar days elapsed since the most recent BTC halving."""
    days = _utc_epoch_days(df)
    idx = np.searchsorted(_HALVING_EPOCH_DAYS, days, side="right") - 1
    out = np.full(len(days), np.nan, dtype=np.float64)
    valid = idx >= 0
    out[valid] = (days[valid] - _HALVING_EPOCH_DAYS[idx[valid]]).astype(np.float64)
    df["days_since_halving"] = out
    return df


def add_days_to_halving(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``days_to_halving``: UTC calendar days remaining until the next BTC halving."""
    days = _utc_epoch_days(df)
    idx = np.searchsorted(_HALVING_EPOCH_DAYS, days, side="left")
    out = np.full(len(days), np.nan, dtype=np.float64)
    valid = idx < len(_HALVING_EPOCH_DAYS)
    out[valid] = (_HALVING_EPOCH_DAYS[idx[valid]] - days[valid]).astype(np.float64)
    df["days_to_halving"] = out
    return df


def add_month_of_year(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``month_of_year``: UTC calendar month (1 = Jan .. 12 = Dec)."""
    df["month_of_year"] = _utc_timestamps(df).dt.month.to_numpy(dtype=np.float64)
    return df


def add_day_of_week(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``day_of_week``: UTC day of week (1 = Mon .. 7 = Sun)."""
    df["day_of_week"] = (_utc_timestamps(df).dt.dayofweek + 1).to_numpy(dtype=np.float64)
    return df


def add_day_of_month(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``day_of_month``: UTC day of month (1 .. 31)."""
    df["day_of_month"] = _utc_timestamps(df).dt.day.to_numpy(dtype=np.float64)
    return df


_PLAIN_ADDERS = {
    "fear_greed": add_fear_greed,
    "halving_days": add_halving_days,
    "days_since_halving": add_days_since_halving,
    "days_to_halving": add_days_to_halving,
    "month_of_year": add_month_of_year,
    "day_of_week": add_day_of_week,
    "day_of_month": add_day_of_month,
}


# Every period indicator's column name -> the function that adds it. Functions that produce
# several columns at once (Bollinger, Donchian, stochastic) appear under each of them.
_ADDERS = {
    "ema": add_ema,
    "sma": add_sma,
    "rsi": add_rsi,
    "atr": add_atr,
    "bb_upper": add_bollinger_bands,
    "bb_middle": add_bollinger_bands,
    "bb_lower": add_bollinger_bands,
    "donchian_high": add_donchian,
    "donchian_low": add_donchian,
    "stoch_k": add_stochastic,
    "stoch_d": add_stochastic,
    "adx": add_adx,
    "roc": add_roc,
    "volume_ratio": add_volume_ratio,
    "drawdown": add_drawdown,
}


def ensure_column(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Compute the indicator behind ``col`` if it is not there yet."""
    if col in df.columns:
        return df
    if col in MACD_COLUMNS:
        return add_macd(df)
    if col in _PLAIN_ADDERS:
        return _PLAIN_ADDERS[col](df)
    match = _PERIOD_REF_RE.match(col)
    if not match:
        raise ValueError(f"Unknown indicator column '{col}'")
    name, period = match.group(1), int(match.group(2))
    return _ADDERS[name](df, period)


def compute_indicators(df: pd.DataFrame, rules: Iterable, extra_columns: Iterable[str] = ()) -> pd.DataFrame:
    """Add every indicator column the rules (plus ``extra_columns``) need."""
    for col in sorted(required_columns(rules) | set(extra_columns)):
        df = ensure_column(df, col)
    return df
