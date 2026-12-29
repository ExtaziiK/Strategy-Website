"""Engine v7: HMA / EMA slope / Keltner width / OBV indicators, dynamic position sizing, partial
take profit (scale-out) and the consecutive-loss pause.

Every engine scenario below is hand-computed on explicit candles, so each assertion is an exact
number rather than "something happened". ``no_fees`` keeps the arithmetic readable; the fee,
slippage and funding accounting of a partial exit has its own tests.
"""
import math

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.models import StrategyConfig, StrategyConfigInput, StrategyRule
from app.models_research import OptimizeParamSpec, OptimizeRequest
from app.services import backtester, optimizer
from app.services import indicators as ind
from app.services.backtester import run_backtest
from app.services.indicators import (
    _wma,
    add_ema,
    add_ema_slope,
    add_hma,
    add_keltner,
    add_keltner_width,
    add_obv,
    add_obv_ema,
    compute_indicators,
    compute_mtf_indicators,
    ensure_column,
    indicator_column,
    required_columns,
    value_column,
)
from app.services.live_signals import evaluate_live_signal, required_warmup_candles
from app.services.optimizer import load_market, patch_config, run_optimization
from app.tests.conftest import make_candles

V7_COLUMNS = ("hma_20", "ema_slope_20", "keltner_width_20", "obv", "obv_ema_20")
HOUR_MS = 3_600_000


# ── Helpers ──────────────────────────────────────────────────────────────────

def frame(rows, start="2024-01-01", freq="1h", **columns):
    """Explicit candles: rows of (open, high, low, close) plus any indicator columns."""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], dtype=float)
    df.insert(0, "timestamp", pd.date_range(start, periods=len(rows), freq=freq, tz="UTC"))
    df["volume"] = 1.0
    for name, values in columns.items():
        df[name] = np.asarray(values, dtype=float)
    return df


def rule(indicator, comparator, value, period=None, **kwargs):
    return StrategyRule(indicator=indicator, params={"period": period} if period else {},
                        comparator=comparator, value=value, **kwargs)


def iso(df, i, minutes=0):
    ts = df["timestamp"].iloc[i] + pd.Timedelta(minutes=minutes)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def rsi_long(**cfg):
    """Long on RSI < 30, out on RSI > 70 (judged on the supplied ``rsi_14`` column)."""
    return StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        **cfg,
    )


def rsi_short(**cfg):
    return StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        **cfg,
    )


@pytest.fixture
def no_fees(monkeypatch):
    monkeypatch.setitem(backtester.EXCHANGE_FEES, "nofee", 0.0)
    return "nofee"


def margin_from_equity(equity_after, initial, entry_price, close, leverage=1.0):
    """Margin a fee-free position committed, recovered from one marked-to-market equity point."""
    qty = (equity_after - initial) / (close - entry_price)
    return qty * entry_price / leverage


# ── Indicators: math ─────────────────────────────────────────────────────────

def reference_wma(values, period):
    """Plain loop: weights 1..L over the last L = min(i + 1, period) values."""
    out = []
    for i in range(len(values)):
        window = values[max(0, i - period + 1): i + 1]
        weights = range(1, len(window) + 1)
        out.append(sum(w * v for w, v in zip(weights, window)) / sum(weights))
    return np.array(out)


@pytest.mark.parametrize("period", [1, 2, 5, 20])
def test_wma_matches_a_reference_loop(period):
    values = make_candles(60)["close"].to_numpy()
    np.testing.assert_allclose(_wma(values, period), reference_wma(values, period), rtol=1e-12)
    assert len(_wma(np.empty(0), period)) == 0


@pytest.mark.parametrize("period", [4, 9, 20, 55])
def test_hma_is_the_hull_formula(period):
    close = make_candles(200)["close"].to_numpy()
    half, root = max(1, period // 2), max(1, math.isqrt(period))
    raw = 2 * reference_wma(close, half) - reference_wma(close, period)
    expected = reference_wma(raw, root)
    df = add_hma(make_candles(200), period)
    np.testing.assert_allclose(df[f"hma_{period}"].to_numpy(), expected, rtol=1e-12)


def test_hma_removes_almost_all_lag_on_a_straight_trend():
    """On a ramp of slope b a WMA(n) lags (n-1)/3 bars; the Hull combination cancels that down to
    ``(n + 2 - 2h - r) / 3`` bars (h = n // 2, r = isqrt(n)): -2/3 for n = 20, versus 9.5 for SMA(20)."""
    n_bars, slope = 120, 2.0
    close = 1000.0 + slope * np.arange(n_bars)
    df = frame(list(zip(close, close, close, close)))
    add_hma(df, 20)
    h, r = 10, 4
    settled = slice(20 - 1 + r - 1, None)  # every WMA inside the Hull MA has a full window
    expected = close + slope * (20 + 2 - 2 * h - r) / 3.0
    np.testing.assert_allclose(df["hma_20"].to_numpy()[settled], expected[settled], rtol=1e-12)
    sma_lag = slope * (20 - 1) / 2.0
    assert abs(df["hma_20"].iloc[-1] - close[-1]) < sma_lag / 10


def test_hma_of_period_one_is_the_close():
    df = add_hma(make_candles(30), 1)
    np.testing.assert_allclose(df["hma_1"], df["close"])


def test_ema_slope_is_the_one_bar_percent_change_of_the_ema():
    df = add_ema(add_ema_slope(make_candles(120), 20), 20)
    ema = df["ema_20"].to_numpy()
    expected = np.concatenate(([0.0], (ema[1:] / ema[:-1] - 1.0) * 100.0))
    np.testing.assert_allclose(df["ema_slope_20"], expected, rtol=1e-10, atol=1e-12)
    assert df["ema_slope_20"].iloc[0] == 0.0

    rising = frame([(p, p, p, p) for p in np.linspace(100, 200, 50)])
    falling = frame([(p, p, p, p) for p in np.linspace(200, 100, 50)])
    assert (add_ema_slope(rising, 10)["ema_slope_10"].iloc[1:] > 0).all()
    assert (add_ema_slope(falling, 10)["ema_slope_10"].iloc[1:] < 0).all()


def test_keltner_width_is_the_channel_width_over_its_midline():
    df = add_keltner_width(add_keltner(add_ema(make_candles(150), 20), 20), 20)
    expected = (df["keltner_upper_20"] - df["keltner_lower_20"]) / df["ema_20"] * 100.0
    np.testing.assert_allclose(df["keltner_width_20"], expected, rtol=1e-12)
    assert (df["keltner_width_20"] > 0).all()


def test_obv_accumulates_signed_volume():
    df = frame([(c, c, c, c) for c in (10, 11, 11, 9, 12)])
    df["volume"] = [5.0, 2.0, 7.0, 3.0, 4.0]
    add_obv(df)
    #           start  up(+2)  flat(0)  down(-3)  up(+4)
    assert df["obv"].tolist() == [0.0, 2.0, 2.0, -1.0, 3.0]


def test_obv_ema_is_the_ema_of_obv_and_needs_no_obv_column():
    df = add_obv_ema(make_candles(100), 20)
    assert "obv" not in df.columns  # computed internally, no stray chart column
    obv = add_obv(make_candles(100))["obv"]
    np.testing.assert_allclose(df["obv_ema_20"], obv.ewm(span=20, adjust=False).mean(), rtol=1e-12)


def test_obv_survives_missing_volume():
    df = frame([(c, c, c, c) for c in (10, 11, 12)])
    df["volume"] = [1.0, np.nan, 4.0]
    assert add_obv(df)["obv"].tolist() == [0.0, 0.0, 4.0]


# ── Indicators: zero lookahead & plumbing ────────────────────────────────────

@pytest.mark.parametrize("column", V7_COLUMNS)
def test_v7_indicators_are_strictly_causal(column):
    """A value at candle i only reads candles <= i: rewriting the future changes nothing before it."""
    full = make_candles(300, seed=3)
    future_changed = full.copy()
    rng = np.random.default_rng(99)
    cut = 200
    for col in ("open", "high", "low", "close", "volume"):
        future_changed.loc[cut:, col] = future_changed.loc[cut:, col] * rng.uniform(0.5, 1.5, 100)
    a = ensure_column(full.copy(), column)[column].to_numpy()
    b = ensure_column(future_changed, column)[column].to_numpy()
    prefix = ensure_column(full.iloc[:cut].copy(), column)[column].to_numpy()
    np.testing.assert_array_equal(a[:cut], b[:cut])
    np.testing.assert_allclose(a[:cut], prefix, rtol=1e-12)
    assert np.isfinite(a).all()


def test_v7_columns_resolve_like_every_other_indicator():
    assert indicator_column("hma", {"period": 50}) == "hma_50"
    assert indicator_column("ema_slope", {}) == "ema_slope_20"
    assert indicator_column("keltner_width", {"period": 10}) == "keltner_width_10"
    assert indicator_column("obv_ema", {"period": 9}) == "obv_ema_9"
    assert indicator_column("obv", {}) == "obv"
    for ref in ("obv", "obv_ema_20", "ema_slope_5", "hma_100", "keltner_width_20"):
        assert value_column(ref.upper()) == ref
    assert value_column("obv_20") is None  # OBV has no period
    rules = [rule("obv", "crosses_above", "obv_ema_20"),
             rule("ema_slope", ">", 0, period=9),
             rule("price", ">", "hma_50"),
             rule("keltner_width", ">", "bb_width_20", period=20)]
    assert required_columns(rules) == {"obv", "obv_ema_20", "ema_slope_9", "hma_50",
                                       "keltner_width_20", "bb_width_20"}
    df = compute_indicators(make_candles(120), rules)
    for col in required_columns(rules):
        assert col in df.columns and len(df[col]) == 120
    for bad in ("obv_20", "obv_ema", "hma", "ema_slope"):
        with pytest.raises(ValueError):
            ensure_column(make_candles(10), bad)


def test_ema_slope_never_masquerades_as_an_ema():
    """``ema_slope_20`` shares the ``ema_`` stem; the longest-name-first regex must keep them apart."""
    df = ensure_column(make_candles(50), "ema_slope_20")
    assert "ema_slope_20" in df.columns and "ema_20" not in df.columns
    assert "ema_20" in ensure_column(make_candles(50), "ema_20").columns


def _daily(closes, volumes=None, start="2024-01-01"):
    n = len(closes)
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq="1D", tz="UTC"),
        "open": closes, "high": np.asarray(closes) * 1.01, "low": np.asarray(closes) * 0.99,
        "close": closes, "volume": volumes if volumes is not None else [10.0] * n,
    })


