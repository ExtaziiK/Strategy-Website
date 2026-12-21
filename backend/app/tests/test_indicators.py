import numpy as np
import pandas as pd
import pytest

from app.models import PERIOD_INDICATORS, StrategyRule
from app.services import indicators as ind
from app.services.indicators import (
    DEFAULT_PERIODS,
    add_adx,
    add_atr,
    add_bollinger_bands,
    add_donchian,
    add_drawdown,
    add_fear_greed,
    add_macd,
    add_roc,
    add_rsi,
    add_sma,
    add_stochastic,
    add_volume_ratio,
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


# ── New indicators ───────────────────────────────────────────────────────────

def test_sma_is_a_rolling_mean_from_the_first_candle():
    df = add_sma(make_candles(60), 10)
    close = df["close"].to_numpy()
    sma = df["sma_10"].to_numpy()
    assert not np.isnan(sma).any()
    assert sma[0] == pytest.approx(close[0])          # min_periods=1
    assert sma[4] == pytest.approx(close[:5].mean())  # still warming up
    assert sma[30] == pytest.approx(close[21:31].mean())


def test_bollinger_bands_bracket_the_middle():
    df = add_bollinger_bands(make_candles(80), 20)
    mid, upper, lower = (df[f"bb_{k}_20"].to_numpy() for k in ("middle", "upper", "lower"))
    assert not np.isnan(np.concatenate([mid, upper, lower])).any()
    np.testing.assert_allclose(mid, df["close"].rolling(20, min_periods=1).mean())
    std = df["close"].rolling(20, min_periods=1).std(ddof=0).fillna(0.0).to_numpy()
    np.testing.assert_allclose(upper - mid, 2 * std)
    np.testing.assert_allclose(mid - lower, 2 * std)
    assert upper[0] == lower[0] == mid[0]  # a single candle has no deviation yet
    assert (upper[1:] > lower[1:]).all()


def test_donchian_channel_only_looks_at_prior_bars():
    df = add_donchian(make_candles(50), 5)
    high, low = df["high"].to_numpy(), df["low"].to_numpy()
    dc_high, dc_low = df["donchian_high_5"].to_numpy(), df["donchian_low_5"].to_numpy()
    assert dc_high[0] == high[0] and dc_low[0] == low[0]  # nothing before the first candle
    for i in range(1, 50):
        window = slice(max(0, i - 5), i)
        assert dc_high[i] == pytest.approx(high[window].max())
        assert dc_low[i] == pytest.approx(low[window].min())
    # A new all-time high must not already be inside its own channel.
    peak = int(np.argmax(high))
    if peak > 0:
        assert high[peak] > dc_high[peak]


def test_stochastic_tracks_the_position_in_the_range():
    df = add_stochastic(make_candles(60), 14)
    k, d = df["stoch_k_14"].to_numpy(), df["stoch_d_14"].to_numpy()
    assert not np.isnan(np.concatenate([k, d])).any()
    assert ((k >= 0) & (k <= 100)).all()
    np.testing.assert_allclose(d, pd.Series(k).rolling(3, min_periods=1).mean())

    flat = pd.DataFrame({"high": [100.0] * 5, "low": [100.0] * 5, "close": [100.0] * 5})
    assert (add_stochastic(flat, 3)["stoch_k_3"] == 50.0).all()  # no range: neutral

    edges = pd.DataFrame({"high": [10.0, 20.0], "low": [10.0, 5.0], "close": [10.0, 20.0]})
    assert add_stochastic(edges, 2)["stoch_k_2"].iloc[1] == 100.0  # closing at the range high


def test_adx_is_bounded_and_rises_with_trend():
    df = add_adx(make_candles(120), 14)
    adx = df["adx_14"].to_numpy()
    assert not np.isnan(adx).any() and ((adx >= 0) & (adx <= 100)).all()

    flat = pd.DataFrame({"high": [100.0] * 30, "low": [100.0] * 30, "close": [100.0] * 30})
    assert (add_adx(flat, 14)["adx_14"] == 0.0).all()

    rising = np.arange(100.0, 160.0)
    trend = pd.DataFrame({"high": rising, "low": rising, "close": rising})
    assert (add_adx(trend, 14)["adx_14"].to_numpy()[1:] > 90).all()

    assert (add_adx(pd.DataFrame({"high": [1.0], "low": [1.0], "close": [1.0]}), 14)
            ["adx_14"] == 0.0).all()


def test_roc_is_undefined_until_the_lookback_is_filled():
    close = np.array([100.0, 110.0, 120.0, 90.0, 99.0])
    df = add_roc(pd.DataFrame({"close": close}), 2)
    roc = df["roc_2"].to_numpy()
    assert np.isnan(roc[:2]).all()
    np.testing.assert_allclose(roc[2:], [20.0, -18.181818, -17.5], rtol=1e-5)
    # Too short to ever be defined.
    assert np.isnan(add_roc(pd.DataFrame({"close": close[:2]}), 5)["roc_5"]).all()


def test_volume_ratio_compares_volume_to_its_average():
    steady = pd.DataFrame({"volume": [100.0] * 10})
    assert (add_volume_ratio(steady, 5)["volume_ratio_5"] == 1.0).all()
    spike = pd.DataFrame({"volume": [100.0, 100.0, 100.0, 400.0]})
    ratio = add_volume_ratio(spike, 4)["volume_ratio_4"].to_numpy()
    assert ratio[0] == 1.0 and ratio[3] == pytest.approx(400 / 175)
    assert (add_volume_ratio(pd.DataFrame({"volume": [0.0] * 5}), 3)["volume_ratio_3"] == 1.0).all()


def test_drawdown_measures_the_drop_from_the_rolling_high():
    df = pd.DataFrame({"high": [100.0, 100.0, 100.0, 80.0], "close": [100.0, 90.0, 75.0, 80.0]})
    dd = add_drawdown(df, 3)["drawdown_3"].to_numpy()
    assert dd[0] == 0.0                      # at the high
    assert dd[1] == pytest.approx(10.0)
    assert dd[2] == pytest.approx(25.0)      # 25% below the 3-candle high
    assert dd[3] == pytest.approx(20.0)      # the 100 high is still in the window
    # A close above the rolling high clamps at zero rather than going negative.
    rising = pd.DataFrame({"high": [10.0, 11.0], "close": [10.5, 12.0]})
    assert (add_drawdown(rising, 2)["drawdown_2"] == 0.0).all()


def test_fear_greed_is_fetched_once_and_reused(monkeypatch):
    calls = []

    def fake_series(timestamps):
        calls.append(len(timestamps))
        return np.arange(len(timestamps), dtype=float)

    monkeypatch.setattr(ind, "get_fear_greed_series", fake_series)
    df = add_fear_greed(make_candles(10))
    assert df["fear_greed"].tolist() == list(range(10))
    add_fear_greed(df)  # already present: no second fetch
    assert calls == [10]


# ── Dispatch ─────────────────────────────────────────────────────────────────

def test_column_naming():
    assert indicator_column("price", {}) == "close"
    assert indicator_column("EMA", {"period": 50}) == "ema_50"
    assert indicator_column("rsi", {}) == "rsi_14"
    assert indicator_column("macd_hist", {}) == "macd_hist"
    assert indicator_column("sma", {}) == "sma_50"
    assert indicator_column("BB_Upper", {"period": 30}) == "bb_upper_30"
    assert indicator_column("stoch_d", {}) == "stoch_d_14"
    assert indicator_column("drawdown", {}) == "drawdown_90"
    assert indicator_column("fear_greed", {}) == "fear_greed"
    assert indicator_column("vwap", {}) is None
    assert value_column("ema_200") == "ema_200"
    assert value_column(" Price ") == "close"
    assert value_column("Fear_Greed") == "fear_greed"
    assert value_column("donchian_high_55") == "donchian_high_55"
    assert value_column("volume_ratio_20") == "volume_ratio_20"
    assert value_column(30) is None
    assert value_column("30") is None
    assert value_column("vwap_20") is None


def test_default_periods_match_the_api_models():
    assert DEFAULT_PERIODS == PERIOD_INDICATORS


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


def test_compute_covers_every_new_indicator(monkeypatch):
    monkeypatch.setattr(ind, "get_fear_greed_series", lambda ts: np.full(len(ts), 50.0))
    rules = [StrategyRule(indicator=name, params={}, comparator=">", value=1)
             for name in PERIOD_INDICATORS]
    rules.append(StrategyRule(indicator="fear_greed", params={}, comparator=">", value=50))
    wanted = {f"{name}_{period}" for name, period in PERIOD_INDICATORS.items()} | {"fear_greed"}
    assert required_columns(rules) == wanted

    df = compute_indicators(make_candles(150), rules)
    for col in wanted:
        assert col in df.columns, col
        assert len(df[col]) == 150


def test_ensure_column_rejects_unknown():
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "vwap_20")
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "fear_greed_20")
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "adx")  # a period indicator needs its suffix
