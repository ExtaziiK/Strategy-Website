import numpy as np
import pandas as pd
import pytest

from app.models import StrategyConfig, StrategyRule
from app.services import backtester
from app.services.backtester import run_backtest
from app.services.indicators import add_bollinger_bands, add_ema, add_macd, add_rsi


def make_test_df():
    """Create a small mock DataFrame for testing."""
    dates = pd.date_range("2024-01-01", periods=50, freq="1h", tz="UTC")
    np.random.seed(42)
    prices = 40000 + np.cumsum(np.random.randn(50) * 100)
    return pd.DataFrame({
        "timestamp": dates,
        "open": prices - 50,
        "high": prices + 100,
        "low": prices - 100,
        "close": prices,
        "volume": np.random.rand(50) * 1000,
    })


def frame(rows, **columns):
    """Explicit candles: rows of (open, high, low, close) plus any indicator columns."""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], dtype=float)
    df.insert(0, "timestamp", pd.date_range("2024-01-01", periods=len(rows), freq="1h", tz="UTC"))
    df["volume"] = 1.0
    for name, values in columns.items():
        df[name] = np.asarray(values, dtype=float)
    return df


def rule(indicator, comparator, value, period=None, delta=0.0):
    return StrategyRule(indicator=indicator, params={"period": period} if period else {},
                        comparator=comparator, value=value, delta_pct=delta)


@pytest.fixture
def no_fees(monkeypatch):
    monkeypatch.setitem(backtester.EXCHANGE_FEES, "nofee", 0.0)
    return "nofee"


def iso(df, i):
    return df["timestamp"].iloc[i].strftime("%Y-%m-%dT%H:%M:%SZ")


# ── General behaviour ────────────────────────────────────────────────────────

def test_backtest_basic():
    df = add_rsi(make_test_df(), 14)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 40, period=14)],
        sell_rules=[rule("rsi", ">", 60, period=14)],
        initial_balance=10000.0,
    )
    out = run_backtest(df, config)
    result = out.result
    assert result.total_trades >= 0
    assert result.final_balance > 0
    assert -100 <= result.roi_pct <= 1000
    assert 0 <= result.win_rate <= 100
    assert len(out.equity) == len(df)


def test_backtest_with_ema_filter():
    df = add_rsi(add_ema(make_test_df(), 10), 14)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 45, period=14)],
        sell_rules=[rule("rsi", ">", 55, period=14)],
        filters=[rule("price", ">", "ema_10")],
    )
    result = run_backtest(df, config).result
    assert result.total_trades >= 0
    assert result.final_balance > 0


def test_backtest_no_trades():
    df = add_rsi(make_test_df(), 14)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 1, period=14)],
        sell_rules=[rule("rsi", ">", 99, period=14)],
    )
    out = run_backtest(df, config)
    assert out.result.total_trades == 0
    assert out.result.final_balance == 10000.0
    assert out.result.roi_pct == 0.0
    assert out.result.max_drawdown == 0.0
    assert np.all(out.equity == 10000.0)


def test_macd_crossover():
    df = add_macd(make_test_df())
    config = StrategyConfig(
        buy_rules=[rule("macd", "crosses_above", "macd_signal")],
        sell_rules=[rule("macd", "crosses_below", "macd_signal")],
    )
    result = run_backtest(df, config).result
    assert result.total_trades > 0
    # Indicator crossings fill at the candle close, never at the indicator's own value.
    closes = {round(c, 2) for c in df["close"].tolist()}
    for t in result.trades:
        assert t.entry_price in closes and t.exit_price in closes


def test_round_trip_fees_are_exact():
    df = frame([(100, 100, 100, 100), (100, 100, 100, 100)], rsi_14=[20, 80])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        exchange="binance",
    )
    out = run_backtest(df, config)
    # 10,000 in, 0.1% fee each way at an unchanged price.
    (trade,) = out.result.trades
    assert trade.pnl == -19.99
    assert trade.pnl_pct == -0.2
    assert out.result.total_fees == 19.99
    assert out.result.final_balance == 9980.01
    assert out.result.exposure_pct == 50.0


def test_equity_curve_is_aligned_and_consistent():
    df = add_rsi(make_test_df(), 14)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 50, period=14)],
        sell_rules=[rule("rsi", ">", 55, period=14)],
        exchange="kraken",
    )
    out = run_backtest(df, config)
    result = out.result
    assert result.total_trades > 0
    assert len(out.equity) == len(df)
    assert out.equity[-1] == pytest.approx(result.final_balance, abs=0.01)
    # Trade P&L includes both fees, so it adds up to the total profit.
    assert sum(t.pnl for t in result.trades) == pytest.approx(
        result.final_balance - config.initial_balance, abs=0.01 * result.total_trades)
    peaks = np.maximum.accumulate(np.maximum(out.equity, config.initial_balance))
    assert result.max_drawdown == pytest.approx(((peaks - out.equity) / peaks).max() * 100, abs=0.01)


def test_buy_and_hold_and_trade_stats(no_fees):
    df = frame([(100, 100, 100, 100), (110, 110, 110, 110), (120, 120, 120, 120), (125, 125, 125, 125)],
               rsi_14=[20, 80, 20, 80])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        exchange=no_fees,
    )
    result = run_backtest(df, config).result
    assert result.buy_hold_roi_pct == 25.0
    assert [t.pnl_pct for t in result.trades] == [10.0, pytest.approx(4.17, abs=0.01)]
    assert result.winning_trades == 2 and result.losing_trades == 0
    assert result.profit_factor is None  # no losing trades
    assert result.avg_trade_pct == pytest.approx(7.08, abs=0.01)


# ── Fill prices ──────────────────────────────────────────────────────────────

def test_price_cross_fills_at_threshold_or_gap_open(no_fees):
    # Candle 0 is a warm-up: "price crosses <series>" reads the *previous* candle's series value
    # (zero lookahead), so the threshold is undefined on the first candle and the crossing state
    # only initialises on candle 1.
    df = frame(
        [
            (95, 96, 94, 95),        # 0: warm-up, the shifted threshold is still undefined
            (95, 96, 94, 95),        # 1: below the level, initialises state
            (96, 103, 95, 99),       # 2: high pierces 100 -> buy at the level
            (104, 106, 103, 105),    # 3: stays above
            (97, 98, 96, 97),        # 4: gaps below 100 -> sell at the open
            (97, 98, 96, 97),        # 5: below
            (101, 102, 100.5, 101.5),  # 6: gaps above -> buy at the open
        ],
        ema_3=[100] * 7,
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3")],
        sell_rules=[rule("price", "crosses_below", "ema_3")],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.entry_price, t.exit_price, t.exit_reason) for t in trades] == [
        (100.0, 97.0, "sell_rule"),
        (101.0, 101.5, "end_of_data"),
    ]


def test_indicator_cross_fills_at_close(no_fees):
    df = frame(
        [(100, 100, 100, 100), (100, 101, 100, 101), (101, 102, 101, 102),
         (102, 103, 102, 103), (103, 104, 103, 104), (104, 105, 104, 105)],
        ema_2=[1, 1, 3, 3, 1, 1],
        ema_5=[2, 2, 2, 2, 2, 2],
    )
    config = StrategyConfig(
        buy_rules=[rule("ema", "crosses_above", "ema_5", period=2)],
        sell_rules=[rule("ema", "crosses_below", "ema_5", period=2)],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Used to fill at the EMA value itself (2.0), i.e. "selling BTC for $2".
    assert (trade.entry_price, trade.exit_price) == (102.0, 104.0)
    assert (trade.entry_date, trade.exit_date) == (iso(df, 2), iso(df, 4))


# ── Filters ──────────────────────────────────────────────────────────────────

def test_filters_gate_entries_only():
    df = frame([(100, 100, 100, 100)] * 5, rsi_14=[50, 20, 50, 20, 50], ema_10=[200, 200, 200, 0, 0])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        filters=[rule("price", ">", "ema_10")],
    )
    trades = run_backtest(df, config).result.trades
    # Candle 1 is blocked by the filter; candle 3 passes.
    assert [t.entry_date for t in trades] == [iso(df, 3)]


def test_filter_does_not_trap_an_open_position():
    df = frame([(100, 100, 100, 100)] * 5, rsi_14=[20, 50, 80, 50, 50], ema_10=[90, 90, 110, 110, 110])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        filters=[rule("price", ">", "ema_10")],
    )
    (trade,) = run_backtest(df, config).result.trades
    # The filter turns false on candle 2, the same candle the sell rule fires: we still exit.
    assert (trade.exit_date, trade.exit_reason) == (iso(df, 2), "sell_rule")


def test_trailing_stop_fires_while_filter_is_false(no_fees):
    df = frame(
        [(100, 100, 100, 100), (104, 105, 104, 105), (104, 104, 100, 101), (101, 101, 101, 101)],
        rsi_14=[20, 50, 50, 50],
        ema_10=[0, 0, 1000, 1000],
        atr_14=[1, 1, 1, 1],
    )
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        filters=[rule("price", ">", "ema_10")],
        trailing_stop_atr=2.0,
        trailing_stop_atr_period=14,
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # High watermark 105, stop at 105 - 2 x 1 = 103; candle 2 trades down through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 103.0, "trailing_stop")
    assert out.stop_level[1] == 103.0 and np.isnan(out.stop_level[3])


def test_sell_rules_optional_with_trailing_stop(no_fees):
    df = frame([(100, 100, 100, 100), (105, 110, 105, 110), (110, 110, 101, 102)],
               rsi_14=[20, 50, 50], atr_14=[2, 2, 2])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        trailing_stop_atr=3.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (104.0, "trailing_stop")


def test_empty_frame():
    df = frame([])
    config = StrategyConfig(buy_rules=[rule("price", ">", 0)], sell_rules=[])
    out = run_backtest(df, config)
    assert out.result.total_trades == 0 and out.result.final_balance == 10000.0
    assert len(out.equity) == 0


# ── Stop loss / take profit ──────────────────────────────────────────────────

def buy_then_hold(rows, **columns):
    """Candles whose first one triggers ``rsi < 30``; nothing sells afterwards."""
    return frame(rows, rsi_14=[20] + [50] * (len(rows) - 1), **columns)


def risk_config(no_fees, **kwargs):
    return StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        exchange=no_fees,
        **kwargs,
    )


def test_stop_loss_fills_at_the_level(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 102, 96, 97), (97, 97, 94, 95)])
    out = run_backtest(df, risk_config(no_fees, stop_loss_pct=5.0))
    (trade,) = out.result.trades
    # Entry 100 -> stop at 95; candle 1 holds above it, candle 2 trades through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 95.0, "stop_loss")
    assert np.isnan(out.stop_loss_level[0])
    assert out.stop_loss_level[1] == 95.0 and out.stop_loss_level[2] == 95.0
    assert not np.isfinite(out.take_profit_level).any()


def test_stop_loss_fills_at_a_gapped_open(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (90, 91, 89, 90)])
    (trade,) = run_backtest(df, risk_config(no_fees, stop_loss_pct=5.0)).result.trades
    assert (trade.exit_price, trade.exit_reason) == (90.0, "stop_loss")


def test_take_profit_fills_at_the_level(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 104, 100, 103), (103, 112, 103, 111)])
    out = run_backtest(df, risk_config(no_fees, take_profit_pct=10.0))
    (trade,) = out.result.trades
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 110.0, "take_profit")
    assert out.take_profit_level[1] == pytest.approx(110.0)
    assert not np.isfinite(out.stop_loss_level).any()


def test_take_profit_fills_at_a_gapped_open(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (115, 116, 114, 115)])
    (trade,) = run_backtest(df, risk_config(no_fees, take_profit_pct=10.0)).result.trades
    assert (trade.exit_price, trade.exit_reason) == (115.0, "take_profit")


@pytest.mark.parametrize("candle, price, reason", [
    ((90, 115, 89, 105), 90.0, "stop_loss"),      # gapped below the stop: the open decides
    ((115, 116, 94, 100), 115.0, "take_profit"),  # gapped above the target
    ((100, 115, 94, 105), 95.0, "stop_loss"),     # bullish: the low printed first
    ((105, 115, 94, 100), 110.0, "take_profit"),  # bearish: the high printed first
])
def test_stop_and_target_in_the_same_candle(no_fees, candle, price, reason):
    df = buy_then_hold([(100, 100, 100, 100), candle])
    config = risk_config(no_fees, stop_loss_pct=5.0, take_profit_pct=10.0)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (price, reason)


def test_percentage_trailing_stop_follows_the_high(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 110, 100, 108), (108, 110, 98, 99)])
    out = run_backtest(df, risk_config(no_fees, trailing_stop_pct=10.0))
    (trade,) = out.result.trades
    # High watermark 110 -> stop at 99; candle 2 trades down through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 99.0, "trailing_stop")
    assert out.stop_level[1] == 99.0


def test_the_tighter_of_the_two_trailing_stops_wins(no_fees):
    df = buy_then_hold(
        [(100, 100, 100, 100), (109, 110, 109, 109.5), (109.5, 109.5, 108, 108.5)],
        atr_14=[2, 2, 2],
    )
    config = risk_config(no_fees, trailing_stop_atr=2.0, trailing_stop_pct=1.0)
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # ATR stop 110 - 2x2 = 106, percentage stop 110 x 0.99 = 108.9: the percentage one is tighter.
    assert out.stop_level[1] == pytest.approx(108.9)
    assert trade.exit_price == pytest.approx(108.9) and trade.exit_reason == "trailing_stop"


def test_a_tie_between_stop_loss_and_trailing_stop_reports_the_stop_loss(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 100, 94, 96)])
    config = risk_config(no_fees, stop_loss_pct=5.0, trailing_stop_pct=5.0)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (95.0, "stop_loss")


def test_a_tighter_trailing_stop_beats_a_wide_stop_loss(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (108, 110, 107, 109), (109, 109, 100, 101)])
    config = risk_config(no_fees, stop_loss_pct=20.0, trailing_stop_pct=5.0)
    (trade,) = run_backtest(df, config).result.trades
    # The stop loss sits at 80, the trailing stop at 110 x 0.95 = 104.5.
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(104.5), "trailing_stop")


# ── Breakeven / profit-lock stop ─────────────────────────────────────────────

