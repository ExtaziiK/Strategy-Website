"""Engine v7 live-bot parity: dynamic sizing, partial take profit, the loss-streak pause and the
per-bot runtime state that carries them across ticks, restarts and storage backends.

Like ``test_bots``, nothing here reaches a real venue: the Hyperliquid SDK, the public price feed
and the candle loaders are deterministic fakes.
"""
import math
import re
import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services import bot_monitor, bot_runner, bot_store, hyperliquid_client
from app.services.backtester import run_backtest
from app.services.bot_runner import EngineState, engine_state_of
from app.services.bot_store import BotStore
from app.services.hyperliquid_client import TAKER_FEE_RATE, plan_partial_close
from app.services.live_signals import (
    effective_size_pct,
    evaluate_live_signal,
    loss_pause_remaining,
    partial_tp_price,
    realized_volatility_pct,
)
from app.tests.conftest import FakeSupabase
from app.tests.test_bots import (
    AUTH,
    HOUR_MS,
    LONG_CLOSES,
    SECRET,
    SHORT_CLOSES,
    TEST_ACCOUNT,
    TEST_KEY,
    FakeExchange,
    FakeInfo,
    candle_ms,
    candles,
    config,
    fill,
    last_ms,
    rule,
)

# LONG_CLOSES / SHORT_CLOSES plus a few more bars on the same side of the rule, so a test can
# tick on candle 300 and beyond.
LONG_RUN = LONG_CLOSES + [90.0] * 11
SHORT_RUN = SHORT_CLOSES + [200.0] * 11

V7_CONFIG_KEYS = (
    "sizing_mode", "target_vol_pct", "vol_lookback_bars", "risk_per_trade_pct",
    "partial_tp_pct", "partial_tp_size_pct", "partial_tp_move_sl_to_be",
    "max_consecutive_losses_pause", "loss_pause_candles",
)


# ── Fixtures & helpers ───────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setattr(settings, "bot_api_secret", SECRET)
    return SECRET


@pytest.fixture
def store():
    return bot_store.get_store()


@pytest.fixture
def fake_price(monkeypatch):
    """Pin the paper broker's live price; tests move the market through the returned dict."""
    state = {"price": 90.0}
    monkeypatch.setattr(hyperliquid_client, "get_btc_mid_price",
                        lambda network="mainnet": state["price"])
    return state


@pytest.fixture
def fake_candles(monkeypatch):
    state = {"df": candles(LONG_RUN)}
    monkeypatch.setattr(
        bot_runner, "get_btc_data",
        lambda timeframe="1h", lookback_days=365, start_date=None, end_date=None: state["df"],
    )
    return state


@pytest.fixture
def api(client, secret, fake_db, fake_price, fake_candles):
    return client


class Venue(FakeInfo):
    """A FakeInfo whose BTC mid price the test can move."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mid = 50_000.0

    def all_mids(self):
        return {"BTC": str(self.mid)}


@pytest.fixture
def venue(monkeypatch):
    """Mocked Hyperliquid SDK plus a configured testnet wallet."""
    info, exchange = Venue(), FakeExchange()
    monkeypatch.setattr(hyperliquid_client, "Info", lambda *a, **k: info)
    monkeypatch.setattr(hyperliquid_client, "Exchange", lambda *a, **k: exchange)
    monkeypatch.setattr(settings, "hyperliquid_testnet_account_address", TEST_ACCOUNT)
    monkeypatch.setattr(settings, "hyperliquid_testnet_api_private_key", TEST_KEY)
    return info, exchange


@pytest.fixture
def monitor_market(monkeypatch, fake_candles, fake_price):
    """Serve the runner's candles and live price to the monitor too."""
    monkeypatch.setattr(
        bot_monitor, "get_btc_data",
        lambda timeframe="1h", lookback_days=365, start_date=None, end_date=None: fake_candles["df"],
    )
    monkeypatch.setattr(bot_monitor, "get_intrabar_data", lambda *a, **k: None)
    monkeypatch.setattr(bot_monitor, "get_btc_mid_price",
                        lambda network="mainnet": fake_price["price"])
    return fake_candles


def paper_bot(api, store, df, *, capital=1000.0, leverage=1.0, **cfg) -> str:
    """A running paper bot whose last evaluated candle is 298, so candle 299 is its first signal."""
    cfg.setdefault("buy_rules", [rule(value=100.0)])
    resp = api.post("/bots/", headers=AUTH, json={
        "name": "v7", "capital_usd": capital, "leverage": leverage, "max_position_usd": 1_000_000.0,
        "max_daily_loss_pct": None, "strategy_config": config(**cfg).model_dump(),
        "auto_start": True,
    })
    assert resp.status_code == 200, resp.text
    bot_id = resp.json()["id"]
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})
    return bot_id