@pytest.mark.parametrize("column, rule_def", [
    ("hma_5", rule("hma", ">", 0, period=5, timeframe="1d")),
    ("ema_slope_5", rule("ema_slope", ">", 0, period=5, timeframe="1d")),
    ("keltner_width_5", rule("keltner_width", ">", 0, period=5, timeframe="1d")),
    ("obv", rule("obv", ">", "obv_ema_5", timeframe="1d")),
])
def test_v7_indicators_align_onto_a_lower_timeframe_without_lookahead(monkeypatch, column, rule_def):
    """A 4h candle only ever reads the daily value of the last day that had already closed."""
    days = 40
    closes = 100.0 + np.cumsum(np.random.default_rng(5).normal(0, 2, days))
    volumes = np.random.default_rng(6).uniform(1, 50, days)
    daily = _daily(closes, volumes)
    monkeypatch.setattr(ind, "get_market_data", lambda *a, **k: daily.copy())
    base = make_candles(days * 6, freq="4h")
    out = compute_mtf_indicators(base, [rule_def], "BTC", "4h")
    reference = ensure_column(daily.copy(), column)[column].to_numpy()
    aligned = out[f"{column}@1d"].to_numpy()
    for k in range(len(base)):
        closed_days = (k + 1) // 6  # base candle k closes at (k + 1) * 4h
        if closed_days == 0:
            assert np.isnan(aligned[k])
        else:
            assert aligned[k] == pytest.approx(reference[closed_days - 1], rel=1e-12)


# ── Models ───────────────────────────────────────────────────────────────────

