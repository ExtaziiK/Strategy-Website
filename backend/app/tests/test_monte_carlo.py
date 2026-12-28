"""Monte Carlo stress test: trade-return extraction, the vectorised simulation and the API."""
import math
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.models import StrategyConfigInput
from app.models_research import MC_HISTOGRAM_BINS, MC_MAX_BAND_POINTS, MonteCarloRequest
from app.services import optimizer
from app.services.backtester import run_backtest
from app.services.indicators import compute_mtf_indicators
from app.services.monte_carlo import (
    band_indices,
    max_drawdown_pct,
    monte_carlo_from_trades,
    run_monte_carlo,
    simulate_equity_paths,
    trade_equity_path,
)
from app.tests.conftest import make_candles

RSI_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 45}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 55}],
    "timeframe": "1h",
}
# Fractional sizing plus a partial take profit: per-trade dollars and per-trade account returns
# are no longer the same thing, which is exactly what the extraction has to get right.
SCALED_CONFIG = {
    **RSI_CONFIG,
    "position_size_pct": 60,
    "take_profit_pct": 3,
    "partial_tp_pct": 1.0,
    "partial_tp_size_pct": 50,
}


def random_pnls(n: int, seed: int = 0, mean: float = 8.0, sd: float = 120.0) -> list[float]:
    """Cent-rounded P&Ls, like the engine's trade records."""
    return [round(float(x), 2) for x in np.random.default_rng(seed).normal(mean, sd, n)]


def simulate(pnls, method="bootstrap", simulations=500, seed=42, ruin=50.0, initial=10_000.0,
             final=None):
    final = initial + sum(pnls) if final is None else final
    return monte_carlo_from_trades(pnls, initial, final, simulations=simulations, method=method,
                                   ruin_drawdown_pct=ruin, seed=seed)


