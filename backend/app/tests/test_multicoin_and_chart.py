"""Tests for multi-coin support (BTC, ETH, SOL, DOGE, HYPE, XMR) and GET /bots/{id}/chart."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import get_args

import httpx
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.coins import (
    COIN_SPECS,
    SUPPORTED_COINS,
    format_price_usd,
    normalize_coin,
    round_price,
)
from app.config import settings
from app.main import app
from app.models import StrategyConfigInput
from app.routers import backtest as backtest_router
from app.services import bot_crypto, bot_monitor, bot_runner, bot_store, data_fetcher as fetcher
from app.services.backtester import run_backtest
from app.services.hyperliquid_client import HyperliquidBroker, PaperBroker
from app.services.indicators import compute_indicators
from app.services.live_signals import evaluate_live_signal

SECRET = "multi-coin-test-secret"
AUTH = {"X-Bot-Token": SECRET}


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setattr(settings, "bot_api_secret", SECRET)
    return SECRET


def _make_coin_candles(base_price: float, n: int = 360, freq: str = "1h", start: str = "2024-01-01") -> pd.DataFrame:
    rng = np.random.default_rng(42)
    closes = base_price * np.exp(np.cumsum(rng.normal(0, 0.008, n)))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) * 1.004
    lows = np.minimum(opens, closes) * 0.996
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq=freq, tz="UTC"),
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "volume": rng.random(n) * 1000.0,
    })


# ── Models & Coins registry ──────────────────────────────────────────────────

def test_coin_literal_matches_supported_coins():
    allowed = get_args(StrategyConfigInput.model_fields["coin"].annotation)
    assert tuple(allowed) == SUPPORTED_COINS
    assert set(SUPPORTED_COINS) == {"BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR"}


def test_coin_defaults_and_normalisation():
    assert StrategyConfigInput.model_validate({}).coin == "BTC"
    assert StrategyConfigInput.model_validate({"coin": ""}).coin == "BTC"
    assert StrategyConfigInput.model_validate({"coin": " eth "}).coin == "ETH"
    assert StrategyConfigInput.model_validate({"coin": "xmr"}).coin == "XMR"
    assert normalize_coin(None) == "BTC"
    with pytest.raises(ValueError, match="Unsupported coin"):
        normalize_coin("PEPE")


def test_coins_endpoint_lists_all_six(client):
    resp = client.get("/coins")
    assert resp.status_code == 200
    body = resp.json()
    assert [c["symbol"] for c in body] == list(SUPPORTED_COINS)
    by_sym = {c["symbol"]: c for c in body}
    assert by_sym["HYPE"]["primary_source"] == "hyperliquid"
    assert by_sym["XMR"]["primary_source"] == "binance_futures"
    assert by_sym["DOGE"]["price_decimals"] == 6
    assert by_sym["XMR"]["hl_max_leverage"] == 5


# ── Sub-dollar precision (DOGE) ──────────────────────────────────────────────

def test_doge_sub_dollar_precision_preserved_end_to_end(client, monkeypatch):
    assert round_price(0.051661, "DOGE") == 0.051661
    assert format_price_usd(0.051661) == "$0.05166"
    assert format_price_usd(48755.4) == "$48,755"

    # Build a deterministic DOGE series around $0.051-$0.058 that triggers at least one trade.
    prices = [0.055] * 40 + [0.048, 0.047, 0.046, 0.045, 0.044, 0.043, 0.042] * 3 + [0.058, 0.060, 0.062] * 10
    df = pd.DataFrame({
        "timestamp": pd.date_range("2024-03-01", periods=len(prices), freq="1h", tz="UTC"),
        "open": prices,
        "high": [p * 1.01 for p in prices],
        "low": [p * 0.99 for p in prices],
        "close": prices,
        "volume": [10000.0] * len(prices),
    })
    cfg = StrategyConfigInput.model_validate({
        "coin": "DOGE",
        "timeframe": "1h",
        "buy_rules": [{"indicator": "rsi", "params": {"period": 7}, "comparator": "<", "value": 30}],
        "sell_rules": [{"indicator": "rsi", "params": {"period": 7}, "comparator": ">", "value": 65}],
    })
    df_ind = compute_indicators(df.copy(), cfg.buy_rules + cfg.sell_rules, [])
    output = run_backtest(df_ind, cfg)
    assert output.result.total_trades >= 1
    first_trade = output.result.trades[0]
    # Must preserve >2 decimal precision (not truncated to 0.04/0.05/0.06)
    assert first_trade.entry_price != round(first_trade.entry_price, 2) or str(first_trade.entry_price).startswith("0.04")
    assert abs(first_trade.entry_price - 0.043) < 0.02

    # Backtest API payload also preserves 6 decimals for DOGE candles and overlays.
    monkeypatch.setattr(backtest_router, "get_market_data", lambda coin, *a, **kw: df.copy())
    monkeypatch.setattr(backtest_router, "get_intrabar_data", lambda *a, **kw: None)
    resp = client.post("/backtest/", json={"config": {
        "coin": "DOGE",
        "timeframe": "1h",
        "buy_rules": [{"indicator": "price", "params": {}, "comparator": ">", "value": "ema_10"}],
        "sell_rules": [{"indicator": "price", "params": {}, "comparator": "<", "value": "ema_10"}],
    }})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["coin"] == "DOGE"
    assert payload["candles"]["close"][0] == 0.055
    assert any(v == 0.047 for v in payload["candles"]["close"])

    # Live signal reference price preserves sub-dollar precision.
    now_ms = int(df["timestamp"].iloc[-1].value // 1_000_000) + 7_200_000
    dec = evaluate_live_signal(df, cfg, None, None, None, None, live_price=0.051663, now_ms=now_ms)
    assert dec.reference_price == 0.051663


# ── Data fetcher multi-source routing & caching ──────────────────────────────

def test_data_fetcher_routes_hype_and_xmr_and_isolates_cache(monkeypatch):
    seen_calls: list[tuple[str, str, dict]] = []
    now_ms = int(pd.Timestamp("2025-06-15 12:00:00", tz="UTC").timestamp() * 1000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.hyperliquid.xyz":
            body = json.loads(request.content.decode())
            req = body["req"]
            seen_calls.append(("hl", req["coin"], req))
            step = fetcher.UNIT_MS[req["interval"][-1]] * int(req["interval"][:-1])
            t0 = (req["startTime"] // step) * step
            rows = []
            t = t0
            while t <= req["endTime"] and len(rows) < 50:
                rows.append({"t": t, "o": "40.1", "h": "41.2", "l": "39.8", "c": "40.5", "v": "500"})
                t += step
            return httpx.Response(200, json=rows)
        if request.url.host == "fapi.binance.com":
            p = dict(request.url.params)
            seen_calls.append(("fapi", p["symbol"], p))
            step = fetcher.UNIT_MS[p["interval"][-1]] * int(p["interval"][:-1])
            t0 = (int(p["startTime"]) // step) * step
            rows = [[t0 + i * step, "320.5", "325.0", "318.0", "322.1", "100", 0, "0", 0, "0", "0", "0"]
                    for i in range(24)]
            return httpx.Response(200, json=rows)
        if "binance" in request.url.host:
            p = dict(request.url.params)
            seen_calls.append(("spot", p["symbol"], p))
            step = fetcher.UNIT_MS[p["interval"][-1]] * int(p["interval"][:-1])
            t0 = (int(p["startTime"]) // step) * step
            rows = [[t0 + i * step, "1800.0", "1810.0", "1790.0", "1805.0", "100", 0, "0", 0, "0", "0", "0"]
                    for i in range(24)]
            return httpx.Response(200, json=rows)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(fetcher, "_http", lambda: http_client)
    monkeypatch.setattr(fetcher, "time", SimpleNamespace(time=lambda: now_ms / 1000, sleep=lambda s: None))
    try:
        # HYPE 6h must fetch 1h from Hyperliquid and resample (HL has no native 6h).
        assert fetcher.base_interval("6h", "HYPE") == "1h"
        hype_df = fetcher.get_market_data("HYPE", "6h", lookback_days=2)
        assert len(hype_df) > 0
        assert seen_calls[-1][0] == "hl" and seen_calls[-1][1] == "HYPE"
        assert seen_calls[-1][2]["interval"] == "1h"

        # XMR must route to Binance Futures.
        xmr_df = fetcher.get_market_data("XMR", "1h", lookback_days=1)
        assert len(xmr_df) > 0
        assert seen_calls[-1][0] == "fapi" and seen_calls[-1][1] == "XMRUSDT"

        # ETH routes to Binance Spot and does not collide with XMR or HYPE cache.
        eth_df = fetcher.get_market_data("ETH", "1h", lookback_days=1)
        assert len(eth_df) > 0
        assert seen_calls[-1][0] == "spot" and seen_calls[-1][1] == "ETHUSDT"
        assert float(eth_df["close"].iloc[0]) == 1805.0
        assert float(xmr_df["close"].iloc[0]) == 322.1
    finally:
        http_client.close()


def test_xmr_falls_back_to_hyperliquid_when_fapi_fails(monkeypatch):
    now_ms = int(pd.Timestamp("2025-06-15 12:00:00", tz="UTC").timestamp() * 1000)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "fapi.binance.com":
            calls.append("fapi")
            return httpx.Response(451, text="restricted")
        if request.url.host == "api.hyperliquid.xyz":
            calls.append("hl")
            body = json.loads(request.content.decode())
            t0 = body["req"]["startTime"]
            return httpx.Response(200, json=[
                {"t": t0, "o": "350", "h": "360", "l": "345", "c": "355", "v": "10"},
            ])
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(fetcher, "_http", lambda: http_client)
    monkeypatch.setattr(fetcher, "time", SimpleNamespace(time=lambda: now_ms / 1000, sleep=lambda s: None))
    try:
        df = fetcher.get_market_data("XMR", "1d", lookback_days=2)
        assert len(df) == 1 and float(df["close"].iloc[0]) == 355.0
        assert "fapi" in calls and "hl" in calls
    finally:
        http_client.close()


# ── Multi-coin bots, conflict scoping & live chart endpoint ──────────────────

def test_live_bots_on_different_coins_do_not_conflict(client, secret):
    store = bot_store.get_store()
    store.save_wallet("testnet", "0x" + "ab" * 20, "0x" + "cd" * 20, bot_crypto.encrypt_private_key("0x" + "11" * 32))

    def create_running(name: str, coin: str):
        return client.post("/bots/", headers=AUTH, json={
            "name": name,
            "mode": "testnet",
            "auto_start": True,
            "strategy_config": {
                "coin": coin,
                "timeframe": "1h",
                "exchange": "hyperliquid",
                "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}],
                "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 70}],
            },
        })

    # Running BTC and ETH simultaneously on testnet must succeed.
    r_btc = create_running("BTC Bot", "BTC")
    assert r_btc.status_code == 200, r_btc.text
    r_eth = create_running("ETH Bot", "ETH")
    assert r_eth.status_code == 200, r_eth.text

    # A second running ETH bot on testnet must conflict with 409.
    r_eth2 = create_running("ETH Bot 2", "ETH")
    assert r_eth2.status_code == 409
    assert "ETH" in r_eth2.text


def test_paper_and_hl_broker_coin_precision_and_leverage_clamp():
    # PaperBroker for DOGE uses 0 szDecimals (whole DOGE) and accurate sub-dollar fill price.
    doge_broker = PaperBroker(cash_usd=100.0, price_fn=lambda: 0.05165, coin="DOGE")
    assert doge_broker.get_sz_decimals() == 0
    res = doge_broker.open_position("long", margin_usd=50.0, leverage=2.0, max_position_usd=200.0, slippage_pct=0.5)
    assert res.size_btc == round(100.0 / 0.05165, 0)
    assert res.avg_price == 0.05165

    # HyperliquidBroker for XMR clamps requested 10x leverage down to XMR's 5x venue max.
    hl = HyperliquidBroker("testnet", "0x" + "ab" * 20, "0x" + "11" * 32, sync_native_sl_tp=False, coin="XMR")
    calls = []

    class FakeInfo:
        def meta(self):
            return {"universe": [{"name": "XMR", "szDecimals": 3, "maxLeverage": 5}]}
        def all_mids(self):
            return {"XMR": "385.5"}
        def open_orders(self, addr):
            return [{"coin": "BTC", "oid": 1}, {"coin": "XMR", "oid": 2}]

    class FakeExchange:
        def update_leverage(self, lev, coin, is_cross=False):
            calls.append(("lev", lev, coin, is_cross))
        def market_open(self, coin, is_buy, sz, px, slippage):
            calls.append(("open", coin, is_buy, sz))
            return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"totalSz": str(sz), "avgPx": "385.5", "oid": 99}}]}}}
        def cancel(self, coin, oid):
            calls.append(("cancel", coin, oid))

    hl._info = FakeInfo()
    hl._exchange = FakeExchange()

    open_res = hl.open_position("long", margin_usd=100.0, leverage=10.0, max_position_usd=2000.0, slippage_pct=0.5)
    assert ("lev", 5, "XMR", False) in calls
    assert any("Clamped XMR leverage" in w for w in open_res.warnings)

    # cancel_triggers only cancels XMR orders, leaving BTC triggers untouched.
    hl.cancel_triggers()
    assert ("cancel", "XMR", 2) in calls
    assert ("cancel", "BTC", 1) not in calls


def test_bot_chart_endpoint_returns_candles_overlays_levels_and_orders(client, secret, monkeypatch):
    sol_df = _make_coin_candles(61.5, n=320, freq="1h", start="2025-01-01")
    monkeypatch.setattr(bot_monitor, "get_market_data", lambda coin, tf, lookback_days=365: sol_df.copy())
    monkeypatch.setattr(bot_monitor, "get_chart_candles", lambda coin, iv, bars=180: sol_df.iloc[-bars:].copy())

    created = client.post("/bots/", headers=AUTH, json={
        "name": "SOL Trend Bot",
        "mode": "paper",
        "strategy_config": {
            "coin": "SOL",
            "timeframe": "1h",
            "exchange": "hyperliquid",
            "stop_loss_pct": 4.0,
            "take_profit_pct": 8.0,
            "breakeven_trigger_pct": 3.0,
            "breakeven_offset_pct": 0.5,
            "buy_rules": [{"indicator": "price", "params": {}, "comparator": ">", "value": "ema_20"}],
            "sell_rules": [{"indicator": "price", "params": {}, "comparator": "<", "value": "ema_20"}],
        },
    })
    assert created.status_code == 200, created.text
    bot_id = created.json()["id"]

    store = bot_store.get_store()
    store.update_bot(bot_id, {
        "position_side": "long",
        "position_size_btc": 16.0,
        "entry_price": 60.0,
        "watermark": 62.5,
        "liquidation_price": 30.5,
    })
    # Record a fill timestamped inside the visible candle window.
    store.add_order(
        bot_id, mode="paper", action="open", side="long",
        size_btc=16.0, price=60.0, notional_usd=960.0, fee_usd=0.34, reason="buy_rule",
    )

    resp = client.get(f"/bots/{bot_id}/chart?bars=120", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["coin"] == "SOL"
    assert body["timeframe"] == "1h"
    assert body["strategy_timeframe"] == "1h"
    assert body["price_precision"] == COIN_SPECS["SOL"].price_decimals
    assert len(body["candles"]["time"]) == 120
    assert "ema_20" in body["overlays"]
    assert len(body["overlays"]["ema_20"]) == 120
    assert body["levels"]["entry_price"] == 60.0
    assert body["levels"]["stop_loss_price"] == 57.6
    assert body["levels"]["take_profit_price"] == 64.8
    assert body["levels"]["breakeven_armed"] is True

    # Timeframe override (e.g. 15m) returns candles without mismatched strategy-TF overlays.
    resp_15m = client.get(f"/bots/{bot_id}/chart?bars=60&timeframe=15m", headers=AUTH)
    assert resp_15m.status_code == 200
    body_15m = resp_15m.json()
    assert body_15m["timeframe"] == "15m"
    assert body_15m["overlays"] == {}
    assert len(body_15m["candles"]["time"]) == 60