BASE = {"buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}]}


def strict(**patch) -> StrategyConfigInput:
    return StrategyConfigInput.model_validate({**BASE, **patch})


def test_v7_settings_default_to_the_v6_engine():
    for cfg in (strict(), StrategyConfig()):
        assert cfg.sizing_mode == "fixed_pct"
        assert cfg.target_vol_pct is None and cfg.risk_per_trade_pct is None
        assert cfg.vol_lookback_bars == 20
        assert cfg.partial_tp_pct is None and cfg.partial_tp_size_pct == 50.0
        assert cfg.partial_tp_move_sl_to_be is False
        assert cfg.max_consecutive_losses_pause == 0 and cfg.loss_pause_candles == 0


def test_a_pre_v7_saved_strategy_loads_unchanged():
    legacy = {**BASE, "sell_rules": [], "stop_loss_pct": 5, "leverage": 2, "funding_mode": "fixed",
              "stop_loss_atr": 2.0, "time_stop_candles": 10}
    lenient, checked = StrategyConfig.model_validate(legacy), StrategyConfigInput.model_validate(legacy)
    assert lenient.sizing_mode == checked.sizing_mode == "fixed_pct"
    assert checked.partial_tp_pct is None and checked.stop_loss_pct == 5.0


@pytest.mark.parametrize("raw, expected", [
    (None, "fixed_pct"), ("", "fixed_pct"), ("  ", "fixed_pct"),
    ("Volatility_Target", "volatility_target"), (" risk_per_trade ", "risk_per_trade"),
])
def test_sizing_mode_is_normalised(raw, expected):
    assert strict(sizing_mode=raw).sizing_mode == expected


@pytest.mark.parametrize("field", ["target_vol_pct", "risk_per_trade_pct", "partial_tp_pct"])
def test_v7_optional_amounts_treat_non_positive_as_off(field):
    assert getattr(strict(**{field: 0}), field) is None
    assert getattr(strict(**{field: -3}), field) is None
    assert getattr(strict(**{field: "0"}), field) is None
    assert getattr(strict(**{field: 2.5}), field) == 2.5


@pytest.mark.parametrize("patch", [
    {"sizing_mode": "kelly"},
    {"target_vol_pct": 501}, {"risk_per_trade_pct": 51}, {"partial_tp_pct": 10001},
    {"vol_lookback_bars": 1}, {"vol_lookback_bars": 501},
    {"partial_tp_size_pct": 4.9}, {"partial_tp_size_pct": 95.1},
    {"max_consecutive_losses_pause": -1}, {"max_consecutive_losses_pause": 51},
    {"loss_pause_candles": -1}, {"loss_pause_candles": 501},
    {"target_vol_pct": "lots"},
])
def test_out_of_range_v7_settings_are_rejected(patch):
    with pytest.raises(ValidationError):
        strict(**patch)


def test_the_runner_stop_must_sit_behind_the_partial_fill():
    ok = strict(partial_tp_pct=5, partial_tp_move_sl_to_be=True, breakeven_offset_pct=1)
    assert ok.partial_tp_move_sl_to_be and ok.breakeven_offset_pct == 1.0
    with pytest.raises(ValidationError, match="partial_tp_pct"):
        strict(partial_tp_pct=5, partial_tp_move_sl_to_be=True, breakeven_offset_pct=5)
    # Without the move-to-breakeven flag the offset is irrelevant to the partial.
    assert strict(partial_tp_pct=5, breakeven_offset_pct=5).partial_tp_pct == 5.0


@pytest.mark.parametrize("ref", ["obv", "obv_ema_20", "hma_50", "ema_slope_9", "keltner_width_20"])
def test_v7_series_can_be_referenced_as_a_value(ref):
    from app.models import RuleInput
    assert RuleInput(indicator="price", comparator=">", value=ref.upper()).value == ref


@pytest.mark.parametrize("ref", ["obv_20", "obv_ema", "hma", "ema_slope_0"])
def test_bad_v7_references_are_rejected(ref):
    from app.models import RuleInput
    with pytest.raises(ValidationError):
        RuleInput(indicator="price", comparator=">", value=ref)


def test_obv_takes_no_period():
    from app.models import RuleInput
    assert RuleInput(indicator="obv", params={"period": 14}, comparator=">", value=0).params == {}
    assert RuleInput(indicator="obv_ema", comparator=">", value=0).params == {"period": 20}


# ── Sizing: volatility target ────────────────────────────────────────────────

def alternating(n, step=0.001, start=100.0):
    """Closes whose log returns alternate +step / -step: a known, constant realised volatility."""
    return start * np.exp(step * (np.arange(n) % 2))


def vol_frame(entry_index=10, n_after=1, jump=1.1, step=0.001):
    closes = list(alternating(entry_index + 1, step))
    after = [closes[-1] * jump ** (k + 1) for k in range(n_after)]
    all_closes = closes + after
    rows = [(c, c, c, c) for c in all_closes]
    rsi = [50.0] * len(rows)
    rsi[entry_index] = 20.0
    rsi[entry_index + 1] = 80.0
    return frame(rows, rsi_14=rsi), np.asarray(all_closes)


def expected_vol_pct(closes, j, lookback, target):
    log_ret = np.diff(np.log(closes))[: j]          # returns of candles 1..j
    window = log_ret[-lookback:]
    ann = np.std(window, ddof=1) * math.sqrt(365 * 24) * 100.0
    return target / ann * 100.0


def test_volatility_target_scales_the_allocation_by_realised_volatility(no_fees):
    df, closes = vol_frame()
    cfg = rsi_long(sizing_mode="volatility_target", target_vol_pct=5.0, vol_lookback_bars=4,
                   exchange=no_fees)
    out = run_backtest(df, cfg)
    pct = expected_vol_pct(closes, 10, 4, 5.0)
    assert 1.0 < pct < 100.0  # this fixture really scales, it does not just hit a clamp
    margin = margin_from_equity(out.equity[11], 10000.0, closes[10], closes[11])
    assert margin == pytest.approx(10000.0 * pct / 100.0, rel=1e-9)


def test_volatility_target_divides_by_leverage(no_fees):
    df, closes = vol_frame()
    cfg = rsi_long(sizing_mode="volatility_target", target_vol_pct=5.0, vol_lookback_bars=4,
                   leverage=2.0, exchange=no_fees)
    out = run_backtest(df, cfg)
    pct = expected_vol_pct(closes, 10, 4, 5.0) / 2.0
    margin = margin_from_equity(out.equity[11], 10000.0, closes[10], closes[11], leverage=2.0)
    assert margin == pytest.approx(10000.0 * pct / 100.0, rel=1e-9)


@pytest.mark.parametrize("target, size_pct, expected_margin", [
    (1000.0, 50.0, 5000.0),   # wants far more than allowed -> capped at position_size_pct
    (0.001, 100.0, 100.0),    # wants almost nothing -> floored at 1% of the balance
])
def test_volatility_target_is_clamped(no_fees, target, size_pct, expected_margin):
    df, closes = vol_frame()
    cfg = rsi_long(sizing_mode="volatility_target", target_vol_pct=target, vol_lookback_bars=4,
                   position_size_pct=size_pct, exchange=no_fees)
    out = run_backtest(df, cfg)
    margin = margin_from_equity(out.equity[11], 10000.0, closes[10], closes[11])
    assert margin == pytest.approx(expected_margin, rel=1e-9)


@pytest.mark.parametrize("patch", [
    {"vol_lookback_bars": 20},                 # only 10 returns exist at the entry candle
    {"target_vol_pct": None},                  # mode selected, nothing to target
])
def test_volatility_target_falls_back_to_position_size(no_fees, patch):
    df, closes = vol_frame()
    cfg = rsi_long(**{"sizing_mode": "volatility_target", "target_vol_pct": 5.0,
                      "vol_lookback_bars": 4, "position_size_pct": 40.0, "exchange": no_fees,
                      **patch})
    out = run_backtest(df, cfg)
    margin = margin_from_equity(out.equity[11], 10000.0, closes[10], closes[11])
    assert margin == pytest.approx(4000.0, rel=1e-9)


def test_volatility_target_on_a_flat_window_falls_back(no_fees):
    rows = [(100, 100, 100, 100)] * 11 + [(110, 110, 110, 110)]
    rsi = [50] * 10 + [20, 80]
    df = frame(rows, rsi_14=rsi)
    cfg = rsi_long(sizing_mode="volatility_target", target_vol_pct=5.0, vol_lookback_bars=4,
                   position_size_pct=30.0, exchange=no_fees)
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.pnl == pytest.approx(3000.0 * 0.10, abs=0.01)


def test_volatility_target_intrabar_fill_only_knows_the_previous_close(no_fees):
    """An order resting intrabar sizes on candle i - 1's volatility; candle i's close is unknown."""
    k = 12
    closes = list(alternating(k, step=0.002))   # candles 0..k-1, all below the 101 threshold
    margins = []
    for final_close in (101.5, 108.0):          # wildly different returns on the entry candle
        rows = [(c, c, c, c) for c in closes] + [(closes[-1], 109.0, closes[-1], final_close)]
        df = frame(rows)
        cfg = StrategyConfig(buy_rules=[rule("price", "crosses_above", 101.0)], sell_rules=[],
                             sizing_mode="volatility_target", target_vol_pct=5.0,
                             vol_lookback_bars=6, exchange=no_fees)
        out = run_backtest(df, cfg)
        assert out.result.trades[0].entry_price == 101.0
        margins.append(margin_from_equity(out.equity[k], 10000.0, 101.0, final_close))
    expected = 10000.0 * expected_vol_pct(np.asarray(closes), k - 1, 6, 5.0) / 100.0
    assert margins[0] == pytest.approx(expected, rel=1e-9)
    assert margins[1] == pytest.approx(expected, rel=1e-9)


# ── Sizing: risk per trade ───────────────────────────────────────────────────

def stop_out_frame():
    #        0: entry at 100        1: straight down to 80 (no new high to drag a trailing stop up)
    return frame([(100, 100, 100, 100), (100, 100, 80, 85)], rsi_14=[20, 50], atr_14=[5, 5])


@pytest.mark.parametrize("cfg, exit_reason, exit_price", [
    ({"stop_loss_pct": 5.0}, "stop_loss", 95.0),
    ({"stop_loss_pct": 5.0, "leverage": 2.0}, "stop_loss", 95.0),
    ({"stop_loss_atr": 2.0}, "stop_loss", 90.0),                         # 2 x ATR 5 = 10%
    ({"stop_loss_pct": 5.0, "trailing_stop_pct": 2.0}, "trailing_stop", 98.0),  # tightest wins
    ({"trailing_stop_atr": 1.0}, "trailing_stop", 95.0),                 # 1 x ATR 5 = 5%
])
def test_a_stopped_out_trade_loses_exactly_the_risk_budget(no_fees, cfg, exit_reason, exit_price):
    config = rsi_long(sizing_mode="risk_per_trade", risk_per_trade_pct=1.0,
                      trailing_stop_atr_period=14, exchange=no_fees, **cfg)
    (trade,) = run_backtest(stop_out_frame(), config).result.trades
    assert trade.exit_reason == exit_reason and trade.exit_price == pytest.approx(exit_price)
    assert trade.pnl == pytest.approx(-100.0, abs=0.01)  # 1% of the 10,000 equity


def test_risk_per_trade_is_capped_at_position_size(no_fees):
    config = rsi_long(sizing_mode="risk_per_trade", risk_per_trade_pct=10.0, stop_loss_pct=5.0,
                      position_size_pct=60.0, exchange=no_fees)
    (trade,) = run_backtest(stop_out_frame(), config).result.trades
    # 10% risk / 5% stop wants 200% of the balance; it gets the 60% cap and loses 5% of that.
    assert trade.pnl == pytest.approx(-6000.0 * 0.05, abs=0.01)


def test_risk_per_trade_without_a_stop_falls_back_to_position_size(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 100, 110)], rsi_14=[20, 80])
    config = rsi_long(sizing_mode="risk_per_trade", risk_per_trade_pct=1.0,
                      position_size_pct=25.0, exchange=no_fees)
    (trade,) = run_backtest(df, config).result.trades
    assert trade.pnl == pytest.approx(2500.0 * 0.10, abs=0.01)


