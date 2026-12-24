import uuid

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import backtest as backtest_router

RSI_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    "filters": [],
    "timeframe": "1h",
}

SHORT_RULES = [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}]
COVER_RULES = [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}]
SHORT_CONFIG = {
    "direction": "short",
    "short_rules": SHORT_RULES,
    "cover_rules": COVER_RULES,
    "timeframe": "1h",
}


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def api(client, fake_db, fake_market):
    return client


def create(api, name="RSI", config=None):
    resp = api.post("/strategies/", json={"name": name, "config": config or RSI_CONFIG})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── Strategies ───────────────────────────────────────────────────────────────

def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_strategy_crud(api):
    created = create(api, name="  My strategy  ")
    sid = created["id"]
    assert created["name"] == "My strategy"
    assert created["config"]["exchange"] == "binance" and created["config"]["lookback_days"] == 365

    assert api.get(f"/strategies/{sid}").json()["name"] == "My strategy"

    updated = api.put(f"/strategies/{sid}", json={"name": "Renamed", "config": {**RSI_CONFIG, "timeframe": "4H"}})
    assert updated.status_code == 200
    assert updated.json()["name"] == "Renamed" and updated.json()["config"]["timeframe"] == "4h"

    assert api.delete(f"/strategies/{sid}").status_code == 200
    assert api.get(f"/strategies/{sid}").status_code == 404


def test_unknown_and_malformed_ids_are_404(api):
    for path in (f"/strategies/{uuid.uuid4()}", "/strategies/not-a-uuid", "/backtest/not-a-uuid"):
        assert api.get(path).status_code == 404
    assert api.put("/strategies/nope", json={"name": "x", "config": RSI_CONFIG}).status_code == 404
    assert api.post("/backtest/", json={"strategy_id": str(uuid.uuid4())}).status_code == 404


def test_list_is_newest_first_with_latest_result(api, fake_db):
    a = create(api, "A")
    b = create(api, "B")
    assert [s["name"] for s in api.get("/strategies/").json()] == ["B", "A"]

    assert api.post("/backtest/", json={"strategy_id": a["id"]}).status_code == 200
    second = api.post("/backtest/", json={"strategy_id": a["id"]}).json()["result"]
    listed = {s["name"]: s for s in api.get("/strategies/").json()}
    assert listed["B"]["last_result"] is None
    last = listed["A"]["last_result"]
    assert last["total_trades"] == second["total_trades"]
    assert last["total_fees"] == second["total_fees"]  # used to be missing, showing "—"
    assert last["created_at"]


def test_rules_are_normalised(api):
    config = {
        "buy_rules": [{"indicator": "EMA", "params": {"period": "50"}, "comparator": "crosses_above", "value": "EMA_200"}],
        "sell_rules": [{"indicator": "price", "params": {"period": 9}, "comparator": "<", "value": "100.5"}],
        "trailing_stop_atr": 0,
    }
    saved = create(api, config=config)["config"]
    assert saved["buy_rules"][0] == {"indicator": "ema", "params": {"period": 50}, "comparator": "crosses_above",
                                     "value": "ema_200", "delta_pct": 0.0, "timeframe": None, "confirm_bars": 1}
    assert saved["sell_rules"][0]["params"] == {} and saved["sell_rules"][0]["value"] == 100.5
    assert saved["trailing_stop_atr"] is None


@pytest.mark.parametrize("patch, fragment", [
    ({"timeframe": "15m"}, "timeframe"),
    ({"buy_rules": [{"indicator": "rsi", "params": {"period": 0}, "comparator": "<", "value": 30}]}, "period"),
    ({"buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": "banana"}]}, "banana"),
    ({"buy_rules": [{"indicator": "bogus_ind", "params": {}, "comparator": "<", "value": 1}]}, "indicator"),
    ({"buy_rules": [{"indicator": "rsi", "params": {}, "comparator": "<=", "value": 1}]}, "comparator"),
    ({"initial_balance": 0}, "initial_balance"),
    ({"position_size_pct": 150}, "position_size_pct"),
    ({"start_date": "2024-02-01", "end_date": "2024-01-01"}, "end_date"),
    ({"start_date": "yesterday"}, "valid date"),
    ({"exchange": "ftx"}, "exchange"),
])
def test_invalid_configs_are_422(api, patch, fragment):
    resp = api.post("/strategies/", json={"name": "bad", "config": {**RSI_CONFIG, **patch}})
    assert resp.status_code == 422
    assert fragment in resp.text
    # The same validation applies to inline backtests.
    assert api.post("/backtest/", json={"config": {**RSI_CONFIG, **patch}}).status_code == 422


