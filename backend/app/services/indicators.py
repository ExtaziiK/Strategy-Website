"""Technical indicators, computed with vectorised pandas/numpy.

Every indicator covers the full range (min_periods=1, RSI seeds with a neutral 50), so chart
overlays start at the first candle.

Multi-timeframe (engine v5)
A rule may carry a ``timeframe`` higher than the strategy's own — "enter on 4h, but only while the
1d EMA 200 is rising". Those series live in ``<column>@<timeframe>`` columns, computed from real
higher-timeframe candles and then aligned back onto the base candles by
:func:`align_htf_series` with **strict zero lookahead**: a base candle only ever sees the last
higher-timeframe candle that had already *closed* when it opened.
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.coins import get_coin_spec
from app.services.data_fetcher import get_market_data, timeframe_ms
from app.services.funding_fetcher import EIGHT_H_MS, get_funding_rates
from app.services.news_fetcher import get_news_series
from app.services.sentiment_fetcher import get_fear_greed_series

log = logging.getLogger(__name__)

MACD_COLUMNS = ("macd", "macd_signal", "macd_hist")
SENTIMENT_COLUMNS = ("fear_greed",)
PERP_COLUMNS = ("funding_rate",)
NEWS_COLUMNS = ("news_sentiment", "news_volume", "news_shock")
EVENT_COLUMNS = (
    "halving_days",
    "days_since_halving",
    "days_to_halving",
    "month_of_year",
    "day_of_week",
    "day_of_month",
)
VOLUME_COLUMNS = ("obv",)
PLAIN_COLUMNS = (MACD_COLUMNS + SENTIMENT_COLUMNS + PERP_COLUMNS + NEWS_COLUMNS + EVENT_COLUMNS
                 + VOLUME_COLUMNS)  # indicators without a period suffix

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
    "vwap": 20,
    "supertrend": 10,
    "supertrend_dir": 10,
    "keltner_upper": 20,
    "keltner_lower": 20,
    "ichimoku_tenkan": 9,
    "ichimoku_kijun": 26,
    "rsi": 14,
    "cci": 20,
    "williams_r": 14,
    "mfi": 14,
    "cmf": 20,
    "atr": 14,
    "atr_pct": 14,
    "bb_upper": 20,
    "bb_middle": 20,
    "bb_lower": 20,
    "bb_width": 20,
    "bb_pct_b": 20,
    "zscore": 20,
    "donchian_high": 20,
    "donchian_low": 20,
    "stoch_k": 14,
    "stoch_d": 14,
    "adx": 14,
    "roc": 14,
    "volume_ratio": 20,
    "drawdown": 90,
    # Engine v7
    "hma": 20,
    "ema_slope": 20,
    "keltner_width": 20,
    "obv_ema": 20,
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


def mtf_column(col: str, timeframe: str | None) -> str:
    """``("ema_200", "1d") -> "ema_200@1d"``; the plain column name for a base-timeframe rule."""
    return f"{col}@{timeframe}" if timeframe else col


def rule_columns_for_rule(rule) -> tuple[str | None, str | None]:
    """``(lhs_column, rhs_column)`` of one rule, each carrying the rule's ``@timeframe`` suffix."""
    timeframe = getattr(rule, "timeframe", None)
    lhs = indicator_column(rule.indicator, rule.params)
    rhs = value_column(rule.value)
    return (mtf_column(lhs, timeframe) if lhs else None,
            mtf_column(rhs, timeframe) if rhs else None)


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


# ── Engine v6 pro indicators ─────────────────────────────────────────────────

def _true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift()
    return pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)


