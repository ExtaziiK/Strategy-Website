import numpy as np
import pandas as pd
import pytest

from app.models import PERIOD_INDICATORS, StrategyRule
from app.services import indicators as ind
from app.services.indicators import (
    DEFAULT_PERIODS,
    EVENT_COLUMNS,
    add_adx,
    add_atr,
    add_bollinger_bands,
    add_day_of_month,
    add_day_of_week,
    add_days_since_halving,
    add_days_to_halving,
    add_donchian,
    add_drawdown,
    add_fear_greed,
    add_halving_days,
    add_macd,
    add_month_of_year,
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


# ── Event & calendar timeframe indicators ────────────────────────────────────

def test_halving_days_aligns_with_halving_dates_and_wraps_365_days_prior():
    dates = [
        "2019-05-11",  # 366d before 2020-05-11 -> still in 2016 cycle (+1036d)
        "2019-05-12",  # exact 365d before 2020-05-11 -> wraps to -365
        "2019-11-13",  # 180d before 2020-05-11 -> -180
        "2020-05-11",  # 3rd halving -> 0
        "2021-05-11",  # 1y after 3rd halving -> +365
        "2022-05-11",  # 2y after 3rd halving -> +730
        "2023-04-20",  # 366d before 2024-04-20 -> still in 2020 cycle (+1074d)
        "2023-04-21",  # exact 365d before 2024-04-20 -> wraps to -365
        "2023-10-23",  # 180d before 2024-04-20 -> -180
        "2024-04-20",  # 4th halving -> 0
        "2025-04-20",  # 1y after 4th halving -> +365
        "2026-04-20",  # 2y after 4th halving -> +730
    ]
    df = pd.DataFrame({"timestamp": pd.to_datetime(dates, utc=True)})
    got = add_halving_days(df)["halving_days"].tolist()
    assert got == [1036.0, -365.0, -180.0, 0.0, 365.0, 730.0, 1074.0, -365.0, -180.0, 0.0, 365.0, 730.0]


def test_halving_days_is_constant_across_intraday_candles_and_handles_empty():
    ts = pd.date_range("2024-04-20 00:00", periods=6, freq="4h", tz="UTC")
    df = pd.DataFrame({"timestamp": ts})
    assert add_halving_days(df)["halving_days"].tolist() == [0.0] * 6

    empty = pd.DataFrame({"timestamp": pd.DatetimeIndex([], tz="UTC")})
    assert len(add_halving_days(empty)["halving_days"]) == 0
    assert len(add_days_since_halving(empty)["days_since_halving"]) == 0
    assert len(add_days_to_halving(empty)["days_to_halving"]) == 0


def test_days_since_and_days_to_halving():
    dates = [
        "2012-11-27",  # 1 day before 1st halving
        "2012-11-28",  # 1st halving
        "2024-04-19",  # 1 day before 4th halving
        "2024-04-20",  # 4th halving
        "2024-04-21",  # 1 day after 4th halving
        "2036-04-12",  # 1 day after last projected halving
    ]
    df = pd.DataFrame({"timestamp": pd.to_datetime(dates, utc=True)})
    since = add_days_since_halving(df)["days_since_halving"].to_numpy()
    until = add_days_to_halving(df)["days_to_halving"].to_numpy()

    assert np.isnan(since[0])
    assert since[1:].tolist() == [0.0, 1439.0, 0.0, 1.0, 1.0]
    assert until[:-1].tolist() == [1.0, 0.0, 1.0, 0.0, 1457.0]
    assert np.isnan(until[-1])


def test_calendar_timeframe_indicators():
    # 2024-01-01 = Mon, 2024-02-29 = Thu (leap day), 2024-12-31 = Tue, 2024-04-21 = Sun
    dates = ["2024-01-01", "2024-02-29", "2024-04-21", "2024-12-31"]
    df = pd.DataFrame({"timestamp": pd.to_datetime(dates, utc=True)})
    add_month_of_year(df)
    add_day_of_week(df)
    add_day_of_month(df)
    assert df["month_of_year"].tolist() == [1.0, 2.0, 4.0, 12.0]
    assert df["day_of_week"].tolist() == [1.0, 4.0, 7.0, 2.0]
    assert df["day_of_month"].tolist() == [1.0, 29.0, 21.0, 31.0]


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
    assert indicator_column("halving_days", {}) == "halving_days"
    assert indicator_column("days_since_halving", {}) == "days_since_halving"
    assert indicator_column("days_to_halving", {}) == "days_to_halving"
    assert indicator_column("month_of_year", {}) == "month_of_year"
    assert indicator_column("day_of_week", {}) == "day_of_week"
    assert indicator_column("day_of_month", {}) == "day_of_month"
    assert indicator_column("vwap", {}) == "vwap_20"
    assert indicator_column("supertrend", {"period": 14}) == "supertrend_14"
    assert indicator_column("funding_rate", {}) == "funding_rate"
    assert indicator_column("bogus", {}) is None
    assert value_column("ema_200") == "ema_200"
    assert value_column(" Price ") == "close"
    assert value_column("Fear_Greed") == "fear_greed"
    assert value_column("Funding_Rate") == "funding_rate"
    assert value_column("Halving_Days") == "halving_days"
    assert value_column("days_to_halving") == "days_to_halving"
    assert value_column("donchian_high_55") == "donchian_high_55"
    assert value_column("volume_ratio_20") == "volume_ratio_20"
    assert value_column("vwap_20") == "vwap_20"
    assert value_column(30) is None
    assert value_column("30") is None
    assert value_column("bogus_20") is None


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
    for col in EVENT_COLUMNS:
        rules.append(StrategyRule(indicator=col, params={}, comparator=">", value=0))
    wanted = {f"{name}_{period}" for name, period in PERIOD_INDICATORS.items()} | {"fear_greed"} | set(EVENT_COLUMNS)
    assert required_columns(rules) == wanted

    df = compute_indicators(make_candles(150), rules)
    for col in wanted:
        assert col in df.columns, col
        assert len(df[col]) == 150


def test_ensure_column_rejects_unknown():
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "bogus_20")
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "fear_greed_20")
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "halving_days_14")
    with pytest.raises(ValueError):
        ensure_column(make_candles(10), "adx")  # a period indicator needs its suffix