def test_blank_name_is_422(api):
    assert api.post("/strategies/", json={"name": "   ", "config": RSI_CONFIG}).status_code == 422


def test_database_not_configured_is_503(client):
    assert client.get("/strategies/").status_code == 503
    assert client.post("/strategies/", json={"name": "x", "config": RSI_CONFIG}).status_code == 503


# ── Backtests ────────────────────────────────────────────────────────────────

def test_inline_backtest_payload(api, fake_db, fake_market):
    resp = api.post("/backtest/", json={"config": {**RSI_CONFIG, "filters": [
        {"indicator": "price", "params": {}, "comparator": ">", "value": "ema_50"}]}})
    assert resp.status_code == 200
    body = resp.json()
    candles = body["candles"]
    n = len(candles["time"])
    assert n == 400
    assert all(len(candles[k]) == n for k in ("open", "high", "low", "close", "volume"))
    assert candles["time"] == sorted(candles["time"]) and candles["time"][1] - candles["time"][0] == 3600
    assert set(body["indicators"]) == {"rsi_14", "ema_50"}
    assert all(len(v) == n for v in body["indicators"].values())
    assert len(body["equity"]) == n
    assert body["equity"][-1] == body["result"]["final_balance"]
    assert "trailing_stop" not in body and "equity_curve" not in body["result"]
    for key in ("buy_hold_roi_pct", "sharpe_ratio", "exposure_pct", "profit_factor", "avg_trade_pct"):
        assert key in body["result"]
    # Previews are not stored.
    assert fake_db.tables.get("backtest_results", []) == []
    assert fake_market == [("1h", 365, None, None)]


def test_saved_backtest_is_recorded(api, fake_db, monkeypatch):
    monkeypatch.setattr(backtest_router, "STORED_EQUITY_POINTS", 100)
    sid = create(api)["id"]
    body = api.post("/backtest/", json={"strategy_id": sid}).json()
    (stored,) = fake_db.tables["backtest_results"]
    assert stored["strategy_id"] == sid and stored["id"] == body["result"]["id"]
    assert stored["total_trades"] == body["result"]["total_trades"]
    assert 90 <= len(stored["equity_curve"]) <= 100  # downsampled
    assert stored["equity_curve"][0]["timestamp"].endswith("Z")
    assert stored["equity_curve"][-1]["equity"] == body["result"]["final_balance"]

    latest = api.get(f"/backtest/{sid}").json()
    assert latest["id"] == body["result"]["id"]


def test_new_indicator_series_reach_the_chart(api):
    config = {
        **RSI_CONFIG,
        "buy_rules": [
            {"indicator": "stoch_k", "params": {"period": 14}, "comparator": "<", "value": 20},
            {"indicator": "price", "params": {}, "comparator": "crosses_above", "value": "donchian_high_20"},
        ],
        "sell_rules": [{"indicator": "adx", "params": {"period": 14}, "comparator": "<", "value": 20}],
        "filters": [
            {"indicator": "volume_ratio", "params": {"period": 20}, "comparator": ">", "value": 1},
            {"indicator": "drawdown", "params": {"period": 90}, "comparator": "<", "value": 30},
            {"indicator": "bb_lower", "params": {"period": 20}, "comparator": "<", "value": "price"},
            {"indicator": "sma", "params": {"period": 50}, "comparator": "<", "value": "price"},
            {"indicator": "roc", "params": {"period": 14}, "comparator": ">", "value": -50},
        ],
    }
    body = api.post("/backtest/", json={"config": config}).json()
    n = len(body["candles"]["time"])
    expected = {"stoch_k_14", "stoch_d_14", "donchian_high_20", "donchian_low_20", "adx_14",
                "volume_ratio_20", "drawdown_90", "bb_lower_20", "bb_middle_20", "bb_upper_20",
                "sma_50", "roc_14"}
    assert set(body["indicators"]) == expected
    assert all(len(v) == n for v in body["indicators"].values())
    # ROC is undefined over its first candles; the payload carries that through as null.
    assert body["indicators"]["roc_14"][:14] == [None] * 14


