"""Cross-coin batch backtesting and the combined portfolio equity curve."""
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.models_research import CoinBacktestRow, PortfolioRequest
from app.services import portfolio
from app.services.portfolio import _CoinRun, _pair_correlation, run_portfolio_backtest

# 150 daily candles from 2024-01-01. Two mirror-image price waves: whenever one is at a peak the
# other is at a trough, which is exactly the shape diversification is supposed to exploit.
N = 150
_I = np.arange(N, dtype=np.float64)
UP_DOWN = 100.0 * (1.0 + 0.30 * np.sin(2.0 * np.pi * _I / 50.0))
DOWN_UP = 100.0 * (1.0 - 0.30 * np.sin(2.0 * np.pi * _I / 50.0))

# Buy on the first candle RSI exists for and never sell: the equity curve is then a pure function
# of the price series, so every number below can be derived by hand.
HOLD_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 0}],
    "sell_rules": [],
    "timeframe": "1d",
    "start_date": "2024-01-01",
    "end_date": "2024-05-29",
    "initial_balance": 10000.0,
}
INITIAL = HOLD_CONFIG["initial_balance"]


def candles(closes, start: str = "2024-01-01") -> pd.DataFrame:
    close = np.asarray(closes, dtype=np.float64)
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=len(close), freq="1D", tz="UTC"),
        "open": open_,
        "high": np.maximum(open_, close),
        "low": np.minimum(open_, close),
        "close": close,
        "volume": np.full(len(close), 1000.0),
    })


@pytest.fixture
def market(monkeypatch):
    """Serve per-coin synthetic candles instead of calling a venue.

    ``frames[symbol]`` is what that coin's history is; ``errors[symbol]`` makes the fetch fail the
    way a coin that had not launched yet does.
    """
    frames: dict[str, pd.DataFrame] = {}
    errors: dict[str, Exception] = {}

    def fetch(symbol: str) -> pd.DataFrame:
        if symbol in errors:
            raise errors[symbol]
        frame = frames.get(symbol)
        if frame is None:
            raise ValueError(f"No {symbol} candles for this period")
        return frame.copy()

    monkeypatch.setattr(portfolio, "get_btc_data", lambda *a, **k: fetch("BTC"))
    monkeypatch.setattr(portfolio, "get_market_data", lambda coin, *a, **k: fetch(coin))
    monkeypatch.setattr(portfolio, "get_intrabar_data", lambda *a, **k: None)
    frames["BTC"] = candles(UP_DOWN)
    frames["ETH"] = candles(DOWN_UP)
    return {"frames": frames, "errors": errors}


@pytest.fixture
def api(market):
    return TestClient(app)


def request(**kwargs) -> PortfolioRequest:
    return PortfolioRequest(config=HOLD_CONFIG, **kwargs)


def rows_by_coin(data) -> dict[str, CoinBacktestRow]:
    return {row.coin: row for row in data.coins}


# ── Request validation ───────────────────────────────────────────────────────

def test_coins_are_normalized_and_deduplicated():
    req = request(coins=[" btc ", "eth", "BTC", "sol"])
    assert req.coins == ["BTC", "ETH", "SOL"]


def test_portfolio_needs_at_least_two_distinct_coins():
    with pytest.raises(ValidationError, match="at least 2"):
        request(coins=["BTC"])
    with pytest.raises(ValidationError, match="at least 2"):
        request(coins=["BTC", "btc"])


def test_unknown_coins_are_rejected():
    with pytest.raises(ValidationError):
        request(coins=["BTC", "PEPE"])


def test_custom_weights_default_missing_coins_to_zero():
    req = request(coins=["BTC", "ETH", "SOL"], allocation="custom", weights={"btc": 3, "eth": 1})
    assert req.weights == {"BTC": 3.0, "ETH": 1.0, "SOL": 0.0}