def test_risk_per_trade_sizes_shorts_against_the_stop_above(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 99.5, 108)], rsi_14=[80, 50])
    config = rsi_short(sizing_mode="risk_per_trade", risk_per_trade_pct=2.0, stop_loss_pct=4.0,
                       exchange=no_fees)
    (trade,) = run_backtest(df, config).result.trades
    assert trade.exit_reason == "stop_loss" and trade.exit_price == pytest.approx(104.0)
    assert trade.pnl == pytest.approx(-200.0, abs=0.01)


# ── Partial take profit ──────────────────────────────────────────────────────

def test_partial_take_profit_scales_out_a_long(no_fees):
    df = frame([
        (100, 100, 100, 100),   # 0: long at 100, qty 100
        (100, 106, 99, 104),    # 1: bullish, low then high: +5% at 105 closes half
        (104, 110, 104, 110),   # 2: sell rule at the close, the runner exits at 110
    ], rsi_14=[20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.exit_reason, partial.exit_price, partial.exit_date) == ("partial_tp", 105.0, iso(df, 1))
    assert partial.pnl == pytest.approx(250.0) and partial.pnl_pct == pytest.approx(5.0)
    assert partial.entry_date == runner.entry_date == iso(df, 0)
    assert partial.exit_detail.startswith("Partial TP (+5% · 50% closed → $105.00)")
    assert (runner.exit_reason, runner.exit_price) == ("sell_rule", 110.0)
    assert runner.pnl == pytest.approx(500.0) and runner.pnl_pct == pytest.approx(10.0)
    assert out.result.final_balance == pytest.approx(10750.0)
    assert out.result.partial_exits == 1 and out.result.total_trades == 2
    # Bar 1 marks 5,250 of realised cash plus the runner (5,000 margin + 50 x 4).
    assert out.equity[1] == pytest.approx(10450.0)
    # The pending level is drawn until (and including) the candle it fills on.
    assert out.partial_tp_level[1] == pytest.approx(105.0) and np.isnan(out.partial_tp_level[2])


def test_partial_take_profit_scales_out_a_short(no_fees):
    df = frame([
        (100, 100, 100, 100),   # 0: short at 100
        (100, 101, 94, 96),     # 1: bearish, high then low: -5% at 95 covers half
        (96, 96, 90, 90),       # 2: cover rule at 90
    ], rsi_14=[80, 50, 20])
    out = run_backtest(df, rsi_short(partial_tp_pct=5.0, exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.side, partial.exit_reason, partial.exit_price) == ("short", "partial_tp", 95.0)
    assert partial.pnl == pytest.approx(250.0)
    assert partial.exit_detail.startswith("Partial TP (-5% · 50% closed")
    assert (runner.exit_reason, runner.exit_price, runner.pnl) == ("cover_rule", 90.0, pytest.approx(500.0))
    assert out.result.final_balance == pytest.approx(10750.0)


@pytest.mark.parametrize("size_pct, partial_pnl, runner_pnl", [(25.0, 125.0, 750.0), (75.0, 375.0, 250.0)])
def test_partial_size_sets_the_slice(no_fees, size_pct, partial_pnl, runner_pnl):
    df = frame([(100, 100, 100, 100), (100, 106, 99, 104), (104, 110, 104, 110)], rsi_14=[20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, partial_tp_size_pct=size_pct, exchange=no_fees))
    partial, runner = out.result.trades
    assert partial.pnl == pytest.approx(partial_pnl) and runner.pnl == pytest.approx(runner_pnl)
    assert f"{size_pct:g}% closed" in partial.exit_detail


def test_a_stop_that_prints_first_on_the_path_beats_the_partial(no_fees):
    """Bullish bar: open -> low -> high. The low takes the 3% stop before the high reaches +5%."""
    df = frame([(100, 100, 100, 100), (100, 106, 96, 104)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, stop_loss_pct=3.0, exchange=no_fees))
    (trade,) = out.result.trades
    assert (trade.exit_reason, trade.exit_price) == ("stop_loss", 97.0)
    assert trade.pnl == pytest.approx(-300.0) and out.result.partial_exits == 0


def test_a_partial_that_prints_first_leaves_the_runner_to_the_stop(no_fees):
    """Bearish bar: open -> high -> low. Half is banked at 105, then the runner is stopped at 97."""
    df = frame([(100, 100, 100, 100), (100, 106, 96, 97.5)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, stop_loss_pct=3.0, exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.exit_reason, partial.pnl) == ("partial_tp", pytest.approx(250.0))
    assert (runner.exit_reason, runner.exit_price, runner.pnl) == ("stop_loss", 97.0, pytest.approx(-150.0))
    assert out.result.final_balance == pytest.approx(10100.0)


def test_the_partial_never_fires_after_a_liquidation_at_the_open(no_fees):
    """10x long, liquidation at 90.05. The bar gaps to 85 and only *then* rallies through +5%."""
    df = frame([(100, 100, 100, 100), (85, 106, 84, 100)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, leverage=10.0, exchange=no_fees))
    (trade,) = out.result.trades
    assert trade.exit_reason == "liquidation" and trade.pnl == pytest.approx(-10000.0)
    assert out.result.partial_exits == 0


def test_a_gap_through_the_partial_level_fills_at_the_open(no_fees):
    df = frame([(100, 100, 100, 100), (107, 108, 106, 107.5), (107.5, 108, 107, 108)],
               rsi_14=[20, 50, 80])
    partial, runner = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees)).result.trades
    assert (partial.exit_reason, partial.exit_price, partial.pnl) == ("partial_tp", 107.0, pytest.approx(350.0))
    assert runner.exit_price == 108.0


def test_the_partial_fires_at_most_once(no_fees):
    df = frame([
        (100, 100, 100, 100),
        (100, 106, 99, 101),     # partial at 105
        (101, 107, 100.5, 101.5),  # back through 105: nothing more to scale out
        (101.5, 108, 101, 106),  # and again
        (106, 106, 106, 106),
    ], rsi_14=[20, 50, 50, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees))
    assert [t.exit_reason for t in out.result.trades] == ["partial_tp", "sell_rule"]
    assert out.result.partial_exits == 1


def test_each_new_position_gets_its_own_partial(no_fees):
    df = frame([
        (100, 100, 100, 100), (100, 106, 99, 104), (104, 104, 104, 104),   # trade 1
        (104, 104, 104, 104), (104, 110, 103, 109), (109, 109, 109, 109),  # trade 2: +5% = 109.2
    ], rsi_14=[20, 50, 80, 20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees))
    assert [t.exit_reason for t in out.result.trades] == ["partial_tp", "sell_rule", "partial_tp", "sell_rule"]
    assert out.result.trades[2].exit_price == pytest.approx(109.2)


@pytest.mark.parametrize("tp_pct", [4.0, 5.0])
def test_a_full_take_profit_at_or_inside_the_partial_closes_everything(no_fees, tp_pct):
    df = frame([(100, 100, 100, 100), (100, 106, 99, 104)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, take_profit_pct=tp_pct, exchange=no_fees))
    (trade,) = out.result.trades
    assert trade.exit_reason == "take_profit" and out.result.partial_exits == 0


def test_a_full_take_profit_beyond_the_partial_takes_the_runner_on_the_same_leg(no_fees):
    df = frame([(100, 100, 100, 100), (100, 106, 99, 104)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, take_profit_pct=5.5, exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.exit_price, runner.exit_reason, runner.exit_price) == (105.0, "take_profit", 105.5)
    assert out.result.final_balance == pytest.approx(10000 + 250 + 275)


# ── Partial take profit: moving the runner's stop ────────────────────────────

def test_the_partial_arms_breakeven_on_the_runner_for_the_rest_of_the_bar(no_fees):
    """Bearish bar: high (+5%, partial) then low (back through the entry): the runner is stopped at
    breakeven on the very next leg."""
    df = frame([(100, 100, 100, 100), (102, 106, 99.5, 101), (101, 103, 100, 103)],
               rsi_14=[20, 50, 80])
    moved = run_backtest(df, rsi_long(partial_tp_pct=5.0, partial_tp_move_sl_to_be=True,
                                      exchange=no_fees))
    partial, runner = moved.result.trades
    assert (runner.exit_reason, runner.exit_price, runner.exit_date) == ("breakeven_stop", 100.0, iso(df, 1))
    assert runner.pnl == pytest.approx(0.0)
    assert "runner stop → breakeven" in partial.exit_detail
    assert moved.breakeven_level[1] == pytest.approx(100.0)
    assert moved.result.final_balance == pytest.approx(10250.0)

    # Without the flag the same pullback leaves the runner alone.
    kept = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees))
    assert [t.exit_reason for t in kept.result.trades] == ["partial_tp", "sell_rule"]
    assert kept.result.final_balance == pytest.approx(10000 + 250 + 150)