def test_fear_greed_series_reaches_the_chart(api, monkeypatch):
    import app.services.indicators as indicators

    monkeypatch.setattr(indicators, "get_fear_greed_series",
                        lambda ts: np.linspace(10.0, 90.0, len(ts)))
    config = {**RSI_CONFIG,
              "filters": [{"indicator": "fear_greed", "params": {}, "comparator": "<", "value": 80}]}
    body = api.post("/backtest/", json={"config": config}).json()
    assert set(body["indicators"]) == {"rsi_14", "fear_greed"}
    assert body["indicators"]["fear_greed"][0] == 10.0
    assert body["indicators"]["fear_greed"][-1] == 90.0


def test_sentiment_errors_are_mapped(api, monkeypatch):
    import app.services.indicators as indicators
    from app.services.data_fetcher import MarketDataError

    def boom(_timestamps):
        raise MarketDataError("Alternative.me is down")

    monkeypatch.setattr(indicators, "get_fear_greed_series", boom)
    config = {**RSI_CONFIG,
              "filters": [{"indicator": "fear_greed", "params": {}, "comparator": "<", "value": 80}]}
    resp = api.post("/backtest/", json={"config": config})
    assert resp.status_code == 502 and "Alternative.me is down" in resp.json()["detail"]


def test_stop_loss_and_take_profit_series(api):
    config = {**RSI_CONFIG, "stop_loss_pct": 3, "take_profit_pct": 5}
    body = api.post("/backtest/", json={"config": config}).json()
    n = len(body["candles"]["time"])
    for key in ("stop_loss", "take_profit"):
        assert len(body[key]) == n
        assert any(v is None for v in body[key]) and any(isinstance(v, float) for v in body[key])
    assert "trailing_stop" not in body  # no trailing stop was configured
    assert {t["exit_reason"] for t in body["result"]["trades"]} <= {
        "stop_loss", "take_profit", "sell_rule", "end_of_data"}


def test_breakeven_stop_series_is_emitted_only_when_armed(api):
    """The profit-lock series exists once a trade arms it, and is absent when the feature is off."""
    config = {**SHORT_CONFIG, "cover_rules": [],
              "breakeven_trigger_pct": 2, "breakeven_offset_pct": 0.5}
    body = api.post("/backtest/", json={"config": config}).json()
    levels = body["breakeven_stop"]
    assert len(levels) == len(body["candles"]["time"])
    # null while the trigger has not been cleared, the locked price once it has.
    assert any(v is None for v in levels) and any(isinstance(v, float) for v in levels)
    assert {t["exit_reason"] for t in body["result"]["trades"]} <= {
        "breakeven_stop", "cover_rule", "end_of_data"}

    off = api.post("/backtest/", json={"config": {**SHORT_CONFIG, "cover_rules": []}}).json()
    assert "breakeven_stop" not in off


def test_max_drawdown_halt_is_reported(api):
    body = api.post("/backtest/", json={"config": {**RSI_CONFIG, "max_drawdown_pct": 1}}).json()
    result = body["result"]
    assert result["halted_by_drawdown"] is True
    assert result["drawdown_halt_date"].endswith("Z")
    # Nothing trades after the breaker fires, so equity is flat from there on.
    halt = body["candles"]["time"].index(
        int(pd.Timestamp(result["drawdown_halt_date"]).timestamp()))
    assert len(set(body["equity"][halt:])) == 1


def test_no_halt_is_reported_by_default(api):
    result = api.post("/backtest/", json={"config": RSI_CONFIG}).json()["result"]
    assert result["halted_by_drawdown"] is False
    assert result["drawdown_halt_date"] is None
    assert "stop_loss" not in result and "take_profit" not in result


def test_risk_and_logic_settings_round_trip(api):
    config = {
        **RSI_CONFIG,
        "buy_logic": "OR", "sell_logic": "or",
        "stop_loss_pct": 4.5, "take_profit_pct": 12, "trailing_stop_pct": 8,
        "max_drawdown_pct": 25, "cooldown_candles": 6,
    }
    saved = create(api, config=config)["config"]
    assert saved["buy_logic"] == "or" and saved["sell_logic"] == "or"
    assert saved["stop_loss_pct"] == 4.5 and saved["take_profit_pct"] == 12
    assert saved["trailing_stop_pct"] == 8 and saved["max_drawdown_pct"] == 25
    assert saved["cooldown_candles"] == 6
    assert api.post("/backtest/", json={"config": config}).status_code == 200