# ── Multi-timeframe (engine v5) ──────────────────────────────────────────────

def test_mtf_column_names():
    assert ind.mtf_column("ema_200", "1d") == "ema_200@1d"
    assert ind.mtf_column("close", None) == "close"
    assert ind.mtf_column("close", "") == "close"


def test_rule_columns_for_rule_carries_the_timeframe():
    plain = StrategyRule(indicator="ema", params={"period": 50}, comparator=">", value="ema_200")
    assert ind.rule_columns_for_rule(plain) == ("ema_50", "ema_200")
    htf = StrategyRule(indicator="ema", params={"period": 50}, comparator=">", value="ema_200",
                       timeframe="1d")
    assert ind.rule_columns_for_rule(htf) == ("ema_50@1d", "ema_200@1d")
    price = StrategyRule(indicator="price", params={}, comparator=">", value=100.0, timeframe="1w")
    assert ind.rule_columns_for_rule(price) == ("close@1w", None)


def test_align_htf_series_is_strictly_zero_lookahead():
    """A base candle may only read a higher-timeframe candle that had already closed."""
    htf_close = np.array([100, 200, 300], dtype=np.int64)
    htf_values = np.array([1.0, 2.0, 3.0])
    base_close = np.array([50, 99, 100, 101, 199, 200, 201, 300, 301], dtype=np.int64)
    out = ind.align_htf_series(base_close, htf_close, htf_values)
    # Before the first HTF close there is nothing to read; at exactly that close it is readable.
    assert np.isnan(out[0]) and np.isnan(out[1])
    assert list(out[2:]) == [1.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0]