def assert_all_finite(value):
    """No NaN / inf anywhere in a (nested) response."""
    if isinstance(value, float):
        assert math.isfinite(value), value
    elif isinstance(value, dict):
        for item in value.values():
            assert_all_finite(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            assert_all_finite(item)


def assert_invariants(s):
    assert len(s.bands) >= 1 and s.bands[0].trade_index == 0
    assert s.bands[-1].trade_index == s.trade_count
    for band in s.bands:
        assert band.p5 <= band.p25 <= band.p50 <= band.p75 <= band.p95
    assert 0.0 <= s.prob_profit_pct <= 100.0
    assert 0.0 <= s.prob_ruin_pct <= 100.0
    assert 0.0 <= s.median_max_drawdown_pct <= s.p95_max_drawdown_pct <= s.worst_max_drawdown_pct <= 100.0
    assert s.p5_final_balance <= s.median_final_balance <= s.p95_final_balance
    assert s.p5_roi_pct <= s.median_roi_pct <= s.p95_roi_pct
    assert len(s.final_roi_histogram) == MC_HISTOGRAM_BINS
    assert sum(b.count for b in s.final_roi_histogram) == s.simulations
    for b in s.final_roi_histogram:
        assert b.bin_min <= b.bin_max
    assert 1 <= len(s.sample_paths) <= 15
    for path in s.sample_paths:
        assert len(path) == len(s.bands)
    assert_all_finite(s.model_dump())


# ── Trade-return extraction ──────────────────────────────────────────────────

def test_factors_compound_back_to_the_final_balance():
    pnls = random_pnls(300)
    final = 10_000.0 + sum(pnls) + 0.37  # a few cents of rounding drift, as the engine leaves
    equity, factors = trade_equity_path(pnls, 10_000.0, final)
    assert equity[0] == 10_000.0 and equity[-1] == final
    assert len(factors) == len(pnls) == len(equity) - 1
    assert 10_000.0 * np.prod(factors) == pytest.approx(final, rel=1e-12)
    np.testing.assert_allclose(10_000.0 * np.cumprod(factors), equity[1:], rtol=1e-12)
    # The drift is spread at well under a cent per trade, never dumped on one trade.
    assert np.abs(np.diff(equity) - np.asarray(pnls)).max() < 0.005


def test_factors_are_account_level_not_dollar_level():
    # +1000 on 10k is +10%; the same +1000 on 20k later is only +5%.
    _, factors = trade_equity_path([10_000.0, 1_000.0], 10_000.0, 21_000.0)
    np.testing.assert_allclose(factors, [2.0, 1.05])


def test_a_wipe_out_is_floored_at_zero_and_stays_there():
    # A liquidation at full size loses exactly the account (the engine floors proceeds at 0).
    equity, factors = trade_equity_path([500.0, -10_500.0], 10_000.0, 0.0)
    assert equity.tolist() == [10_000.0, 10_500.0, 0.0]
    assert factors.tolist() == [1.05, 0.0]
    # Sub-cent dust left by rounding is a wiped-out account too, and nothing revives it.
    equity, factors = trade_equity_path([-9_999.998, 0.0], 10_000.0, 0.002)
    assert equity.tolist() == [10_000.0, 0.0, 0.0] and factors.tolist() == [0.0, 1.0]


def test_drift_beyond_cent_rounding_is_logged(caplog):
    with caplog.at_level("WARNING", logger="app.services.monte_carlo"):
        trade_equity_path([100.0, 200.0], 10_000.0, 10_300.01)
    assert not caplog.records  # a cent is rounding
    with caplog.at_level("WARNING", logger="app.services.monte_carlo"):
        equity, _ = trade_equity_path([100.0, 200.0], 10_000.0, 10_400.0)
    assert "away from the final balance" in caplog.text
    assert equity[-1] == 10_400.0  # still anchored, so the response stays self-consistent


def test_no_trades_is_just_the_initial_balance():
    equity, factors = trade_equity_path([], 10_000.0, 10_000.0)
    assert equity.tolist() == [10_000.0] and factors.size == 0


def test_max_drawdown_pct():
    assert max_drawdown_pct(np.array([100.0, 120.0, 60.0, 130.0])) == pytest.approx(50.0)
    assert max_drawdown_pct(np.array([100.0, 110.0, 120.0])) == pytest.approx(0.0)
    rows = max_drawdown_pct(np.array([[100.0, 50.0, 100.0], [100.0, 0.0, 0.0]]))
    np.testing.assert_allclose(rows, [50.0, 100.0])


def test_band_indices_thin_long_runs_but_keep_both_ends():
    assert band_indices(0).tolist() == [0]
    assert band_indices(250).tolist() == list(range(251))
    idx = band_indices(1234)
    assert len(idx) == MC_MAX_BAND_POINTS and idx[0] == 0 and idx[-1] == 1234
    assert (np.diff(idx) > 0).all()


# ── Simulation ───────────────────────────────────────────────────────────────

def test_shuffle_keeps_every_final_balance_and_varies_the_drawdown():
    pnls = random_pnls(200, seed=3)
    final = 10_000.0 + sum(pnls)
    _, factors = trade_equity_path(pnls, 10_000.0, final)
    paths = simulate_equity_paths(factors, 10_000.0, 2000, "shuffle", np.random.default_rng(42))
    assert paths.shape == (2000, 201)
    assert (paths[:, 0] == 10_000.0).all()
    np.testing.assert_allclose(paths[:, -1], final, rtol=1e-9)
    drawdowns = max_drawdown_pct(paths)
    assert drawdowns.std() > 0.5  # the path really is reshuffled
    # Every row is a permutation of the real trades, not a resample.
    first_row = np.sort(paths[0, 1:] / paths[0, :-1])
    np.testing.assert_allclose(first_row, np.sort(factors), rtol=1e-9)


def test_shuffle_summary():
    pnls = random_pnls(200, seed=3)
    s = simulate(pnls, method="shuffle", simulations=1000)
    assert_invariants(s)
    assert s.method == "shuffle" and s.trade_count == 200
    assert s.p5_final_balance == s.median_final_balance == s.p95_final_balance == s.actual_final_balance
    assert s.median_roi_pct == s.actual_roi_pct
    assert s.prob_profit_pct == (100.0 if s.actual_final_balance > 10_000 else 0.0)
    last = s.bands[-1]
    assert last.p5 == last.p95 == last.actual == s.actual_final_balance
    assert s.p95_max_drawdown_pct > s.median_max_drawdown_pct  # drawdowns do vary
    assert sum(1 for b in s.final_roi_histogram if b.count) == 1  # one spike, not float noise


def test_bootstrap_summary():
    pnls = random_pnls(200, seed=3)
    s = simulate(pnls, method="bootstrap", simulations=1000)
    assert_invariants(s)
    assert s.method == "bootstrap" and s.simulations == 1000
    assert s.p5_final_balance < s.median_final_balance < s.p95_final_balance  # returns vary too
    assert sum(1 for b in s.final_roi_histogram if b.count) > 3
    assert s.bands[-1].actual == s.actual_final_balance
    assert s.bands[0].p5 == s.bands[0].p95 == s.bands[0].actual == 10_000.0


def test_bootstrap_of_identical_trades_is_the_actual_path():
    # Equal *account* returns: +1% compounding, so every resample is the same sequence.
    initial = 10_000.0
    equity = initial * 1.01 ** np.arange(11)
    pnls = np.diff(equity).tolist()
    s = simulate(pnls, method="bootstrap", initial=initial, final=float(equity[-1]))
    for band in s.bands:
        assert band.p5 == band.p95 == pytest.approx(band.actual, abs=0.011)
    assert s.prob_profit_pct == 100.0 and s.worst_max_drawdown_pct == 0.0


def test_seed_makes_runs_reproducible():
    pnls = random_pnls(150, seed=9)
    for method in ("bootstrap", "shuffle"):
        a = simulate(pnls, method=method, seed=123).model_dump(exclude={"elapsed_ms"})
        b = simulate(pnls, method=method, seed=123).model_dump(exclude={"elapsed_ms"})
        c = simulate(pnls, method=method, seed=124).model_dump(exclude={"elapsed_ms"})
        assert a == b
        assert a["sample_paths"] != c["sample_paths"]


def test_ruin_probability():
    # Every permutation contains the -60% trade, so every path draws down at least 60%.
    pnls = [500.0, 300.0, -6_480.0, 200.0, 100.0]
    s = simulate(pnls, method="shuffle", ruin=50.0)
    assert s.prob_ruin_pct == 100.0 and s.median_max_drawdown_pct >= 60.0
    assert simulate(pnls, method="shuffle", ruin=95.0).prob_ruin_pct == 0.0
    # A strategy that never loses never draws down.
    calm = simulate([50.0] * 30, method="bootstrap", ruin=5.0)
    assert calm.prob_ruin_pct == 0.0 and calm.worst_max_drawdown_pct == 0.0


def test_a_wipe_out_trade_spreads_through_the_bootstrap_without_nan():
    pnls = [400.0] * 20 + [-18_000.0]  # the last trade liquidates the whole account
    s = simulate(pnls, method="bootstrap", final=0.0, simulations=500)
    assert_invariants(s)
    assert s.actual_final_balance == 0.0 and s.actual_max_drawdown_pct == 100.0
    assert s.worst_max_drawdown_pct == 100.0
    assert 0.0 < s.prob_ruin_pct < 100.0  # most, but not all, resamples draw the wipe-out


def test_overflowing_paths_stay_finite():
    factors = np.array([2.0] * 1200 + [0.0])  # 2 ** 1200 overflows float64
    paths = simulate_equity_paths(factors, 1.0, 200, "bootstrap", np.random.default_rng(1))
    assert np.isfinite(paths).all() and (paths >= 0).all()
    assert np.isfinite(max_drawdown_pct(paths)).all()


@pytest.mark.parametrize("method", ["bootstrap", "shuffle"])
def test_no_trades(method):
    s = simulate([], method=method)
    assert_invariants(s)
    assert s.trade_count == 0 and len(s.bands) == 1
    band = s.bands[0]
    assert band.p5 == band.p50 == band.p95 == band.actual == 10_000.0
    assert s.actual_final_balance == s.median_final_balance == 10_000.0
    assert s.prob_profit_pct == 0.0 and s.prob_ruin_pct == 0.0
    assert s.worst_max_drawdown_pct == 0.0 and s.actual_roi_pct == 0.0


@pytest.mark.parametrize("method", ["bootstrap", "shuffle"])
@pytest.mark.parametrize("pnl", [250.0, -400.0])
def test_one_trade(method, pnl):
    s = simulate([pnl], method=method)
    assert_invariants(s)
    assert s.trade_count == 1 and [b.trade_index for b in s.bands] == [0, 1]
    for band, expected in zip(s.bands, (10_000.0, 10_000.0 + pnl)):
        assert band.p5 == band.p50 == band.p95 == band.actual == expected
    assert s.median_final_balance == s.actual_final_balance == 10_000.0 + pnl
    assert s.prob_profit_pct == (100.0 if pnl > 0 else 0.0)
    assert s.median_max_drawdown_pct == s.actual_max_drawdown_pct == (4.0 if pnl < 0 else 0.0)


def test_long_runs_are_downsampled():
    s = simulate(random_pnls(600, seed=5), method="bootstrap", simulations=200)
    assert_invariants(s)
    assert len(s.bands) == MC_MAX_BAND_POINTS and s.bands[-1].trade_index == 600
    assert all(len(p) == MC_MAX_BAND_POINTS for p in s.sample_paths)


@pytest.mark.parametrize("method", ["bootstrap", "shuffle"])
def test_2000_simulations_over_500_trades_is_fast(method):
    pnls = random_pnls(500, seed=11)
    simulate(pnls, method=method, simulations=2000)  # warm-up
    started = time.perf_counter()
    s = simulate(pnls, method=method, simulations=2000)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert_invariants(s)
    # The target is < 100 ms (it runs in ~30-50 ms); the bound leaves room for a loaded CI box
    # while still catching an accidental per-path Python loop, which would take seconds.
    assert elapsed_ms < 500, f"{elapsed_ms:.0f} ms"


# ── Request validation ───────────────────────────────────────────────────────

def test_request_defaults():
    req = MonteCarloRequest(config=RSI_CONFIG)
    assert (req.simulations, req.method, req.ruin_drawdown_pct, req.seed) == (500, "bootstrap", 50.0, 42)


@pytest.mark.parametrize("override", [
    {"simulations": 49}, {"simulations": 2001}, {"method": "jackknife"},
    {"ruin_drawdown_pct": 4.9}, {"ruin_drawdown_pct": 99.5}, {"ruin_drawdown_pct": float("nan")},
    {"seed": -1}, {"seed": 2_147_483_648},
])
def test_request_rejects_out_of_range_values(override):
    with pytest.raises(ValidationError):
        MonteCarloRequest(config=RSI_CONFIG, **override)


# ── Against the real engine ──────────────────────────────────────────────────

@pytest.fixture
def market(monkeypatch):
    """Serve synthetic candles to the shared research loader instead of calling a venue."""
    state = {"df": make_candles(3000, seed=1)}
    monkeypatch.setattr(optimizer, "get_btc_data", lambda *a, **k: state["df"].copy())
    monkeypatch.setattr(optimizer, "get_market_data", lambda *a, **k: state["df"].copy())
    monkeypatch.setattr(optimizer, "get_intrabar_data", lambda *a, **k: None)
    return state


@pytest.fixture
def api(market):
    return TestClient(app)


def _reference_backtest(df, config_dict):
    config = StrategyConfigInput(**config_dict)
    frame = compute_mtf_indicators(df.copy(), optimizer._active_rules(config), "BTC", "1h", [])
    return run_backtest(frame, config).result


@pytest.mark.parametrize("config", [RSI_CONFIG, SCALED_CONFIG], ids=["full-size", "scaled+partial"])
def test_run_monte_carlo_matches_the_backtest(market, config):
    reference = _reference_backtest(market["df"], config)
    assert len(reference.trades) >= 2
    for method in ("shuffle", "bootstrap"):
        s = run_monte_carlo(MonteCarloRequest(config=config, method=method, simulations=300))
        assert_invariants(s)
        assert s.trade_count == len(reference.trades)
        assert s.initial_balance == 10_000.0
        assert s.actual_final_balance == reference.final_balance
        assert s.actual_roi_pct == pytest.approx(reference.roi_pct, abs=0.011)
        # Closed-trade drawdown never exceeds the candle-level one, which also sees open dips.
        assert s.actual_max_drawdown_pct <= reference.max_drawdown + 0.01
    if config is SCALED_CONFIG:
        assert reference.partial_exits > 0


def test_run_monte_carlo_without_candles(market):
    market["df"] = make_candles(3000).iloc[:0]
    with pytest.raises(ValueError, match="No candles"):
        run_monte_carlo(MonteCarloRequest(config=RSI_CONFIG))


# ── API ──────────────────────────────────────────────────────────────────────

def test_monte_carlo_endpoint(api):
    payload = {"config": SCALED_CONFIG, "simulations": 400, "method": "bootstrap",
               "ruin_drawdown_pct": 30, "seed": 7}
    resp = api.post("/backtest/monte-carlo", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["simulations"] == 400 and body["method"] == "bootstrap"
    assert body["ruin_drawdown_pct"] == 30.0 and body["trade_count"] >= 2
    assert {"p5", "p25", "p50", "p75", "p95", "actual", "trade_index"} <= set(body["bands"][0])
    assert sum(b["count"] for b in body["final_roi_histogram"]) == 400
    assert all(len(p) == len(body["bands"]) for p in body["sample_paths"])
    assert isinstance(body["elapsed_ms"], int)
    assert_all_finite(body)
    # Same seed, same answer.
    again = api.post("/backtest/monte-carlo", json=payload).json()
    body.pop("elapsed_ms"), again.pop("elapsed_ms")
    assert again == body


def test_monte_carlo_endpoint_defaults_to_bootstrap(api):
    resp = api.post("/backtest/monte-carlo", json={"config": RSI_CONFIG})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["method"] == "bootstrap" and body["simulations"] == 500


@pytest.mark.parametrize("override", [
    {"simulations": 10}, {"method": "jackknife"}, {"ruin_drawdown_pct": 120}, {"seed": -5},
])
def test_monte_carlo_endpoint_rejects_invalid_input(api, override):
    resp = api.post("/backtest/monte-carlo", json={"config": RSI_CONFIG, **override})
    assert resp.status_code == 422


def test_monte_carlo_endpoint_rejects_an_invalid_config(api):
    resp = api.post("/backtest/monte-carlo", json={"config": {**RSI_CONFIG, "leverage": 0}})
    assert resp.status_code == 422


def test_monte_carlo_endpoint_reports_an_empty_window(api, market):
    market["df"] = make_candles(3000).iloc[:0]
    resp = api.post("/backtest/monte-carlo", json={"config": RSI_CONFIG})
    assert resp.status_code == 400 and "No candles" in resp.json()["detail"]


def test_monte_carlo_endpoint_reports_a_venue_outage(api, monkeypatch):
    def down(*args, **kwargs):
        raise optimizer.MarketDataError("Binance is unreachable")
    monkeypatch.setattr(optimizer, "get_btc_data", down)
    resp = api.post("/backtest/monte-carlo", json={"config": RSI_CONFIG})
    assert resp.status_code == 502 and "unreachable" in resp.json()["detail"]


def test_monte_carlo_route_is_not_read_as_a_strategy_id(api):
    assert api.post("/backtest/monte-carlo", json={}).status_code == 422