@pytest.mark.parametrize("patch, fragment", [
    ({"buy_logic": "xor"}, "buy_logic"),
    ({"sell_logic": "nand"}, "sell_logic"),
    ({"stop_loss_pct": 100}, "stop_loss_pct"),
    ({"trailing_stop_pct": 120}, "trailing_stop_pct"),
    ({"take_profit_pct": 20000}, "take_profit_pct"),
    ({"max_drawdown_pct": 100}, "max_drawdown_pct"),
    ({"cooldown_candles": -1}, "cooldown_candles"),
    ({"cooldown_candles": 1000}, "cooldown_candles"),
])
def test_invalid_risk_settings_are_422(api, patch, fragment):
    resp = api.post("/strategies/", json={"name": "bad", "config": {**RSI_CONFIG, **patch}})
    assert resp.status_code == 422 and fragment in resp.text
    assert api.post("/backtest/", json={"config": {**RSI_CONFIG, **patch}}).status_code == 422


def test_trailing_stop_series(api):
    config = {**RSI_CONFIG, "sell_rules": [], "trailing_stop_atr": 2, "trailing_stop_atr_period": 10}
    body = api.post("/backtest/", json={"config": config}).json()
    assert "atr_10" in body["indicators"]
    stops = body["trailing_stop"]
    assert len(stops) == len(body["candles"]["time"])
    assert any(s is None for s in stops) and any(isinstance(s, float) for s in stops)
    assert body["result"]["total_trades"] > 0
    assert {t["exit_reason"] for t in body["result"]["trades"]} <= {"trailing_stop", "end_of_data"}


def test_backtest_needs_a_strategy_or_config(api):
    assert api.post("/backtest/", json={}).status_code == 400


def test_invalid_saved_config_gives_a_helpful_422(api, fake_db):
    sid = str(uuid.uuid4())
    fake_db.table("strategies").insert({"id": sid, "name": "old", "config": {**RSI_CONFIG, "timeframe": "15m"}}).execute()
    resp = api.post("/backtest/", json={"strategy_id": sid})
    assert resp.status_code == 422
    assert "Open it in the editor" in resp.json()["detail"]
    # Listing stays lenient, so the strategy can still be opened and fixed.
    assert api.get("/strategies/").json()[0]["config"]["timeframe"] == "15m"


def test_market_errors_are_mapped(client, fake_db, monkeypatch):
    from app.services.data_fetcher import MarketDataError

    def boom(*args, **kwargs):
        raise MarketDataError("Binance is down")

    monkeypatch.setattr(backtest_router, "get_btc_data", boom)
    resp = client.post("/backtest/", json={"config": RSI_CONFIG})
    assert resp.status_code == 502 and "Binance is down" in resp.json()["detail"]

    def empty(*args, **kwargs):
        raise ValueError("No BTC/USDT data for this period")

    monkeypatch.setattr(backtest_router, "get_btc_data", empty)
    assert client.post("/backtest/", json={"config": RSI_CONFIG}).status_code == 400


def test_large_responses_are_gzipped(api):
    resp = api.post("/backtest/", json={"config": RSI_CONFIG}, headers={"Accept-Encoding": "gzip"})
    assert resp.headers.get("content-encoding") == "gzip"