def live_bot(api, **cfg) -> str:
    resp = api.post("/bots/", headers=AUTH, json={
        "name": "v7-live", "mode": "testnet", "capital_usd": 1000.0, "leverage": 1.0,
        "max_position_usd": 5000.0, "max_daily_loss_pct": None,
        "strategy_config": config(**cfg).model_dump(),
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def tick(store, bot_id, now_ms):
    return bot_runner.tick_bot_sync(bot_id, store, now_ms=now_ms)


def events_of(store, bot_id, kind):
    return [e for e in store.list_events(bot_id, limit=500) if e["kind"] == kind]


def flat_market():
    df = candles([100.0] * 300)
    return df, last_ms(df) + HOUR_MS


# ── Dynamic sizing: the signal ───────────────────────────────────────────────

@pytest.mark.parametrize("cfg, leverage, expected", [
    ({"risk_per_trade_pct": 1.0, "stop_loss_pct": 2.0}, 1.0, 50.0),
    ({"risk_per_trade_pct": 1.0, "stop_loss_pct": 2.0}, 2.0, 25.0),      # margin = notional / lev
    ({"risk_per_trade_pct": 5.0, "stop_loss_pct": 2.0}, 1.0, 100.0),     # capped at the size cap
    ({"risk_per_trade_pct": 5.0, "stop_loss_pct": 2.0, "position_size_pct": 40.0}, 1.0, 40.0),
    ({"risk_per_trade_pct": 0.01, "stop_loss_pct": 50.0}, 1.0, 1.0),     # floored at 1%
    ({"risk_per_trade_pct": 0.5, "stop_loss_pct": 4.0, "trailing_stop_pct": 1.0}, 1.0, 50.0),
    ({"risk_per_trade_pct": 1.0, "position_size_pct": 60.0}, 1.0, 60.0),  # no stop: falls back
])
def test_risk_per_trade_sizes_against_the_tightest_initial_stop(cfg, leverage, expected):
    strategy = config(sizing_mode="risk_per_trade", leverage=leverage, **cfg)
    assert effective_size_pct(strategy, "long", 100.0) == pytest.approx(expected)
    assert effective_size_pct(strategy, "short", 100.0) == pytest.approx(expected)


def test_live_signal_reports_the_allocation_on_entries_only():
    df = candles(LONG_RUN)
    now = last_ms(df) + HOUR_MS
    cfg = config(buy_rules=[rule(value=100.0)], sizing_mode="risk_per_trade",
                 risk_per_trade_pct=1.0, stop_loss_pct=2.0)
    opened = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now)
    assert opened.action == "open_long" and opened.effective_size_pct == pytest.approx(50.0)
    held = evaluate_live_signal(df, cfg, "long", 90.0, 90.0, None, now_ms=now)
    assert held.action == "hold" and held.effective_size_pct is None
    # fixed_pct reports position_size_pct exactly, as the backtester commits it.
    fixed = evaluate_live_signal(df, config(buy_rules=[rule(value=100.0)], position_size_pct=70.0),
                                 None, None, None, None, now_ms=now)
    assert fixed.effective_size_pct == pytest.approx(70.0)


def test_realised_volatility_is_the_backtesters_rolling_formula():
    df = candles(LONG_CLOSES[:250] + [150.0, 210.0, 190.0])
    closes = df["close"]
    log_ret = np.log(closes / closes.shift(1))
    expected = log_ret.rolling(20, min_periods=20).std(ddof=1).iloc[-1] * math.sqrt(365 * 24) * 100
    assert realized_volatility_pct(df, 20) == pytest.approx(expected, rel=1e-12)
    assert realized_volatility_pct(df.iloc[:20], 20) is None          # 19 returns: warming up
    broken = df.copy()
    broken.loc[broken.index[-3], "close"] = 0.0                        # no return across a zero
    assert realized_volatility_pct(broken, 20) is None


def _dip_closes():
    # Alternating closes keep the realised volatility well defined; only candle 250 dips below 995.
    return [1000.0 if k % 2 == 0 else 1010.0 for k in range(250)] + [990.0, 1000.0, 1005.0, 1010.0]


@pytest.mark.parametrize("sizing", [
    {"sizing_mode": "volatility_target", "target_vol_pct": 30.0, "vol_lookback_bars": 20},
    {"sizing_mode": "volatility_target", "target_vol_pct": 30.0, "vol_lookback_bars": 20,
     "leverage": 2.0},
    {"sizing_mode": "risk_per_trade", "risk_per_trade_pct": 1.0, "stop_loss_pct": 2.0},
])
def test_live_allocation_matches_the_backtester(sizing):
    """The % a live entry commits is exactly the share of the balance the backtest commits."""
    df = candles(_dip_closes())
    live_cfg = config(buy_rules=[rule(value=995.0)], initial_balance=100_000.0, **sizing)
    decision = evaluate_live_signal(df.iloc[:252], live_cfg, None, None, None, None,
                                    now_ms=candle_ms(df, 251))
    assert decision.action == "open_long"
    pct = decision.effective_size_pct
    assert 1.0 < pct < 100.0  # this fixture really scales, it does not just hit a clamp

    fixed = run_backtest(df, live_cfg.model_copy(update={"sizing_mode": "fixed_pct"})).result.trades
    sized = run_backtest(df, live_cfg).result.trades
    assert len(fixed) == len(sized) == 1
    # One trade, same prices: P&L is linear in the committed margin, fees included.
    assert sized[0].pnl / fixed[0].pnl == pytest.approx(pct / 100.0, rel=1e-4)


# ── Dynamic sizing: execution ────────────────────────────────────────────────

def test_paper_risk_per_trade_commits_the_sized_margin(api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, sizing_mode="risk_per_trade", risk_per_trade_pct=1.0,
                       stop_loss_pct=2.0)

    opened = tick(store, bot_id, candle_ms(df, 300))
    assert opened.decision.action == "open_long"
    assert opened.decision.effective_size_pct == pytest.approx(50.0)
    bot = store.get_bot(bot_id)
    assert bot["position_margin_usd"] == pytest.approx(500.0, abs=0.01)
    assert bot["paper_equity_usd"] == pytest.approx(500.0, abs=0.01)
    assert bot["engine_state"]["entry_size_pct"] == pytest.approx(50.0)
    (event,) = events_of(store, bot_id, "position_opened")
    assert event["data"]["effective_size_pct"] == pytest.approx(50.0)
    assert event["data"]["sizing_mode"] == "risk_per_trade"
    assert event["data"]["margin_usd"] == pytest.approx(500.0)

    # The stop costs about the 1% of capital the strategy risked, not 2%.
    fake_price["price"] = 88.0
    stopped = tick(store, bot_id, candle_ms(df, 300) + 60_000)
    assert stopped.decision.reason == "stop_loss"
    assert -12.5 < stopped.orders[0]["realized_pnl_usd"] < -10.0


def test_paper_volatility_target_commits_target_over_realised_vol(
        api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, sizing_mode="volatility_target", target_vol_pct=200.0,
                       vol_lookback_bars=20)

    opened = tick(store, bot_id, candle_ms(df, 300))
    expected = 200.0 / realized_volatility_pct(df.iloc[:300], 20) * 100.0
    assert 1.0 < expected < 100.0
    assert opened.decision.action == "open_long"
    assert opened.decision.effective_size_pct == pytest.approx(expected, abs=1e-4)
    assert store.get_bot(bot_id)["position_margin_usd"] == pytest.approx(
        1000.0 * expected / 100.0, abs=0.01)


def test_an_allocation_below_the_venue_minimum_skips_the_entry(
        api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    # 0.1% risk over a 2% stop is a 5% allocation: $5 of a $100 bot, under the $10 minimum.
    bot_id = paper_bot(api, store, df, capital=100.0, sizing_mode="risk_per_trade",
                       risk_per_trade_pct=0.1, stop_loss_pct=2.0)

    outcome = tick(store, bot_id, candle_ms(df, 300))
    assert outcome.decision.action == "open_long"
    assert outcome.decision.effective_size_pct == pytest.approx(5.0)
    assert outcome.orders == []
    bot = store.get_bot(bot_id)
    assert bot["position_side"] is None and bot["status"] == "running"
    assert bot["consecutive_errors"] == 0
    (skipped,) = events_of(store, bot_id, "entry_skipped")
    assert skipped["level"] == "warning"
    assert skipped["data"]["notional_usd"] == pytest.approx(5.0)


def test_live_entry_size_follows_the_risk_per_trade_allocation(api, store, venue, fake_candles):
    info, exchange = venue
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = live_bot(api, buy_rules=[rule(value=100.0)], sizing_mode="risk_per_trade",
                      risk_per_trade_pct=1.0, stop_loss_pct=2.0)
    store.update_bot(bot_id, {"last_candle_ms": candle_ms(df, 298)})
    exchange.open_response = fill(0.01, 50_000.0)

    opened = tick(store, bot_id, candle_ms(df, 300))
    assert opened.decision.action == "open_long"
    assert opened.decision.effective_size_pct == pytest.approx(50.0)
    market_open = next(c for c in exchange.calls if c[0] == "market_open")
    assert market_open[3] == pytest.approx(0.01)            # $500 of margin at 1x on a $50k mid
    (event,) = events_of(store, bot_id, "position_opened")
    assert event["data"]["margin_usd"] == pytest.approx(500.0)


# ── Partial take profit: the signal ──────────────────────────────────────────

@pytest.mark.parametrize("side, expected", [("long", 103.0), ("short", 97.0)])
def test_partial_tp_level_sits_strictly_before_the_full_target(side, expected):
    assert partial_tp_price(config(partial_tp_pct=3.0, take_profit_pct=10.0), side, 100.0) \
        == pytest.approx(expected)
    assert partial_tp_price(config(partial_tp_pct=3.0), side, 100.0) == pytest.approx(expected)
    # At or beyond the full take profit the partial can never fire, as in the backtester.
    assert partial_tp_price(config(partial_tp_pct=3.0, take_profit_pct=3.0), side, 100.0) is None
    assert partial_tp_price(config(partial_tp_pct=3.0, take_profit_pct=2.0), side, 100.0) is None
    assert partial_tp_price(config(), side, 100.0) is None


PTP = dict(direction="both", buy_rules=[rule(value=1.0)], partial_tp_pct=3.0,
           take_profit_pct=10.0, stop_loss_pct=5.0)


@pytest.mark.parametrize("side, hit, miss, beyond_tp, level", [
    ("long", 103.5, 102.9, 111.0, 103.0),
    ("short", 96.5, 97.1, 89.0, 97.0),
])
@pytest.mark.parametrize("evaluated", [False, True], ids=["new_candle", "same_candle"])
def test_partial_take_profit_fires_on_the_live_price(side, hit, miss, beyond_tp, level, evaluated):
    df, now = flat_market()
    args = (df, config(**PTP), side, 100.0, 100.0, last_ms(df) if evaluated else None)

    scaled = evaluate_live_signal(*args, live_price=hit, now_ms=now)
    assert scaled.action == f"scale_out_{side}" and scaled.reason == "partial_tp"
    assert scaled.scales_out and not scaled.closes_position and not scaled.opens_position
    assert scaled.partial_tp_price == pytest.approx(level)

    waiting = evaluate_live_signal(*args, live_price=miss, now_ms=now)
    assert waiting.action == "hold" and waiting.partial_tp_price == pytest.approx(level)

    # Taken once, it never fires again and is no longer reported as pending.
    taken = evaluate_live_signal(*args, live_price=hit, now_ms=now, partial_tp_taken=True)
    assert taken.action == "hold" and taken.partial_tp_taken is True
    assert taken.partial_tp_price is None

    # A full take profit reached on the same tick takes the whole position instead.
    full = evaluate_live_signal(*args, live_price=beyond_tp, now_ms=now)
    assert full.action == f"close_{side}" and full.reason == "take_profit"


@pytest.mark.parametrize("side, hit, dip, be_level", [
    ("long", 103.5, 100.4, 100.5),
    ("short", 96.5, 99.6, 99.5),
])
def test_partial_take_profit_moves_the_runner_stop_to_breakeven(side, hit, dip, be_level):
    df, now = flat_market()
    cfg = config(**PTP, partial_tp_move_sl_to_be=True, breakeven_offset_pct=0.5)

    scaled = evaluate_live_signal(df, cfg, side, 100.0, 100.0, None, live_price=hit, now_ms=now)
    assert scaled.action == f"scale_out_{side}"
    # The scale-out decision already describes the stop guarding the runner after the partial.
    assert scaled.breakeven_armed is True
    assert scaled.breakeven_stop_price == pytest.approx(be_level)

    before = evaluate_live_signal(df, cfg, side, 100.0, hit, None, live_price=dip, now_ms=now)
    assert before.action == "hold" and before.breakeven_armed is False
    after = evaluate_live_signal(df, cfg, side, 100.0, hit, None, live_price=dip, now_ms=now,
                                 partial_tp_taken=True)
    assert after.action == f"close_{side}" and after.reason == "breakeven_stop"
    # Without the option the partial leaves the runner's stop where it was.
    plain = evaluate_live_signal(df, config(**PTP), side, 100.0, hit, None, live_price=dip,
                                 now_ms=now, partial_tp_taken=True)
    assert plain.action == "hold"


def test_plan_partial_close_keeps_both_legs_tradeable():
    plan = plan_partial_close(0.02, 0.5, 50_000.0, 5)
    assert (plan.size_btc, plan.full_close, plan.note) == (0.01, False, None)
    # A slice under $10 is raised to the smallest legal one (closing more only reduces risk)...
    raised = plan_partial_close(0.0005, 0.25, 50_000.0, 5)
    assert raised.full_close is False and raised.size_btc == pytest.approx(0.0002)
    assert "minimum legal size" in raised.note
    # ...unless the runner left behind could not trade either: then everything closes.
    full = plan_partial_close(0.0003, 0.5, 50_000.0, 5)
    assert full.full_close is True and full.size_btc == pytest.approx(0.0003)
    assert "closing 100% instead" in full.note
    assert plan_partial_close(0.02, 0.5, 0.0, 5).full_close is True


# ── Partial take profit: paper execution ─────────────────────────────────────

PAPER_PTP = dict(buy_rules=[rule(value=100.0)], stop_loss_pct=3.0, take_profit_pct=10.0,
                 partial_tp_pct=5.0, partial_tp_size_pct=50.0, partial_tp_move_sl_to_be=True,
                 breakeven_offset_pct=0.5)


def test_paper_long_scales_out_once_and_rides_the_runner_to_breakeven(
        api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, **PAPER_PTP)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"
    bot = store.get_bot(bot_id)
    size, margin, entry_fee = (bot["position_size_btc"], bot["position_margin_usd"],
                               bot["position_entry_fee_usd"])
    cash = bot["paper_equity_usd"]

    fake_price["price"] = 95.0                       # +5.6%: past the +5% partial, short of +10%
    scaled = tick(store, bot_id, candle_ms(df, 300) + 60_000)
    assert scaled.decision.action == "scale_out_long" and scaled.decision.reason == "partial_tp"
    (order,) = scaled.orders
    assert (order["action"], order["side"], order["reason"]) == ("close", "long", "partial_tp")
    piece = order["size_btc"]
    assert piece == pytest.approx(size / 2, abs=1e-5)
    frac = piece / size
    # backtester.partial_close: the slice's own exit fee and its pro-rata share of the entry fee.
    expected_pnl = piece * (95.0 - 90.0) - piece * 95.0 * TAKER_FEE_RATE - entry_fee * frac
    assert order["realized_pnl_usd"] == pytest.approx(expected_pnl, abs=0.01)

    bot = store.get_bot(bot_id)
    assert bot["position_side"] == "long"
    assert bot["position_size_btc"] == pytest.approx(size - piece, abs=1e-9)
    assert bot["position_margin_usd"] == pytest.approx(margin * (1 - frac), abs=0.01)
    assert bot["realized_pnl_usd"] == pytest.approx(expected_pnl, abs=0.01)
    assert bot["paper_equity_usd"] == pytest.approx(cash + margin * frac + expected_pnl, abs=0.02)
    assert bot["engine_state"]["partial_tp_taken"] is True
    assert bot["engine_state"]["position_realized_pnl_usd"] == pytest.approx(expected_pnl, abs=0.01)
    (event,) = events_of(store, bot_id, "partial_tp")
    assert event["data"]["moved_stop_to_breakeven"] is True
    assert event["data"]["breakeven_stop_price"] == pytest.approx(90.45)

    # Idempotent: the price keeps rising, but the partial already fired.
    fake_price["price"] = 97.0
    held = tick(store, bot_id, candle_ms(df, 300) + 120_000)
    assert held.decision.action == "hold" and held.orders == []
    assert held.decision.partial_tp_taken is True and held.decision.partial_tp_price is None
    assert held.decision.breakeven_armed is True
    assert held.decision.breakeven_stop_price == pytest.approx(90.45)

    # The runner's stop sits at +0.5% now: a dip the original 3% stop would ignore closes it.
    fake_price["price"] = 90.4
    closed = tick(store, bot_id, candle_ms(df, 300) + 180_000)
    assert closed.decision.action == "close_long" and closed.decision.reason == "breakeven_stop"
    runner_pnl = closed.orders[0]["realized_pnl_usd"]
    bot = store.get_bot(bot_id)
    assert bot["position_side"] is None and bot["engine_state"]["partial_tp_taken"] is False
    assert bot["realized_pnl_usd"] == pytest.approx(expected_pnl + runner_pnl, abs=0.02)
    (closed_event,) = events_of(store, bot_id, "position_closed")
    assert closed_event["data"]["partial_tp_taken"] is True
    assert closed_event["data"]["position_net_pnl_usd"] == pytest.approx(
        expected_pnl + runner_pnl, abs=0.02)
    assert closed_event["data"]["losing"] is False
    assert [o["reason"] for o in store.list_orders(bot_id)] == [
        "breakeven_stop", "partial_tp", "buy_rule"]


def test_paper_short_scales_out_once(api, store, fake_price, fake_candles):
    df = candles(SHORT_RUN)
    fake_candles["df"] = df
    fake_price["price"] = 200.0
    bot_id = paper_bot(api, store, df, direction="short", buy_rules=[],
                       short_rules=[rule(comparator=">", value=150.0)], partial_tp_pct=5.0,
                       take_profit_pct=10.0, partial_tp_size_pct=40.0)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_short"
    size = store.get_bot(bot_id)["position_size_btc"]

    fake_price["price"] = 189.0                      # -5.5%: through the 190 partial level
    scaled = tick(store, bot_id, candle_ms(df, 300) + 60_000)
    assert scaled.decision.action == "scale_out_short"
    (order,) = scaled.orders
    assert (order["side"], order["reason"]) == ("short", "partial_tp")
    assert order["size_btc"] == pytest.approx(size * 0.4, abs=1e-5)
    assert order["realized_pnl_usd"] > 0
    bot = store.get_bot(bot_id)
    assert bot["position_side"] == "short"
    assert bot["position_size_btc"] == pytest.approx(size - order["size_btc"], abs=1e-9)

    fake_price["price"] = 185.0
    again = tick(store, bot_id, candle_ms(df, 300) + 120_000)
    assert again.decision.action == "hold" and again.orders == []
    assert again.decision.breakeven_armed is False   # the stop only moves when configured to


def test_a_partial_that_would_strand_a_sub_minimum_runner_closes_everything(
        api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    # $15 of BTC: half of it is under $10, and so is what would be left behind.
    bot_id = paper_bot(api, store, df, capital=15.0, partial_tp_pct=5.0, partial_tp_size_pct=50.0)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"

    fake_price["price"] = 95.0
    outcome = tick(store, bot_id, candle_ms(df, 300) + 60_000)
    assert outcome.decision.action == "scale_out_long"
    (order,) = outcome.orders
    assert order["reason"] == "partial_tp" and "closing 100% instead" in order["detail"]
    bot = store.get_bot(bot_id)
    assert bot["position_side"] is None and bot["engine_state"]["partial_tp_taken"] is False
    (warning,) = events_of(store, bot_id, "partial_tp")
    assert warning["level"] == "warning" and warning["data"]["full_close"] is True
    (closed,) = events_of(store, bot_id, "position_closed")
    assert closed["data"]["reason"] == "partial_tp"


def test_a_position_held_since_before_v7_scales_out_only_once(
        api, store, fake_price, fake_candles):
    """A position the runner did not open itself has no v7 state yet; the partial must claim it."""
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, partial_tp_pct=5.0)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"
    store.update_bot(bot_id, {"engine_state": None})           # as if stored by an older build

    fake_price["price"] = 95.0
    assert tick(store, bot_id, candle_ms(df, 300) + 60_000).decision.action == "scale_out_long"
    for offset in (120_000, 180_000):
        again = tick(store, bot_id, candle_ms(df, 300) + offset)
        assert again.decision.action == "hold" and again.orders == []
    assert len([o for o in store.list_orders(bot_id) if o["reason"] == "partial_tp"]) == 1


# ── Partial take profit: Hyperliquid execution ───────────────────────────────

LIVE_PTP = dict(buy_rules=[rule(value=1.0)], stop_loss_pct=3.0, take_profit_pct=10.0,
                partial_tp_pct=5.0, partial_tp_size_pct=50.0, partial_tp_move_sl_to_be=True,
                breakeven_offset_pct=0.5)


def live_long(api, store, info, df, **cfg) -> str:
    """A testnet bot holding 0.02 BTC long from $50,000, matching the venue."""
    bot_id = live_bot(api, **cfg)
    info.position = {"szi": "0.02"}
    store.update_bot(bot_id, {
        "status": "running", "position_side": "long", "position_size_btc": 0.02,
        "entry_price": 50_000.0, "watermark": 50_000.0, "position_margin_usd": 1000.0,
        "position_entry_fee_usd": 0.35, "last_candle_ms": last_ms(df),
    })
    return bot_id


def triggers(calls):
    return [(c[3], c[4], c[5]["trigger"]["tpsl"], c[6]) for c in calls if c[0] == "order"]


def test_live_partial_take_profit_scales_out_and_resizes_native_protection(
        api, store, venue, fake_candles):
    info, exchange = venue
    df = candles([50_000.0] * 300)
    fake_candles["df"] = df
    now = last_ms(df) + HOUR_MS
    bot_id = live_long(api, store, info, df, **LIVE_PTP)

    info.mid = 52_600.0                              # +5.2%: through the 52,500 partial level
    exchange.close_response = fill(0.01, 52_600.0, oid=2)
    outcome = tick(store, bot_id, now)
    assert outcome.decision.action == "scale_out_long"

    # A reduce-only IOC for exactly half, then the triggers re-placed at the runner's size: the
    # stop at breakeven + 0.5% (tighter than the original 3% stop), the target unchanged.
    close_call = ("market_close", "BTC", 0.01, 0.005)
    assert close_call in exchange.calls
    after = exchange.calls[exchange.calls.index(close_call) + 1:]
    assert ("cancel", "BTC", 77) in after and ("cancel", "BTC", 88) not in after
    assert triggers(after) == [(0.01, 50_250.0, "sl", True), (0.01, 55_000.0, "tp", True)]

    (order,) = outcome.orders
    assert (order["action"], order["reason"], order["size_btc"]) == ("close", "partial_tp", 0.01)
    expected_pnl = round(0.01 * 2_600.0 - 0.01 * 52_600.0 * TAKER_FEE_RATE, 2)
    assert order["realized_pnl_usd"] == pytest.approx(expected_pnl)
    bot = store.get_bot(bot_id)
    assert bot["position_size_btc"] == pytest.approx(0.01)
    assert bot["position_margin_usd"] == pytest.approx(500.0)
    assert bot["position_entry_fee_usd"] == pytest.approx(0.175)
    assert bot["realized_pnl_usd"] == pytest.approx(expected_pnl)
    state = bot["engine_state"]
    assert state["partial_tp_taken"] is True and state["native_resize_pending"] is False
    # Net of both fees, like the backtester: the venue's figure only nets the exit fee.
    assert state["position_realized_pnl_usd"] == pytest.approx(expected_pnl - 0.175, abs=1e-4)
    (partial,) = events_of(store, bot_id, "partial_tp")
    assert partial["data"]["runner_size_btc"] == pytest.approx(0.01)
    (synced,) = events_of(store, bot_id, "native_sl_synced")
    assert synced["data"]["reason"] == "partial_tp"
    assert synced["data"]["stop_loss_price"] == pytest.approx(50_250.0)
    assert synced["data"]["take_profit_price"] == pytest.approx(55_000.0)

    # The venue now holds the runner. Higher still: no second partial, no trigger churn.
    info.position = {"szi": "0.01"}
    info.mid = 53_000.0
    seen = len(exchange.calls)
    held = tick(store, bot_id, now + 15_000)
    assert held.decision.action == "hold" and held.decision.partial_tp_taken is True
    assert exchange.calls[seen:] == []

    # Through the breakeven stop: the runner closes, and the position is judged as a whole.
    info.mid = 50_200.0
    exchange.close_response = fill(0.01, 50_200.0, oid=3)
    closed = tick(store, bot_id, now + 30_000)
    assert closed.decision.action == "close_long" and closed.decision.reason == "breakeven_stop"
    bot = store.get_bot(bot_id)
    assert bot["position_side"] is None and bot["engine_state"]["partial_tp_taken"] is False
    (closed_event,) = events_of(store, bot_id, "position_closed")
    runner_pnl = closed.orders[0]["realized_pnl_usd"]
    assert closed_event["data"]["position_net_pnl_usd"] == pytest.approx(
        expected_pnl - 0.175 + runner_pnl - 0.175, abs=0.01)
    assert closed_event["data"]["losing"] is False


def test_a_rejected_native_resize_is_retried_without_a_second_partial(
        api, store, venue, fake_candles):
    info, exchange = venue
    df = candles([50_000.0] * 300)
    fake_candles["df"] = df
    now = last_ms(df) + HOUR_MS
    bot_id = live_long(api, store, info, df, **LIVE_PTP)

    info.mid = 52_600.0
    exchange.close_response = fill(0.01, 52_600.0, oid=2)
    exchange.order_response = {"status": "err", "response": "Order could not be placed"}
    outcome = tick(store, bot_id, now)
    assert outcome.decision.action == "scale_out_long"
    bot = store.get_bot(bot_id)
    # The slice is booked even though the venue refused the re-sized triggers...
    assert bot["position_size_btc"] == pytest.approx(0.01)
    assert bot["engine_state"]["partial_tp_taken"] is True
    assert bot["engine_state"]["native_resize_pending"] is True
    assert any("re-size" in e["message"] for e in events_of(store, bot_id, "order_warning"))
    assert events_of(store, bot_id, "native_sl_synced") == []

    # ...and the next tick retries the triggers, never the partial.
    info.position = {"szi": "0.01"}
    exchange.order_response = {"status": "ok",
                               "response": {"data": {"statuses": [{"resting": {"oid": 9}}]}}}
    seen = len(exchange.calls)
    retried = tick(store, bot_id, now + 15_000)
    assert retried.decision.action == "hold"
    assert [c for c in exchange.calls if c[0] == "market_close"] == [
        ("market_close", "BTC", 0.01, 0.005)]
    assert triggers(exchange.calls[seen:]) == [(0.01, 50_250.0, "sl", True),
                                               (0.01, 55_000.0, "tp", True)]
    assert store.get_bot(bot_id)["engine_state"]["native_resize_pending"] is False
    (synced,) = events_of(store, bot_id, "native_sl_synced")
    assert synced["data"]["size_btc"] == pytest.approx(0.01)


# ── Loss-streak pause ────────────────────────────────────────────────────────

def test_loss_pause_remaining_counts_closed_candles():
    tf = HOUR_MS
    assert loss_pause_remaining(None, 5 * tf, tf) == 0
    assert loss_pause_remaining(10 * tf, 7 * tf, tf) == 4
    assert loss_pause_remaining(10 * tf, 10 * tf, tf) == 1
    assert loss_pause_remaining(10 * tf, 11 * tf, tf) == 0


def test_loss_pause_blocks_entries_and_reversals_but_never_exits():
    df = candles(LONG_RUN)
    now = last_ms(df) + HOUR_MS
    cfg = config(buy_rules=[rule(value=100.0)], stop_loss_pct=5.0)
    until = last_ms(df) + 2 * HOUR_MS

    blocked = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now,
                                   loss_pause_until_candle_ms=until, consecutive_losses=1)
    assert blocked.action == "hold" and blocked.reason == "loss_pause (3 candles left)"
    assert blocked.loss_pause_active is True and blocked.loss_pause_remaining_candles == 3
    assert blocked.consecutive_losses == 1
    expired = evaluate_live_signal(df, cfg, None, None, None, None, now_ms=now,
                                   loss_pause_until_candle_ms=last_ms(df) - HOUR_MS)
    assert expired.action == "open_long" and expired.loss_pause_active is False

    # Protective exits keep running during a pause...
    stopped = evaluate_live_signal(df, cfg, "long", 100.0, 100.0, None, live_price=94.0,
                                   now_ms=now, loss_pause_until_candle_ms=until)
    assert stopped.action == "close_long" and stopped.reason == "stop_loss"

    # ...and a reversal degrades to a plain close: the exit is never blocked, the entry is.
    flip_cfg = config(direction="both", buy_rules=[rule(value=100.0)],
                      short_rules=[rule(comparator=">", value=150.0)])
    sdf = candles(SHORT_RUN)
    snow = last_ms(sdf) + HOUR_MS
    free = evaluate_live_signal(sdf, flip_cfg, "long", 90.0, 90.0, None, now_ms=snow)
    assert free.action == "flip_long_to_short"
    paused = evaluate_live_signal(sdf, flip_cfg, "long", 90.0, 90.0, None, now_ms=snow,
                                  loss_pause_until_candle_ms=last_ms(sdf))
    assert paused.action == "close_long" and paused.reason == "short_rule"


def test_loss_streak_pause_blocks_entries_for_n_candles_then_resumes(
        api, store, fake_price, fake_candles):
    df = candles([200.0] * 299 + [90.0] * 12)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, stop_loss_pct=2.0, take_profit_pct=5.0,
                       max_consecutive_losses_pause=2, loss_pause_candles=3)

    def trade(i, exit_price):
        fake_price["price"] = 90.0
        opened = tick(store, bot_id, candle_ms(df, i))
        assert opened.decision.action == "open_long", (i, opened.decision.reason)
        fake_price["price"] = exit_price
        return tick(store, bot_id, candle_ms(df, i) + 60_000)

    def engine():
        return store.get_bot(bot_id)["engine_state"]

    assert trade(300, 85.0).decision.reason == "stop_loss"
    assert engine()["consecutive_losses"] == 1
    assert trade(301, 95.0).decision.reason == "take_profit"
    assert engine()["consecutive_losses"] == 0       # a winner resets the streak
    assert trade(302, 85.0).decision.reason == "stop_loss"
    assert engine()["consecutive_losses"] == 1       # ...so this loss does not trigger the pause
    assert engine()["loss_pause_until_candle_ms"] is None

    last = trade(303, 85.0)                          # the second loss in a row
    assert last.decision.reason == "stop_loss"
    state = engine()
    assert state["consecutive_losses"] == 0          # the pause serves the streak
    assert state["loss_pause_started_candle_ms"] == candle_ms(df, 303)
    assert state["loss_pause_until_candle_ms"] == candle_ms(df, 306)
    assert state["loss_pauses"] == 1
    (pause,) = events_of(store, bot_id, "loss_pause")
    assert pause["level"] == "warning"
    assert pause["data"]["losing_streak"] == 2 and pause["data"]["pause_candles"] == 3
    kinds = [e["kind"] for e in store.list_events(bot_id, limit=500)]   # newest first
    assert kinds.index("loss_pause") < kinds.index("position_closed")  # logged after its close
    assert events_of(store, bot_id, "position_closed")[0]["data"]["loss_pause_triggered"] is True

    # The exit candle (303) counts as elapsed 0, as in the backtester: 303..306 stay blocked.
    fake_price["price"] = 90.0
    for i, left in ((304, 4), (305, 3), (306, 2), (307, 1)):
        held = tick(store, bot_id, candle_ms(df, i))
        assert held.decision.action == "hold", i
        assert held.decision.reason == f"loss_pause ({left} candle{'s' if left != 1 else ''} left)"
        assert held.decision.loss_pause_remaining_candles == left
        assert store.get_bot(bot_id)["position_side"] is None
    resumed = tick(store, bot_id, candle_ms(df, 308))
    assert resumed.decision.action == "open_long" and resumed.decision.loss_pause_active is False