def test_the_runner_stop_honours_the_profit_lock_offset(no_fees):
    df = frame([(100, 100, 100, 100), (102, 106, 99.5, 101)], rsi_14=[20, 50])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, partial_tp_move_sl_to_be=True,
                                    breakeven_offset_pct=1.0, exchange=no_fees))
    partial, runner = out.result.trades
    assert (runner.exit_reason, runner.exit_price, runner.pnl) == ("breakeven_stop", 101.0, pytest.approx(50.0))
    assert "+1% profit lock" in partial.exit_detail


def test_the_runner_stop_for_a_short_sits_at_its_entry(no_fees):
    df = frame([(100, 100, 100, 100), (98, 99.6, 94, 99.5), (99.5, 101, 99.5, 101)],
               rsi_14=[80, 50, 50])
    out = run_backtest(df, rsi_short(partial_tp_pct=5.0, partial_tp_move_sl_to_be=True,
                                     exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.exit_price, runner.exit_reason, runner.exit_price) == (95.0, "breakeven_stop", 100.0)


# ── Partial take profit vs. an intrabar exit rule ────────────────────────────

def price_exit_config(level, **cfg):
    return StrategyConfig(buy_rules=[rule("rsi", "<", 30, period=14)],
                          sell_rules=[rule("price", "crosses_above", level)], **cfg)


def test_an_exit_rule_level_below_the_partial_closes_everything_first(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 99.5, 101)], rsi_14=[20, 50])
    out = run_backtest(df, price_exit_config(103.0, partial_tp_pct=5.0, exchange=no_fees))
    (trade,) = out.result.trades
    assert (trade.exit_reason, trade.exit_price) == ("sell_rule", 103.0)
    assert out.result.partial_exits == 0


def test_an_exit_rule_level_beyond_the_partial_takes_only_the_runner(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 99.5, 101)], rsi_14=[20, 50])
    out = run_backtest(df, price_exit_config(108.0, partial_tp_pct=5.0, exchange=no_fees))
    partial, runner = out.result.trades
    assert (partial.exit_reason, partial.exit_price) == ("partial_tp", 105.0)
    assert (runner.exit_reason, runner.exit_price) == ("sell_rule", 108.0)
    assert out.result.final_balance == pytest.approx(10000 + 250 + 400)


def test_an_exit_rule_at_exactly_the_partial_level_closes_everything(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 99.5, 101)], rsi_14=[20, 50])
    out = run_backtest(df, price_exit_config(105.0, partial_tp_pct=5.0, exchange=no_fees))
    (trade,) = out.result.trades
    assert (trade.exit_reason, trade.exit_price) == ("sell_rule", 105.0)


# ── Partial take profit: sub-bars, fees, funding, conservation ───────────────

def test_the_partial_is_timestamped_by_the_sub_bar_that_reached_it(no_fees):
    df = frame([(100, 100, 100, 100), (100, 105.5, 99.8, 103.5), (103.5, 104, 103, 104)],
               rsi_14=[20, 50, 80])
    sub_rows = [(100, 100, 100, 100)] * 4 + [
        (100, 101, 99.8, 100.5), (100.5, 102, 100, 101.5),
        (101.5, 105.5, 101, 104),            # third 15-minute bar reaches 105
        (104, 104.5, 103, 103.5),
    ] + [(103.5, 104, 103, 104)] * 4
    intrabar = frame(sub_rows, freq="15min")
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees), intrabar=intrabar)
    partial, runner = out.result.trades
    assert partial.exit_date == iso(df, 1, minutes=30)
    # A close fill is stamped with its candle's open (00:00), so the slice lived 1.5 hours.
    assert partial.duration_hours == pytest.approx(1.5)
    assert runner.exit_reason == "sell_rule"


def test_sub_bars_are_the_authority_on_whether_the_partial_printed(no_fees):
    """The aggregate bar's high reaches +5%, but no sub-bar does: nothing is scaled out."""
    df = frame([(100, 100, 100, 100), (100, 105.5, 99.8, 103.5)], rsi_14=[20, 50])
    intrabar = frame([(100, 100, 100, 100)] * 4 + [(100, 104, 99.8, 103.5)] * 4, freq="15min")
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange=no_fees), intrabar=intrabar)
    assert out.result.partial_exits == 0