def test_long_profit_lock_arms_intrabar_and_fires_on_the_pullback(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 106, 100, 104), (104, 104, 100, 100.5)])
    out = run_backtest(df, risk_config(no_fees, breakeven_trigger_pct=5.0,
                                       breakeven_offset_pct=1.0))
    (trade,) = out.result.trades
    # Entry 100: candle 1's high of 106 clears the +5% trigger and arms the stop at +1% = 101,
    # which candle 2 trades down through.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (
        iso(df, 2), pytest.approx(101.0), "breakeven_stop")
    assert trade.pnl_pct == pytest.approx(1.0)
    assert np.isnan(out.breakeven_level[0])                 # unarmed on the entry candle
    assert out.breakeven_level[1] == pytest.approx(101.0)
    assert out.breakeven_level[2] == pytest.approx(101.0)
    assert trade.exit_detail == "Profit-lock stop (+1% from $100.00 → $101.00; armed at +5%)"


def test_a_zero_offset_locks_the_stop_at_the_entry_price(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 106, 100, 104), (104, 104, 99, 99.5)])
    out = run_backtest(df, risk_config(no_fees, breakeven_trigger_pct=5.0))
    (trade,) = out.result.trades
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(100.0), "breakeven_stop")
    assert out.breakeven_level[1] == pytest.approx(100.0)
    assert trade.exit_detail == "Breakeven stop (entry $100.00 → $100.00; armed at +5%)"


def test_short_profit_lock_mirrors_the_long_side(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 100, 94, 96), (96, 100, 96, 99.5)])
    out = run_backtest(df, short_risk_config(no_fees, breakeven_trigger_pct=5.0,
                                             breakeven_offset_pct=1.0))
    (trade,) = out.result.trades
    # A short arms once price falls 5% (to 95) and locks the stop 1% *below* the entry, at 99.
    assert (trade.side, trade.exit_date, trade.exit_reason) == (
        "short", iso(df, 2), "breakeven_stop")
    assert trade.exit_price == pytest.approx(99.0)
    assert trade.pnl_pct == pytest.approx(1.0)
    assert np.isnan(out.breakeven_level[0])
    assert out.breakeven_level[1] == pytest.approx(99.0)
    assert trade.exit_detail == "Profit-lock stop (-1% from $100.00 → $99.00; armed at -5%)"


def test_a_low_printed_before_the_arming_high_cannot_fire_the_profit_lock(no_fees):
    """Zero lookahead: the stop only exists from the leg that armed it onwards.

    Candle 1 is bullish, so its path is open -> low -> high -> close: the 99 low prints *before*
    the 106 high that arms the +1% lock at 101. The lock did not exist yet at that low.
    """
    df = buy_then_hold([(100, 100, 100, 100), (100, 106, 99, 105), (105, 105, 100, 100.5)])
    config = risk_config(no_fees, breakeven_trigger_pct=5.0, breakeven_offset_pct=1.0)
    (trade,) = run_backtest(df, config).result.trades
    assert trade.exit_date == iso(df, 2)                    # not candle 1's earlier 99 low
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(101.0), "breakeven_stop")

    # The same two extremes in the opposite order (a bearish bar: open -> high -> low -> close)
    # arm the lock first, so the very same low does fire it.
    bearish = buy_then_hold([(100, 100, 100, 100), (100, 106, 99, 99.5)])
    (same_bar,) = run_backtest(bearish, config).result.trades
    assert same_bar.exit_date == iso(bearish, 1)
    assert (same_bar.exit_price, same_bar.exit_reason) == (pytest.approx(101.0), "breakeven_stop")


@pytest.mark.parametrize("rows, trail_pct, price, reason", [
    # Watermark 106: the lock at 101 is tighter than the 10% trail at 95.4.
    ([(100, 100, 100, 100), (100, 106, 100, 105), (105, 105, 100, 100.5)],
     10.0, 101.0, "breakeven_stop"),
    # Watermark 110: the 2% trail at 107.8 is tighter than the lock at 101.
    ([(100, 100, 100, 100), (100, 110, 100, 109), (109, 109, 100, 101)],
     2.0, 107.8, "trailing_stop"),
])
def test_the_tighter_of_the_profit_lock_and_the_trailing_stop_wins(
        no_fees, rows, trail_pct, price, reason):
    df = buy_then_hold(rows)
    config = risk_config(no_fees, breakeven_trigger_pct=5.0, breakeven_offset_pct=1.0,
                         trailing_stop_pct=trail_pct)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(price), reason)


def test_a_disabled_profit_lock_changes_nothing(no_fees):
    """``None`` and ``0`` leave every trade bit-for-bit identical to the feature not existing."""
    df = buy_then_hold([(100, 100, 100, 100), (100, 106, 100, 104), (104, 104, 95, 96)])
    baseline = run_backtest(df, risk_config(no_fees, stop_loss_pct=5.0)).result
    for patch in ({"breakeven_trigger_pct": None}, {"breakeven_trigger_pct": 0.0},
                  {"breakeven_trigger_pct": 0.0, "breakeven_offset_pct": 2.0}):
        out = run_backtest(df, risk_config(no_fees, stop_loss_pct=5.0, **patch))
        assert out.result.trades == baseline.trades
        assert not np.isfinite(out.breakeven_level).any()


def test_intrabar_stop_beats_close_only_sell_rule(no_fees):
    df = frame([(100, 100, 100, 100), (100, 100, 90, 92)], rsi_14=[20, 80])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        stop_loss_pct=5.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Price hit the 95 stop intrabar long before candle close at 92 triggered RSI > 70.
    assert (trade.exit_price, trade.exit_reason) == (95.0, "stop_loss")


def test_intrabar_price_cross_sell_above_stop_wins(no_fees):
    # Candle 0 warms up the shifted series threshold; the trade is opened on candle 1.
    df = frame([(100, 100, 100, 100), (100, 100, 100, 100), (100, 100, 90, 92)],
               rsi_14=[50, 20, 50], ema_3=[97, 97, 97])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("price", "crosses_below", "ema_3")],
        stop_loss_pct=5.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Falling from 100 -> 90 reaches the intrabar price-cross sell at 97 before the 95 stop.
    assert (trade.exit_price, trade.exit_reason) == (97.0, "sell_rule")


def test_a_reached_take_profit_wins_over_a_sell_rule(no_fees):
    df = frame([(100, 100, 100, 100), (100, 115, 100, 105)], rsi_14=[20, 80])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        take_profit_pct=10.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (110.0, "take_profit")


def test_risk_levels_are_not_reported_when_flat(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[50, 50, 50])
    out = run_backtest(df, risk_config(no_fees, stop_loss_pct=5.0, take_profit_pct=5.0))
    assert out.result.total_trades == 0
    assert not np.isfinite(out.stop_loss_level).any()
    assert not np.isfinite(out.take_profit_level).any()


# ── Max drawdown circuit breaker ─────────────────────────────────────────────

def test_max_drawdown_liquidates_intrabar_and_halts(no_fees):
    df = frame([(100, 100, 100, 100), (100, 100, 80, 80), (80, 80, 80, 80), (80, 80, 80, 80)],
               rsi_14=[20, 50, 20, 20])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        max_drawdown_pct=15.0,
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # Equity crosses -15% intrabar at price 85 (not waiting for the 80 candle close), then stops.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 1), 85.0, "max_drawdown")
    assert out.result.halted_by_drawdown is True
    assert out.result.drawdown_halt_date == iso(df, 1)
    assert out.result.total_trades == 1  # candles 2 and 3 would have bought again
    assert out.result.final_balance == 8500.0
    assert out.equity[1] == 8500.0 and out.equity[3] == 8500.0


def test_max_drawdown_fills_at_gapped_open(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (75, 76, 74, 75)])
    out = run_backtest(df, risk_config(no_fees, max_drawdown_pct=15.0))
    (trade,) = out.result.trades
    assert (trade.exit_price, trade.exit_reason) == (75.0, "max_drawdown")
    assert out.result.halted_by_drawdown is True


def test_max_drawdown_halts_without_a_second_exit(no_fees):
    df = frame([(100, 100, 100, 100), (100, 100, 79, 80), (80, 80, 80, 80)], rsi_14=[20, 50, 20])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        stop_loss_pct=15.0,
        max_drawdown_pct=15.0,
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # The stop loss already closed the trade; the breaker only blocks further entries.
    assert trade.exit_reason == "stop_loss" and trade.exit_price == 85.0
    assert out.result.halted_by_drawdown is True
    assert out.result.drawdown_halt_date == iso(df, 1)


def test_no_halt_without_the_setting(no_fees):
    df = frame([(100, 100, 100, 100), (100, 100, 50, 50)], rsi_14=[20, 50])
    out = run_backtest(df, risk_config(no_fees))
    assert out.result.halted_by_drawdown is False
    assert out.result.drawdown_halt_date is None
    assert out.result.max_drawdown == 50.0  # still reported, just not acted on


# ── Cooldown ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cooldown, entries", [(0, [0, 2]), (2, [0, 4]), (3, [0])])
def test_cooldown_delays_the_next_entry(no_fees, cooldown, entries):
    df = frame([(100, 100, 100, 100)] * 5, rsi_14=[20, 80, 20, 20, 20])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        cooldown_candles=cooldown,
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [t.entry_date for t in trades] == [iso(df, i) for i in entries]


@pytest.mark.parametrize("cooldown, entries", [(0, [0, 1]), (1, [0, 3])])
def test_cooldown_blocks_same_candle_re_entry(no_fees, cooldown, entries):
    df = frame(
        [(100, 100, 100, 100), (100, 105, 100, 105), (105, 105, 105, 105), (105, 110, 105, 110)],
        rsi_14=[50, 80, 50, 50],
    )
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 0)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        cooldown_candles=cooldown,
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [t.entry_date for t in trades] == [iso(df, i) for i in entries]


# ── Rule logic (and / or) ────────────────────────────────────────────────────

def compile_rules(df, rules):
    cols = backtester._Columns(df)
    return [backtester._compile(r, cols) for r in rules]


def test_evaluate_arms_crosses_under_and_but_not_under_or():
    df = frame([(100, 100, 100, 100)] * 4,
               ema_2=[1, 3, 3, 3], ema_5=[2, 2, 2, 2], rsi_14=[50, 50, 50, 20])
    rules = compile_rules(df, [rule("ema", "crosses_above", "ema_5", period=2),
                               rule("rsi", "<", 30, period=14)])

    def per_candle(logic):
        states = [None] * len(rules)
        out = []
        for i in range(len(df)):
            triggered, states, fired = backtester._evaluate(rules, states, i, logic)
            out.append((triggered, fired))
        return out

    # "and": the cross on candle 1 is blocked by the level rule and stays armed until candle 3.
    assert per_candle("and") == [(False, []), (False, []), (False, []), (True, [0, 1])]
    # "or": the cross triggers on its own, and is spent afterwards.
    assert per_candle("or") == [(False, []), (True, [0]), (False, []), (True, [1])]


def test_or_logic_triggers_on_any_rule(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[50, 50, 80], ema_10=[200, 50, 200])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14), rule("price", ">", "ema_10")],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        exchange=no_fees,
    )
    # Neither buy rule is ever true at the same time as the other, so "and" never fires.
    assert run_backtest(df, config).result.total_trades == 0

    config.buy_logic = "or"
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.entry_date, trade.exit_date) == (iso(df, 1), iso(df, 2))


def test_or_sell_logic_exits_on_any_rule(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 50, 50], ema_10=[200, 200, 50])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14), rule("price", ">", "ema_10")],
        sell_logic="or",
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_date, trade.exit_reason) == (iso(df, 2), "sell_rule")


def test_or_logic_only_fills_from_the_rules_that_fired(no_fees):
    """A price-cross rule that did not trigger must not lend its fill price to the trade."""
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[50, 20, 80], ema_3=[150, 150, 150])
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3"), rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        buy_logic="or",
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Only the RSI rule fired, so the entry fills at the close, not at the untouched 150 level.
    assert (trade.entry_date, trade.entry_price) == (iso(df, 1), 100.0)


def test_or_sell_logic_only_fills_from_the_rules_that_fired(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 80, 50], ema_3=[40, 40, 40])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("price", "crosses_below", "ema_3"), rule("rsi", ">", 70, period=14)],
        sell_logic="or",
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_date, trade.exit_price) == (iso(df, 1), 100.0)


def test_unknown_logic_values_fall_back_to_and(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[50, 50, 80], ema_10=[200, 50, 200])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14), rule("price", ">", "ema_10")],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        buy_logic="  OR  ",
        exchange=no_fees,
    )
    assert run_backtest(df, config).result.total_trades == 1  # normalised to "or"
    config.buy_logic = "nonsense"
    assert run_backtest(df, config).result.total_trades == 0


def test_an_or_rule_that_still_holds_re_enters_on_a_bullish_candle(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[50, 50, 80], ema_10=[200, 50, 50])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14), rule("price", ">", "ema_10")],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        buy_logic="or",
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    # Candle 2 sells on RSI, then buys straight back because price is still above the EMA.
    assert [(t.entry_date, t.exit_reason) for t in trades] == [
        (iso(df, 1), "sell_rule"),
        (iso(df, 2), "end_of_data"),
    ]


# ── Intrabar price execution & bar magnifier ─────────────────────────────────

def test_bullish_candle_does_not_falsely_stop_against_pre_high_low(no_fees):
    """A bullish candle prints its low (99) before its high (110): a -4% trailing stop must hold."""
    df = buy_then_hold([(100, 100, 100, 100), (100, 110, 99, 109)])
    out = run_backtest(df, risk_config(no_fees, trailing_stop_pct=4.0))
    (trade,) = out.result.trades
    # Low 99 stayed above the pre-rally 96 stop; high 110 moved stop to 105.6; close 109 held above it.
    assert trade.exit_reason == "end_of_data" and trade.exit_price == 109.0
    assert out.stop_level[1] == pytest.approx(105.6)


def test_bullish_candle_wick_reversal_triggers_trailing_stop_at_exact_price(no_fees):
    """If price spikes to 110 then pulls back to 104 before closing, -4% trailing stop exits at 105.6."""
    df = buy_then_hold([(100, 100, 100, 100), (100, 110, 99, 104)])
    (trade,) = run_backtest(df, risk_config(no_fees, trailing_stop_pct=4.0)).result.trades
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(105.6), "trailing_stop")