def test_a_pause_never_blocks_the_exit_of_an_open_position(api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, stop_loss_pct=2.0, max_consecutive_losses_pause=1,
                       loss_pause_candles=10)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"
    # A pause that is running while the position is open (e.g. one adopted from the venue).
    state = engine_state_of(store.get_bot(bot_id))
    state.loss_pause_until_candle_ms = candle_ms(df, 305)
    store.update_bot(bot_id, {"engine_state": state.to_dict()})

    fake_price["price"] = 85.0
    stopped = tick(store, bot_id, candle_ms(df, 300) + 60_000)
    assert stopped.decision.action == "close_long" and stopped.decision.reason == "stop_loss"
    assert stopped.decision.loss_pause_active is True
    assert store.get_bot(bot_id)["position_side"] is None


def test_a_reversal_whose_close_arms_the_pause_does_not_reopen(
        api, store, fake_price, fake_candles):
    df = candles([200.0] * 300 + [90.0] * 6)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, direction="both",
                       buy_rules=[rule(comparator=">", value=150.0)],
                       short_rules=[rule(value=100.0)],
                       max_consecutive_losses_pause=1, loss_pause_candles=2)
    fake_price["price"] = 200.0
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"

    fake_price["price"] = 90.0
    flipped = tick(store, bot_id, candle_ms(df, 301))
    assert flipped.decision.action == "flip_long_to_short"
    assert [o["action"] for o in flipped.orders] == ["close"]      # the short leg never opened
    bot = store.get_bot(bot_id)
    assert bot["position_side"] is None
    # A rule exit belongs to the candle whose rules fired (300).
    assert bot["engine_state"]["loss_pause_until_candle_ms"] == candle_ms(df, 302)
    (skipped,) = events_of(store, bot_id, "entry_skipped")
    assert skipped["data"]["blocked_by"] == "loss_pause" and skipped["data"]["side"] == "short"

    for i, left in ((302, 2), (303, 1)):
        held = tick(store, bot_id, candle_ms(df, i))
        assert held.decision.reason == f"loss_pause ({left} candle{'s' if left != 1 else ''} left)"
    assert tick(store, bot_id, candle_ms(df, 304)).decision.action == "open_short"