def test_partial_fees_are_charged_on_the_slice_alone():
    """Binance 0.1% taker fee: entry fee 10 on 10,000 notional, qty 99.9 at 100."""
    df = frame([(100, 100, 100, 100), (100, 106, 99, 104), (104, 110, 104, 110)], rsi_14=[20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, exchange="binance"))
    partial, runner = out.result.trades
    # Slice: 49.95 units; 4,995 basis + 49.95 x 5 - exit fee 49.95 x 105 x 0.1%.
    assert partial.pnl == pytest.approx(4995 + 249.75 - 5.24475 - 5000, abs=0.006)
    # Runner: the other 49.95 units, closed at 110.
    assert runner.pnl == pytest.approx(4995 + 499.5 - 5.4945 - 5000, abs=0.006)
    assert out.result.total_fees == pytest.approx(10 + 5.24475 + 5.4945, abs=0.006)
    assert out.result.final_balance == pytest.approx(10000 + 239.50525 + 489.0055, abs=0.006)


def test_partial_slippage_moves_only_the_slice_fill(no_fees):
    df = frame([(100, 100, 100, 100), (100, 106, 99, 104), (104, 110, 104, 110)], rsi_14=[20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, slippage_pct=0.1, exchange=no_fees))
    partial, runner = out.result.trades
    entry = 100 * 1.001              # the long's entry slipped up
    qty = 10000 / entry
    level = entry * 1.05             # +5% is measured from the real (slipped) entry
    assert partial.exit_price == pytest.approx(level * 0.999, abs=0.005)
    assert partial.pnl == pytest.approx(qty / 2 * (level * 0.999 - entry), abs=0.006)
    assert runner.pnl == pytest.approx(qty / 2 * (110 * 0.999 - entry), abs=0.006)
    expected_slip = qty * (entry - 100) + qty / 2 * level * 0.001 + qty / 2 * 110 * 0.001
    assert out.result.total_slippage == pytest.approx(expected_slip, abs=0.006)


def test_partial_takes_its_share_of_the_funding_accrued_so_far(no_fees):
    """Fixed +0.01%/8h: longs pay. Entry at 01:00; the 08:00 settlement is on the full 100 units
    at 100 (-1.00), the partial at 10:00 takes half of it, and the 16:00 one is on the 50-unit
    runner at 105 (-0.525)."""
    rows = [(100, 100, 100, 100)] * 10 + [(100, 106, 100, 105)] + [(105, 105, 105, 105)] * 10
    rsi = [20] + [50] * 19 + [80]
    df = frame(rows, rsi_14=rsi)
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, funding_mode="fixed", funding_rate_8h=0.01,
                                    exchange=no_fees))
    partial, runner = out.result.trades
    assert partial.exit_date == iso(df, 10)
    assert partial.funding_pnl == pytest.approx(-0.5)
    assert partial.pnl == pytest.approx(250.0 - 0.5)
    assert runner.funding_pnl == pytest.approx(-1.025, abs=0.006)
    assert runner.pnl == pytest.approx(250.0 - 1.025, abs=0.006)
    assert out.result.total_funding == pytest.approx(-1.525, abs=0.006)
    assert out.result.final_balance == pytest.approx(10000 + 249.5 + 248.975, abs=0.006)


def test_funding_settled_inside_a_candle_before_the_partial_is_shared_with_the_slice(no_fees):
    """Daily candles, hourly sub-bars. The 08:00 settlement of day 1 lands *inside* the candle,
    before the 10:00 partial: it is owed by all 100 units (marked at the 105 fill), so the slice
    carries half of it instead of the runner paying it alone at the day's close."""
    df = frame([(100, 100, 100, 100), (100, 106, 100, 105), (105, 105, 105, 105)],
               freq="1D", rsi_14=[20, 50, 80])
    hours = [(100, 100, 100, 100)] * 24 + [(100, 100, 100, 100)] * 10 \
        + [(100, 106, 100, 105)] + [(105, 105, 105, 105)] * 13 + [(105, 105, 105, 105)] * 24
    intrabar = frame(hours, freq="1h")
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, funding_mode="fixed", funding_rate_8h=0.01,
                                    exchange=no_fees), intrabar=intrabar)
    partial, runner = out.result.trades
    assert partial.exit_date == iso(df, 1, minutes=10 * 60)
    assert partial.funding_pnl == pytest.approx(-100 * 105 * 0.0001 / 2, abs=0.006)  # stored in cents
    # Runner: its half of 08:00, then day 1's 16:00 and 24:00 and day 2's three, on 50 x 105.
    assert runner.funding_pnl == pytest.approx(-0.525 - 5 * 50 * 105 * 0.0001, abs=0.006)
    assert out.result.total_funding == pytest.approx(-1.05 - 5 * 0.525, abs=0.006)


def test_the_partial_cash_counts_towards_the_drawdown_floor_on_the_same_bar(no_fees):
    """Max drawdown 10%: after banking 5,250 at 105 the floor is 0.9 x 10,550 = 9,495, which the
    runner only breaches below 84.90. A pullback to 99 on the same bar must not halt anything."""
    # Bar 1 is bearish: open -> high (partial at 105) -> low 99 -> close 100.
    df = frame([(100, 100, 100, 100), (100.5, 106, 99, 100), (100, 101, 99, 101)], rsi_14=[20, 50, 80])
    out = run_backtest(df, rsi_long(partial_tp_pct=5.0, max_drawdown_pct=10.0, exchange=no_fees))
    assert [t.exit_reason for t in out.result.trades] == ["partial_tp", "sell_rule"]
    assert out.result.halted_by_drawdown is False
    assert out.equity[1] == pytest.approx(10250.0)


@pytest.mark.parametrize("direction", ["long", "short", "both"])
def test_cash_is_conserved_across_partials_fees_funding_and_slippage(direction):
    """Every dollar that leaves the account is in some TradeRecord: realised P&L adds up."""
    df = compute_indicators(make_candles(1500, seed=11), [rule("rsi", "<", 40, period=14)],
                            extra_columns=["atr_14"])
    cfg = StrategyConfig(
        direction=direction,
        buy_rules=[rule("rsi", "<", 40, period=14)], sell_rules=[rule("rsi", ">", 60, period=14)],
        short_rules=[rule("rsi", ">", 60, period=14)], cover_rules=[rule("rsi", "<", 40, period=14)],
        partial_tp_pct=0.8, partial_tp_size_pct=40.0, partial_tp_move_sl_to_be=True,
        stop_loss_pct=2.0, trailing_stop_atr=3.0, leverage=3.0, slippage_pct=0.05,
        funding_mode="fixed", funding_rate_8h=0.01, exchange="binance",
        sizing_mode="risk_per_trade", risk_per_trade_pct=2.0,
        max_consecutive_losses_pause=3, loss_pause_candles=10,
    )
    out = run_backtest(df, cfg)
    r = out.result
    assert r.partial_exits > 5
    assert r.partial_exits == sum(1 for t in r.trades if t.exit_reason == "partial_tp")
    tol = 0.005 * len(r.trades) + 0.01
    assert r.final_balance == pytest.approx(10000 + sum(t.pnl for t in r.trades), abs=tol)
    assert r.total_funding == pytest.approx(sum(t.funding_pnl for t in r.trades), abs=tol)
    assert out.equity[-1] == pytest.approx(r.final_balance, abs=0.01)
    for t in r.trades:
        assert t.exit_date >= t.entry_date
        assert t.mae_pct <= 0 <= t.mfe_pct