def test_close_entry_ignores_prior_wick_on_entry_candle(no_fees):
    """Entering at candle close (100) must seed highest=100, not the pre-entry wick (120)."""
    df = buy_then_hold([(100, 120, 99, 100), (100, 102, 98, 101)])
    (trade,) = run_backtest(df, risk_config(no_fees, trailing_stop_pct=4.0)).result.trades
    # Stop sits at 96 (from entry 100), NOT 115.2 (from pre-entry wick 120), so candle 1 stays open.
    assert trade.exit_reason == "end_of_data" and trade.exit_price == 101.0


def test_intrabar_entry_activates_trailing_stop_on_same_candle(no_fees):
    """Entering intrabar via price cross immediately protects with stops on the same candle."""
    df = frame(
        [(95, 96, 94, 95), (95, 96, 94, 95), (98, 105, 90, 92)],  # candle 0 warms up the threshold
        ema_3=[100, 100, 100],
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3")],
        sell_rules=[],
        trailing_stop_pct=4.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Crosses 100 on up-leg to 105 (stop moves to 105 * 0.96 = 100.8), then drops to 90 -> exits at 100.8.
    assert (trade.entry_price, trade.exit_price, trade.exit_reason) == (100.0, pytest.approx(100.8), "trailing_stop")


def test_intrabar_sub_candles_trigger_trailing_stop_mid_day(no_fees):
    """Sub-bars expose an intraday rally-and-drop hidden inside a bullish daily candle."""
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=2, freq="1d", tz="UTC"),
        "open": [100.0, 100.0],
        "high": [100.0, 108.0],
        "low": [100.0, 100.0],
        "close": [100.0, 108.0],
        "volume": [1.0, 1.0],
        "rsi_14": [20.0, 50.0],
    })
    # Inside day 2 (which looks monotonically up on daily OHLC), 06:00 hits 106 then 10:00 drops to 101 (-4.7%).
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-02T00:00:00Z",
            "2024-01-02T06:00:00Z",
            "2024-01-02T10:00:00Z",
            "2024-01-02T18:00:00Z",
        ]),
        "open": [100.0, 102.0, 105.0, 102.0],
        "high": [102.0, 106.0, 105.0, 108.0],
        "low": [100.0, 102.0, 101.0, 102.0],
        "close": [102.0, 105.0, 102.0, 108.0],
    })
    out = run_backtest(daily, risk_config(no_fees, trailing_stop_pct=4.0), intrabar=hourly)
    (trade,) = out.result.trades
    # 106 * 0.96 = 101.76 hit during the 10:00 UTC hourly bar (exact sub-bar timestamp recorded).
    assert trade.exit_reason == "trailing_stop"
    assert trade.exit_price == pytest.approx(101.76)
    assert trade.exit_date == "2024-01-02T10:00:00Z"


def test_intrabar_sub_candles_catch_same_day_entry_and_stop(no_fees):
    """An intrabar breakout followed by a mid-day stop-out records both exact sub-bar timestamps."""
    # Day 0 warms up the shifted ema_3 threshold; the breakout happens on day 2.
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=3, freq="1d", tz="UTC"),
        "open": [95.0, 95.0, 98.0],
        "high": [96.0, 96.0, 108.0],
        "low": [94.0, 94.0, 96.0],
        "close": [95.0, 95.0, 102.0],
        "volume": [1.0, 1.0, 1.0],
        "ema_3": [100.0, 100.0, 100.0],
    })
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-03T03:00:00Z",
            "2024-01-03T09:00:00Z",
            "2024-01-03T15:00:00Z",
        ]),
        "open": [98.0, 101.0, 107.0],
        "high": [101.0, 108.0, 107.0],
        "low": [98.0, 101.0, 96.0],
        "close": [101.0, 107.0, 102.0],
    })
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3")],
        sell_rules=[],
        trailing_stop_pct=4.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(daily, config, intrabar=hourly).result.trades
    assert trade.entry_date == "2024-01-03T03:00:00Z" and trade.entry_price == 100.0
    assert trade.exit_date == "2024-01-03T15:00:00Z" and trade.exit_price == pytest.approx(103.68)
    assert trade.exit_reason == "trailing_stop"


def test_trailing_stop_exit_does_not_phantom_reenter_above_threshold(no_fees):
    """After a trailing stop exits while price is still above EMA, crosses_above must wait for a real re-cross."""
    df = frame(
        [
            (95, 96, 94, 95),        # 0: warm-up for the shifted (previous-candle) threshold
            (95, 96, 94, 95),        # 1: below 100
            (98, 102, 98, 101),      # 2: crosses above 100 -> buy at 100
            (101, 120, 101, 119),    # 3: rallies to 120 (5% trail = 114)
            (119, 119, 113, 115),    # 4: hits trailing stop at 114; still well above 100!
            (115, 118, 114, 117),    # 5: stays above 100 -> MUST NOT buy
            (117, 117, 95, 96),      # 6: drops below 100 -> resets state to False
            (96, 103, 96, 102),      # 7: genuinely crosses above 100 again -> buy at 100
        ],
        ema_3=[100] * 8,
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3")],
        sell_rules=[],
        trailing_stop_pct=5.0,
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.entry_date, t.entry_price, t.exit_date, t.exit_price, t.exit_reason) for t in trades] == [
        (iso(df, 2), 100.0, iso(df, 4), 114.0, "trailing_stop"),
        (iso(df, 7), 100.0, iso(df, 7), 102.0, "end_of_data"),
    ]


def test_entry_below_sell_threshold_does_not_phantom_sell(no_fees):
    """Entering via RSI while already below EMA must not immediately fire price crosses_below EMA."""
    df = frame(
        [(80, 81, 79, 80), (80, 82, 79, 81), (81, 83, 80, 82)],
        rsi_14=[20, 50, 50],
        ema_3=[100, 100, 100],
    )
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("price", "crosses_below", "ema_3")],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert trade.exit_reason == "end_of_data" and trade.exit_date == iso(df, 2)


def test_no_backward_timestamps_after_sub_candle_stop_exit(no_fees):
    """A sub-candle trailing stop on a bullish day must never re-enter at 00:00 of the same day."""
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=3, freq="1d", tz="UTC"),
        "open": [100.0, 100.0, 105.0],
        "high": [100.0, 110.0, 106.0],
        "low": [100.0, 95.0, 104.0],
        "close": [100.0, 108.0, 105.0],
        "volume": [1.0, 1.0, 1.0],
    })
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-02T00:00:00Z",
            "2024-01-02T05:00:00Z",
            "2024-01-02T12:00:00Z",
        ]),
        "open": [100.0, 100.0, 96.0],
        "high": [100.0, 100.0, 110.0],
        "low": [99.0, 95.0, 96.0],
        "close": [100.0, 96.0, 108.0],
    })
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 0)],
        sell_rules=[],
        trailing_stop_pct=4.0,
        exchange=no_fees,
    )
    trades = run_backtest(daily, config, intrabar=hourly).result.trades
    assert len(trades) == 2
    assert trades[0].exit_date == "2024-01-02T05:00:00Z" and trades[0].exit_price == 96.0
    assert trades[1].entry_date == "2024-01-03T00:00:00Z"
    for k in range(1, len(trades)):
        assert trades[k].entry_date >= trades[k - 1].exit_date


def test_exact_multi_trade_math_with_fees():
    """Verify exact fees, P&L, ROI, win rate, profit factor, and max drawdown against hand calculation."""
    # Trade 1: buy 100, sell 120 (+20% gross). Binance fee 0.1% each side.
    #   cost = 10000, fee1 = 10, qty = 9990 / 100 = 99.9
    #   gross = 99.9 * 120 = 11988, fee2 = 11.988, proceeds = 11976.012, pnl1 = +1976.012
    # Trade 2: buy 120, stop_loss -10% -> sell 108.
    #   cost = 11976.012, fee3 = 11.976012, qty = (11976.012 - 11.976012) / 120 = 99.7003
    #   gross = 99.7003 * 108 = 10767.6324, fee4 = 10.7676324, proceeds = 10756.8647676, pnl2 = -1219.1472324
    # Total fees = 44.7316444 -> 44.73, final_balance = 10756.86, ROI = +7.57%, PF = 1976.01 / 1219.15 = 1.62
    # Peak equity = 11976.012 (at end of candle 1), trough = 10756.8647676 -> max_dd = 10.18%
    df = frame(
        [
            (100, 100, 100, 100),  # 0: buy at 100
            (120, 120, 120, 120),  # 1: sell at 120 (RSI > 70)
            (120, 120, 120, 120),  # 2: buy at 120 (RSI < 30)
            (120, 120, 105, 106),  # 3: stop loss -10% fires intrabar at 108
        ],
        rsi_14=[20, 80, 20, 50],
    )
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        stop_loss_pct=10.0,
        exchange="binance",
        initial_balance=10000.0,
    )
    r = run_backtest(df, config).result
    assert r.total_trades == 2
    assert r.winning_trades == 1 and r.losing_trades == 1 and r.win_rate == 50.0
    assert r.trades[0].pnl == 1976.01 and r.trades[0].exit_reason == "sell_rule"
    assert r.trades[1].exit_price == 108.0 and r.trades[1].pnl == -1219.15 and r.trades[1].exit_reason == "stop_loss"
    assert r.total_fees == 44.73
    assert r.final_balance == 10756.86
    assert r.roi_pct == 7.57
    assert r.profit_factor == 1.62
    assert r.max_drawdown == 10.18


# ── Zero lookahead / zero time travel ────────────────────────────────────────

def bollinger_reversion(no_fees):
    """Buy the lower band intrabar, sell when price reaches the middle band."""
    return StrategyConfig(
        buy_rules=[rule("price", "crosses_below", "bb_lower_20")],
        sell_rules=[rule("price", "crosses_above", "bb_middle_20")],
        exchange=no_fees,
    )


def test_bearish_entry_candle_does_not_exit_at_its_earlier_high(no_fees):
    """The high of a bearish entry candle printed *before* a crosses_below fill at its low.

    Buying the lower band on the way down must never be closed at the middle band on that same
    candle: on a bearish candle (open -> high -> low -> close) only ``low -> close`` is left once
    the entry filled, so the sell level can only be reached if the candle *closes* above it.
    """
    df = frame(
        [
            (100, 101, 99, 100),   # 0: warm-up for the previous-candle thresholds
            (100, 101, 99, 100),   # 1: initialises both crossing states
            (100, 110, 88, 89),    # 2: spikes to 110 (above the 105 middle band) and *then*
                                   #    crashes through the 90 lower band -> buy at 90
            (89, 95, 88, 94),      # 3: recovers, but not to the middle band
            (94, 106, 94, 106),    # 4: finally reaches 105 -> sell
        ],
        bb_lower_20=[90] * 5,
        bb_middle_20=[105] * 5,
    )
    (trade,) = run_backtest(df, bollinger_reversion(no_fees)).result.trades
    # Used to exit at 105 on candle 2 itself, at a high that happened before the entry.
    assert (trade.entry_date, trade.entry_price) == (iso(df, 2), 90.0)
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 4), 105.0, "sell_rule")
    assert trade.exit_date > trade.entry_date


def test_bearish_entry_sub_bars_do_not_exit_at_a_pre_entry_high(no_fees):
    """Same guarantee with the bar magnifier: the pre-entry sub-bar high is off limits."""
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=4, freq="1d", tz="UTC"),
        "open": [100.0, 100.0, 100.0, 89.0],
        "high": [101.0, 101.0, 110.0, 106.0],
        "low": [99.0, 99.0, 88.0, 89.0],
        "close": [100.0, 100.0, 89.0, 106.0],
        "volume": [1.0] * 4,
        "bb_lower_20": [90.0] * 4,
        "bb_middle_20": [105.0] * 4,
    })
    hourly = pd.DataFrame({  # the 110 high prints hours before the crash to the lower band
        "timestamp": pd.to_datetime(["2024-01-03T00:00:00Z", "2024-01-03T12:00:00Z"]),
        "open": [100.0, 108.0],
        "high": [110.0, 108.0],
        "low": [100.0, 88.0],
        "close": [108.0, 89.0],
    })
    (trade,) = run_backtest(daily, bollinger_reversion(no_fees), intrabar=hourly).result.trades
    assert (trade.entry_date, trade.entry_price) == ("2024-01-03T12:00:00Z", 90.0)
    assert (trade.exit_date, trade.exit_price) == ("2024-01-04T00:00:00Z", 105.0)
    assert trade.exit_date > trade.entry_date


def test_close_filled_entry_cannot_sell_on_its_own_candle(no_fees):
    """A buy at the close has no candle left to sell in — not even on a bearish candle."""
    df = frame(
        [
            (100, 101, 99, 100),   # 0: warm-up / initialises the sell crossing state
            (105, 106, 90, 100),   # 1: bearish; the 90 low pierced the 95 sell level *before*
                                   #    RSI bought at this candle's close
            (100, 101, 96, 100),   # 2: never revisits 95
        ],
        rsi_14=[50, 20, 50],
        ema_3=[95] * 3,
    )
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("price", "crosses_below", "ema_3")],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Used to "sell" at 95 on candle 1, i.e. before the 100 entry it was paired with.
    assert (trade.entry_date, trade.entry_price) == (iso(df, 1), 100.0)
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 100.0, "end_of_data")


def test_intrabar_entry_keeps_a_filter_that_this_candle_later_broke(no_fees):
    """A limit buy that filled while price was above the EMA stays filled if the candle crashes.

    The filter state the resting order could see is candle 0's; candle 1's close does not exist
    yet when the 95 level is touched, so it cannot retroactively cancel the entry.
    """
    df = frame(
        [
            (101, 102, 100.5, 101),  # 0: closes above the EMA -> the filter the order can see
            (101, 101, 90, 91),      # 1: dips to 95 (fill) and only *then* breaks the EMA
            (91, 92, 90, 91),        # 2: still below the EMA
        ],
        ema_200=[100] * 3,
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", 95)],
        sell_rules=[],
        filters=[rule("price", ">", "ema_200")],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.entry_date, trade.entry_price) == (iso(df, 1), 95.0)
    assert (trade.exit_date, trade.exit_reason) == (iso(df, 2), "end_of_data")


def test_intrabar_entry_is_not_granted_by_a_filter_that_only_passes_at_the_close(no_fees):
    """The mirror image: a candle that was below the EMA when the level was touched never fills."""
    df = frame(
        [
            (99, 99.5, 98, 99),      # 0: closes below the EMA -> the order is not allowed to rest
            (98, 105, 90, 104),      # 1: dips to 95, then rebounds above the EMA by the close
            (104, 105, 103, 104),    # 2: above the EMA, but no new crossing of 95
        ],
        ema_200=[100] * 3,
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", 95)],
        sell_rules=[],
        filters=[rule("price", ">", "ema_200")],
        exchange=no_fees,
    )
    assert run_backtest(df, config).result.total_trades == 0