def test_an_exchange_side_stop_counts_toward_the_loss_streak(api, store, venue, fake_candles):
    info, exchange = venue
    df = candles([50_000.0] * 300)
    fake_candles["df"] = df
    bot_id = live_bot(api, buy_rules=[rule(value=1.0)], stop_loss_pct=3.0,
                      max_consecutive_losses_pause=1, loss_pause_candles=2)
    store.update_bot(bot_id, {
        "status": "running", "position_side": "long", "position_size_btc": 0.02,
        "entry_price": 51_000.0, "watermark": 51_000.0, "position_margin_usd": 1020.0,
        "position_entry_fee_usd": 0.357, "last_candle_ms": candle_ms(df, 298),
    })
    info.position = None                             # the native stop filled while we were away
    info.mid = 49_400.0

    now = last_ms(df) + HOUR_MS + 60_000
    outcome = tick(store, bot_id, now)
    assert store.get_bot(bot_id)["position_side"] is None
    (reconciled,) = events_of(store, bot_id, "position_reconciled")
    assert reconciled["data"]["losing"] is True
    assert reconciled["data"]["loss_pause_triggered"] is True
    exit_candle = last_ms(df) + HOUR_MS              # the candle forming when it was noticed
    state = store.get_bot(bot_id)["engine_state"]
    assert state["loss_pause_until_candle_ms"] == exit_candle + 2 * HOUR_MS
    assert len(events_of(store, bot_id, "loss_pause")) == 1
    # Candle 299 just closed; the pause covers the exit candle (300) and the two after it.
    assert outcome.decision.action == "hold"
    assert outcome.decision.reason == "loss_pause (4 candles left)"
    assert outcome.decision.loss_pause_active is True