def test_partial_take_profit_survives_reversals():
    """Long & Short with reversals: every partial belongs to an open position, never a closed one."""
    df = compute_indicators(make_candles(1200, seed=21),
                            [rule("ema", "crosses_above", "ema_50", period=10)])
    cfg = StrategyConfig(
        direction="both",
        buy_rules=[rule("ema", "crosses_above", "ema_50", period=10)],
        short_rules=[rule("ema", "crosses_below", "ema_50", period=10)],
        partial_tp_pct=1.0, exchange="hyperliquid",
    )
    r = run_backtest(df, cfg).result
    assert r.partial_exits > 0
    for k, t in enumerate(r.trades):
        if t.exit_reason == "partial_tp":
            nxt = r.trades[k + 1]  # the runner of the same position closes later
            assert nxt.entry_date == t.entry_date and nxt.side == t.side
            assert nxt.exit_date >= t.exit_date and nxt.exit_reason != "partial_tp"
    assert r.final_balance == pytest.approx(10000 + sum(t.pnl for t in r.trades),
                                            abs=0.005 * len(r.trades) + 0.01)


# ── Consecutive-loss pause ───────────────────────────────────────────────────

def losing_streak_frame(n=24):
    """Price falls 1 per candle; with a 1-candle time stop every position loses."""
    closes = 200.0 - np.arange(n)
    return frame([(c + 0.5, c + 0.5, c, c) for c in closes], rsi_14=[20.0] * n)


def streak_config(**cfg):
    return StrategyConfig(buy_rules=[rule("rsi", "<", 30, period=14)], sell_rules=[],
                          time_stop_candles=1, **cfg)


def entry_bars(df, trades):
    stamps = [iso(df, i) for i in range(len(df))]
    return [stamps.index(t.entry_date) for t in trades]


def test_without_a_pause_the_strategy_re_enters_every_other_candle(no_fees):
    df = losing_streak_frame()
    r = run_backtest(df, streak_config(exchange=no_fees)).result
    assert entry_bars(df, r.trades)[:5] == [0, 2, 4, 6, 8]
    assert r.loss_pauses == 0


def test_k_losses_in_a_row_pause_entries_for_n_candles(no_fees):
    df = losing_streak_frame()
    r = run_backtest(df, streak_config(max_consecutive_losses_pause=2, loss_pause_candles=3,
                                       exchange=no_fees)).result
    # Losses close on 1 and 3; the 2nd triggers the pause: candles 3..6 blocked, entry on 7.
    # The streak starts again: losses close on 8 and 10 -> blocked 10..13, entry on 14.
    assert entry_bars(df, r.trades)[:6] == [0, 2, 7, 9, 14, 16]
    assert r.loss_pauses == 3
    assert "Loss-streak pause: 2 losing trades in a row → no new entries for 3 candles" \
        in r.trades[1].exit_detail
    assert "Loss-streak pause" not in (r.trades[0].exit_detail or "")


@pytest.mark.parametrize("patch", [
    {"max_consecutive_losses_pause": 2, "loss_pause_candles": 0},
    {"max_consecutive_losses_pause": 0, "loss_pause_candles": 5},
])
def test_the_pause_needs_both_settings(no_fees, patch):
    df = losing_streak_frame()
    r = run_backtest(df, streak_config(exchange=no_fees, **patch)).result
    assert entry_bars(df, r.trades)[:5] == [0, 2, 4, 6, 8] and r.loss_pauses == 0


def test_a_winning_trade_resets_the_streak(no_fees):
    #         L          W          L          L -> pause (blocked 7..10)
    closes = [100, 99, 99, 100, 100, 99, 99, 98, 98, 98, 98, 98, 97]
    df = frame([(c, c + 0.1, c - 0.1, c) for c in closes], rsi_14=[20.0] * len(closes))
    paused = run_backtest(df, streak_config(max_consecutive_losses_pause=2, loss_pause_candles=3,
                                            exchange=no_fees)).result
    assert [t.pnl > 0 for t in paused.trades[:4]] == [False, True, False, False]
    assert entry_bars(df, paused.trades) == [0, 2, 4, 6, 11]
    # Three in a row never happened, so K = 3 never pauses.
    never = run_backtest(df, streak_config(max_consecutive_losses_pause=3, loss_pause_candles=3,
                                           exchange=no_fees)).result
    # (8 -> 9 and 10 -> 11 are flat at 98: a flat trade breaks a streak too.)
    assert entry_bars(df, never.trades) == [0, 2, 4, 6, 8, 10, 12] and never.loss_pauses == 0


def test_the_pause_judges_a_scaled_out_position_as_a_whole(no_fees):
    """+250 banked by the partial, -150 on the runner: the position won, so no pause."""
    rows = [(100, 100, 100, 100), (100, 106, 96, 97.5), (97.5, 97.5, 97.5, 97.5)]
    df = frame(rows, rsi_14=[20, 50, 20])
    cfg = rsi_long(partial_tp_pct=5.0, stop_loss_pct=3.0, max_consecutive_losses_pause=1,
                   loss_pause_candles=5, exchange=no_fees)
    r = run_backtest(df, cfg).result
    assert [t.exit_reason for t in r.trades] == ["partial_tp", "stop_loss", "end_of_data"]
    assert r.trades[1].pnl < 0 and r.trades[2].entry_date == iso(df, 2)
    assert r.loss_pauses == 0

    # The same stop without the partial is a plain loss and pauses the very next entry.
    lost = run_backtest(df, rsi_long(stop_loss_pct=3.0, max_consecutive_losses_pause=1,
                                     loss_pause_candles=5, exchange=no_fees)).result
    assert len(lost.trades) == 1 and lost.loss_pauses == 1


def test_the_pause_also_blocks_a_same_candle_reversal(no_fees):
    """Long & Short: a losing cover-rule exit would normally reverse straight into a long."""
    df = frame([(100, 100, 100, 100), (100, 102, 100, 102), (102, 102, 102, 102)],
               rsi_14=[80, 20, 50])
    base = dict(direction="both", buy_rules=[rule("rsi", "<", 30, period=14)],
                short_rules=[rule("rsi", ">", 70, period=14)], exchange=no_fees)
    flipped = run_backtest(df, StrategyConfig(**base)).result
    assert [t.side for t in flipped.trades] == ["short", "long"]
    paused = run_backtest(df, StrategyConfig(**base, max_consecutive_losses_pause=1,
                                             loss_pause_candles=2)).result
    assert [t.side for t in paused.trades] == ["short"] and paused.loss_pauses == 1


# ── Optimizer ────────────────────────────────────────────────────────────────

RSI_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    "timeframe": "1h",
}