def test_filter_rejected_intrabar_cross_is_spent_not_armed(no_fees):
    """A crossing rejected by the filter is spent at the candle close, not left armed.

    Otherwise candle 2 — which never crosses 95, it is simply already below it — would fill a
    phantom buy at 95, above its own high.
    """
    df = frame(
        [
            (99, 99.5, 98, 99),   # 0: below the EMA -> blocks the intrabar fill on candle 1
            (99, 100, 90, 91),    # 1: crosses below 95 but may not fill; closes below 95
            (91, 92, 90, 91),     # 2: still below 95 -> no new crossing
            (91, 92, 90, 91),     # 3: unchanged
        ],
        rsi_14=[50, 20, 20, 20],
        ema_200=[100, 80, 80, 80],
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", 95), rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        filters=[rule("price", ">", "ema_200")],
        exchange=no_fees,
    )
    assert run_backtest(df, config).result.total_trades == 0


def test_series_crossing_threshold_uses_the_previous_candles_value(no_fees):
    """``Price crosses_below ema_20`` fills at candle ``i - 1``'s EMA, never at candle ``i``'s."""
    df = frame(
        [
            (100, 101, 99, 100),   # 0: warm-up, the shifted threshold is undefined
            (100, 101, 99, 100),   # 1: above the (80) threshold -> initialises the state
            (100, 100, 90, 91),    # 2: dips; only candle 1's EMA of 95 was knowable here
        ],
        ema_20=[80, 95, 92],
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", "ema_20")],
        sell_rules=[],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # 92 is candle 2's own EMA: it already contains the 91 close that is still in the future
    # while the order rests at the threshold.
    assert (trade.entry_date, trade.entry_price) == (iso(df, 2), 95.0)


def test_numeric_crossing_threshold_is_not_shifted(no_fees):
    """A constant level does not depend on any close, so it needs no one-candle warm-up."""
    df = frame([(105, 106, 104, 105), (105, 105, 95, 96)])
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", 100)],
        sell_rules=[],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.entry_date, trade.entry_price) == (iso(df, 1), 100.0)


def test_close_filled_entry_uses_this_candles_filter(no_fees):
    """Close fills see candle ``i``'s own filters: both its close and its indicators are known."""
    df = frame(
        [(100, 100, 100, 100)] * 4,
        rsi_14=[50, 20, 80, 20],
        ema_200=[110, 90, 90, 110],  # filter false, true, true, false
    )
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        filters=[rule("price", ">", "ema_200")],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    # Candle 1 buys although candle 0's filter was false; candle 3 is blocked although candle 2's was true.
    assert [(t.entry_date, t.exit_date) for t in trades] == [(iso(df, 1), iso(df, 2))]


def band_fuzz_frames():
    """A random 4H series with its hourly sub-bars, plus Bollinger bands and the 200 EMA."""
    rng = np.random.default_rng(11)
    m = 2400
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, m)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    hourly = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=m, freq="1h", tz="UTC"),
        "open": open_,
        "high": np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.003, m))),
        "low": np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.003, m))),
        "close": close,
    })
    df = hourly.set_index("timestamp").resample("4h").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).reset_index()
    return add_ema(add_bollinger_bands(df, 20), 200), hourly


def test_no_trade_ever_exits_before_it_entered(no_fees):
    """Fuzz the reported 4H band-reversion strategy, with and without the hourly bar magnifier.

    This is the shape that produced backward-in-time trades: an intrabar fill at the lower band
    on a bearish candle, paired with an upside sell level the same candle had already visited.
    """
    df, hourly = band_fuzz_frames()
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_below", "bb_lower_20")],
        sell_rules=[rule("price", "crosses_above", "bb_middle_20")],
        filters=[rule("price", ">", "ema_200")],
        stop_loss_pct=8.0,  # wide enough to leave the sell rule room to act
        exchange=no_fees,
    )
    for intra in (None, hourly):
        result = run_backtest(df, config, intrabar=intra).result
        assert result.total_trades > 0
        for t in result.trades:
            assert t.exit_date >= t.entry_date
        for earlier, later in zip(result.trades, result.trades[1:]):
            assert later.entry_date >= earlier.exit_date


# ── Short selling ────────────────────────────────────────────────────────────

def short_then_hold(rows, **columns):
    """Candles whose first one triggers ``rsi > 70``; nothing covers afterwards."""
    return frame(rows, rsi_14=[80] + [50] * (len(rows) - 1), **columns)


def short_risk_config(no_fees, **kwargs):
    return StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[],
        exchange=no_fees,
        **kwargs,
    )


def short_round_trip(exchange, closes):
    """Short at the first candle's close (RSI > 70), cover at the second's (RSI < 30)."""
    df = frame([(c, c, c, c) for c in closes], rsi_14=[80, 20])
    return StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        exchange=exchange,
    ), df


def test_short_profits_when_price_falls():
    config, df = short_round_trip("binance", [100, 90])
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # 10,000 margin, 0.1% fee each way: qty = 9,990 / 100 = 99.9 units sold at 100, bought at 90.
    #   entry fee 10, exit fee 99.9 * 90 * 0.001 = 8.991
    #   proceeds = 9,990 + 99.9 * 10 - 8.991 = 10,980.009
    assert (trade.side, trade.exit_reason) == ("short", "cover_rule")
    assert (trade.entry_price, trade.exit_price) == (100.0, 90.0)
    assert trade.pnl == 980.01 and trade.pnl_pct == 9.8
    assert out.result.total_fees == 18.99
    assert out.result.final_balance == 10980.01
    assert (out.result.long_trades, out.result.short_trades) == (0, 1)
    assert out.result.liquidations == 0


def test_short_loses_when_price_rises():
    config, df = short_round_trip("binance", [100, 110])
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # exit fee 99.9 * 110 * 0.001 = 10.989 -> proceeds = 9,990 - 999 - 10.989 = 8,980.011
    assert trade.pnl == -1019.99 and trade.pnl_pct == -10.2
    assert out.result.total_fees == 20.99
    assert out.result.final_balance == 8980.01
    assert out.result.losing_trades == 1


def test_short_equity_is_marked_to_market_while_open(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 100, 100, 100), (80, 80, 80, 80)])
    out = run_backtest(df, short_risk_config(no_fees))
    # A short gains exactly what the same long would have lost.
    assert list(out.equity) == [10000.0, 10000.0, 12000.0]
    assert out.result.trades[0].pnl == 2000.0


# ── Short protective exits (mirror images of the long ones) ──────────────────

def test_short_stop_loss_sits_above_the_entry(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 102, 99, 101), (101, 106, 101, 104)])
    out = run_backtest(df, short_risk_config(no_fees, stop_loss_pct=5.0))
    (trade,) = out.result.trades
    # Entry 100 -> stop at 105; candle 1 holds below it, candle 2 trades through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 105.0, "stop_loss")
    assert np.isnan(out.stop_loss_level[0])
    assert out.stop_loss_level[1] == 105.0 and out.stop_loss_level[2] == 105.0
    assert not np.isfinite(out.take_profit_level).any()


def test_short_take_profit_sits_below_the_entry(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 100, 96, 97), (97, 97, 88, 89)])
    out = run_backtest(df, short_risk_config(no_fees, take_profit_pct=10.0))
    (trade,) = out.result.trades
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 90.0, "take_profit")
    assert out.take_profit_level[1] == pytest.approx(90.0)
    assert not np.isfinite(out.stop_loss_level).any()


@pytest.mark.parametrize("candle, price, reason", [
    ((110, 111, 85, 95), 110.0, "stop_loss"),     # gapped above the stop: the open decides
    ((85, 106, 84, 90), 85.0, "take_profit"),     # gapped below the target
    ((95, 106, 84, 100), 90.0, "take_profit"),    # bullish: the low printed first
    ((95, 106, 84, 90), 105.0, "stop_loss"),      # bearish: the high printed first
])
def test_short_stop_and_target_in_the_same_candle(no_fees, candle, price, reason):
    df = short_then_hold([(100, 100, 100, 100), candle])
    config = short_risk_config(no_fees, stop_loss_pct=5.0, take_profit_pct=10.0)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (price, reason)


def test_short_percentage_trailing_stop_follows_the_low(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 100, 90, 92), (92, 101, 91, 100)])
    out = run_backtest(df, short_risk_config(no_fees, trailing_stop_pct=10.0))
    (trade,) = out.result.trades
    # Low watermark 90 -> stop at 99; candle 2 trades up through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 99.0, "trailing_stop")
    assert out.stop_level[1] == pytest.approx(99.0)


def test_short_atr_trailing_stop_follows_the_low(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 100, 95, 96), (96, 98, 96, 97.5)],
                         atr_14=[1, 1, 1])
    config = short_risk_config(no_fees, trailing_stop_atr=2.0, trailing_stop_atr_period=14)
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # Low watermark 95, stop at 95 + 2 x 1 = 97; candle 2 trades up through it.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 2), 97.0, "trailing_stop")
    assert out.stop_level[1] == pytest.approx(97.0)


def test_short_tie_between_stop_loss_and_trailing_stop_reports_the_stop_loss(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 106, 100, 104)])
    config = short_risk_config(no_fees, stop_loss_pct=5.0, trailing_stop_pct=5.0)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (105.0, "stop_loss")


def test_short_max_drawdown_halts_on_rising_prices(no_fees):
    df = frame([(100, 100, 100, 100), (100, 120, 100, 120), (120, 120, 120, 120)],
               rsi_14=[80, 50, 80])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[],
        max_drawdown_pct=15.0,
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # Equity crosses -15% intrabar at price 115, long before the 120 close.
    assert (trade.exit_date, trade.exit_price, trade.exit_reason) == (iso(df, 1), 115.0, "max_drawdown")
    assert out.result.halted_by_drawdown is True
    assert out.result.drawdown_halt_date == iso(df, 1)
    assert out.result.total_trades == 1  # candle 2 would have shorted again
    assert out.result.final_balance == 8500.0


def test_short_max_drawdown_fills_at_gapped_open(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (125, 126, 124, 125)])
    out = run_backtest(df, short_risk_config(no_fees, max_drawdown_pct=15.0))
    (trade,) = out.result.trades
    assert (trade.exit_price, trade.exit_reason) == (125.0, "max_drawdown")
    assert out.result.halted_by_drawdown is True
    assert out.result.final_balance == 7500.0


def test_short_cover_rule_loses_to_an_earlier_intrabar_stop(no_fees):
    df = frame([(100, 100, 100, 100), (100, 110, 100, 108)], rsi_14=[80, 20])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        stop_loss_pct=5.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # The 105 stop was hit intrabar long before the close triggered RSI < 30 at 108.
    assert (trade.exit_price, trade.exit_reason) == (105.0, "stop_loss")


def test_intrabar_price_cross_cover_above_stop_wins(no_fees):
    # Candle 0 warms up the shifted series threshold; the short is opened on candle 1.
    df = frame([(100, 100, 100, 100), (100, 100, 100, 100), (100, 110, 100, 108)],
               rsi_14=[50, 80, 50], ema_3=[103, 103, 103])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("price", "crosses_above", "ema_3")],
        stop_loss_pct=5.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Rising from 100 -> 110 reaches the intrabar cover at 103 before the 105 stop.
    assert (trade.exit_price, trade.exit_reason) == (103.0, "cover_rule")


# ── Short intrabar chronology ────────────────────────────────────────────────

def test_short_sub_candles_catch_same_day_entry_and_stop(no_fees):
    """An intrabar breakdown followed by a mid-day stop-out records both sub-bar timestamps."""
    # Day 0 warms up the shifted ema_3 threshold; the breakdown happens on day 2.
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=3, freq="1d", tz="UTC"),
        "open": [105.0, 105.0, 102.0],
        "high": [106.0, 106.0, 104.0],
        "low": [104.0, 104.0, 95.0],
        "close": [105.0, 105.0, 96.0],
        "volume": [1.0, 1.0, 1.0],
        "ema_3": [100.0, 100.0, 100.0],
    })
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-03T03:00:00Z",
            "2024-01-03T09:00:00Z",
            "2024-01-03T15:00:00Z",
        ]),
        "open": [102.0, 101.0, 99.5],
        "high": [103.0, 101.0, 104.0],
        "low": [101.0, 99.0, 99.0],
        "close": [101.0, 99.5, 104.0],
    })
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", "crosses_below", "ema_3")],
        cover_rules=[],
        trailing_stop_pct=4.0,
        exchange=no_fees,
    )
    (trade,) = run_backtest(daily, config, intrabar=hourly).result.trades
    # Filled at the 100 threshold in the 09:00 sub-bar, whose 99 low pulls the stop to 102.96.
    assert trade.entry_date == "2024-01-03T09:00:00Z" and trade.entry_price == 100.0
    assert trade.exit_date == "2024-01-03T15:00:00Z"
    assert trade.exit_price == pytest.approx(102.96)
    assert trade.exit_reason == "trailing_stop" and trade.side == "short"
    assert trade.exit_date > trade.entry_date


def test_no_backward_timestamps_after_a_short_sub_candle_stop(no_fees):
    """A sub-candle stop on a falling day must never re-short at 00:00 of that same day."""
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=3, freq="1d", tz="UTC"),
        "open": [100.0, 100.0, 95.0],
        "high": [100.0, 105.0, 96.0],
        "low": [100.0, 90.0, 94.0],
        "close": [100.0, 92.0, 95.0],
        "volume": [1.0, 1.0, 1.0],
    })
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-02T00:00:00Z",
            "2024-01-02T05:00:00Z",
            "2024-01-02T12:00:00Z",
        ]),
        "open": [100.0, 100.0, 104.0],
        "high": [101.0, 100.0, 104.0],
        "low": [100.0, 100.0, 90.0],
        "close": [100.0, 100.0, 92.0],
    })
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", ">", 0)],
        cover_rules=[],
        trailing_stop_pct=4.0,
        exchange=no_fees,
    )
    trades = run_backtest(daily, config, intrabar=hourly).result.trades
    assert len(trades) == 2
    assert trades[0].exit_date == "2024-01-02T12:00:00Z" and trades[0].exit_price == 104.0
    assert trades[1].entry_date == "2024-01-03T00:00:00Z"
    for k in range(1, len(trades)):
        assert trades[k].entry_date >= trades[k - 1].exit_date