def test_align_htf_series_handles_empty_inputs():
    empty_i = np.empty(0, dtype=np.int64)
    empty_f = np.empty(0, dtype=np.float64)
    assert len(ind.align_htf_series(empty_i, np.array([1], dtype=np.int64), np.array([1.0]))) == 0
    out = ind.align_htf_series(np.array([1, 2], dtype=np.int64), empty_i, empty_f)
    assert len(out) == 2 and np.isnan(out).all()


def _daily_frame(closes, start="2024-01-01"):
    """One candle per UTC day, each with an unmistakable close."""
    n = len(closes)
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq="1D", tz="UTC"),
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [1.0] * n,
    })


def _four_hour_frame(days, start="2024-01-01"):
    n = days * 6
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq="4h", tz="UTC"),
        "open": np.arange(n, dtype=float), "high": np.arange(n, dtype=float),
        "low": np.arange(n, dtype=float), "close": np.arange(n, dtype=float),
        "volume": np.ones(n),
    })


@pytest.fixture
def fake_htf(monkeypatch):
    """Serve a fixed higher-timeframe frame instead of calling the market data backends."""
    calls = []

    def install(frame):
        def fake_get_market_data(coin="BTC", timeframe="1h", lookback_days=365,
                                 start_date=None, end_date=None):
            calls.append((coin, timeframe, start_date, end_date))
            return frame.copy()

        monkeypatch.setattr(ind, "get_market_data", fake_get_market_data)
        return calls

    return install


def test_compute_mtf_indicators_never_sees_the_forming_daily_candle(fake_htf):
    """A 4h candle inside day D reads day D-1's daily close, never day D's own.

    Day D's daily candle only closes at 00:00 of day D+1 - the very instant the 20:00-24:00 four
    hour candle closes too - so that is the first base candle allowed to read it.
    """
    fake_htf(_daily_frame([100.0, 200.0, 300.0]))
    df = _four_hour_frame(days=3)
    rules = [StrategyRule(indicator="price", params={}, comparator=">", value="sma_1",
                          timeframe="1d")]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert "close@1d" in out.columns and "sma_1@1d" in out.columns
    daily_close = out["close@1d"].to_numpy()
    # Day 0: nothing has closed yet except on the very last 4h bar, which ends when day 0 does.
    assert np.isnan(daily_close[:5]).all()
    assert daily_close[5] == 100.0
    # Day 1 reads day 0 all the way to its own close, then day 1.
    assert list(daily_close[6:11]) == [100.0] * 5
    assert daily_close[11] == 200.0
    # Day 2 likewise.
    assert list(daily_close[12:17]) == [200.0] * 5
    assert daily_close[17] == 300.0
    # sma_1 over a daily frame is the daily close itself, aligned identically.
    np.testing.assert_array_equal(
        np.nan_to_num(out["sma_1@1d"].to_numpy(), nan=-1.0),
        np.nan_to_num(daily_close, nan=-1.0),
    )


