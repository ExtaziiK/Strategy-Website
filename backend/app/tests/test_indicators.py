import numpy as np
import pandas as pd
import pytest

from app.models import StrategyRule
from app.services.indicators import (
    add_atr,
    add_macd,
    add_rsi,
    compute_indicators,
    ensure_column,
    indicator_column,
    required_columns,
    value_column,
)
from app.tests.conftest import make_candles


def reference_rsi(close, period):
    """Straightforward Wilder RSI loop (the previous implementation's algorithm)."""
    n = len(close)
    out = [50.0] * n
    if n <= period:
        return out
    gains = [max(close[i] - close[i - 1], 0.0) for i in range(1, n)]
    losses = [max(close[i - 1] - close[i], 0.0) for i in range(1, n)]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, n):
        if i > period:
            avg_gain = avg_gain * (1 - 1 / period) + gains[i - 1] / period
            avg_loss = avg_loss * (1 - 1 / period) + losses[i - 1] / period
        if avg_loss == 0:
            out[i] = 50.0 if avg_gain == 0 else 100.0
        else:
            out[i] = 100 - 100 / (1 + avg_gain / avg_loss)
    return out


@pytest.mark.parametrize("period", [2, 7, 14, 50])
def test_rsi_matches_reference_loop(period):
    df = make_candles(600, seed=period)
    got = add_rsi(df, period)[f"rsi_{period}"].to_numpy()
    want = reference_rsi(df["close"].tolist(), period)
    np.testing.assert_allclose(got, want, rtol=1e-9, atol=1e-9)
    assert np.all((got >= 0) & (got <= 100))


@pytest.mark.parametrize("n", [0, 1, 5, 14])
def test_rsi_on_short_series_is_neutral(n):
    df = make_candles(n) if n else make_candles(1).iloc[:0].copy()
    rsi = add_rsi(df, 14)["rsi_14"].to_numpy()
    assert len(rsi) == n and np.all(rsi == 50.0)


def test_rsi_flat_and_one_sided_series():
    flat = pd.DataFrame({"close": [100.0] * 30})
    assert np.all(add_rsi(flat, 14)["rsi_14"] == 50.0)
    rising = pd.DataFrame({"close": np.arange(30, dtype=float)})
    rsi = add_rsi(rising, 14)["rsi_14"].to_numpy()
    assert np.all(rsi[:14] == 50.0) and np.all(rsi[14:] == 100.0)


def test_atr_and_macd_cover_every_candle():
    df = add_macd(add_atr(make_candles(100), 14))
    for col in ("atr_14", "macd", "macd_signal", "macd_hist"):
        assert not df[col].isna().any()
    np.testing.assert_allclose(df["macd_hist"], df["macd"] - df["macd_signal"])
    assert (df["atr_14"] > 0).all()


def test_column_naming():
    assert indicator_column("price", {}) == "close"
    assert indicator_column("EMA", {"period": 50}) == "ema_50"
    assert indicator_column("rsi", {}) == "rsi_14"
    assert indicator_column("macd_hist", {}) == "macd_hist"
    assert value_column("ema_200") == "ema_200"
    assert value_column(" Price ") == "close"
    assert value_column(30) is None
    assert value_column("30") is None


def test_required_columns_and_compute():
    rules = [
        StrategyRule(indicator="rsi", params={"period": 7}, comparator="<", value=30),
        StrategyRule(indicator="price", comparator="crosses_above", value="ema_50"),
        StrategyRule(indicator="macd", comparator="crosses_above", value="macd_signal"),
        StrategyRule(indicator="ema", params={"period": 10}, comparator=">", value="price"),
    ]
    assert required_columns(rules) == {"rsi_7", "ema_50", "macd", "macd_signal", "ema_10"}
    df = compute_indicators(make_candles(80), rules, extra_columns=["atr_21"])
    for col in ("rsi_7", "ema_50", "ema_10", "macd", "macd_signal", "macd_hist", "atr_21"):
        assert col in df.columns


def test_ensure_column_rejects_unknown():
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "vwap_20")