def test_losing_is_judged_on_the_whole_position_including_the_partial(
        api, store, fake_price, fake_candles):
    """A runner stopped out below its entry after a banked partial is still a winning position."""
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, stop_loss_pct=1.0, partial_tp_pct=5.0,
                       partial_tp_size_pct=80.0, max_consecutive_losses_pause=1,
                       loss_pause_candles=5)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"
    fake_price["price"] = 95.0
    assert tick(store, bot_id, candle_ms(df, 300) + 60_000).decision.action == "scale_out_long"
    fake_price["price"] = 89.0                       # through the 1% stop at 89.10
    stopped = tick(store, bot_id, candle_ms(df, 300) + 120_000)
    assert stopped.decision.reason == "stop_loss"
    assert stopped.orders[0]["realized_pnl_usd"] < 0     # the runner itself lost...
    (closed,) = events_of(store, bot_id, "position_closed")
    assert closed["data"]["position_net_pnl_usd"] > 0    # ...but the position won
    assert closed["data"]["losing"] is False
    state = store.get_bot(bot_id)["engine_state"]
    assert state["consecutive_losses"] == 0 and state["loss_pause_until_candle_ms"] is None


# ── State persistence & backward compatibility ───────────────────────────────

def test_engine_state_parses_leniently_and_defaults_for_pre_v7_records():
    assert engine_state_of({}).to_dict() == EngineState().to_dict()
    assert engine_state_of({"engine_state": None}).consecutive_losses == 0
    assert engine_state_of({"engine_state": "garbage"}).loss_pause_until_candle_ms is None
    state = engine_state_of({"engine_state": {
        "consecutive_losses": "2", "loss_pause_until_candle_ms": 1.7e12, "loss_pauses": -3,
        "partial_tp_taken": True, "position_side": "long", "position_entry_price": 100.0,
    }})
    assert state.consecutive_losses == 2 and state.loss_pause_until_candle_ms == 1_700_000_000_000
    assert state.loss_pauses == 0
    # Position-scoped fields only survive while they describe the position actually held.
    assert state.partial_tp_taken is False
    held = engine_state_of({"position_side": "long", "entry_price": 100.0, "engine_state": {
        "partial_tp_taken": True, "position_side": "long", "position_entry_price": 100.0,
        "consecutive_losses": 1}})
    assert held.partial_tp_taken is True and held.consecutive_losses == 1