def test_custom_weights_reject_negative_and_non_numeric():
    with pytest.raises(ValidationError, match="0 or more"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": -1, "ETH": 1})
    with pytest.raises(ValidationError, match="0 or more"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": float("nan"), "ETH": 1})
    with pytest.raises(ValidationError, match="0 or more"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": float("inf"), "ETH": 1})
    with pytest.raises(ValidationError, match="valid number"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": "lots"})


def test_custom_weights_must_fund_at_least_one_selected_coin():
    with pytest.raises(ValidationError, match="more than 0"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": 0, "ETH": 0})
    # Weight on a coin that is not in the portfolio funds nothing.
    with pytest.raises(ValidationError, match="more than 0"):
        request(coins=["BTC", "ETH"], allocation="custom", weights={"SOL": 5})
    # Equal weight never reads `weights`, so a nonsense one cannot fail the request.
    assert request(coins=["BTC", "ETH"], weights={"BTC": 0, "ETH": 0}).allocation == "equal"


# ── Equal-weight aggregation ─────────────────────────────────────────────────

def test_equal_weight_portfolio_is_the_weighted_average_of_its_coins(market):
    data = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    rows = rows_by_coin(data)

    assert data.available_coins == 2
    assert [row.weight_pct for row in data.coins] == [50.0, 50.0]
    # Both coins ran the whole requested window, so the union grid is each coin's own grid.
    assert data.times == rows["BTC"].times == rows["ETH"].times
    assert len(data.times) == N

    for index in range(N):
        combined = 0.5 * rows["BTC"].equity[index] + 0.5 * rows["ETH"].equity[index]
        assert data.equity[index] == pytest.approx(combined, abs=0.02)

    expected_final = 0.5 * rows["BTC"].final_balance + 0.5 * rows["ETH"].final_balance
    assert data.final_balance == pytest.approx(expected_final, abs=0.02)
    assert data.roi_pct == pytest.approx((expected_final / INITIAL - 1.0) * 100.0, abs=0.01)

    # Buy & hold is the same blend of each coin's own buy & hold.
    expected_bh = sum(0.5 * (1.0 + rows[c].buy_hold_roi_pct / 100.0) for c in ("BTC", "ETH"))
    assert data.buy_hold_roi_pct == pytest.approx((expected_bh - 1.0) * 100.0, abs=0.02)
    for coin, closes in (("BTC", UP_DOWN), ("ETH", DOWN_UP)):
        assert rows[coin].buy_hold_roi_pct == pytest.approx(
            (closes[-1] / closes[0] - 1.0) * 100.0, abs=0.01)

    # Costs are charged at the capital each coin actually traded, not at full size twice over.
    assert data.total_fees == pytest.approx(
        0.5 * rows["BTC"].total_fees + 0.5 * rows["ETH"].total_fees, abs=0.02)
    assert data.total_trades == rows["BTC"].total_trades + rows["ETH"].total_trades


def test_anti_correlated_coins_cut_the_drawdown(market):
    data = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    rows = rows_by_coin(data)

    avg = round((rows["BTC"].max_drawdown + rows["ETH"].max_drawdown) / 2, 2)
    assert data.avg_single_coin_max_drawdown == avg
    assert data.max_drawdown < avg  # the whole point of holding both
    assert data.diversification_dd_reduction == round(avg - data.max_drawdown, 2)
    assert data.diversification_dd_reduction > 0


def test_monthly_returns_compound_to_the_portfolio_return(market):
    data = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    assert len(data.monthly_returns) >= 2
    compounded = 1.0
    for month in data.monthly_returns:
        compounded *= 1.0 + month.return_pct / 100.0
    assert (compounded - 1.0) * 100.0 == pytest.approx(data.roi_pct, abs=0.2)


def test_alpha_is_the_edge_over_each_coins_own_buy_and_hold(market):
    data = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    for row in data.coins:
        assert row.alpha_pct == pytest.approx(row.roi_pct - row.buy_hold_roi_pct, abs=0.01)
    assert data.profitable_coins == sum(1 for r in data.coins if (r.roi_pct or 0) > 0)
    assert data.beat_bh_coins == sum(
        1 for r in data.coins if (r.roi_pct or 0) > (r.buy_hold_roi_pct or 0))


# ── Custom weights ───────────────────────────────────────────────────────────

def test_custom_weights_shift_the_portfolio_towards_the_heavier_coin(market):
    equal = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    tilted = run_portfolio_backtest(
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": 75, "ETH": 25}))

    assert [row.weight_pct for row in tilted.coins] == [75.0, 25.0]
    rows = rows_by_coin(tilted)
    expected = 0.75 * rows["BTC"].final_balance + 0.25 * rows["ETH"].final_balance
    assert tilted.final_balance == pytest.approx(expected, abs=0.02)
    # Same per-coin results either way; only the blend changed.
    assert rows["BTC"].final_balance == rows_by_coin(equal)["BTC"].final_balance
    assert tilted.final_balance != equal.final_balance


def test_relative_weights_are_scale_free(market):
    a = run_portfolio_backtest(
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": 3, "ETH": 1}))
    b = run_portfolio_backtest(
        request(coins=["BTC", "ETH"], allocation="custom", weights={"BTC": 300, "ETH": 100}))
    assert a.final_balance == b.final_balance
    assert [r.weight_pct for r in a.coins] == [75.0, 25.0]


# ── Partial histories and unavailable coins ──────────────────────────────────

def test_a_coin_that_lists_mid_window_sits_in_cash_until_it_launches(market):
    late = market["frames"]["BTC"].iloc[60:].reset_index(drop=True)
    market["frames"]["ETH"] = late

    data = run_portfolio_backtest(request(coins=["BTC", "ETH"]))
    rows = rows_by_coin(data)
    assert rows["ETH"].listing_clamped is True
    assert rows["BTC"].listing_clamped is False
    assert rows["ETH"].actual_start_date.startswith("2024-03-01")

    # The whole window is still covered, and the half of the account waiting for ETH holds its
    # value exactly — no NaN, no spike on the candle it joins.
    assert len(data.times) == N
    assert all(np.isfinite(data.equity))
    for index in range(60):
        assert data.equity[index] == pytest.approx(
            0.5 * rows["BTC"].equity[index] + 0.5 * INITIAL, abs=0.02)
    joined = data.equity[60]
    assert joined == pytest.approx(0.5 * rows["BTC"].equity[60] + 0.5 * rows["ETH"].equity[0], abs=0.02)
    assert abs(joined - data.equity[59]) < INITIAL * 0.2  # continuous across the join


def test_one_unavailable_coin_does_not_abort_the_portfolio(market):
    market["errors"]["HYPE"] = ValueError("HYPE has no candles before 2024-12-05")

    data = run_portfolio_backtest(request(coins=["BTC", "HYPE", "ETH"]))
    rows = rows_by_coin(data)
    assert [row.coin for row in data.coins] == ["BTC", "HYPE", "ETH"]  # requested order kept
    assert rows["HYPE"].status == "unavailable"
    assert "2024-12-05" in rows["HYPE"].error
    assert rows["HYPE"].weight_pct == 0.0 and rows["HYPE"].equity == []

    assert data.available_coins == 2
    assert rows["BTC"].weight_pct + rows["ETH"].weight_pct == 100.0
    assert data.correlation_coins == ["BTC", "ETH"]


def test_custom_weights_are_renormalized_over_the_coins_that_ran(market):
    market["errors"]["SOL"] = ValueError("SOL is unavailable")
    data = run_portfolio_backtest(request(
        coins=["BTC", "ETH", "SOL"], allocation="custom", weights={"BTC": 25, "ETH": 25, "SOL": 50}))
    rows = rows_by_coin(data)
    assert rows["BTC"].weight_pct == 50.0 and rows["ETH"].weight_pct == 50.0
    assert rows["SOL"].weight_pct == 0.0


def test_custom_weights_fall_back_to_equal_when_every_available_coin_is_zero(market):
    market["errors"]["SOL"] = ValueError("SOL is unavailable")
    data = run_portfolio_backtest(request(
        coins=["BTC", "ETH", "SOL"], allocation="custom", weights={"SOL": 10}))
    rows = rows_by_coin(data)
    assert rows["BTC"].weight_pct == 50.0 and rows["ETH"].weight_pct == 50.0


def test_a_market_outage_on_every_coin_is_an_error(market):
    market["errors"]["BTC"] = ValueError("no candles")
    market["errors"]["ETH"] = ValueError("no candles")
    with pytest.raises(ValueError, match="No selected coins had market data"):
        run_portfolio_backtest(request(coins=["BTC", "ETH"]))


# ── Correlation ──────────────────────────────────────────────────────────────

def make_run(coin: str, times: list[int], equity: list[float]) -> _CoinRun:
    array = np.asarray(equity, dtype=np.float64)
    return _CoinRun(
        row=CoinBacktestRow(coin=coin, status="ok"),
        times_ms=np.asarray(times, dtype=np.int64),
        equity=array,
        closes=array,
    )


DAY_MS = 86_400_000
RETURNS = np.array([0.01, -0.02, 0.015, 0.004, -0.011, 0.02, -0.003, 0.012, -0.018, 0.006])
STAMPS = [i * DAY_MS for i in range(len(RETURNS) + 1)]


def curve(returns: np.ndarray) -> list[float]:
    return (10_000.0 * np.concatenate([[1.0], np.cumprod(1.0 + returns)])).tolist()


def test_identical_curves_correlate_perfectly():
    a = make_run("BTC", STAMPS, curve(RETURNS))
    b = make_run("ETH", STAMPS, curve(RETURNS))
    assert _pair_correlation(a, b) == 1.0


def test_mirrored_returns_correlate_perfectly_negatively():
    a = make_run("BTC", STAMPS, curve(RETURNS))
    b = make_run("ETH", STAMPS, curve(-RETURNS))
    assert _pair_correlation(a, b) == -1.0


def test_correlation_needs_enough_overlapping_candles():
    a = make_run("BTC", STAMPS, curve(RETURNS))
    # Only the last 5 timestamps are shared: 4 return pairs, which says nothing.
    short = STAMPS[-5:] + [STAMPS[-1] + DAY_MS * (i + 1) for i in range(6)]
    b = make_run("ETH", short, curve(np.resize(RETURNS, len(short) - 1)))
    assert _pair_correlation(a, b) is None


def test_a_flat_curve_correlates_with_nothing():
    a = make_run("BTC", STAMPS, curve(RETURNS))
    b = make_run("ETH", STAMPS, [10_000.0] * len(STAMPS))
    assert _pair_correlation(a, b) is None


def test_correlation_matrix_is_symmetric_with_a_unit_diagonal(market):
    market["frames"]["SOL"] = candles(UP_DOWN * 1.5)
    data = run_portfolio_backtest(request(coins=["BTC", "ETH", "SOL"]))

    size = len(data.correlation_coins)
    assert data.correlation_coins == ["BTC", "ETH", "SOL"]
    assert len(data.correlation_matrix) == size
    for i in range(size):
        assert data.correlation_matrix[i][i] == 1.0
        for j in range(size):
            assert data.correlation_matrix[i][j] == data.correlation_matrix[j][i]
    # BTC and SOL are the same wave scaled, so they move together; ETH is the mirror image.
    assert data.correlation_matrix[0][2] > 0.9
    assert data.correlation_matrix[0][1] < -0.5


# ── API ──────────────────────────────────────────────────────────────────────

def test_portfolio_endpoint_returns_the_combined_run(api):
    response = api.post("/backtest/portfolio", json={"config": HOLD_CONFIG, "coins": ["BTC", "ETH"]})
    assert response.status_code == 200
    body = response.json()
    assert body["allocation"] == "equal"
    assert body["available_coins"] == 2
    assert [c["coin"] for c in body["coins"]] == ["BTC", "ETH"]
    assert len(body["times"]) == len(body["equity"]) == len(body["benchmark"]) == N
    assert body["initial_balance"] == INITIAL
    assert body["elapsed_ms"] >= 0


def test_portfolio_endpoint_rejects_an_invalid_request(api):
    one_coin = api.post("/backtest/portfolio", json={"config": HOLD_CONFIG, "coins": ["BTC"]})
    assert one_coin.status_code == 422
    bad_weights = api.post("/backtest/portfolio", json={
        "config": HOLD_CONFIG, "coins": ["BTC", "ETH"], "allocation": "custom",
        "weights": {"BTC": 0, "ETH": 0},
    })
    assert bad_weights.status_code == 422


def test_portfolio_endpoint_reports_a_period_with_no_data_at_all(api, market):
    market["errors"]["BTC"] = ValueError("no candles")
    market["errors"]["ETH"] = ValueError("no candles")
    response = api.post("/backtest/portfolio", json={"config": HOLD_CONFIG, "coins": ["BTC", "ETH"]})
    assert response.status_code == 400
    assert "No selected coins" in response.json()["detail"]


def test_portfolio_route_is_not_read_as_a_strategy_id(api):
    """POST /backtest/portfolio must never fall through to GET /backtest/{strategy_id}."""
    assert api.post("/backtest/portfolio", json={"config": HOLD_CONFIG}).status_code == 200
