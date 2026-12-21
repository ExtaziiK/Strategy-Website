import numpy as np
import pandas as pd
import pytest

from app.models import StrategyConfig, StrategyRule
from app.services import backtester
from app.services.backtester import run_backtest
from app.services.indicators import add_ema, add_macd, add_rsi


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
    df = frame(
        [
            (95, 96, 94, 95),        # 0: below the level, initialises state
            (96, 103, 95, 99),       # 1: high pierces 100 -> buy at the level
            (104, 106, 103, 105),    # 2: stays above
            (97, 98, 96, 97),        # 3: gaps below 100 -> sell at the open
            (97, 98, 96, 97),        # 4: below
            (101, 102, 100.5, 101.5),  # 5: gaps above -> buy at the open
        ],
        ema_3=[100] * 6,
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
    df = frame([(100, 100, 100, 100), (100, 100, 90, 92)], rsi_14=[20, 50], ema_3=[97, 97])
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
        [(95, 96, 94, 95), (98, 105, 90, 92)],
        ema_3=[100, 100],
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
    daily = pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=2, freq="1d", tz="UTC"),
        "open": [95.0, 98.0],
        "high": [96.0, 108.0],
        "low": [94.0, 96.0],
        "close": [95.0, 102.0],
        "volume": [1.0, 1.0],
        "ema_3": [100.0, 100.0],
    })
    hourly = pd.DataFrame({
        "timestamp": pd.to_datetime([
            "2024-01-02T03:00:00Z",
            "2024-01-02T09:00:00Z",
            "2024-01-02T15:00:00Z",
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
    assert trade.entry_date == "2024-01-02T03:00:00Z" and trade.entry_price == 100.0
    assert trade.exit_date == "2024-01-02T15:00:00Z" and trade.exit_price == pytest.approx(103.68)
    assert trade.exit_reason == "trailing_stop"


def test_trailing_stop_exit_does_not_phantom_reenter_above_threshold(no_fees):
    """After a trailing stop exits while price is still above EMA, crosses_above must wait for a real re-cross."""
    df = frame(
        [
            (95, 96, 94, 95),        # 0: below 100
            (98, 102, 98, 101),      # 1: crosses above 100 -> buy at 100
            (101, 120, 101, 119),    # 2: rallies to 120 (5% trail = 114)
            (119, 119, 113, 115),    # 3: hits trailing stop at 114; still well above 100!
            (115, 118, 114, 117),    # 4: stays above 100 -> MUST NOT buy
            (117, 117, 95, 96),      # 5: drops below 100 -> resets state to False
            (96, 103, 96, 102),      # 6: genuinely crosses above 100 again -> buy at 100
        ],
        ema_3=[100] * 7,
    )
    config = StrategyConfig(
        buy_rules=[rule("price", "crosses_above", "ema_3")],
        sell_rules=[],
        trailing_stop_pct=5.0,
        exchange=no_fees,
    )
    trades = run_backtest(df, config).result.trades
    assert [(t.entry_date, t.entry_price, t.exit_date, t.exit_price, t.exit_reason) for t in trades] == [
        (iso(df, 1), 100.0, iso(df, 3), 114.0, "trailing_stop"),
        (iso(df, 6), 100.0, iso(df, 6), 102.0, "end_of_data"),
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