def test_intrabar_short_keeps_a_short_filter_that_this_candle_later_broke(no_fees):
    """A resting short order that filled while price was below the EMA stays filled."""
    df = frame(
        [
            (99, 99.5, 98, 99),    # 0: closes below the EMA -> the filter the order can see
            (99, 110, 99, 109),    # 1: touches 105 (fill) and only *then* breaks above the EMA
            (109, 110, 108, 109),  # 2: still above the EMA
        ],
        ema_200=[100] * 3,
    )
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", "crosses_above", 105)],
        cover_rules=[],
        short_filters=[rule("price", "<", "ema_200")],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.entry_date, trade.entry_price) == (iso(df, 1), 105.0)
    assert (trade.exit_date, trade.exit_reason) == (iso(df, 2), "end_of_data")


def test_intrabar_short_is_not_granted_by_a_filter_that_only_passes_at_the_close(no_fees):
    """The mirror image: a candle that was above the EMA when 105 printed never fills."""
    df = frame(
        [
            (101, 102, 100.5, 101),  # 0: closes above the EMA -> the order may not rest
            (102, 110, 95, 96),      # 1: touches 105, then falls below the EMA by the close
            (96, 97, 95, 96),        # 2: below the EMA, but no new crossing of 105
        ],
        ema_200=[100] * 3,
    )
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", "crosses_above", 105)],
        cover_rules=[],
        short_filters=[rule("price", "<", "ema_200")],
        exchange=no_fees,
    )
    assert run_backtest(df, config).result.total_trades == 0


def test_short_filters_gate_entries_only(no_fees):
    df = frame([(100, 100, 100, 100)] * 5, rsi_14=[50, 80, 50, 80, 50], ema_10=[0, 0, 0, 200, 200])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 60, period=14)],
        short_filters=[rule("price", "<", "ema_10")],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    # Candle 1 is blocked by the short filter; candle 3 passes.
    assert [t.entry_date for t in trades] == [iso(df, 3)]


# ── Direction gating ─────────────────────────────────────────────────────────

def both_sided_config(no_fees, direction, **kwargs):
    return StrategyConfig(
        direction=direction,
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        exchange=no_fees,
        **kwargs,
    )


def test_direction_long_ignores_the_short_rules(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 80, 50])
    result = run_backtest(df, both_sided_config(no_fees, "long")).result
    # The short rule fires on candle 1, but a long-only run must stay flat afterwards.
    assert (result.long_trades, result.short_trades) == (1, 0)
    assert [t.exit_reason for t in result.trades] == ["sell_rule"]


def test_direction_short_ignores_the_buy_rules(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 80, 50])
    result = run_backtest(df, both_sided_config(no_fees, "short")).result
    # The buy rule fires on candle 0; only the short entry on candle 1 may act.
    assert (result.long_trades, result.short_trades) == (0, 1)
    assert [(t.entry_date, t.exit_reason) for t in result.trades] == [(iso(df, 1), "end_of_data")]


def test_direction_defaults_to_long_for_older_configs(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 80, 50])
    config = StrategyConfig.model_validate({
        "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}],
        "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 70}],
        "exchange": no_fees,
    })
    assert config.direction == "long" and config.leverage == 1.0
    result = run_backtest(df, config).result
    assert (result.long_trades, result.short_trades, result.liquidations) == (1, 0, 0)


# ── Long & Short reversals ───────────────────────────────────────────────────

def test_both_flips_straight_from_long_into_short_and_back(no_fees):
    df = frame([(100, 100, 100, 100)] * 4, rsi_14=[20, 80, 80, 20])
    result = run_backtest(df, both_sided_config(no_fees, "both")).result
    # Candle 1 sells the long and reverses into a short; candle 3 covers and reverses back.
    assert [(t.side, t.entry_date, t.exit_date, t.exit_reason) for t in result.trades] == [
        ("long", iso(df, 0), iso(df, 1), "sell_rule"),
        ("short", iso(df, 1), iso(df, 3), "cover_rule"),
        ("long", iso(df, 3), iso(df, 3), "end_of_data"),
    ]
    assert (result.long_trades, result.short_trades) == (2, 1)


def test_both_lets_the_opposite_entry_close_a_position_without_exit_rules(no_fees):
    df = frame([(100, 100, 100, 100)] * 3, rsi_14=[20, 80, 80])
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.side, t.exit_date, t.exit_reason) for t in trades] == [
        ("long", iso(df, 1), "sell_rule"),
        ("short", iso(df, 2), "end_of_data"),
    ]


def test_both_respects_the_cooldown_before_reversing(no_fees):
    df = frame([(100, 100, 100, 100)] * 4, rsi_14=[20, 80, 80, 80])
    config = both_sided_config(no_fees, "both", cooldown_candles=1)
    trades = run_backtest(df, config).result.trades
    # The long still exits on candle 1, but the reversal has to wait out the cooldown.
    assert [(t.side, t.entry_date, t.exit_date) for t in trades] == [
        ("long", iso(df, 0), iso(df, 1)),
        ("short", iso(df, 3), iso(df, 3)),
    ]


def test_ema_regime_trend_cycles_long_cash_short_cash(no_fees):
    """EMA 50/200 regime trend: long above the band, short below it, cash in between."""
    closes = [100, 100, 105, 110, 110, 105, 100, 100]
    df = frame([(c, c, c, c) for c in closes],
               ema_50=[100, 102, 102, 99.5, 98, 98, 100.5, 102],
               ema_200=[100] * 8)
    config = StrategyConfig(
        direction="both",
        # +1% above the slow EMA opens a long, back below it closes one.
        buy_rules=[rule("ema", ">", "ema_200", period=50, delta=1.0)],
        sell_rules=[rule("ema", "<", "ema_200", period=50)],
        # -1% below the slow EMA opens a short, back above it covers.
        short_rules=[rule("ema", "<", "ema_200", period=50, delta=1.0)],
        cover_rules=[rule("ema", ">", "ema_200", period=50)],
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    assert [(t.side, t.entry_date, t.exit_date, t.exit_reason) for t in out.result.trades] == [
        ("long", iso(df, 1), iso(df, 3), "sell_rule"),     # regime turns neutral -> cash
        ("short", iso(df, 4), iso(df, 6), "cover_rule"),   # regime turns neutral -> cash
        ("long", iso(df, 7), iso(df, 7), "end_of_data"),
    ]
    # Long 100 -> 110 (+10%), then short 110 -> 100 on the bigger balance (+9.09%).
    assert [t.pnl for t in out.result.trades] == [1000.0, 1000.0, 0.0]
    assert out.result.final_balance == 12000.0
    assert out.result.exposure_pct == 62.5  # candles 0, 3 and 6 end in cash


def test_both_fuzz_keeps_trades_chronological_and_capped(no_fees):
    """Fuzz a leveraged long & short band strategy: no time travel, no loss beyond the margin."""
    df, hourly = band_fuzz_frames()
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("price", "crosses_above", "bb_middle_20")],
        sell_rules=[rule("price", "crosses_below", "bb_middle_20")],
        short_rules=[rule("price", "crosses_below", "bb_middle_20")],
        cover_rules=[rule("price", "crosses_above", "bb_middle_20")],
        stop_loss_pct=8.0,
        leverage=3.0,
        exchange=no_fees,
    )
    for intra in (None, hourly):
        result = run_backtest(df, config, intrabar=intra).result
        assert result.long_trades > 0 and result.short_trades > 0
        assert result.long_trades + result.short_trades == result.total_trades
        for t in result.trades:
            assert t.exit_date >= t.entry_date
            assert t.pnl_pct >= -100.0  # isolated margin can never lose more than it allocated
        for earlier, later in zip(result.trades, result.trades[1:]):
            assert later.entry_date >= earlier.exit_date


def test_a_close_filled_exit_cannot_reverse_into_an_earlier_intrabar_wick(no_fees):
    """The long sold at the close, so the 95 short level the candle visited first is off limits."""
    df = frame(
        [
            (100, 101, 99, 100),  # 0: buys on RSI, initialises the crossing state above 95
            (100, 101, 90, 92),   # 1: dips to 90 (through 95) and only *then* closes at 92
            (92, 93, 91, 92),     # 2: already below 95, so there is no new crossing
        ],
        rsi_14=[20, 80, 50],
    )
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        short_rules=[rule("price", "crosses_below", 95)],
        cover_rules=[],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    # Reversing at 95 would have sold before the 92 close that triggered the exit.
    assert [(t.side, t.exit_price, t.exit_reason) for t in trades] == [
        ("long", 92.0, "sell_rule"),
    ]


def test_an_intrabar_exit_reverses_into_a_level_below_it(no_fees):
    """A long stopped out of its 98 sell level may reverse short at the 95 level beneath it."""
    df = frame(
        [
            (100, 101, 99, 100),     # 0: warm-up above both levels
            (100, 101, 99.5, 100),   # 1: buys on RSI, still above both levels
            (100, 100, 90, 92),      # 2: pierces 98 (sell), then 95 (short entry)
        ],
        rsi_14=[50, 20, 50],
    )
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("price", "crosses_below", 98)],
        short_rules=[rule("price", "crosses_below", 95)],
        cover_rules=[],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.side, t.entry_date, t.entry_price, t.exit_price, t.exit_reason) for t in trades] == [
        ("long", iso(df, 1), 100.0, 98.0, "sell_rule"),
        ("short", iso(df, 2), 95.0, 92.0, "end_of_data"),
    ]
    assert trades[1].entry_date >= trades[0].exit_date


def test_a_close_filled_reversal_ignores_the_candle_colour(no_fees):
    """Both fills are the same close, so the direction the candle travelled cannot block them.

    A regime flip prints at ``C[i]`` on both legs: the exit and the reversal are one price and
    one instant, with no distance left between them for the candle to have to cover.
    """
    df = frame(
        [
            (100, 101, 99, 100),     # 0: price above the EMA -> long at the close
            (98, 100, 97, 99),       # 1: *green* candle, yet it closes below the EMA -> short
            (102, 104, 100, 101),    # 2: *red* candle, yet it closes above the EMA -> long
            (101, 102, 100, 101),    # 3: still above the EMA, so the long rides to the end
        ],
        ema_50=[95, 105, 95, 95],
    )
    assert df["close"][1] > df["open"][1] and df["close"][2] < df["open"][2]
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("price", ">", "ema_50")],
        sell_rules=[rule("price", "<", "ema_50")],
        short_rules=[rule("price", "<", "ema_50")],
        cover_rules=[rule("price", ">", "ema_50")],
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.side, t.entry_date, t.entry_price, t.exit_date, t.exit_price, t.exit_reason)
            for t in trades] == [
        ("long", iso(df, 0), 100.0, iso(df, 1), 99.0, "sell_rule"),
        ("short", iso(df, 1), 99.0, iso(df, 2), 101.0, "cover_rule"),
        ("long", iso(df, 2), 101.0, iso(df, 3), 101.0, "end_of_data"),
    ]
    # Each reversal entered at the very price and instant the previous trade exited at.
    for earlier, later in zip(trades, trades[1:]):
        assert (later.entry_date, later.entry_price) == (earlier.exit_date, earlier.exit_price)


def race_config(no_fees, buy_rule, short_rule):
    """Long & short entries that can both fire on the same candle, with no exit rules at all."""
    return StrategyConfig(
        direction="both",
        buy_rules=[buy_rule],
        sell_rules=[],
        short_rules=[short_rule],
        cover_rules=[],
        exchange=no_fees,
    )


def test_an_intrabar_long_beats_a_close_filled_short(no_fees):
    df = frame([(100, 101, 99, 100), (100, 110, 99, 101)], rsi_14=[50, 80])
    config = race_config(no_fees, rule("price", "crosses_above", 105),
                         rule("rsi", ">", 70, period=14))
    (trade,) = run_backtest(df, config).result.trades
    # The 105 level printed inside candle 1; the short could only have filled at its close.
    assert (trade.side, trade.entry_price, trade.exit_reason) == ("long", 105.0, "end_of_data")


def test_an_intrabar_short_beats_a_close_filled_long(no_fees):
    df = frame([(100, 101, 99, 100), (100, 101, 90, 96)], rsi_14=[50, 20])
    config = race_config(no_fees, rule("rsi", "<", 30, period=14),
                         rule("price", "crosses_below", 95))
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.side, trade.entry_price, trade.exit_reason) == ("short", 95.0, "end_of_data")


def test_two_close_filled_entries_tie_break_to_long(no_fees):
    df = frame([(100, 100, 100, 100)], rsi_14=[20])
    config = race_config(no_fees, rule("rsi", "<", 30, period=14),
                         rule("rsi", "<", 30, period=14))
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.side, trade.entry_date) == ("long", iso(df, 0))


def test_sub_bars_decide_which_side_of_a_race_filled_first(no_fees):
    """Both levels print inside one candle; only the sub-bars know the 105 came first."""
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=2, freq="1d", tz="UTC"),
        "open": [100.0, 100.0],
        "high": [101.0, 106.0],
        "low": [99.0, 94.0],
        "close": [100.0, 101.0],
        "volume": [1.0, 1.0],
    })
    hourly = pd.DataFrame({  # the 106 high prints hours before the drop to 94
        "timestamp": pd.to_datetime([
            "2024-01-02T00:00:00Z",
            "2024-01-02T06:00:00Z",
            "2024-01-02T12:00:00Z",
        ]),
        "open": [100.0, 106.0, 95.0],
        "high": [106.0, 106.0, 101.0],
        "low": [100.0, 94.0, 94.0],
        "close": [106.0, 95.0, 101.0],
    })
    config = race_config(no_fees, rule("price", "crosses_above", 105),
                         rule("price", "crosses_below", 95))
    (trade,) = run_backtest(daily, config, intrabar=hourly).result.trades
    assert (trade.side, trade.entry_price) == ("long", 105.0)
    assert trade.entry_date == "2024-01-02T00:00:00Z"
    # Without the magnifier the bullish daily path visits its low first, so the short wins instead.
    (fallback,) = run_backtest(daily, config).result.trades
    assert (fallback.side, fallback.entry_price) == ("short", 95.0)

# ── Isolated leverage ────────────────────────────────────────────────────────