@pytest.fixture
def market(monkeypatch):
    calls = []
    monkeypatch.setattr(optimizer, "get_btc_data", lambda *a, **k: make_candles(800))
    monkeypatch.setattr(optimizer, "get_market_data", lambda *a, **k: make_candles(800))

    def fake_intrabar(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(optimizer, "get_intrabar_data", fake_intrabar)
    return calls


@pytest.mark.parametrize("field", [
    "partial_tp_pct", "partial_tp_size_pct", "target_vol_pct", "vol_lookback_bars",
    "risk_per_trade_pct", "max_consecutive_losses_pause", "loss_pause_candles",
])
def test_v7_settings_can_be_swept(field):
    spec = OptimizeParamSpec(kind="config", field=field, values=[5, 10])
    assert optimizer.describe_param_spec(StrategyConfigInput.model_validate(RSI_CONFIG), spec) \
        == optimizer.CONFIG_LABELS[field]


def test_patching_v7_settings_validates_and_rounds():
    base = StrategyConfigInput.model_validate(RSI_CONFIG)
    spec = lambda field: OptimizeParamSpec(kind="config", field=field, values=[0, 1])  # noqa: E731
    patched, _ = patch_config(base, [spec("partial_tp_pct")], (0.0,))
    assert patched.partial_tp_pct is None          # 0 is the "switched off" baseline cell
    patched, _ = patch_config(base, [spec("loss_pause_candles")], (4.6,))
    assert patched.loss_pause_candles == 5
    patched, _ = patch_config(base, [spec("max_consecutive_losses_pause")], (2.4,))
    assert patched.max_consecutive_losses_pause == 2
    patched, error = patch_config(base, [spec("partial_tp_size_pct")], (99.0,))
    assert patched is None and "partial_tp_size_pct" in error


def test_sweeping_the_partial_take_profit_downloads_sub_candles(market):
    cfg = StrategyConfigInput.model_validate(RSI_CONFIG)
    load_market(cfg, [OptimizeParamSpec(kind="config", field="target_vol_pct", values=[5, 10])])
    assert market == []
    load_market(cfg, [OptimizeParamSpec(kind="config", field="partial_tp_pct", values=[1, 2])])
    assert len(market) == 1
    with_ptp = StrategyConfigInput.model_validate({**RSI_CONFIG, "partial_tp_pct": 2})
    load_market(with_ptp, [OptimizeParamSpec(kind="config", field="loss_pause_candles", values=[1, 2])])
    assert len(market) == 2


def test_a_partial_take_profit_sweep_runs_end_to_end(market):
    req = OptimizeRequest(
        config=StrategyConfigInput.model_validate(RSI_CONFIG),
        params=[OptimizeParamSpec(kind="config", field="partial_tp_pct", values=[0, 0.5, 1.0])],
        metric="roi_pct", min_trades=0,
    )
    res = run_optimization(req)
    assert res.x_label == "Partial take profit (%)" and res.valid_combinations == 3
    off, half, one = res.cells
    # Every scaled-out slice is a trade record of its own, so the partials add trades.
    assert off.total_trades == res.baseline.total_trades
    assert half.total_trades > off.total_trades and one.total_trades > off.total_trades


def test_a_sizing_sweep_changes_the_result(market):
    req = OptimizeRequest(
        config=StrategyConfigInput.model_validate({**RSI_CONFIG, "sizing_mode": "volatility_target"}),
        params=[OptimizeParamSpec(kind="config", field="target_vol_pct", values=[5, 40])],
        metric="roi_pct", min_trades=0,
    )
    low, high = run_optimization(req).cells
    assert low.total_trades == high.total_trades     # sizing never changes *when* it trades
    assert abs(low.roi_pct) < abs(high.roi_pct)      # only how much it commits


# ── Live signals ─────────────────────────────────────────────────────────────

V7_LIVE_CONFIG = StrategyConfigInput.model_validate({
    "direction": "both",
    "buy_rules": [{"indicator": "obv", "comparator": "crosses_above", "value": "obv_ema_20"}],
    "filters": [{"indicator": "price", "comparator": ">", "value": "hma_55"}],
    "sell_rules": [{"indicator": "ema_slope", "params": {"period": 20}, "comparator": "<", "value": 0}],
    "short_rules": [{"indicator": "keltner_width", "params": {"period": 20}, "comparator": ">",
                     "value": "bb_width_20"}],
    "cover_rules": [{"indicator": "obv", "comparator": ">", "value": "obv_ema_20"}],
    "partial_tp_pct": 3, "sizing_mode": "risk_per_trade", "risk_per_trade_pct": 1,
    "stop_loss_pct": 2, "max_consecutive_losses_pause": 2, "loss_pause_candles": 5,
})


def test_live_warmup_covers_the_v7_indicators():
    assert required_warmup_candles(V7_LIVE_CONFIG) >= 55 * 3 + 50


@pytest.mark.parametrize("side", [None, "long", "short"])
def test_live_signals_evaluate_v7_rules(side):
    df = make_candles(400)
    now_ms = int(df["timestamp"].iloc[-1].value // 1_000_000) + HOUR_MS
    entry = float(df["close"].iloc[-10]) if side else None
    decision = evaluate_live_signal(df, V7_LIVE_CONFIG, side, entry, entry, None, now_ms=now_ms)
    assert decision.action in ("hold", "open_long", "open_short", "close_long", "close_short",
                               "flip_long_to_short", "flip_short_to_long",
                               "scale_out_long", "scale_out_short")
    for col in ("hma_55", "ema_slope_20", "keltner_width_20", "bb_width_20", "obv", "obv_ema_20"):
        assert col in decision.indicators_snapshot, col
    # The snapshot is computed on exactly the candles a backtest ending there would see.
    reference = add_hma(df.copy(), 55)["hma_55"].iloc[-1]
    assert decision.indicators_snapshot["hma_55"] == pytest.approx(reference, rel=1e-4)


# ── API ──────────────────────────────────────────────────────────────────────

def test_backtest_endpoint_reports_engine_v7_and_v7_series(fake_market):
    client = TestClient(app)
    body = client.post("/backtest/", json={"config": {
        "buy_rules": [{"indicator": "obv", "comparator": "crosses_above", "value": "obv_ema_20"}],
        "sell_rules": [{"indicator": "ema_slope", "params": {"period": 20}, "comparator": "<", "value": 0}],
        "filters": [{"indicator": "price", "comparator": ">", "value": "hma_20"},
                    {"indicator": "keltner_width", "params": {"period": 20}, "comparator": ">", "value": 0}],
        "partial_tp_pct": 0.5, "stop_loss_pct": 2,
        "sizing_mode": "risk_per_trade", "risk_per_trade_pct": 1,
        "max_consecutive_losses_pause": 2, "loss_pause_candles": 3,
    }}).json()
    assert body["engine_version"] == 7
    for col in V7_COLUMNS:
        assert col in body["indicators"], col
    # EMA slope is a fraction of a percent per bar: it keeps 4 decimals, not 2 (and is no price).
    slope = np.asarray([v for v in body["indicators"]["ema_slope_20"] if v is not None])
    assert np.allclose(slope, np.round(slope, 4)) and not np.allclose(slope, np.round(slope, 2))
    result = body["result"]
    assert result["total_trades"] > 0 and "partial_exits" in result and "loss_pauses" in result
    if result["partial_exits"]:
        assert "partial_tp" in body
    assert result["partial_exits"] == sum(t["exit_reason"] == "partial_tp" for t in result["trades"])


def test_backtest_endpoint_omits_the_partial_series_when_unused(fake_market):
    client = TestClient(app)
    body = client.post("/backtest/", json={"config": {
        "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
        "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    }}).json()
    assert "partial_tp" not in body
    assert body["result"]["partial_exits"] == 0 and body["result"]["loss_pauses"] == 0


def test_a_lenient_config_never_arms_a_runner_stop_beyond_the_partial_fill(no_fees):
    """Validation rejects offset >= partial; a stored (lenient) config must still not book a fill
    at a level the market never traded at after the partial."""
    df = frame([(100, 100, 100, 100), (102, 106, 99.5, 101), (101, 103, 100, 103)],
               rsi_14=[20, 50, 80])
    cfg = rsi_long(partial_tp_pct=5.0, partial_tp_move_sl_to_be=True, breakeven_offset_pct=6.0,
                   exchange=no_fees)
    partial, runner = run_backtest(df, cfg).result.trades
    assert runner.exit_reason == "sell_rule" and runner.exit_price == 103.0
    assert "runner stop" not in partial.exit_detail