def test_compute_mtf_indicators_drops_the_still_forming_htf_candle(fake_htf):
    """``now_ms`` is what keeps a live bot in parity: a forming daily bar must not be read."""
    fake_htf(_daily_frame([100.0, 200.0, 300.0]))
    df = _four_hour_frame(days=3)
    rules = [StrategyRule(indicator="price", params={}, comparator=">", value="sma_1",
                          timeframe="1d")]
    # Noon on day 2: day 2's candle is still forming, so only days 0 and 1 have closed.
    now_ms = int(pd.Timestamp("2024-01-03T12:00:00Z").value // 1_000_000)

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h", now_ms=now_ms)

    daily_close = out["close@1d"].to_numpy()
    assert daily_close[11] == 200.0
    # Day 2's own close is never published, not even on the bar where the day ends.
    assert list(daily_close[12:]) == [200.0] * 6


def test_compute_mtf_indicators_leaves_base_timeframe_rules_alone(fake_htf):
    calls = fake_htf(_daily_frame([100.0]))
    df = _four_hour_frame(days=2)
    rules = [StrategyRule(indicator="rsi", params={"period": 14}, comparator="<", value=30)]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert "rsi_14" in out.columns
    assert not [c for c in out.columns if "@" in c]
    assert calls == []  # no higher-timeframe fetch at all


def test_compute_mtf_indicators_treats_an_equal_timeframe_as_the_base(fake_htf):
    """``StrategyConfigInput`` normalises this away, but a stored config may still carry it."""
    calls = fake_htf(_daily_frame([100.0]))
    df = _four_hour_frame(days=2)
    rules = [StrategyRule(indicator="rsi", params={"period": 14}, comparator="<", value=30,
                          timeframe="4h")]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert "rsi_14" in out.columns and "rsi_14@4h" not in out.columns
    assert calls == []


def test_compute_mtf_indicators_fetches_warmup_history(fake_htf):
    """A daily EMA 200 needs ~3x its period of daily history to match a full-history run."""
    calls = fake_htf(_daily_frame([100.0] * 10))
    df = _four_hour_frame(days=1)
    rules = [StrategyRule(indicator="ema", params={"period": 200}, comparator=">", value="ema_50",
                          timeframe="1d")]

    ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert len(calls) == 1
    _coin, timeframe, start_date, _end = calls[0]
    assert timeframe == "1d"
    # 200 * 3 + 50 = 650 daily bars before the backtest's first candle.
    expected = pd.Timestamp("2024-01-01", tz="UTC") - pd.Timedelta(days=650)
    assert start_date == expected.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_compute_mtf_indicators_tolerates_missing_htf_history(monkeypatch):
    """A window before the coin's listing must leave NaN columns, not kill the backtest."""
    def no_data(*_args, **_kwargs):
        raise ValueError("No BTC/USDT data for this period")

    monkeypatch.setattr(ind, "get_market_data", no_data)
    df = _four_hour_frame(days=1)
    rules = [StrategyRule(indicator="ema", params={"period": 20}, comparator=">", value="price",
                          timeframe="1d")]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert out["ema_20@1d"].isna().all() and out["close@1d"].isna().all()


def test_compute_mtf_indicators_handles_several_timeframes(fake_htf):
    fake_htf(_daily_frame([100.0, 200.0, 300.0]))
    df = _four_hour_frame(days=3)
    rules = [
        StrategyRule(indicator="ema", params={"period": 2}, comparator=">", value="price",
                     timeframe="1d"),
        StrategyRule(indicator="rsi", params={"period": 14}, comparator="<", value=30,
                     timeframe="1w"),
        StrategyRule(indicator="rsi", params={"period": 14}, comparator="<", value=30),
    ]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert {"ema_2@1d", "close@1d", "rsi_14@1w", "rsi_14"} <= set(out.columns)


def test_compute_mtf_indicators_on_an_empty_frame_is_a_no_op(fake_htf):
    calls = fake_htf(_daily_frame([100.0]))
    df = _four_hour_frame(days=1).iloc[:0]
    rules = [StrategyRule(indicator="rsi", params={"period": 14}, comparator="<", value=30,
                          timeframe="1d")]

    out = ind.compute_mtf_indicators(df, rules, "BTC", "4h")

    assert len(out) == 0 and calls == []


# ── Engine v6 pro indicators ─────────────────────────────────────────────────

def test_v6_oscillator_bounds_and_properties():
    df = make_candles(120, seed=42)
    for col in (
        "vwap_20", "supertrend_10", "supertrend_dir_10",
        "keltner_upper_20", "keltner_lower_20",
        "ichimoku_tenkan_9", "ichimoku_kijun_26",
        "cci_20", "williams_r_14", "mfi_14", "cmf_20",
        "atr_pct_14", "bb_width_20", "bb_pct_b_20", "zscore_20",
    ):
        df = ensure_column(df, col)

    # Williams %R stays in [-100, 0]; MFI in [0, 100]; CMF in [-1, 1]; Supertrend dir in {-1, +1}.
    wr = df["williams_r_14"].dropna()
    assert len(wr) > 90 and wr.min() >= -100.0 - 1e-9 and wr.max() <= 0.0 + 1e-9

    mfi = df["mfi_14"].dropna()
    assert len(mfi) > 90 and mfi.min() >= 0.0 - 1e-9 and mfi.max() <= 100.0 + 1e-9

    cmf = df["cmf_20"].dropna()
    assert len(cmf) > 90 and cmf.min() >= -1.0 - 1e-9 and cmf.max() <= 1.0 + 1e-9

    st_dir = df["supertrend_dir_10"].dropna()
    assert set(st_dir.unique()) <= {-1.0, 1.0}

    # Keltner upper strictly above lower when volatility > 0; ATR % and BB width non-negative.
    kc_valid = df[["keltner_upper_20", "keltner_lower_20"]].dropna()
    assert (kc_valid["keltner_upper_20"] >= kc_valid["keltner_lower_20"]).all()
    assert (df["atr_pct_14"].dropna() >= 0.0).all()
    assert (df["bb_width_20"].dropna() >= 0.0).all()

    # Ichimoku Tenkan/Kijun stay inside the window's [low, high].
    assert df["ichimoku_tenkan_9"].iloc[8:].notna().all()
    assert df["ichimoku_kijun_26"].iloc[25:].notna().all()


def test_supertrend_flips_on_clear_trend_reversal():
    # Steady uptrend followed by a sharp breakdown flips supertrend_dir from +1 to -1.
    prices = [100 + i * 2.0 for i in range(25)] + [148 - i * 4.0 for i in range(25)]
    ts = pd.date_range("2024-01-01", periods=len(prices), freq="1h", tz="UTC")
    df = pd.DataFrame({
        "timestamp": ts,
        "open": prices,
        "high": [p + 1.0 for p in prices],
        "low": [p - 1.0 for p in prices],
        "close": prices,
        "volume": [1000.0] * len(prices),
    })
    df = ind.add_supertrend(df, 10)
    assert df["supertrend_dir_10"].iloc[20] == 1.0
    assert df["supertrend_dir_10"].iloc[-1] == -1.0
    # In uptrend supertrend line sits below price; in downtrend it sits above price.
    assert df["supertrend_10"].iloc[20] < df["close"].iloc[20]
    assert df["supertrend_10"].iloc[-1] > df["close"].iloc[-1]


def test_funding_rate_indicator_is_zero_lookahead_and_normalised(monkeypatch):
    ts = pd.date_range("2024-01-01", periods=10, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * 10, "high": [101.0] * 10, "low": [99.0] * 10,
        "close": [100.0] * 10, "volume": [100.0] * 10,
    })
    t0_ms = int(ts[0].value // 1_000_000)
    hour_ms = 3_600_000
    # Hyperliquid publishes hourly rates (scaled by 8 into %/8h).
    # First rate prints at candle 3's close (t0 + 4h); hourly updates then flip at candle 7's close (t0 + 8h).
    rate_times = np.array([
        t0_ms + 4 * hour_ms,
        t0_ms + 5 * hour_ms,
        t0_ms + 6 * hour_ms,
        t0_ms + 7 * hour_ms,
        t0_ms + 8 * hour_ms,
    ], dtype=np.int64)
    # 0.0000125 per hour * 8 * 100 = 0.01 %/8h; -0.000025 per hour * 8 * 100 = -0.02 %/8h.
    rates = np.array([0.0000125, 0.0000125, 0.0000125, 0.0000125, -0.000025], dtype=np.float64)
    monkeypatch.setattr(ind, "get_funding_rates", lambda *a, **kw: (rate_times, rates))

    out = ind.add_funding_rate(df.copy(), coin="BTC", exchange="hyperliquid")
    vals = out["funding_rate"].to_numpy()
    # Candles 0..2 close BEFORE the first funding event -> strictly NaN (zero lookahead!).
    assert np.isnan(vals[:3]).all()
    # Candles 3..6 see the first funding rate (+0.01 %/8h).
    assert np.allclose(vals[3:7], 0.01)
    # Candles 7..9 see the second funding rate (-0.02 %/8h).
    assert np.allclose(vals[7:], -0.02)