@pytest.mark.parametrize("leverage, pnl_pct", [(1.0, 5.0), (2.0, 10.0), (5.0, 25.0), (10.0, 50.0)])
@pytest.mark.parametrize("side", ["long", "short"])
def test_leverage_scales_pnl_on_both_sides(no_fees, side, leverage, pnl_pct):
    closes = (100.0, 105.0) if side == "long" else (100.0, 95.0)
    df = frame([(c, c, c, c) for c in closes],
               rsi_14=[20, 80] if side == "long" else [80, 20])
    config = StrategyConfig(
        direction=side,
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        leverage=leverage,
        exchange=no_fees,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # A 5% move on 10,000 of margin: the notional (and so the P&L) scales exactly with leverage.
    assert trade.side == side
    assert trade.pnl == pytest.approx(500.0 * leverage)
    assert trade.pnl_pct == pytest.approx(pnl_pct)
    assert out.result.final_balance == pytest.approx(10000.0 + 500.0 * leverage)
    assert out.result.liquidations == 0


def test_leveraged_fees_are_charged_on_the_full_notional():
    df = frame([(100, 100, 100, 100), (100, 100, 100, 100)], rsi_14=[20, 80])
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        leverage=5.0,
        exchange="binance",
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # 10,000 margin at 5x = 50,000 notional: 0.1% each way is 5x the unleveraged round trip.
    assert out.result.total_fees == 99.95
    assert trade.pnl == -99.95 and trade.pnl_pct == -1.0


# ── Liquidation ──────────────────────────────────────────────────────────────

def leveraged_config(no_fees, side, leverage, **kwargs):
    rules = {"short_rules": [rule("rsi", ">", 70, period=14)], "cover_rules": []} \
        if side == "short" else {"buy_rules": [rule("rsi", "<", 30, period=14)], "sell_rules": []}
    return StrategyConfig(direction=side, leverage=leverage, exchange=no_fees, **rules, **kwargs)


def test_long_liquidation_loses_exactly_the_allocated_margin(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 100, 70, 75)])
    config = leveraged_config(no_fees, "long", 5.0, position_size_pct=50.0)
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # 5x long from 100 is liquidated at 100 * (1 - 0.995 / 5) = 80.10.
    assert (trade.exit_price, trade.exit_reason) == (80.1, "liquidation")
    assert trade.pnl == -5000.0 and trade.pnl_pct == -100.0
    # Only the allocated half was at risk; the rest of the balance is untouched.
    assert out.result.final_balance == 5000.0
    assert out.result.liquidations == 1 and out.equity[1] == 5000.0


def test_short_liquidation_loses_exactly_the_allocated_margin(no_fees):
    df = short_then_hold([(100, 100, 100, 100), (100, 130, 100, 125)])
    config = leveraged_config(no_fees, "short", 5.0, position_size_pct=50.0)
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    # 5x short from 100 is liquidated at 100 * (1 + 0.995 / 5) = 119.90.
    assert (trade.exit_price, trade.exit_reason) == (119.9, "liquidation")
    assert trade.pnl == -5000.0 and trade.pnl_pct == -100.0
    assert out.result.final_balance == 5000.0
    assert out.result.liquidations == 1


@pytest.mark.parametrize("stop_loss_pct, price, reason", [
    (20.0, 90.05, "liquidation"),  # the stop sits at 80, past the liquidation level
    (5.0, 95.0, "stop_loss"),      # the stop sits at 95, tighter than the liquidation level
])
def test_liquidation_only_loses_to_a_tighter_stop(no_fees, stop_loss_pct, price, reason):
    df = buy_then_hold([(100, 100, 100, 100), (100, 100, 70, 75)])
    config = leveraged_config(no_fees, "long", 10.0, stop_loss_pct=stop_loss_pct)
    (trade,) = run_backtest(df, config).result.trades
    assert (trade.exit_price, trade.exit_reason) == (pytest.approx(price), reason)


def test_a_gap_through_the_liquidation_level_beats_a_tighter_stop(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (85, 86, 84, 85)])
    config = leveraged_config(no_fees, "long", 10.0, stop_loss_pct=5.0)
    (trade,) = run_backtest(df, config).result.trades
    # The candle opened below the 90.05 liquidation level, so the 95 stop never got to fill.
    assert (trade.exit_price, trade.exit_reason) == (85.0, "liquidation")
    assert trade.pnl_pct == -100.0


def test_nothing_can_be_opened_after_a_full_liquidation(no_fees):
    df = frame([(100, 100, 100, 100), (100, 100, 70, 75), (75, 80, 75, 80)], rsi_14=[20, 20, 20])
    out = run_backtest(df, leveraged_config(no_fees, "long", 5.0))
    # The whole balance was allocated, so the liquidation leaves nothing to trade with.
    assert out.result.total_trades == 1 and out.result.liquidations == 1
    assert out.result.final_balance == 0.0
    assert list(out.equity[1:]) == [0.0, 0.0]


def test_unleveraged_positions_are_never_liquidated(no_fees):
    df = buy_then_hold([(100, 100, 100, 100), (100, 100, 1, 2)])
    out = run_backtest(df, leveraged_config(no_fees, "long", 1.0))
    (trade,) = out.result.trades
    assert trade.exit_reason == "end_of_data" and out.result.liquidations == 0


# ── Event & calendar timeframes (pure + hybrid with technicals) ──────────────

def test_btc_halving_cycle_longs_pre_halving_flips_short_at_1y_and_covers_at_2y(no_fees):
    """Exact BTC halving cycle strategy across the 2020 and 2024 halvings."""
    from app.services.indicators import compute_indicators

    dates = pd.date_range("2019-06-01", "2026-06-01", freq="1D", tz="UTC")
    # Synthetic cycle: price rises into halving+1y, falls during halving+1y..+2y.
    halv_days = (dates - pd.Timestamp("2020-05-11", tz="UTC")).days
    prices = np.where(
        (dates >= pd.Timestamp("2019-11-13", tz="UTC")) & (dates <= pd.Timestamp("2021-05-12", tz="UTC")),
        100.0 + (dates - pd.Timestamp("2019-11-13", tz="UTC")).days * 0.5,
        np.where(
            (dates > pd.Timestamp("2021-05-12", tz="UTC")) & (dates <= pd.Timestamp("2022-05-12", tz="UTC")),
            373.0 - (dates - pd.Timestamp("2021-05-12", tz="UTC")).days * 0.4,
            np.where(
                (dates >= pd.Timestamp("2023-10-23", tz="UTC")) & (dates <= pd.Timestamp("2025-04-21", tz="UTC")),
                200.0 + (dates - pd.Timestamp("2023-10-23", tz="UTC")).days * 0.5,
                np.where(
                    (dates > pd.Timestamp("2025-04-21", tz="UTC")) & (dates <= pd.Timestamp("2026-04-21", tz="UTC")),
                    473.0 - (dates - pd.Timestamp("2025-04-21", tz="UTC")).days * 0.4,
                    200.0,
                ),
            ),
        ),
    )
    del halv_days
    df = pd.DataFrame({
        "timestamp": dates,
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": np.full(len(dates), 100.0),
    })
    config = StrategyConfig(
        direction="both",
        timeframe="1d",
        buy_rules=[rule("halving_days", ">", -180), rule("halving_days", "<", 365)],
        buy_logic="and",
        sell_rules=[rule("halving_days", ">", 365)],
        short_rules=[rule("halving_days", ">", 365), rule("halving_days", "<", 730)],
        short_logic="and",
        cover_rules=[rule("halving_days", ">", 730), rule("halving_days", "<", 365)],
        cover_logic="or",
        exchange=no_fees,
    )
    all_rules = config.buy_rules + config.sell_rules + config.short_rules + config.cover_rules
    df = compute_indicators(df, all_rules)
    result = run_backtest(df, config).result

    assert [(t.side, t.entry_date[:10], t.exit_date[:10], t.exit_reason) for t in result.trades] == [
        ("long", "2019-11-14", "2021-05-12", "sell_rule"),
        ("short", "2021-05-12", "2022-05-12", "cover_rule"),
        ("long", "2023-10-24", "2025-04-21", "sell_rule"),
        ("short", "2025-04-21", "2026-04-21", "cover_rule"),
    ]
    assert result.win_rate == 100.0
    assert (result.long_trades, result.short_trades) == (2, 2)


def test_hybrid_technical_and_event_timeframe_strategy(no_fees):
    """Technical indicators (EMA) and event timeframes (halving_days + month_of_year) compose cleanly."""
    from app.services.indicators import compute_indicators

    # Spanning 2023-09-01 (halving_days=-232, outside bull window) through 2023-11-30 (inside bull window, Oct/Nov)
    dates = pd.date_range("2023-09-01", "2023-11-30", freq="1D", tz="UTC")
    prices = np.linspace(100.0, 160.0, len(dates))  # steadily rising, so close > ema_10 throughout
    df = pd.DataFrame({
        "timestamp": dates,
        "open": prices, "high": prices, "low": prices, "close": prices,
        "volume": np.full(len(dates), 100.0),
    })
    config = StrategyConfig(
        direction="long",
        timeframe="1d",
        buy_rules=[rule("price", ">", "ema_10")],
        sell_rules=[rule("month_of_year", ">", 10)],  # exit when November starts
        filters=[
            rule("halving_days", ">", -180),
            rule("halving_days", "<", 365),
            rule("month_of_year", "<", 11),           # only enter during October (or earlier)
        ],
        exchange=no_fees,
    )
    df = compute_indicators(df, config.buy_rules + config.sell_rules + config.filters)
    trades = run_backtest(df, config).result.trades
    # Technical buy_rule holds every day, so entry is gated until halving_days=-179 (2023-10-24),
    # and calendar exit closes on the first day of November (2023-11-01).
    assert [(t.side, t.entry_date[:10], t.exit_date[:10], t.exit_reason) for t in trades] == [
        ("long", "2023-10-24", "2023-11-01", "sell_rule"),
    ]


# ── Trade trigger details (chart hover explanations) ─────────────────────────

def test_trade_trigger_details_pinpoint_or_rules_filters_and_stops(no_fees):
    """Under OR exit logic only the rule that actually fired is named; stops report levels."""
    df = frame(
        [
            (100, 100, 100, 100),  # 0: enters long on RSI < 30 with price > ema_50 filter
            (100, 100, 100, 100),  # 1: exits via MACD < 0 (RSI is still 50, not > 70!)
            (100, 100, 100, 100),  # 2: re-enters long
            (100, 100, 90, 92),    # 3: hits 5% stop loss @ 95
        ],
        rsi_14=[25.0, 50.0, 22.0, 50.0],
        ema_50=[90.0, 90.0, 90.0, 90.0],
        macd=[1.0, -2.5, 1.0, 1.0],
    )
    config = StrategyConfig(
        direction="long",
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14), rule("macd", "<", 0)],
        sell_logic="or",
        filters=[rule("price", ">", "ema_50")],
        stop_loss_pct=5.0,
        exchange=no_fees,
    )
    t1, t2 = run_backtest(df, config).result.trades

    assert t1.entry_reason == "buy_rule"
    assert "RSI(14) (25.0) < 30" in t1.entry_detail
    assert "Filter: Price ($100.00) > EMA(50) ($90.00)" in t1.entry_detail
    # Only the MACD rule fired on candle 1 — RSI > 70 must not appear in exit_detail.
    assert t1.exit_reason == "sell_rule"
    assert "MACD (-2.50) < 0" in t1.exit_detail
    assert "RSI" not in t1.exit_detail

    assert t2.exit_reason == "stop_loss"
    assert "Stop loss (-5% from $100.00 → $95.00)" == t2.exit_detail


def test_trade_trigger_details_cover_reversals_trailing_stops_and_liquidation(no_fees):
    """Opposite-entry reversals, trailing stops, and liquidations all record clear explanations."""
    # 1. Reversal without exit rules
    df_rev = frame([(100, 100, 100, 100)] * 3, rsi_14=[20.0, 80.0, 50.0])
    cfg_rev = StrategyConfig(
        direction="both",
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[],
        exchange=no_fees,
    )
    t_long, t_short = run_backtest(df_rev, cfg_rev).result.trades
    assert t_long.exit_detail.startswith("Reversed to Short:")
    assert "RSI(14) (80.0) > 70" in t_long.exit_detail
    assert t_short.entry_reason == "short_rule"
    assert "RSI(14) (80.0) > 70" in t_short.entry_detail
    assert t_short.exit_detail == "Closed at end of backtest period"

    # 2. Percentage trailing stop reports peak watermark and trigger price
    df_trail = buy_then_hold([(100, 100, 100, 100), (100, 120, 105, 106)])
    cfg_trail = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        trailing_stop_pct=10.0,
        exchange=no_fees,
    )
    (t_trail,) = run_backtest(df_trail, cfg_trail).result.trades
    assert t_trail.exit_reason == "trailing_stop"
    assert "Trailing stop (-10% from peak $120.00 → $108.00)" == t_trail.exit_detail

    # 3. Liquidation reports leverage and liq price
    df_liq = buy_then_hold([(100, 100, 100, 100), (100, 100, 70, 75)])
    (t_liq,) = run_backtest(df_liq, leveraged_config(no_fees, "long", 5.0)).result.trades
    assert t_liq.exit_reason == "liquidation"
    assert "5× leverage" in t_liq.exit_detail and "$80.10" in t_liq.exit_detail


# ── Engine v5: simulated slippage ────────────────────────────────────────────

def flat_frame(rows, start="2024-01-01", freq="1h", **columns):
    """``frame()`` with a configurable start and spacing, for funding-boundary arithmetic."""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], dtype=float)
    df.insert(0, "timestamp", pd.date_range(start, periods=len(rows), freq=freq, tz="UTC"))
    df["volume"] = 1.0
    for name, values in columns.items():
        df[name] = np.asarray(values, dtype=float)
    return df


def test_slippage_moves_a_long_against_the_trader(no_fees):
    """Buys fill above the close, sells below it; the gap is reported as total_slippage."""
    df = flat_frame([(100, 100, 100, 100), (110, 110, 110, 110), (130, 130, 130, 130)])
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 105)],
        sell_rules=[rule("price", ">", 125)],
        exchange=no_fees,
        slippage_pct=1.0,
        initial_balance=10000.0,
        cooldown_candles=1,  # the entry rule still holds at the exit, so block the re-entry
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    assert trade.entry_price == 111.1   # 110 * 1.01
    assert trade.exit_price == 128.7    # 130 * 0.99
    qty = 10000.0 / 111.1
    assert out.result.total_slippage == round((1.1 + 1.3) * qty, 2)
    assert out.result.final_balance == round(qty * 128.7, 2)


