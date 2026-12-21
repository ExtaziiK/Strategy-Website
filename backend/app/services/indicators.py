"""Technical indicators, computed with vectorised pandas/numpy.

Every indicator covers the full range (min_periods=1, RSI seeds with a neutral 50), so chart
overlays start at the first candle.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

import numpy as np
import pandas as pd

MACD_COLUMNS = ("macd", "macd_signal", "macd_hist")
DEFAULT_PERIODS = {"ema": 20, "rsi": 14, "atr": 14}
_PERIOD_REF_RE = re.compile(r"^(ema|rsi|atr)_(\d+)$")


# ── Column naming ────────────────────────────────────────────────────────────

def indicator_column(indicator: str, params: dict | None) -> str | None:
    """Column holding a rule's left-hand side ("close" for price)."""
    ind = indicator.lower()
    if ind == "price":
        return "close"
    if ind in DEFAULT_PERIODS:
        return f"{ind}_{int((params or {}).get('period', DEFAULT_PERIODS[ind]))}"
    if ind in MACD_COLUMNS:
        return ind
    return None


def value_column(value) -> str | None:
    """Column referenced by a rule's comparison value, or None for plain numbers."""
    if not isinstance(value, str):
        return None
    ref = value.strip().lower()
    if ref == "price":
        return "close"
    if ref in MACD_COLUMNS or _PERIOD_REF_RE.match(ref):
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


def ensure_column(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Compute the indicator behind ``col`` if it is not there yet."""
    if col in df.columns:
        return df
    if col in MACD_COLUMNS:
        return add_macd(df)
    match = _PERIOD_REF_RE.match(col)
    if not match:
        raise ValueError(f"Unknown indicator column '{col}'")
    name, period = match.group(1), int(match.group(2))
    return {"ema": add_ema, "rsi": add_rsi, "atr": add_atr}[name](df, period)


def compute_indicators(df: pd.DataFrame, rules: Iterable, extra_columns: Iterable[str] = ()) -> pd.DataFrame:
    """Add every indicator column the rules (plus ``extra_columns``) need."""
    for col in sorted(required_columns(rules) | set(extra_columns)):
        df = ensure_column(df, col)
    return df