def test_cors_preflight_for_vercel_previews(client):
    resp = client.options("/backtest/", headers={
        "Origin": "https://strategy-website-git-feature-x.vercel.app",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "https://strategy-website-git-feature-x.vercel.app"
    assert resp.headers["access-control-max-age"] == "86400"


# ── Short selling & leverage ─────────────────────────────────────────────────

def test_short_only_strategy_round_trips_without_buy_rules(api):
    saved = create(api, name="Short RSI", config=SHORT_CONFIG)["config"]
    assert saved["direction"] == "short" and saved["buy_rules"] == []
    assert saved["short_rules"][0]["value"] == 60.0 and saved["cover_rules"][0]["value"] == 40.0
    assert saved["short_logic"] == "and" and saved["cover_logic"] == "and"
    assert saved["leverage"] == 1.0


def test_short_backtest_reports_engine_v3_and_short_trades(api):
    body = api.post("/backtest/", json={"config": SHORT_CONFIG}).json()
    assert body["engine_version"] == 6
    result = body["result"]
    assert result["total_trades"] > 0
    assert (result["long_trades"], result["short_trades"]) == (0, result["total_trades"])
    assert result["liquidations"] == 0
    assert {t["side"] for t in result["trades"]} == {"short"}
    assert {t["exit_reason"] for t in result["trades"]} <= {"cover_rule", "end_of_data"}
    # Only the active direction's rules reach the chart.
    assert set(body["indicators"]) == {"rsi_14"}


def test_long_and_short_backtest_reports_both_sides(api):
    config = {**RSI_CONFIG, "direction": "both",
              "short_rules": SHORT_RULES, "cover_rules": COVER_RULES}
    result = api.post("/backtest/", json={"config": config}).json()["result"]
    assert result["long_trades"] > 0 and result["short_trades"] > 0
    assert result["long_trades"] + result["short_trades"] == result["total_trades"]
    assert {t["side"] for t in result["trades"]} == {"long", "short"}
    assert {t["exit_reason"] for t in result["trades"]} <= {
        "sell_rule", "cover_rule", "end_of_data"}


def test_direction_long_does_not_render_the_short_sides_indicators(api):
    config = {**RSI_CONFIG, "direction": "long", "short_filters": [
        {"indicator": "sma", "params": {"period": 50}, "comparator": ">", "value": "price"}]}
    body = api.post("/backtest/", json={"config": config}).json()
    assert set(body["indicators"]) == {"rsi_14"}  # sma_50 belongs to the inactive short side


def test_leveraged_backtest_reports_liquidations(api):
    config = {**RSI_CONFIG, "leverage": 20, "position_size_pct": 25}
    saved = create(api, name="Leveraged", config=config)["config"]
    assert saved["leverage"] == 20.0
    result = api.post("/backtest/", json={"config": config}).json()["result"]
    assert result["liquidations"] > 0
    assert {t["exit_reason"] for t in result["trades"]} >= {"liquidation"}
    # Isolated margin: every liquidation loses its allocation and nothing more.
    assert all(t["pnl_pct"] >= -100.0 for t in result["trades"])
    assert result["final_balance"] > 0  # the unallocated 75% is never at risk


@pytest.mark.parametrize("patch, fragment", [
    ({"direction": "sideways"}, "direction"),
    ({"short_logic": "nand"}, "short_logic"),
    ({"cover_logic": "xor"}, "cover_logic"),
    ({"leverage": 0.5}, "leverage"),
    ({"leverage": 25}, "leverage"),
])
def test_invalid_direction_and_leverage_are_422(api, patch, fragment):
    resp = api.post("/strategies/", json={"name": "bad", "config": {**RSI_CONFIG, **patch}})
    assert resp.status_code == 422 and fragment in resp.text
    assert api.post("/backtest/", json={"config": {**RSI_CONFIG, **patch}}).status_code == 422


def test_direction_and_logic_modes_are_normalised(api):
    config = {**SHORT_CONFIG, "direction": "  BOTH  ", "short_logic": "OR", "cover_logic": " Or "}
    saved = create(api, name="Normalised", config=config)["config"]
    assert saved["direction"] == "both"
    assert saved["short_logic"] == "or" and saved["cover_logic"] == "or"


def test_intrabar_fetch_failure_falls_back_gracefully(api, monkeypatch):
    from app.services.data_fetcher import MarketDataError

    def boom(*args, **kwargs):
        raise MarketDataError("sub-bars unavailable")

    monkeypatch.setattr(backtest_router, "get_intrabar_data", boom)
    resp = api.post("/backtest/", json={"config": {**RSI_CONFIG, "trailing_stop_pct": 4.0}})
    assert resp.status_code == 200
    assert "trailing_stop" in resp.json()


def test_event_and_calendar_timeframe_series_reach_the_chart_and_round_trip(api):
    config = {
        "timeframe": "1d",
        "direction": "both",
        "buy_rules": [
            {"indicator": "halving_days", "params": {}, "comparator": ">", "value": -180},
            {"indicator": "halving_days", "params": {}, "comparator": "<", "value": 365},
            {"indicator": "price", "params": {}, "comparator": ">", "value": "ema_20"},
        ],
        "sell_rules": [
            {"indicator": "days_since_halving", "params": {}, "comparator": ">", "value": 365},
        ],
        "filters": [
            {"indicator": "month_of_year", "params": {}, "comparator": ">", "value": 0},
            {"indicator": "day_of_week", "params": {}, "comparator": "<", "value": 8},
        ],
        "short_rules": [
            {"indicator": "days_to_halving", "params": {}, "comparator": ">", "value": 0},
            {"indicator": "day_of_month", "params": {}, "comparator": ">", "value": 0},
        ],
        "cover_rules": [
            {"indicator": "halving_days", "params": {}, "comparator": ">", "value": 730},
        ],
    }
    saved = create(api, name="Halving Hybrid", config=config)["config"]
    assert saved["buy_rules"][0]["indicator"] == "halving_days"
    assert saved["buy_rules"][0]["value"] == -180.0

    resp = api.post("/backtest/", json={"config": config})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    n = len(body["candles"]["time"])
    expected = {
        "ema_20",
        "halving_days",
        "days_since_halving",
        "days_to_halving",
        "month_of_year",
        "day_of_week",
        "day_of_month",
    }
    assert set(body["indicators"]) == expected
    assert all(len(v) == n for v in body["indicators"].values())
    # make_candles starts on 2024-01-01 (Monday, month 1, day 1, 110 days before 2024-04-20 halving).
    assert body["indicators"]["halving_days"][0] == -110.0
    assert body["indicators"]["days_to_halving"][0] == 110.0
    assert body["indicators"]["month_of_year"][0] == 1.0
    assert body["indicators"]["day_of_week"][0] == 1.0
    assert body["indicators"]["day_of_month"][0] == 1.0


def test_backtest_trades_include_entry_and_exit_trigger_details(api):
    body = api.post("/backtest/", json={"config": RSI_CONFIG}).json()
    trades = body["result"]["trades"]
    assert len(trades) > 0
    for t in trades:
        assert t["entry_reason"] == "buy_rule"
        assert isinstance(t["entry_detail"], str) and "RSI(14)" in t["entry_detail"]
        assert isinstance(t["exit_detail"], str) and len(t["exit_detail"]) > 0


# ── Engine v5 ────────────────────────────────────────────────────────────────

MTF_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    "filters": [{"indicator": "ema", "params": {"period": 20}, "comparator": "<",
                 "value": "price", "timeframe": "1d"}],
    "timeframe": "1h",
}


@pytest.fixture
def fake_htf_market(monkeypatch):
    """Serve synthetic daily candles to ``compute_mtf_indicators`` instead of calling Binance."""
    from app.services import indicators as ind
    from app.tests.conftest import make_candles

    calls = []

    def fake_get_market_data(coin="BTC", timeframe="1h", lookback_days=365,
                             start_date=None, end_date=None):
        calls.append(timeframe)
        return make_candles(120, seed=11, freq="1D", start="2023-11-01")

    monkeypatch.setattr(ind, "get_market_data", fake_get_market_data)
    return calls


def test_backtest_reports_engine_v5(api):
    body = api.post("/backtest/", json={"config": RSI_CONFIG}).json()
    assert body["engine_version"] == 6
    assert body["result"]["total_funding"] == 0.0
    assert body["result"]["total_slippage"] == 0.0
    assert all(t["funding_pnl"] == 0.0 for t in body["result"]["trades"])


def test_backtest_reports_the_quant_analytics(api):
    """Every deeper-analytics field serialises cleanly, with no nulls where a number is promised."""
    result = api.post("/backtest/", json={"config": RSI_CONFIG}).json()["result"]
    assert result["total_trades"] > 0

    for key in ("sortino_ratio", "calmar_ratio", "cagr_pct", "expectancy_pct", "avg_win_pct",
                "avg_loss_pct", "best_trade_pct", "worst_trade_pct", "avg_trade_duration_hours",
                "avg_mae_pct", "avg_mfe_pct"):
        assert key in result, key
    assert isinstance(result["max_consecutive_wins"], int)
    assert isinstance(result["max_consecutive_losses"], int)
    assert result["expectancy_pct"] == result["avg_trade_pct"]
    assert result["worst_trade_pct"] <= result["avg_trade_pct"] <= result["best_trade_pct"]
    assert result["avg_mae_pct"] <= 0.0 <= result["avg_mfe_pct"]

    # 400 hourly candles from 2024-01-01 cover a little over two weeks of one month...
    assert [(m["year"], m["month"]) for m in result["monthly_returns"]] == [(2024, 1)]
    # ...which is far too short a window to honestly annualise.
    assert result["cagr_pct"] is None and result["calmar_ratio"] is None

    for trade in result["trades"]:
        assert trade["mae_pct"] <= 0.0 <= trade["mfe_pct"]
        assert trade["duration_hours"] >= 0.0


def test_backtest_returns_multi_timeframe_indicator_series(api, fake_htf_market):
    body = api.post("/backtest/", json={"config": MTF_CONFIG})
    assert body.status_code == 200, body.text
    payload = body.json()
    assert fake_htf_market == ["1d"]  # exactly one higher-timeframe fetch

    indicators = payload["indicators"]
    bars = len(payload["candles"]["time"])
    # The daily EMA the filter reads, plus the daily close it compares against.
    assert "ema_20@1d" in indicators and "close@1d" in indicators and "rsi_14" in indicators
    assert len(indicators["ema_20@1d"]) == bars and len(indicators["close@1d"]) == bars
    # The strategy's own close stays out of `indicators`: it is already in `candles`.
    assert "close" not in indicators


def test_a_rule_timeframe_below_the_strategy_timeframe_is_rejected_by_the_api(api):
    # A 1d rule on a 1w strategy looks *down*, which cannot be done without lookahead.
    resp = api.post("/backtest/", json={"config": {**MTF_CONFIG, "timeframe": "1w"}})
    assert resp.status_code == 422
    assert "cannot be shorter" in resp.text


def test_a_rule_timeframe_equal_to_the_strategy_timeframe_is_accepted_by_the_api(api):
    """It is simply a base-timeframe rule, so no higher-timeframe fetch happens at all."""
    resp = api.post("/backtest/", json={"config": {**MTF_CONFIG, "timeframe": "1d"}})
    assert resp.status_code == 200, resp.text
    assert "ema_20@1d" not in resp.json()["indicators"]
    assert "ema_20" in resp.json()["indicators"]


def test_slippage_reaches_the_engine(api):
    body = api.post("/backtest/", json={"config": {**RSI_CONFIG, "slippage_pct": 0.1}}).json()
    assert body["result"]["total_slippage"] > 0.0
    # Worse fills cannot improve the outcome of the very same signals.
    clean = api.post("/backtest/", json={"config": RSI_CONFIG}).json()
    assert body["result"]["final_balance"] < clean["result"]["final_balance"]


def test_historical_funding_is_fetched_and_passed_to_the_engine(api, monkeypatch):
    """The router asks ``funding_fetcher`` for the window it is about to simulate."""
    calls = []

    def fake_get_funding_rates(coin, start_ms, end_ms, exchange="binance"):
        calls.append((coin, start_ms, end_ms, exchange))
        # One settlement every 8h across the whole window, all charged to longs.
        times = np.arange(start_ms, end_ms, 28_800_000, dtype=np.int64)
        return times, np.full(len(times), 0.0001)

    monkeypatch.setattr(backtest_router, "get_funding_rates", fake_get_funding_rates)
    config = {**RSI_CONFIG, "funding_mode": "historical", "exchange": "hyperliquid"}
    body = api.post("/backtest/", json={"config": config}).json()

    assert len(calls) == 1
    coin, start_ms, end_ms, exchange = calls[0]
    assert coin == "BTC" and exchange == "hyperliquid"
    # 400 hourly candles, and the window runs to the end of the last one.
    assert end_ms - start_ms == 400 * 3_600_000
    # A long-only strategy can only ever pay a positive funding rate.
    assert body["result"]["total_funding"] < 0.0


@pytest.mark.parametrize("funding_mode", ["off", "fixed"])
def test_funding_history_is_not_fetched_unless_it_is_asked_for(api, monkeypatch, funding_mode):
    def fail(*_args, **_kwargs):
        raise AssertionError("funding history must not be fetched for this mode")

    monkeypatch.setattr(backtest_router, "get_funding_rates", fail)
    config = {**RSI_CONFIG, "funding_mode": funding_mode, "funding_rate_8h": 0.01}
    resp = api.post("/backtest/", json={"config": config})
    assert resp.status_code == 200, resp.text
    # "fixed" needs no history at all; it charges the configured rate on the 8h grid.
    assert resp.json()["result"]["total_funding"] <= 0.0