def test_slippage_moves_a_short_against_the_trader(no_fees):
    """A short sells low on the way in and buys high on the way out."""
    df = flat_frame([(100, 100, 100, 100), (90, 90, 90, 90), (70, 70, 70, 70)])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", "<", 95)],
        cover_rules=[rule("price", "<", 75)],
        exchange=no_fees,
        slippage_pct=1.0,
        initial_balance=10000.0,
        cooldown_candles=1,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    assert trade.side == "short"
    assert trade.entry_price == 89.1   # 90 * 0.99
    assert trade.exit_price == 70.7    # 70 * 1.01
    qty = 10000.0 / 89.1
    assert out.result.total_slippage == round((0.9 + 0.7) * qty, 2)


def test_zero_slippage_is_identical_to_the_v4_engine(no_fees):
    """The default must not perturb a single number: fills land exactly on the printed price."""
    df = flat_frame([(100, 100, 100, 100), (110, 115, 105, 110), (130, 130, 130, 130)])
    kwargs = dict(
        buy_rules=[rule("price", ">", 105)],
        sell_rules=[rule("price", ">", 125)],
        exchange=no_fees,
        leverage=3.0,
        stop_loss_pct=50.0,
        initial_balance=10000.0,
        cooldown_candles=1,
    )
    implicit = run_backtest(df, StrategyConfig(**kwargs)).result          # field absent entirely
    explicit = run_backtest(df, StrategyConfig(**kwargs, slippage_pct=0.0)).result

    assert implicit.model_dump() == explicit.model_dump()
    assert implicit.total_slippage == 0.0
    (trade,) = implicit.trades
    assert (trade.entry_price, trade.exit_price) == (110.0, 130.0)


def test_slippage_is_not_charged_on_a_liquidation(no_fees):
    """The exchange closes a liquidated position itself; the trader's fill quality never applies."""
    df = flat_frame([(100, 100, 100, 100), (100, 100, 70, 75)])
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 99)],
        sell_rules=[],
        exchange=no_fees,
        leverage=5.0,
        slippage_pct=1.0,
        initial_balance=10000.0,
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    assert trade.exit_reason == "liquidation"
    # Only the entry slipped: 100 -> 101.
    qty = 10000.0 * 5.0 / 101.0
    assert out.result.total_slippage == round(1.0 * qty, 2)


# ── Engine v5: perpetual funding ─────────────────────────────────────────────

def funding_frame(hours=24, price=100.0, start="2024-01-01"):
    """A perfectly flat market, so every funding settlement marks at the same price."""
    return flat_frame([(price, price, price, price)] * hours, start=start)


def hold_forever(no_fees, **patch) -> StrategyConfig:
    """Open on the first candle's close and never exit on a rule."""
    return StrategyConfig(
        buy_rules=[rule("price", ">", 99)],
        sell_rules=[],
        exchange=no_fees,
        initial_balance=10000.0,
        **patch,
    )


def test_fixed_funding_is_paid_by_a_long(no_fees):
    """Entry at 01:00, held to 24:00: the 08:00, 16:00 and 24:00 settlements all apply."""
    out = run_backtest(funding_frame(), hold_forever(
        no_fees, funding_mode="fixed", funding_rate_8h=0.01,
    ))
    (trade,) = out.result.trades
    # qty 100 at a mark of 100 is $10,000 of notional; 0.01% of it, three times.
    assert trade.funding_pnl == -3.0
    assert out.result.total_funding == -3.0
    assert out.result.final_balance == round(10000.0 - 3.0, 2)


def test_fixed_funding_is_earned_by_a_short(no_fees):
    """A short is on the other side of the same payment."""
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("price", "<", 101)],
        cover_rules=[],
        exchange=no_fees,
        initial_balance=10000.0,
        funding_mode="fixed",
        funding_rate_8h=0.01,
    )
    out = run_backtest(funding_frame(), config)
    (trade,) = out.result.trades
    assert trade.side == "short" and trade.funding_pnl == 3.0
    assert out.result.total_funding == 3.0


def test_negative_fixed_funding_pays_the_long(no_fees):
    """In a bearish funding regime the sign flips and longs are paid to hold."""
    out = run_backtest(funding_frame(), hold_forever(
        no_fees, funding_mode="fixed", funding_rate_8h=-0.01,
    ))
    (trade,) = out.result.trades
    assert trade.funding_pnl == 3.0 and out.result.total_funding == 3.0


def test_funding_mode_off_books_nothing(no_fees):
    """``funding_rate_8h`` is meaningless unless a mode asks for it."""
    out = run_backtest(funding_frame(), hold_forever(no_fees, funding_rate_8h=0.5))
    (trade,) = out.result.trades
    assert trade.funding_pnl == 0.0 and out.result.total_funding == 0.0
    assert out.result.final_balance == 10000.0


def test_no_funding_on_a_close_filled_entry_bar(no_fees):
    """A position opened *at* a candle's close did not exist while that candle was printing.

    The 07:00-08:00 bar contains the 08:00 settlement at its very close, and the position opens at
    that same instant — so it owes nothing for it.
    """
    out = run_backtest(
        funding_frame(hours=2, start="2024-01-01T07:00:00Z"),
        hold_forever(no_fees, funding_mode="fixed", funding_rate_8h=0.01),
    )
    (trade,) = out.result.trades
    assert trade.entry_date == "2024-01-01T07:00:00Z"
    assert trade.funding_pnl == 0.0 and out.result.total_funding == 0.0


def test_historical_funding_replays_the_published_schedule(no_fees):
    """Only events strictly inside the hold window count, each at that segment's mark price."""
    times = np.array([
        _ms("2024-01-01T00:30:00Z"),   # before the entry fill at 01:00
        _ms("2024-01-01T05:00:00Z"),
        _ms("2024-01-01T12:00:00Z"),
        _ms("2024-01-02T06:00:00Z"),   # after the run ends at 24:00
    ], dtype=np.int64)
    rates = np.array([0.0050, 0.0002, -0.0001, 0.0050])

    out = run_backtest(
        funding_frame(),
        hold_forever(no_fees, funding_mode="historical"),
        funding_rates=(times, rates),
    )
    (trade,) = out.result.trades
    # $10,000 notional: -0.02% then +0.01% -> -2.0 + 1.0.
    assert trade.funding_pnl == -1.0
    assert out.result.total_funding == -1.0


def test_historical_funding_without_a_series_books_nothing(no_fees):
    """A coin whose perpetual did not exist yet degrades to "no funding", never to a crash."""
    empty = (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64))
    for rates in (None, empty):
        out = run_backtest(funding_frame(), hold_forever(no_fees, funding_mode="historical"),
                           funding_rates=rates)
        assert out.result.total_funding == 0.0
        assert out.result.final_balance == 10000.0


def test_funding_shows_up_in_the_equity_curve(no_fees):
    """Funding is settled before each mark-to-market, so the curve carries the cost of holding."""
    out = run_backtest(funding_frame(), hold_forever(
        no_fees, funding_mode="fixed", funding_rate_8h=0.01,
    ))
    # Settlements at 08:00, 16:00 and 24:00 land on the candles closing at those instants.
    assert out.equity[6] == pytest.approx(10000.0)     # candle 6 closes at 07:00
    assert out.equity[7] == pytest.approx(9999.0)      # candle 7 closes at 08:00
    assert out.equity[15] == pytest.approx(9998.0)     # candle 15 closes at 16:00
    assert out.equity[23] == pytest.approx(9997.0)


def _ms(iso: str) -> int:
    return int(pd.Timestamp(iso).value // 1_000_000)


# ── Engine v5: multi-timeframe rules ─────────────────────────────────────────

def mtf_rule(indicator, comparator, value, timeframe, period=None):
    return StrategyRule(
        indicator=indicator,
        params={"period": period} if period else {},
        comparator=comparator,
        value=value,
        delta_pct=0.0,
        timeframe=timeframe,
    )


def test_mtf_rule_fires_only_once_the_higher_timeframe_candle_closes(no_fees, monkeypatch):
    """A 4h strategy gated by a daily cross, with the whole MTF pipeline in the loop.

    Daily closes 100 -> 90 -> 200 -> 210 put the daily close above its own EMA(2) for the first
    time on day 2. Day 2 closes at 00:00 of day 3, which is the close of the 20:00-24:00 four hour
    candle (index 17) — so that is the first base candle allowed to act on it, and the entry fills
    at *its close*, never at an earlier wick inside day 2.
    """
    from app.services import indicators as ind

    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=4, freq="1D", tz="UTC"),
        "open": [100.0, 90.0, 200.0, 210.0], "high": [100.0, 90.0, 200.0, 210.0],
        "low": [100.0, 90.0, 200.0, 210.0], "close": [100.0, 90.0, 200.0, 210.0],
        "volume": [1.0] * 4,
    })
    monkeypatch.setattr(ind, "get_market_data", lambda *a, **k: daily.copy())

    n = 24
    base = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC"),
        "open": np.full(n, 50.0), "close": np.full(n, 50.0),
        # Wide wicks everywhere: an MTF rule must never fill against one of them.
        "high": np.full(n, 500.0), "low": np.full(n, 5.0),
        "volume": np.ones(n),
    })
    rules = [mtf_rule("price", "crosses_above", "ema_2", "1d", period=None)]
    df = ind.compute_mtf_indicators(base, rules, "BTC", "4h")
    assert {"close@1d", "ema_2@1d"} <= set(df.columns)

    config = StrategyConfig(
        buy_rules=rules, sell_rules=[], timeframe="4h", exchange=no_fees, initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades

    assert trade.entry_date == "2024-01-03T20:00:00Z"   # candle 17 opens here
    assert trade.entry_price == 50.0                    # its close, not the 500 high
    assert trade.entry_detail.startswith("[1D] ")


def test_mtf_rule_reads_the_higher_timeframe_on_both_sides(no_fees):
    """``[1D] EMA(50) > EMA(200)`` compares two daily series, not a daily one against a 4h one."""
    n = 6
    df = flat_frame(
        [(100, 100, 100, 100)] * n,
        freq="4h",
        **{
            "ema_50@1d": [np.nan, 10.0, 10.0, 30.0, 30.0, 30.0],
            "ema_200@1d": [np.nan, 20.0, 20.0, 20.0, 20.0, 20.0],
        },
    )
    config = StrategyConfig(
        buy_rules=[mtf_rule("ema", ">", "ema_200", "1d", period=50)],
        sell_rules=[],
        timeframe="4h",
        exchange=no_fees,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    # Candles 1-2 read 10 < 20 and stay flat; candle 3 is the first where 30 > 20.
    assert trade.entry_date == "2024-01-01T12:00:00Z"


def test_an_mtf_price_rule_never_fills_intrabar(no_fees):
    """A daily level is only published at the daily close, so no base-bar wick may fill against it."""
    df = flat_frame(
        [(100, 100, 100, 100), (100, 900, 10, 100), (100, 900, 10, 100), (100, 900, 10, 100)],
        freq="4h",
        **{"close@1d": [np.nan, 100.0, 100.0, 100.0], "ema_2@1d": [np.nan, 150.0, 90.0, 90.0]},
    )
    config = StrategyConfig(
        buy_rules=[mtf_rule("price", "crosses_above", "ema_2", "1d")],
        sell_rules=[],
        timeframe="4h",
        exchange=no_fees,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    # The daily close crosses its daily EMA at candle 2 (100 > 90, having been 100 < 150).
    assert trade.entry_date == "2024-01-01T08:00:00Z"
    assert trade.entry_price == 100.0  # the base candle's close, not the 900 high


# ── Funding on candle-close exits ────────────────────────────────────────────

def test_a_candle_close_exit_still_owes_the_exit_candle_s_funding(no_fees):
    """``exit_date`` names the exit candle by its *open*, but the bar was held to its close.

    Day 0's close opens the position (which owes nothing for day 0) and day 1's close exits it, so
    day 1's three UTC settlements — 08:00, 16:00 and 24:00 — are all owed.
    """
    df = flat_frame([(100, 100, 100, 100)] * 2, freq="1D")
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 99)],
        sell_rules=[rule("price", ">", 99)],
        exchange=no_fees,
        initial_balance=10000.0,
        funding_mode="fixed",
        funding_rate_8h=0.01,
        cooldown_candles=1,  # the entry rule still holds at the exit, so block the re-entry
    )
    out = run_backtest(df, config)
    (trade,) = out.result.trades
    assert (trade.entry_date, trade.exit_date) == ("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    # $10,000 of notional, 0.01% three times over.
    assert trade.funding_pnl == -3.0
    assert out.result.total_funding == -3.0


def test_a_close_to_close_reversal_charges_funding_to_the_closing_side_only(no_fees):
    """The long held day 1 and pays for it; the short opened at its close and owes nothing."""
    df = flat_frame([(100, 100, 100, 100)] * 2, freq="1D", rsi_14=[50.0, 80.0])
    config = StrategyConfig(
        direction="both",
        buy_rules=[rule("rsi", "<", 60, period=14)],
        sell_rules=[],
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[],
        exchange=no_fees,
        initial_balance=10000.0,
        funding_mode="fixed",
        funding_rate_8h=0.01,
    )
    out = run_backtest(df, config)
    closing, opened = out.result.trades
    assert closing.side == "long" and closing.funding_pnl == -3.0
    assert opened.side == "short" and opened.funding_pnl == 0.0
    assert out.result.total_funding == -3.0


# ── Portfolio quant analytics ────────────────────────────────────────────────

def test_sortino_only_penalises_downside_deviation(no_fees):
    """Sharpe punishes the big up-days too; Sortino measures only what actually lost money."""
    prices = [100.0, 110.0, 108.0, 130.0, 128.0, 160.0]
    out = run_backtest(flat_frame([(p, p, p, p) for p in prices], freq="1D"),
                       hold_forever(no_fees))

    returns = out.equity[1:] / out.equity[:-1] - 1.0
    downside_dev = np.sqrt(np.mean(np.minimum(0.0, returns) ** 2))
    expected = float(returns.mean() / downside_dev * np.sqrt(365.0))
    assert out.result.sortino_ratio == pytest.approx(round(expected, 2), abs=0.01)
    assert out.result.sortino_ratio > out.result.sharpe_ratio


def test_sortino_is_undefined_without_a_single_losing_candle(no_fees):
    """No downside at all means no downside deviation to divide by."""
    out = run_backtest(flat_frame([(p, p, p, p) for p in (100.0, 110.0, 120.0, 130.0)], freq="1D"),
                       hold_forever(no_fees))
    assert out.result.sortino_ratio is None
    assert out.result.sharpe_ratio is not None


def test_cagr_and_calmar_over_a_full_year(no_fees):
    """A span of exactly 365 days annualises to the run's own return, and Calmar divides by maxDD."""
    prices = [100.0] * 366
    prices[100] = 80.0   # a 20% dip in the equity curve while the position is held
    prices[-1] = 150.0   # +50% by the final close
    result = run_backtest(flat_frame([(p, p, p, p) for p in prices], freq="1D"),
                          hold_forever(no_fees)).result

    assert result.roi_pct == 50.0
    assert result.max_drawdown == 20.0
    assert result.cagr_pct == pytest.approx(result.roi_pct, abs=0.01)
    assert result.calmar_ratio == 2.5


def test_cagr_needs_at_least_thirty_days_of_history(no_fees):
    """Annualising a single day of trading says nothing about a year, so it says nothing at all."""
    result = run_backtest(funding_frame(), hold_forever(no_fees)).result
    assert result.cagr_pct is None
    assert result.calmar_ratio is None


def test_trade_aggregates_report_wins_losses_streaks_and_excursions(no_fees):
    """Six round trips of +10, +20, -5, -10, -20 and 0% exercise every trade-level aggregate."""
    prices = [100, 110, 100, 120, 100, 95, 100, 90, 100, 80, 100, 100]
    df = frame([(p, p, p, p) for p in prices], rsi_14=[20, 80] * 6)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        exchange=no_fees,
        initial_balance=10000.0,
    )
    result = run_backtest(df, config).result

    assert [t.pnl_pct for t in result.trades] == [10.0, 20.0, -5.0, -10.0, -20.0, 0.0]
    assert result.avg_win_pct == 15.0           # (10 + 20) / 2
    assert result.avg_loss_pct == -11.67        # (-5 - 10 - 20) / 3
    assert result.best_trade_pct == 20.0
    assert result.worst_trade_pct == -20.0
    assert result.expectancy_pct == -0.83       # -5 / 6
    # The flat trade breaks both runs, so the losing streak stops at three.
    assert (result.max_consecutive_wins, result.max_consecutive_losses) == (2, 3)
    assert result.avg_trade_duration_hours == 1.0
    assert result.avg_mfe_pct == 5.0            # (10 + 20) / 6
    assert result.avg_mae_pct == -5.83          # (-5 - 10 - 20) / 6