def test_a_pre_v7_bot_record_ticks_with_default_v7_state(api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    legacy_cfg = {k: v for k, v in config(buy_rules=[rule(value=100.0)]).model_dump().items()
                  if k not in V7_CONFIG_KEYS}
    bot_id = api.post("/bots/", headers=AUTH, json={
        "name": "legacy", "capital_usd": 1000.0, "max_daily_loss_pct": None,
        "strategy_config": legacy_cfg, "auto_start": True,
    }).json()["id"]
    store.update_bot(bot_id, {"engine_state": None, "last_candle_ms": candle_ms(df, 298)})
    assert store.get_bot(bot_id)["engine_state"] is None

    body = api.post(f"/bots/{bot_id}/tick", headers=AUTH).json()
    signal = body["signal"]
    assert signal["action"] == "open_long"
    assert signal["effective_size_pct"] == pytest.approx(100.0)   # pre-v7 sizing, unchanged
    assert signal["partial_tp_price"] is None and signal["partial_tp_taken"] is False
    assert signal["consecutive_losses"] == 0 and signal["loss_pause_active"] is False
    assert signal["loss_pause_remaining_candles"] == 0
    bot = store.get_bot(bot_id)
    assert bot["position_margin_usd"] == pytest.approx(1000.0, abs=0.01)
    assert bot["engine_state"]["position_side"] == "long"


def test_mode_switch_resets_the_engine_state(api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    bot_id = paper_bot(api, store, df)
    store.update_bot(bot_id, {"engine_state": {"consecutive_losses": 2, "loss_pauses": 1}})
    api.post(f"/bots/{bot_id}/stop", headers=AUTH)
    resp = api.patch(f"/bots/{bot_id}", headers=AUTH, json={"mode": "testnet"})
    assert resp.status_code == 200, resp.text
    assert store.get_bot(bot_id)["engine_state"] == EngineState().to_dict()


def test_sqlite_store_adds_the_engine_state_column_to_an_existing_database(tmp_path):
    path = tmp_path / "pre_v7.db"
    old_schema = re.sub(r",\s*engine_state\s+TEXT", "", bot_store._SCHEMA)
    assert "engine_state" not in old_schema
    with sqlite3.connect(path) as conn:
        conn.executescript(old_schema)
        conn.execute(
            "INSERT INTO trading_bots (id, name, config, created_at, updated_at) "
            "VALUES ('legacy', 'old bot', '{}', '2024-01-01T00:00:00+00:00', "
            "'2024-01-01T00:00:00+00:00')")

    store = BotStore(path)
    legacy = store.get_bot("legacy")
    assert legacy["name"] == "old bot" and legacy["engine_state"] is None
    store.update_bot("legacy", {"engine_state": {"consecutive_losses": 3}})
    assert BotStore(path).get_bot("legacy")["engine_state"] == {"consecutive_losses": 3}
    created = store.create_bot({"name": "new", "mode": "paper", "config": {}})
    assert store.get_bot(created["id"])["engine_state"] == {}


class NoEngineStateColumn(FakeSupabase):
    """A Supabase project that has not run migration 004: ``engine_state`` writes are rejected."""

    def __init__(self):
        super().__init__()
        self.rejected = 0

    def table(self, name):
        query = super().table(name)
        if name != "trading_bots":
            return query
        execute = query.execute

        def guarded():
            if query.op in ("insert", "update"):
                items = query.payload if isinstance(query.payload, list) else [query.payload]
                if any("engine_state" in item for item in items):
                    self.rejected += 1
                    raise RuntimeError(
                        "{'code': 'PGRST204', 'message': \"Could not find the 'engine_state' "
                        "column of 'trading_bots' in the schema cache\"}")
            return execute()

        query.execute = guarded
        return query


@pytest.fixture
def supabase(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_key", "anon-key")

    def install(fake):
        monkeypatch.setattr(bot_store, "get_supabase", lambda: fake)
        return fake

    return install


def test_supabase_without_the_column_keeps_state_in_the_event_trail(supabase):
    fake = supabase(NoEngineStateColumn())
    store = BotStore()
    assert store.backend == "supabase"
    bot = store.create_bot({"name": "cloud", "mode": "paper", "config": {},
                            "engine_state": {"loss_pauses": 1}})
    assert fake.rejected == 1                        # found out once, then never asked again
    assert store.get_bot(bot["id"])["engine_state"] == {"loss_pauses": 1}

    store.update_bot(bot["id"], {"status": "running",
                                 "engine_state": {"consecutive_losses": 2}})
    assert fake.rejected == 1
    loaded = store.get_bot(bot["id"])
    assert loaded["status"] == "running"             # the rest of the row still updates
    assert loaded["engine_state"] == {"consecutive_losses": 2}
    assert all("engine_state" not in row for row in fake.tables["trading_bots"])
    # Only get_bot resolves the checkpoint; the list stays one query.
    assert store.list_bots()[0]["engine_state"] is None

    # A fresh process finds out on its first state write, and reads the trail back.
    restarted = BotStore()
    restarted.update_bot(bot["id"], {"engine_state": {"consecutive_losses": 3}})
    assert fake.rejected == 2
    assert BotStore().get_bot(bot["id"])["engine_state"] == {"consecutive_losses": 3}
    # Writes without state never add a checkpoint.
    checkpoints = len(store.list_events(bot["id"], kinds=("engine_state",)))
    store.update_bot(bot["id"], {"status": "stopped"})
    assert len(store.list_events(bot["id"], kinds=("engine_state",))) == checkpoints


def test_supabase_with_the_column_stores_state_on_the_row(supabase):
    fake = supabase(FakeSupabase())
    store = BotStore()
    bot = store.create_bot({"name": "cloud", "mode": "paper", "config": {}})
    store.update_bot(bot["id"], {"engine_state": {"consecutive_losses": 1}})
    assert fake.tables["trading_bots"][0]["engine_state"] == {"consecutive_losses": 1}
    assert store.get_bot(bot["id"])["engine_state"] == {"consecutive_losses": 1}
    assert store.list_events(bot["id"], kinds=("engine_state",)) == []

    # A row from before the migration (NULL column) falls back to its last checkpoint...
    fake.tables["trading_bots"][0]["engine_state"] = None
    store._checkpoint_engine_state(bot["id"], {"loss_pauses": 4})
    assert store.get_bot(bot["id"])["engine_state"] == {"loss_pauses": 4}
    # ...until the next write puts the state on the row, where it wins.
    store.update_bot(bot["id"], {"engine_state": {"loss_pauses": 5}})
    assert store.get_bot(bot["id"])["engine_state"] == {"loss_pauses": 5}


@pytest.mark.parametrize("backend", ["sqlite", "supabase"])
def test_list_events_filters_by_kind(backend, supabase, tmp_path):
    if backend == "supabase":
        supabase(FakeSupabase())
        store = BotStore()
    else:
        store = BotStore(tmp_path / "bots.db")
    assert store.backend == backend
    bot = store.create_bot({"name": "chatty", "mode": "paper", "config": {}})
    for i, kind in enumerate(("a", "b", "a", "c", "a")):
        store.add_event(bot["id"], kind, f"event {i}")
    assert [e["message"] for e in store.list_events(bot["id"], kinds=("a",))] == [
        "event 4", "event 2", "event 0"]
    assert [e["message"] for e in store.list_events(bot["id"], limit=1, kinds=("a", "b"))] == [
        "event 4"]
    assert len(store.list_events(bot["id"])) == 5


def test_runner_bookkeeping_sees_past_a_flood_of_state_checkpoints(store):
    """On Supabase without 004 every state write is an event; the scans must look past them."""
    bot = store.create_bot({"name": "noisy", "mode": "paper", "config": {}})
    store.add_event(bot["id"], "position_closed", "closed",
                    data={"exit_candle_ms": 5 * HOUR_MS, "reason": "stop_loss"})
    store.add_event(bot["id"], "launch_armed", "armed", data={"awaiting_reset_sides": ["long"]})
    for _ in range(80):
        store.add_event(bot["id"], "engine_state", "checkpoint", data={"engine_state": {}})
    assert bot_runner._last_exit_candle_ms(store, bot["id"], "1h") == 5 * HOUR_MS
    assert bot_runner._awaiting_reset_sides(store, bot["id"]) == frozenset({"long"})


def test_engine_state_survives_a_restart(api, store, fake_price, fake_candles):
    df = candles(LONG_RUN)
    fake_candles["df"] = df
    bot_id = paper_bot(api, store, df, partial_tp_pct=5.0)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"
    fake_price["price"] = 95.0
    assert tick(store, bot_id, candle_ms(df, 300) + 60_000).decision.action == "scale_out_long"

    bot_store.reset_store()                          # a new process, a new store instance
    fresh = bot_store.get_store()
    assert fresh is not store
    assert fresh.get_bot(bot_id)["engine_state"]["partial_tp_taken"] is True
    again = tick(fresh, bot_id, candle_ms(df, 300) + 120_000)
    assert again.decision.action == "hold" and again.decision.partial_tp_taken is True


# ── Monitor ──────────────────────────────────────────────────────────────────

def test_monitor_reports_the_engine_v7_state(api, store, fake_price, monitor_market):
    df = candles(LONG_RUN)
    monitor_market["df"] = df
    bot_id = paper_bot(api, store, df, **{**PAPER_PTP, "stop_loss_pct": 3.0},
                       sizing_mode="risk_per_trade", risk_per_trade_pct=1.5,
                       max_consecutive_losses_pause=3, loss_pause_candles=5)
    assert tick(store, bot_id, candle_ms(df, 300)).decision.action == "open_long"

    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    engine = body["engine"]
    assert engine["sizing_mode"] == "risk_per_trade"
    assert engine["effective_size_pct"] == pytest.approx(50.0)
    assert engine["partial_tp_enabled"] is True and engine["partial_tp_taken"] is False
    assert engine["partial_tp_price"] == pytest.approx(94.5)
    assert engine["partial_tp_size_pct"] == pytest.approx(50.0)
    assert engine["partial_tp_move_sl_to_be"] is True
    assert engine["max_consecutive_losses_pause"] == 3 and engine["loss_pause_candles"] == 5
    assert body["progress"]["protection"]["partial_tp_price"] == pytest.approx(94.5)

    fake_price["price"] = 95.0
    assert tick(store, bot_id, candle_ms(df, 300) + 60_000).decision.action == "scale_out_long"
    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    engine, protection = body["engine"], body["progress"]["protection"]
    assert engine["partial_tp_taken"] is True and engine["partial_tp_price"] is None
    assert engine["position_realized_pnl_usd"] > 0
    assert protection["partial_tp_price"] is None
    assert protection["breakeven_armed"] is True
    assert protection["breakeven_lock_price"] == pytest.approx(90.45)

    # Flat and paused: the monitor says how long for, as an informational alert.
    state = EngineState(loss_pause_until_candle_ms=last_ms(df) + 2 * HOUR_MS, loss_pauses=1)
    store.update_bot(bot_id, {**bot_runner._flat_position_patch(),
                              "engine_state": state.to_dict()})
    body = api.get(f"/bots/{bot_id}/monitor", headers=AUTH).json()
    engine = body["engine"]
    assert engine["loss_pause_active"] is True and engine["loss_pause_remaining_candles"] == 3
    assert engine["loss_pauses"] == 1
    alert = next(a for a in body["alerts"] if a["code"] == "loss_pause")
    assert alert["severity"] == "info"
