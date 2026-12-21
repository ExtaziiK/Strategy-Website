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