def test_monthly_returns_compound_across_month_and_year_boundaries(no_fees):
    """Each month starts from the previous month's close, so the chain reproduces the run."""
    prices = [100.0] * 62
    prices[1] = 110.0    # 2023-12-31
    prices[32] = 121.0   # 2024-01-31
    prices[61] = 108.9   # 2024-02-29
    result = run_backtest(
        flat_frame([(p, p, p, p) for p in prices], start="2023-12-30", freq="1D"),
        hold_forever(no_fees),
    ).result

    assert [(m.year, m.month, m.return_pct) for m in result.monthly_returns] == [
        (2023, 12, 10.0), (2024, 1, 10.0), (2024, 2, -10.0),
    ]
    compounded = 1.0
    for month in result.monthly_returns:
        compounded *= 1.0 + month.return_pct / 100.0
    assert (compounded - 1.0) * 100.0 == pytest.approx(result.roi_pct, abs=0.01)


# ── Per-trade MAE / MFE ──────────────────────────────────────────────────────

def test_mae_and_mfe_track_the_wicks_of_a_long(no_fees):
    """Entered at 100, wicked up to 130 and down to 85, exited at 110."""
    df = frame([(100, 100, 100, 100), (100, 130, 85, 110)], rsi_14=[20, 80])

    def config(**patch):
        return StrategyConfig(
            buy_rules=[rule("rsi", "<", 30, period=14)],
            sell_rules=[rule("rsi", ">", 70, period=14)],
            exchange=no_fees,
            initial_balance=10000.0,
            **patch,
        )

    (trade,) = run_backtest(df, config()).result.trades
    assert (trade.mfe_pct, trade.mae_pct) == (30.0, -15.0)
    assert trade.mae_pct <= trade.pnl_pct <= trade.mfe_pct
    assert trade.duration_hours == 1.0

    # Leverage scales both excursions, exactly like it scales the realised return.
    (lev,) = run_backtest(df, config(leverage=2.0)).result.trades
    assert (lev.mfe_pct, lev.mae_pct) == (60.0, -30.0)


def test_mae_and_mfe_mirror_for_a_short(no_fees):
    """A short's favourable direction is down, so the 85 low is its MFE and the 130 high its MAE."""
    df = frame([(100, 100, 100, 100), (100, 130, 85, 90)], rsi_14=[80, 20])
    config = StrategyConfig(
        direction="short",
        short_rules=[rule("rsi", ">", 70, period=14)],
        cover_rules=[rule("rsi", "<", 30, period=14)],
        exchange=no_fees,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert trade.side == "short"
    assert (trade.mfe_pct, trade.mae_pct) == (15.0, -30.0)
    assert trade.mae_pct <= trade.pnl_pct <= trade.mfe_pct


def test_an_intrabar_entry_never_inherits_the_wick_that_printed_before_it(no_fees):
    """Zero lookahead: the 70 low printed before the resting order filled at 105."""
    df = flat_frame([(100, 100, 100, 100), (100, 120, 70, 110)])
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", 105)],
        sell_rules=[],
        exchange=no_fees,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert trade.entry_price == 105.0
    assert trade.mae_pct == 0.0     # nothing printed against it after the fill
    assert trade.mfe_pct == 14.29   # the 120 high, measured from 105


def test_adverse_excursion_stops_at_the_level_the_stop_filled_at(no_fees):
    """A wick below the stop fill printed when the position no longer existed."""
    df = flat_frame([(100, 100, 100, 100), (100, 100, 60, 70)])
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 99)],
        sell_rules=[],
        stop_loss_pct=10.0,
        exchange=no_fees,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert trade.exit_reason == "stop_loss" and trade.exit_price == 90.0
    assert trade.mae_pct == -10.0   # the stop fill, never the 60 low


def test_a_liquidated_trade_reports_a_total_adverse_excursion(no_fees):
    """Isolated margin is gone in full, whatever level the exchange closed the position at."""
    df = flat_frame([(100, 100, 100, 100), (100, 100, 70, 75)])
    config = StrategyConfig(
        buy_rules=[rule("price", ">", 99)],
        sell_rules=[],
        exchange=no_fees,
        leverage=5.0,
        initial_balance=10000.0,
    )
    (trade,) = run_backtest(df, config).result.trades
    assert trade.exit_reason == "liquidation"
    assert trade.mae_pct == -100.0 and trade.pnl_pct == -100.0


def test_excursions_always_bracket_the_realised_return(no_fees):
    """``mae_pct <= pnl_pct <= mfe_pct`` holds on every trade of a real run, fees aside."""
    df = add_rsi(make_test_df(), 14)
    config = StrategyConfig(
        buy_rules=[rule("rsi", "<", 45, period=14)],
        sell_rules=[rule("rsi", ">", 55, period=14)],
        exchange=no_fees,
    )
    result = run_backtest(df, config).result
    assert result.total_trades > 0
    for trade in result.trades:
        assert trade.mae_pct <= trade.pnl_pct <= trade.mfe_pct
        assert trade.duration_hours >= 0.0


# ── Engine v6 execution: confirm_bars, ATR SL/TP, time_stop_candles ──────────

def test_confirm_bars_requires_consecutive_true_candles(no_fees):
    """A 2-bar RSI dip must be ignored when confirm_bars=3; a 3-bar dip enters on the 3rd bar."""
    df = frame(
        [(100, 101, 99, 100)] * 8,
        rsi_14=[50, 25, 25, 50, 25, 25, 25, 80],
    )
    cfg = StrategyConfig(
        buy_rules=[StrategyRule(indicator="rsi", params={"period": 14}, comparator="<",
                                value=30, confirm_bars=3)],
        sell_rules=[rule("rsi", ">", 70, period=14)],
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, cfg).result.trades
    # Candles 1-2 only held for 2 bars; candles 4-5-6 held for 3 bars -> entry on candle 6!
    assert trade.entry_date == iso(df, 6)
    assert trade.exit_date == iso(df, 7)
    assert "×3 bars" in (trade.entry_detail or "")


def test_atr_stop_loss_and_take_profit_anchor_to_entry_atr(no_fees):
    """stop_loss_atr / take_profit_atr lock onto entry ATR and fire intrabar."""
    # Entry on candle 1 at close=100 with atr_14=5 -> 2×ATR SL = 90, 3×ATR TP = 115.
    df = frame(
        [
            (100, 101, 99, 100),   # 0
            (100, 101, 99, 100),   # 1: enters long at 100 (entry_atr = 5)
            (100, 105, 88, 95),    # 2: hits 90 SL even though atr_14 exploded to 20 on bar 2
        ],
        rsi_14=[50, 20, 50],
        atr_14=[5, 5, 20],
    )
    cfg = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        stop_loss_atr=2.0,
        take_profit_atr=3.0,
        trailing_stop_atr_period=14,
        exchange=no_fees,
    )
    out = run_backtest(df, cfg)
    (trade,) = out.result.trades
    assert trade.exit_reason == "stop_loss"
    assert trade.exit_price == pytest.approx(90.0)
    assert out.stop_loss_level[2] == pytest.approx(90.0)
    assert out.take_profit_level[2] == pytest.approx(115.0)

    # Now hit TP (115) instead of SL (90).
    df_tp = frame(
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),
            (100, 120, 95, 118),
        ],
        rsi_14=[50, 20, 50],
        atr_14=[5, 5, 20],
    )
    (trade_tp,) = run_backtest(df_tp, cfg).result.trades
    assert trade_tp.exit_reason == "take_profit"
    assert trade_tp.exit_price == pytest.approx(115.0)


def test_combined_pct_and_atr_stops_pick_tighter_sl_and_nearer_tp(no_fees):
    """When both % and ATR SL/TP are set, the tighter SL and nearer TP win."""
    df = frame(
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),   # entry at 100, ATR=2 -> 2×ATR SL = 96 (tighter than 10% = 90)
            (100, 101, 94, 95),
        ],
        rsi_14=[50, 20, 50],
        atr_14=[2, 2, 2],
    )
    cfg = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        stop_loss_pct=10.0,
        stop_loss_atr=2.0,
        trailing_stop_atr_period=14,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.exit_reason == "stop_loss"
    assert trade.exit_price == pytest.approx(96.0)


def test_time_stop_candles_exits_at_close_after_n_bars(no_fees):
    """A position held for time_stop_candles bars force-exits at candle close."""
    df = frame(
        [
            (100, 101, 99, 100),  # 0: entry
            (100, 101, 99, 101),  # 1: 1 bar held
            (101, 102, 100, 102), # 2: 2 bars held
            (102, 104, 101, 103), # 3: 3 bars held -> time_stop exit at close=103
            (103, 105, 102, 105), # 4: flat
        ],
        rsi_14=[20, 50, 50, 50, 50],
    )
    cfg = StrategyConfig(
        buy_rules=[rule("rsi", "<", 30, period=14)],
        sell_rules=[],
        time_stop_candles=3,
        exchange=no_fees,
    )
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.entry_date == iso(df, 0)
    assert trade.exit_date == iso(df, 3)
    assert trade.exit_price == pytest.approx(103.0)
    assert trade.exit_reason == "time_stop"
    assert "3 candles" in (trade.exit_detail or "")


# ── Missing prices (Milestone 4A) ────────────────────────────────────────────

NAN = float("nan")


def test_a_missing_close_is_not_a_phantom_drawdown(no_fees):
    """Regression: a NaN close marked the open position at zero (``_mtm_value`` floors at 0), so
    the equity curve showed a total loss for that candle and tripped the drawdown halt, which then
    settled the position at NaN for nothing."""
    df = frame([(100, 100, 100, 100), (101, 102, 100, 101), (NAN, NAN, NAN, NAN),
                (102, 103, 101, 102), (103, 104, 102, 103)],
               rsi_14=[20, 50, 50, 50, 50])
    config = StrategyConfig(buy_rules=[rule("rsi", "<", 30, period=14)], sell_rules=[],
                            max_drawdown_pct=15.0, exchange=no_fees)
    out = run_backtest(df, config)
    assert out.result.halted_by_drawdown is False
    assert out.equity[2] == out.equity[1]            # no new print: marked at the last close
    (trade,) = out.result.trades
    assert (trade.exit_reason, trade.exit_price) == ("end_of_data", 103.0)
    assert out.result.final_balance == 10300.0


def test_a_missing_last_close_settles_at_the_last_print(no_fees):
    """Regression: the end-of-data close used ``C[n-1]`` even when it was NaN, booking NaN fees
    and zero proceeds (the whole margin vanished)."""
    df = frame([(100, 100, 100, 100), (110, 110, 110, 110), (NAN, NAN, NAN, NAN)],
               rsi_14=[20, 50, 50])
    config = StrategyConfig(buy_rules=[rule("rsi", "<", 30, period=14)], sell_rules=[],
                            exchange="binance")
    result = run_backtest(df, config).result
    (trade,) = result.trades
    assert trade.exit_reason == "end_of_data" and trade.exit_price == 110.0
    assert trade.pnl > 0 and np.isfinite(result.total_fees) and np.isfinite(result.total_slippage)
    assert result.final_balance > 10_000


@pytest.mark.parametrize("closes, expected", [
    ([NAN, 100, 110, 120], 20.0),     # leading gap: from the first print
    ([100, 110, 120, NAN], 20.0),     # trailing gap: to the last print
    ([0.0, 100, 110, 125], 25.0),     # a zero first close used to raise ZeroDivisionError
    ([NAN, NAN, NAN, NAN], 0.0),      # nothing printed at all: no buy & hold to report
])
def test_buy_and_hold_uses_the_first_and_last_print(closes, expected):
    df = frame([(c, c, c, c) for c in closes], rsi_14=[50] * len(closes))
    config = StrategyConfig(buy_rules=[rule("rsi", "<", 30, period=14)], sell_rules=[])
    result = run_backtest(df, config).result
    assert result.buy_hold_roi_pct == expected