def add_vwap(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``vwap_{period}``: rolling volume-weighted average typical price."""
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = (tp * df["volume"]).rolling(period, min_periods=1).sum()
    vol = df["volume"].rolling(period, min_periods=1).sum()
    df[f"vwap_{period}"] = np.where(vol > 0, pv / vol.where(vol > 0, 1.0), tp)
    return df


def add_supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> pd.DataFrame:
    """Add ``supertrend_{period}`` (price line) and ``supertrend_dir_{period}`` (+1 bull / -1 bear)."""
    high = df["high"].to_numpy(dtype=np.float64)
    low = df["low"].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    n = len(close)
    st = np.empty(n, dtype=np.float64)
    direction = np.ones(n, dtype=np.float64)
    if n > 0:
        atr = _true_range(df).ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean().to_numpy(dtype=np.float64)
        hl2 = (high + low) * 0.5
        basic_upper = hl2 + multiplier * atr
        basic_lower = hl2 - multiplier * atr
        final_upper = basic_upper.copy()
        final_lower = basic_lower.copy()
        st[0] = final_lower[0]
        direction[0] = 1.0
        for i in range(1, n):
            if basic_upper[i] < final_upper[i - 1] or close[i - 1] > final_upper[i - 1]:
                final_upper[i] = basic_upper[i]
            else:
                final_upper[i] = final_upper[i - 1]
            if basic_lower[i] > final_lower[i - 1] or close[i - 1] < final_lower[i - 1]:
                final_lower[i] = basic_lower[i]
            else:
                final_lower[i] = final_lower[i - 1]
            if direction[i - 1] > 0:
                if close[i] < final_lower[i]:
                    direction[i] = -1.0
                    st[i] = final_upper[i]
                else:
                    direction[i] = 1.0
                    st[i] = final_lower[i]
            else:
                if close[i] > final_upper[i]:
                    direction[i] = 1.0
                    st[i] = final_lower[i]
                else:
                    direction[i] = -1.0
                    st[i] = final_upper[i]
    df[f"supertrend_{period}"] = st
    df[f"supertrend_dir_{period}"] = direction
    return df


def add_keltner(df: pd.DataFrame, period: int = 20, multiplier: float = 2.0) -> pd.DataFrame:
    """Add ``keltner_upper_{period}`` and ``keltner_lower_{period}`` (EMA +/- 2x ATR)."""
    mid = df["close"].ewm(span=period, min_periods=1, adjust=False).mean()
    atr = _true_range(df).ewm(span=period, min_periods=1, adjust=False).mean()
    df[f"keltner_upper_{period}"] = mid + multiplier * atr
    df[f"keltner_lower_{period}"] = mid - multiplier * atr
    return df


def add_ichimoku_tenkan(df: pd.DataFrame, period: int = 9) -> pd.DataFrame:
    """Add ``ichimoku_tenkan_{period}`` (midpoint of N-bar high and low)."""
    df[f"ichimoku_tenkan_{period}"] = (
        df["high"].rolling(period, min_periods=1).max()
        + df["low"].rolling(period, min_periods=1).min()
    ) * 0.5
    return df


def add_ichimoku_kijun(df: pd.DataFrame, period: int = 26) -> pd.DataFrame:
    """Add ``ichimoku_kijun_{period}`` (midpoint of N-bar high and low)."""
    df[f"ichimoku_kijun_{period}"] = (
        df["high"].rolling(period, min_periods=1).max()
        + df["low"].rolling(period, min_periods=1).min()
    ) * 0.5
    return df


def add_cci(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``cci_{period}`` (Commodity Channel Index)."""
    tp = ((df["high"] + df["low"] + df["close"]) / 3.0).to_numpy(dtype=np.float64)
    n = len(tp)
    cci = np.zeros(n, dtype=np.float64)
    if n > 0:
        sma = pd.Series(tp).rolling(period, min_periods=1).mean().to_numpy(dtype=np.float64)
        mad = np.zeros(n, dtype=np.float64)
        warm = min(n, period - 1)
        for i in range(warm):
            window = tp[: i + 1]
            mad[i] = float(np.mean(np.abs(window - sma[i])))
        if n >= period:
            windows = np.lib.stride_tricks.sliding_window_view(tp, period)
            mad[period - 1 :] = np.mean(np.abs(windows - sma[period - 1 :, None]), axis=1)
        valid = mad > 1e-12
        cci = np.where(valid, (tp - sma) / (0.015 * np.where(valid, mad, 1.0)), 0.0)
    df[f"cci_{period}"] = cci
    return df


def add_williams_r(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add ``williams_r_{period}`` (-100 oversold to 0 overbought)."""
    hh = df["high"].rolling(period, min_periods=1).max()
    ll = df["low"].rolling(period, min_periods=1).min()
    span = hh - ll
    df[f"williams_r_{period}"] = np.where(
        span > 0, -100.0 * (hh - df["close"]) / span.where(span > 0, 1.0), -50.0,
    )
    return df


def add_mfi(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add ``mfi_{period}`` (Money Flow Index, 0-100, volume-weighted RSI)."""
    tp = ((df["high"] + df["low"] + df["close"]) / 3.0).to_numpy(dtype=np.float64)
    vol = df["volume"].to_numpy(dtype=np.float64)
    n = len(tp)
    if n == 0:
        df[f"mfi_{period}"] = np.empty(0, dtype=np.float64)
        return df
    rmf = tp * vol
    delta = np.diff(tp, prepend=tp[0])
    pos = pd.Series(np.where(delta > 0, rmf, 0.0)).rolling(period, min_periods=1).sum().to_numpy()
    neg = pd.Series(np.where(delta < 0, rmf, 0.0)).rolling(period, min_periods=1).sum().to_numpy()
    mfi = np.full(n, 50.0, dtype=np.float64)
    both_zero = (pos <= 0) & (neg <= 0)
    only_pos = (pos > 0) & (neg <= 0)
    normal = ~both_zero & ~only_pos
    mfi[only_pos] = 100.0
    mfi[normal] = 100.0 - 100.0 / (1.0 + pos[normal] / neg[normal])
    df[f"mfi_{period}"] = mfi
    return df


def add_cmf(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``cmf_{period}`` (Chaikin Money Flow, -1 to +1)."""
    high = df["high"].to_numpy(dtype=np.float64)
    low = df["low"].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    vol = df["volume"].to_numpy(dtype=np.float64)
    hl = high - low
    mfm = np.where(hl > 0, ((close - low) - (high - close)) / np.where(hl > 0, hl, 1.0), 0.0)
    mfv = pd.Series(mfm * vol).rolling(period, min_periods=1).sum().to_numpy()
    vol_sum = pd.Series(vol).rolling(period, min_periods=1).sum().to_numpy()
    df[f"cmf_{period}"] = np.where(vol_sum > 0, mfv / np.where(vol_sum > 0, vol_sum, 1.0), 0.0)
    return df


def add_atr_pct(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add ``atr_pct_{period}``: ATR as a percentage of close (scale-invariant volatility)."""
    atr_col = f"atr_{period}"
    if atr_col not in df.columns:
        add_atr(df, period)
    close = df["close"].to_numpy(dtype=np.float64)
    atr = df[atr_col].to_numpy(dtype=np.float64)
    df[f"atr_pct_{period}"] = np.where(close > 0, atr / np.where(close > 0, close, 1.0) * 100.0, 0.0)
    return df


def add_bb_metrics(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``bb_width_{period}`` (% band width) and ``bb_pct_b_{period}`` (0-100 band position)."""
    upper_col, mid_col, lower_col = f"bb_upper_{period}", f"bb_middle_{period}", f"bb_lower_{period}"
    if upper_col not in df.columns or lower_col not in df.columns or mid_col not in df.columns:
        add_bollinger_bands(df, period)
    upper = df[upper_col].to_numpy(dtype=np.float64)
    mid = df[mid_col].to_numpy(dtype=np.float64)
    lower = df[lower_col].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    span = upper - lower
    df[f"bb_width_{period}"] = np.where(mid > 0, span / np.where(mid > 0, mid, 1.0) * 100.0, 0.0)
    df[f"bb_pct_b_{period}"] = np.where(span > 1e-12, (close - lower) / np.where(span > 1e-12, span, 1.0) * 100.0, 50.0)
    return df


def add_zscore(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``zscore_{period}``: standard deviations of close away from its N-bar mean."""
    mean = df["close"].rolling(period, min_periods=1).mean()
    std = df["close"].rolling(period, min_periods=1).std(ddof=0).fillna(0.0)
    df[f"zscore_{period}"] = np.where(std > 1e-12, (df["close"] - mean) / std.where(std > 1e-12, 1.0), 0.0)
    return df


def add_funding_rate(df: pd.DataFrame, coin: str = "BTC", exchange: str = "binance") -> pd.DataFrame:
    """Add ``funding_rate`` (% per 8h interval), aligned strictly zero-lookahead."""
    n = len(df)
    if n == 0:
        df["funding_rate"] = np.empty(0, dtype=np.float64)
        return df
    open_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
    step_ms = int(np.median(np.diff(open_ms))) if n >= 2 else 3_600_000
    close_ms = open_ms + step_ms
    # Fetch a 2-day buffer before the first candle so candle 0 already has the last settled rate.
    f_times, f_rates = get_funding_rates(
        coin, int(open_ms[0]) - 2 * 86_400_000, int(close_ms[-1]), exchange=exchange,
    )
    out = np.full(n, np.nan, dtype=np.float64)
    if len(f_times) > 0:
        # Normalise hourly Hyperliquid rates and 8-hourly Binance rates to the same "% per 8h" unit.
        if len(f_times) >= 2:
            diffs = np.diff(f_times)
            med_step = float(np.median(diffs[diffs > 0])) if (diffs > 0).any() else float(EIGHT_H_MS)
        else:
            med_step = float(EIGHT_H_MS)
        scale = 800.0 if med_step < EIGHT_H_MS * 0.5 else 100.0
        rates_8h_pct = f_rates * scale
        idx = np.searchsorted(f_times, close_ms, side="right") - 1
        known = idx >= 0
        out[known] = rates_8h_pct[idx[known]]
    df["funding_rate"] = out
    return df


def add_news_indicators(
    df: pd.DataFrame, coin: str = "BTC", now_ms: int | None = None,
) -> pd.DataFrame:
    """Add ``news_sentiment``, ``news_volume`` and ``news_shock`` with strict zero lookahead."""
    n = len(df)
    if n == 0:
        for col in NEWS_COLUMNS:
            df[col] = np.empty(0, dtype=np.float64)
        df.attrs["news_events"] = []
        df.attrs["news_items"] = []
        return df
    open_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
    step_ms = int(np.median(np.diff(open_ms))) if n >= 2 else 3_600_000
    close_ms = open_ms + step_ms
    sent, vol, shock, notable, all_items = get_news_series(open_ms, close_ms, coin=coin, now_ms=now_ms)
    df["news_sentiment"] = sent
    df["news_volume"] = vol
    df["news_shock"] = shock
    df.attrs["news_events"] = notable
    df.attrs["news_items"] = all_items
    return df


# ── Engine v7 pro indicators ─────────────────────────────────────────────────
# Same contract as everything above: a value at candle ``i`` reads candles ``<= i`` only, and every
# series is defined from the first candle (min_periods=1 semantics) so overlays start at bar 0.

def _wma(values: np.ndarray, period: int) -> np.ndarray:
    """Linearly weighted moving average (newest bar weighs ``period``, oldest 1).

    Strictly causal. Before ``period`` bars exist it is the WMA of every bar seen so far, which is
    what a rolling window with ``min_periods=1`` means for a weighted average.
    """
    values = np.asarray(values, dtype=np.float64)
    n = len(values)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    w = max(1, int(period))
    warm = min(n, w - 1)
    if warm > 0:
        ranks = np.arange(1, warm + 1, dtype=np.float64)
        out[:warm] = np.cumsum(ranks * values[:warm]) / (ranks * (ranks + 1.0) / 2.0)
    if n >= w:
        weights = np.arange(1, w + 1, dtype=np.float64)
        windows = np.lib.stride_tricks.sliding_window_view(values, w)
        out[w - 1:] = windows @ weights / (w * (w + 1) / 2.0)
    return out


def add_hma(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``hma_{period}``: Hull MA = ``WMA(2*WMA(close, n/2) - WMA(close, n), floor(sqrt(n)))``."""
    close = df["close"].to_numpy(dtype=np.float64)
    n = max(1, int(period))
    half = max(1, n // 2)
    root = max(1, math.isqrt(n))
    raw = 2.0 * _wma(close, half) - _wma(close, n)
    df[f"hma_{period}"] = _wma(raw, root)
    return df


def add_ema_slope(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``ema_slope_{period}``: % change of ``EMA(period)`` over one bar (0 on the first bar)."""
    ema = df["close"].ewm(span=period, min_periods=1, adjust=False).mean().to_numpy(dtype=np.float64)
    slope = np.zeros(len(ema), dtype=np.float64)
    if len(ema) > 1:
        prev = ema[:-1]
        with np.errstate(divide="ignore", invalid="ignore"):
            slope[1:] = np.where(prev != 0, (ema[1:] - prev) / np.where(prev != 0, prev, 1.0) * 100.0, 0.0)
    df[f"ema_slope_{period}"] = slope
    return df


def add_keltner_width(df: pd.DataFrame, period: int = 20, multiplier: float = 2.0) -> pd.DataFrame:
    """Add ``keltner_width_{period}``: Keltner channel width as a % of its EMA midline.

    Built from exactly the same EMA and ATR as :func:`add_keltner`, so it pairs with ``bb_width``
    for a TTM-style squeeze (Bollinger width inside Keltner width).
    """
    mid = df["close"].ewm(span=period, min_periods=1, adjust=False).mean()
    atr = _true_range(df).ewm(span=period, min_periods=1, adjust=False).mean()
    upper = (mid + multiplier * atr).to_numpy(dtype=np.float64)
    lower = (mid - multiplier * atr).to_numpy(dtype=np.float64)
    mid_arr = mid.to_numpy(dtype=np.float64)
    df[f"keltner_width_{period}"] = np.where(
        mid_arr > 0, (upper - lower) / np.where(mid_arr > 0, mid_arr, 1.0) * 100.0, 0.0,
    )
    return df


def _obv_values(df: pd.DataFrame) -> np.ndarray:
    """On-Balance Volume, anchored at 0 on the first candle of the frame.

    The level is relative to wherever the frame starts (a backtest window, a live warm-up), so a
    rule should compare it with its own average (``obv > obv_ema_20``) rather than a fixed number.
    """
    if "obv" in df.columns:
        return df["obv"].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    vol = df["volume"].to_numpy(dtype=np.float64)
    n = len(close)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    step = np.zeros(n, dtype=np.float64)
    if n > 1:
        direction = np.sign(np.diff(close))
        flow = direction * vol[1:]
        step[1:] = np.where(np.isfinite(flow), flow, 0.0)
    return np.cumsum(step)


def add_obv(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``obv``: cumulative volume, signed by each candle's close-to-close direction."""
    if "obv" not in df.columns:
        df["obv"] = _obv_values(df)
    return df


def add_obv_ema(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Add ``obv_ema_{period}``: EMA of :func:`add_obv`'s series, for ``obv`` crossovers."""
    obv = pd.Series(_obv_values(df), index=df.index)
    df[f"obv_ema_{period}"] = obv.ewm(span=period, min_periods=1, adjust=False).mean()
    return df


_PLAIN_ADDERS = {
    "obv": add_obv,
    "fear_greed": add_fear_greed,
    "halving_days": add_halving_days,
    "days_since_halving": add_days_since_halving,
    "days_to_halving": add_days_to_halving,
    "month_of_year": add_month_of_year,
    "day_of_week": add_day_of_week,
    "day_of_month": add_day_of_month,
}


# Every period indicator's column name -> the function that adds it. Functions that produce
# several columns at once (Bollinger, Donchian, stochastic, Supertrend, Keltner) appear under each.
_ADDERS = {
    "ema": add_ema,
    "sma": add_sma,
    "vwap": add_vwap,
    "supertrend": add_supertrend,
    "supertrend_dir": add_supertrend,
    "keltner_upper": add_keltner,
    "keltner_lower": add_keltner,
    "ichimoku_tenkan": add_ichimoku_tenkan,
    "ichimoku_kijun": add_ichimoku_kijun,
    "rsi": add_rsi,
    "cci": add_cci,
    "williams_r": add_williams_r,
    "mfi": add_mfi,
    "cmf": add_cmf,
    "atr": add_atr,
    "atr_pct": add_atr_pct,
    "bb_upper": add_bollinger_bands,
    "bb_middle": add_bollinger_bands,
    "bb_lower": add_bollinger_bands,
    "bb_width": add_bb_metrics,
    "bb_pct_b": add_bb_metrics,
    "zscore": add_zscore,
    "donchian_high": add_donchian,
    "donchian_low": add_donchian,
    "stoch_k": add_stochastic,
    "stoch_d": add_stochastic,
    "adx": add_adx,
    "roc": add_roc,
    "volume_ratio": add_volume_ratio,
    "drawdown": add_drawdown,
    "hma": add_hma,
    "ema_slope": add_ema_slope,
    "keltner_width": add_keltner_width,
    "obv_ema": add_obv_ema,
}


def ensure_column(
    df: pd.DataFrame,
    col: str,
    *,
    coin: str = "BTC",
    exchange: str = "binance",
    now_ms: int | None = None,
) -> pd.DataFrame:
    """Compute the indicator behind ``col`` if it is not there yet."""
    if col in df.columns:
        return df
    if col in MACD_COLUMNS:
        return add_macd(df)
    if col == "funding_rate":
        return add_funding_rate(df, coin=coin, exchange=exchange)
    if col in NEWS_COLUMNS:
        return add_news_indicators(df, coin=coin, now_ms=now_ms)
    if col in _PLAIN_ADDERS:
        return _PLAIN_ADDERS[col](df)
    match = _PERIOD_REF_RE.match(col)
    if not match:
        raise ValueError(f"Unknown indicator column '{col}'")
    name, period = match.group(1), int(match.group(2))
    return _ADDERS[name](df, period)


def compute_indicators(
    df: pd.DataFrame,
    rules: Iterable,
    extra_columns: Iterable[str] = (),
    *,
    coin: str = "BTC",
    exchange: str = "binance",
    now_ms: int | None = None,
) -> pd.DataFrame:
    """Add every indicator column the rules (plus ``extra_columns``) need."""
    for col in sorted(required_columns(rules) | set(extra_columns)):
        df = ensure_column(df, col, coin=coin, exchange=exchange, now_ms=now_ms)
    return df


# ── Multi-timeframe ──────────────────────────────────────────────────────────

# An EMA/RSI/ATR seeded from a short window only *decays* towards its true value, so a
# higher-timeframe series needs the same 3x-period warm-up a live bot needs (see
# ``live_signals.WARMUP_MULTIPLIER``) before it agrees with one computed over full history.
HTF_WARMUP_MULTIPLIER = 3
HTF_WARMUP_BUFFER = 50
MIN_HTF_WARMUP_BARS = 100


def align_htf_series(
    base_close_ms: np.ndarray, htf_close_ms: np.ndarray, htf_values: np.ndarray,
) -> np.ndarray:
    """Higher-timeframe values as seen from each base candle, with strict zero lookahead.

    Both inputs are candle **close** times. A base candle closing at ``t`` may only use a
    higher-timeframe candle that closed at or before ``t`` — never the one still forming around it,
    whose own close is in the future. Base candles earlier than the first closed HTF candle get
    ``NaN`` (and every rule reading a NaN is simply false, as elsewhere in this engine).
    """
    base_close_ms = np.asarray(base_close_ms, dtype=np.int64)
    out = np.full(len(base_close_ms), np.nan, dtype=np.float64)
    htf_close_ms = np.asarray(htf_close_ms, dtype=np.int64)
    if len(base_close_ms) == 0 or len(htf_close_ms) == 0:
        return out
    idx = np.searchsorted(htf_close_ms, base_close_ms, side="right") - 1
    known = idx >= 0
    out[known] = np.asarray(htf_values, dtype=np.float64)[idx[known]]
    return out


def _max_rule_period(rules: Iterable) -> int:
    """Longest indicator period the rules need, on either side of the comparison."""
    periods = [1]
    for rule in rules:
        period = (getattr(rule, "params", None) or {}).get("period")
        if period is not None:
            try:
                periods.append(int(period))
            except (TypeError, ValueError):
                pass
        if isinstance(rule.value, str):
            match = _PERIOD_REF_RE.match(rule.value.strip().lower())
            if match:
                periods.append(int(match.group(2)))
    return max(periods)


def _reads_price(rules: Iterable) -> bool:
    """Does any rule compare against the raw close? (``close`` is not an indicator column.)"""
    for rule in rules:
        if str(rule.indicator).strip().lower() == "price":
            return True
        if isinstance(rule.value, str) and rule.value.strip().lower() == "price":
            return True
    return False


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _split_by_timeframe(rules: Iterable, base_timeframe: str) -> tuple[list, dict[str, list]]:
    """``(base_tf_rules, {higher_timeframe: rules})``."""
    base_rules: list = []
    htf_rules: dict[str, list] = {}
    base = base_timeframe.strip().lower()
    for rule in rules:
        timeframe = getattr(rule, "timeframe", None)
        if not timeframe or str(timeframe).strip().lower() == base:
            base_rules.append(rule)
        else:
            htf_rules.setdefault(str(timeframe).strip().lower(), []).append(rule)
    return base_rules, htf_rules


def compute_mtf_indicators(
    df: pd.DataFrame,
    rules: Iterable,
    coin: str,
    base_timeframe: str,
    extra_columns: Iterable[str] = (),
    now_ms: int | None = None,
    htf_cache: dict | None = None,
    exchange: str = "binance",
) -> pd.DataFrame:
    """:func:`compute_indicators`, plus a ``<column>@<tf>`` series per higher-timeframe rule.

    Each distinct higher timeframe is downloaded as real candles (with its own warm-up history),
    has its indicators computed on that timeframe, and is then aligned back onto ``df``'s candles
    by :func:`align_htf_series`.

    ``now_ms`` drops the higher-timeframe candle that is still forming, which is what keeps a live
    bot in parity with a backtest: a backtest's last base candle is closed by construction, but a
    live 4h candle can close at 12:00 while the 1d candle it sits in has eight hours left to run.

    ``htf_cache`` is a caller-owned dict that keeps the fetched (and progressively indicator-filled)
    higher-timeframe frames across calls. A parameter sweep runs this hundreds of times over the
    same candles, and without it every run would re-download the same 1d history.
    """
    rules = list(rules)
    base_rules, htf_groups = _split_by_timeframe(rules, base_timeframe)
    df = compute_indicators(df, base_rules, extra_columns, coin=coin, exchange=exchange, now_ms=now_ms)
    if not htf_groups or len(df) == 0:
        return df

    spec = get_coin_spec(coin)
    base_tf_ms = timeframe_ms(base_timeframe)
    base_open_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
    base_close_ms = base_open_ms + base_tf_ms

    for htf, htf_rules in htf_groups.items():
        htf_tf_ms = timeframe_ms(htf)
        warmup_bars = max(
            MIN_HTF_WARMUP_BARS,
            _max_rule_period(htf_rules) * HTF_WARMUP_MULTIPLIER + HTF_WARMUP_BUFFER,
        )
        fetch_start_ms = max(spec.listing_ms, int(base_open_ms[0]) - warmup_bars * htf_tf_ms)
        fetch_end_ms = int(base_open_ms[-1]) + base_tf_ms

        needed = sorted(required_columns(htf_rules))
        if _reads_price(htf_rules):
            needed.append("close")
        if all(f"{col}@{htf}" in df.columns for col in needed):
            continue  # already aligned onto these candles by an earlier call

        # Keyed on everything that changes the frame's contents, so a cache hit is never a
        # shorter warm-up (or a differently truncated tail) than the caller asked for.
        cache_key = (spec.symbol, htf, warmup_bars, now_ms)
        htf_df = htf_cache.get(cache_key) if htf_cache is not None else None
        if htf_df is None:
            try:
                htf_df = get_market_data(
                    spec.symbol, htf,
                    start_date=_iso(fetch_start_ms), end_date=_iso(fetch_end_ms),
                )
            except ValueError:
                # The warm-up window can start before the coin's first candle of *this* timeframe
                # (a 1w bucket only opens on the Monday after the listing). Ask for everything.
                try:
                    htf_df = get_market_data(
                        spec.symbol, htf,
                        start_date=spec.listing_date, end_date=_iso(fetch_end_ms),
                    )
                except ValueError as exc:
                    log.warning("No %s %s candles for the MTF rules of this backtest: %s",
                                spec.symbol, htf, exc)
                    # An empty frame is cached too: the history does not appear mid-sweep.
                    htf_df = pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
            if len(htf_df) > 0 and now_ms is not None:
                opens = (htf_df["timestamp"].astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
                closed = opens + htf_tf_ms <= int(now_ms)
                if not closed.all():
                    htf_df = htf_df.iloc[: int(closed.sum())].reset_index(drop=True)
            if htf_cache is not None:
                htf_cache[cache_key] = htf_df

        if len(htf_df) == 0:
            for col in needed:
                df[f"{col}@{htf}"] = np.nan
            continue

        htf_open_ms = (htf_df["timestamp"].astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
        # Mutates the cached frame in place, so the next sweep iteration reuses these columns.
        compute_indicators(htf_df, htf_rules, coin=coin, exchange=exchange, now_ms=now_ms)
        htf_close_ms = htf_open_ms + htf_tf_ms
        for col in needed:
            if col not in htf_df.columns:
                df[f"{col}@{htf}"] = np.nan
                continue
            df[f"{col}@{htf}"] = align_htf_series(
                base_close_ms, htf_close_ms, htf_df[col].to_numpy(dtype=np.float64),
            )
    return df
