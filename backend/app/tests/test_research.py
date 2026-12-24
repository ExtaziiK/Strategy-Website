"""Parameter optimization and walk-forward validation."""
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.models import StrategyConfigInput
from app.models_research import (
    MAX_OPTIMIZE_COMBINATIONS,
    OptimizeParamSpec,
    OptimizeRequest,
    WalkForwardRequest,
)
from app.services import optimizer
from app.services.backtester import run_backtest
from app.services.indicators import compute_mtf_indicators
from app.services.optimizer import (
    fold_boundaries,
    patch_config,
    run_optimization,
    run_walk_forward,
)
from app.tests.conftest import make_candles

RSI_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    "timeframe": "1h",
}

# A 9/9-style config: the same EMA 50 appears on all four sides, plus a 1d filter that reads the
# same indicator on a *different* timeframe (and so must never be swept along with it).
MIRRORED_CONFIG = {
    "direction": "both",
    "buy_rules": [{"indicator": "price", "params": {}, "comparator": "crosses_above",
                   "value": "ema_50", "delta_pct": 0.5}],
    "sell_rules": [{"indicator": "price", "params": {}, "comparator": "crosses_below",
                    "value": "ema_50", "delta_pct": 0.5}],
    "short_rules": [{"indicator": "ema", "params": {"period": 50}, "comparator": "<", "value": "ema_200"}],
    "cover_rules": [{"indicator": "ema", "params": {"period": 50}, "comparator": ">", "value": "ema_200"}],
    "filters": [{"indicator": "ema", "params": {"period": 50}, "comparator": ">",
                 "value": 1000, "timeframe": "1d"}],
    "timeframe": "1h",
}


@pytest.fixture
def market(monkeypatch):
    """Serve synthetic candles to the optimizer instead of calling a venue.

    Returns a setter so a test can swap in its own price series (the leakage test needs two
    histories that only differ in their tail).
    """
    state = {"df": make_candles(800)}
    monkeypatch.setattr(optimizer, "get_btc_data", lambda *a, **k: state["df"].copy())
    monkeypatch.setattr(optimizer, "get_market_data", lambda *a, **k: state["df"].copy())
    monkeypatch.setattr(optimizer, "get_intrabar_data", lambda *a, **k: None)
    return state


@pytest.fixture
def api(market):
    return TestClient(app)


def spec(**kwargs) -> OptimizeParamSpec:
    return OptimizeParamSpec(**kwargs)


def config_spec(field, values, **kwargs) -> OptimizeParamSpec:
    return spec(kind="config", field=field, values=values, **kwargs)


# ── Request validation ───────────────────────────────────────────────────────

def test_values_need_two_distinct_finite_numbers():
    with pytest.raises(ValidationError):
        config_spec("stop_loss_pct", [5.0, 5.0])
    with pytest.raises(ValidationError):
        config_spec("stop_loss_pct", [float("nan"), 5.0])
    # Duplicates are dropped, order preserved.
    assert config_spec("stop_loss_pct", [5.0, 2.0, 5.0, 8.0]).values == [5.0, 2.0, 8.0]


def test_only_allowlisted_config_fields_can_be_swept():
    with pytest.raises(ValidationError, match="cannot be optimized"):
        config_spec("coin", [1, 2])
    with pytest.raises(ValidationError, match="cannot be optimized"):
        config_spec("lookback_days", [100, 200])


def test_rule_param_needs_a_target():
    with pytest.raises(ValidationError, match="rule_list"):
        spec(kind="rule_period", rule_index=0, values=[10, 20])
    with pytest.raises(ValidationError, match="rule_index"):
        spec(kind="rule_period", rule_list="buy_rules", values=[10, 20])


def test_grid_cap_rejects_oversized_sweeps():
    eleven = list(range(1, 12))
    with pytest.raises(ValidationError, match=str(MAX_OPTIMIZE_COMBINATIONS)):
        OptimizeRequest(config=RSI_CONFIG, params=[
            config_spec("stop_loss_pct", eleven),
            config_spec("take_profit_pct", eleven),
        ])
    # 10 x 10 is exactly the limit and must still be accepted.
    ten = list(range(1, 11))
    assert OptimizeRequest(config=RSI_CONFIG, params=[
        config_spec("stop_loss_pct", ten), config_spec("take_profit_pct", ten),
    ]).params[0].values == [float(v) for v in ten]


def test_out_of_range_rule_index_is_rejected():
    with pytest.raises(ValidationError, match="no rule #3"):
        OptimizeRequest(config=RSI_CONFIG, params=[
            spec(kind="rule_period", rule_list="buy_rules", rule_index=2, values=[10, 20]),
        ])
    with pytest.raises(ValidationError, match="no rule #1"):
        OptimizeRequest(config=RSI_CONFIG, params=[
            spec(kind="rule_value", rule_list="short_rules", rule_index=0, values=[10, 20]),
        ])


def test_walk_forward_caps_total_evaluations():
    with pytest.raises(ValidationError, match="50"):
        WalkForwardRequest(config=RSI_CONFIG, params=[config_spec("stop_loss_pct", list(range(1, 52)))])
    # 8 folds x 40 combinations = 320 backtests, past the 250 budget.
    with pytest.raises(ValidationError, match="250"):
        WalkForwardRequest(config=RSI_CONFIG, n_folds=8, params=[
            config_spec("stop_loss_pct", list(range(1, 9))),
            config_spec("take_profit_pct", list(range(1, 6))),
        ])
    # Fixed-stability mode has no grid at all, so no cap applies.
    assert WalkForwardRequest(config=RSI_CONFIG, n_folds=8).params == []


# ── Parameter patching ───────────────────────────────────────────────────────

def mirrored() -> StrategyConfigInput:
    return StrategyConfigInput.model_validate(MIRRORED_CONFIG)


def test_sync_matching_repoints_every_mirrored_reference():
    base = mirrored()
    patched, error = patch_config(
        base, [spec(kind="rule_rhs_period", rule_list="buy_rules", rule_index=0, values=[50, 80])], (80,))
    assert error is None
    # Both sides that compared *against* EMA 50 moved...
    assert patched.buy_rules[0].value == "ema_80"
    assert patched.sell_rules[0].value == "ema_80"
    # ...and both sides whose own indicator *was* EMA 50.
    assert patched.short_rules[0].params == {"period": 80}
    assert patched.cover_rules[0].params == {"period": 80}
    # The 1d EMA 50 is a different series and must be left alone.
    assert patched.filters[0].params == {"period": 50}
    assert patched.short_rules[0].value == "ema_200"


def test_sync_matching_can_be_turned_off():
    base = mirrored()
    patched, _ = patch_config(base, [spec(
        kind="rule_rhs_period", rule_list="buy_rules", rule_index=0,
        sync_matching=False, values=[50, 80])], (80,))
    assert patched.buy_rules[0].value == "ema_80"
    assert patched.sell_rules[0].value == "ema_50"
    assert patched.short_rules[0].params == {"period": 50}


def test_sync_matching_mirrors_rule_periods_and_buffers():
    base = mirrored()
    period_patch, _ = patch_config(base, [spec(
        kind="rule_period", rule_list="short_rules", rule_index=0, values=[50, 120])], (120,))
    assert period_patch.short_rules[0].params == {"period": 120}
    assert period_patch.cover_rules[0].params == {"period": 120}
    assert period_patch.buy_rules[0].value == "ema_120"
    assert period_patch.filters[0].params == {"period": 50}

    delta_patch, _ = patch_config(base, [spec(
        kind="rule_delta_pct", rule_list="buy_rules", rule_index=0, values=[0.5, 2.0])], (2.0,))
    assert delta_patch.buy_rules[0].delta_pct == 2.0
    assert delta_patch.sell_rules[0].delta_pct == 2.0
    # A rule that never had a buffer stays at 0: syncing on 0 would sweep what was never set.
    assert delta_patch.short_rules[0].delta_pct == 0.0


def test_patch_rounds_integer_config_fields():
    base = StrategyConfigInput.model_validate(RSI_CONFIG)
    patched, _ = patch_config(base, [config_spec("cooldown_candles", [0, 5])], (4.6,))
    assert patched.cooldown_candles == 5
    patched, _ = patch_config(base, [config_spec("stop_loss_pct", [2, 4])], (2.5,))
    assert patched.stop_loss_pct == 2.5


def test_patch_reports_invalid_combinations_instead_of_raising():
    base = StrategyConfigInput.model_validate({
        **RSI_CONFIG, "breakeven_trigger_pct": 3.0, "breakeven_offset_pct": 1.0,
    })
    patched, error = patch_config(base, [config_spec("breakeven_offset_pct", [1, 5])], (5.0,))
    assert patched is None and "breakeven" in error


# ── Fold boundaries ──────────────────────────────────────────────────────────

def test_fold_boundaries_tile_the_tail_without_overlap():
    folds = fold_boundaries(800, 5, 70, anchored=False)
    assert len(folds) == 5
    assert folds[0].is_start == 0
    for previous, current in zip(folds, folds[1:]):
        assert previous.oos_end == current.oos_start  # contiguous, never overlapping
    assert folds[-1].oos_end == 800  # the remainder is never thrown away
    for fold in folds:
        assert fold.is_end == fold.oos_start and fold.is_start < fold.is_end


def test_anchored_folds_all_start_at_the_first_candle():
    folds = fold_boundaries(800, 4, 70, anchored=True)
    assert all(fold.is_start == 0 for fold in folds)
    assert [f.is_end for f in folds] == sorted(f.is_end for f in folds)


def test_fold_boundaries_refuse_impossible_splits():
    with pytest.raises(ValueError, match="at least 60 candles"):
        fold_boundaries(40, 5, 70, anchored=False)
    with pytest.raises(ValueError, match="Not enough candles"):
        fold_boundaries(70, 8, 50, anchored=False)


# ── Grid search ──────────────────────────────────────────────────────────────

def test_one_dimensional_config_sweep(market):
    res = run_optimization(OptimizeRequest(
        config=RSI_CONFIG, params=[config_spec("stop_loss_pct", [2, 4, 6, 8])],
        metric="roi_pct", min_trades=1,
    ))
    assert res.x_label == "Stop loss (%)" and res.y_label is None
    assert res.x_values == [2, 4, 6, 8] and res.y_values == []
    assert res.total_combinations == 4 and res.valid_combinations == 4
    assert [c.x for c in res.cells] == [2, 4, 6, 8] and all(c.y is None for c in res.cells)
    assert all(c.score == c.roi_pct for c in res.cells)
    assert res.best is not None and res.best.score == max(c.score for c in res.cells)
    assert res.baseline.total_trades > 0


def test_two_dimensional_sweep_covers_the_whole_grid(market):
    res = run_optimization(OptimizeRequest(
        config=RSI_CONFIG,
        params=[
            spec(kind="rule_period", rule_list="buy_rules", rule_index=0, values=[7, 14, 21]),
            config_spec("stop_loss_pct", [3, 6]),
        ],
        metric="sharpe_ratio", min_trades=1,
    ))
    assert res.x_label == "Buy #1 RSI period" and res.y_label == "Stop loss (%)"
    assert res.x_values == [7, 14, 21] and res.y_values == [3, 6]
    assert len(res.cells) == 6
    assert {(c.x, c.y) for c in res.cells} == {(x, y) for x in (7, 14, 21) for y in (3, 6)}


def test_best_config_reproduces_the_best_cell(market):
    res = run_optimization(OptimizeRequest(
        config=RSI_CONFIG,
        params=[spec(kind="rule_value", rule_list="buy_rules", rule_index=0, values=[25, 30, 35, 40])],
        metric="roi_pct", min_trades=1,
    ))
    assert res.best is not None and res.best_config is not None
    config = StrategyConfigInput.model_validate(res.best_config.model_dump())
    assert config.buy_rules[0].value == res.best.x

    # Re-run that config from scratch: same candles, freshly computed indicators, same result.
    df = market["df"].copy()
    compute_mtf_indicators(df, config.buy_rules + config.sell_rules, "BTC", config.timeframe)
    rerun = run_backtest(df, config).result
    assert rerun.roi_pct == res.best.roi_pct
    assert rerun.total_trades == res.best.total_trades
    assert rerun.max_drawdown == res.best.max_drawdown


def test_invalid_cells_are_skipped_not_fatal(market):
    res = run_optimization(OptimizeRequest(
        config={**RSI_CONFIG, "breakeven_trigger_pct": 3.0, "breakeven_offset_pct": 1.0},
        params=[config_spec("breakeven_offset_pct", [1, 2, 5, 9])],
        metric="roi_pct", min_trades=0,
    ))
    skipped = [c for c in res.cells if not c.valid]
    assert [c.x for c in skipped] == [5, 9]  # at or above the 3% trigger
    assert all(c.skipped_reason and "breakeven" in c.skipped_reason for c in skipped)
    assert res.total_combinations == 4 and res.valid_combinations == 2
    assert res.best is not None and res.best.x in (1, 2)


def test_min_trades_filters_the_winner_but_keeps_the_cell(market):
    params = [spec(kind="rule_value", rule_list="buy_rules", rule_index=0, values=[5, 10, 40])]
    loose = run_optimization(OptimizeRequest(
        config=RSI_CONFIG, params=params, metric="win_rate", min_trades=0))
    strict = run_optimization(OptimizeRequest(
        config=RSI_CONFIG, params=params, metric="win_rate", min_trades=5))

    # "RSI < 5" never fires on this history, so it is reported either way...
    thin = next(c for c in strict.cells if c.x == 5)
    assert thin.valid and thin.total_trades == 0 and not thin.meets_min_trades
    assert len(loose.cells) == len(strict.cells) == 3
    assert all(c.meets_min_trades for c in loose.cells)
    # ...but can never be chosen once a trade floor is set.
    assert strict.best is not None and strict.best.total_trades >= 5
    assert strict.best.x == 40


def test_profit_factor_with_no_losses_still_wins(market):
    """A flawless run reports ``profit_factor = None`` but must outrank every finite one."""
    res = run_optimization(OptimizeRequest(
        config=RSI_CONFIG,
        params=[spec(kind="rule_value", rule_list="buy_rules", rule_index=0, values=[30, 40])],
        metric="profit_factor", min_trades=1,
    ))
    for cell in res.cells:
        if cell.profit_factor is None and cell.total_trades:
            assert cell.score in (None, optimizer.INFINITE_PROFIT_FACTOR_RANK)
        elif cell.profit_factor is not None:
            assert cell.score == cell.profit_factor


def test_higher_timeframe_candles_are_downloaded_once_per_sweep(market, monkeypatch):
    """The HTF cache is the difference between 1 download and 100."""
    calls = []
    real = optimizer.get_market_data

    def counted(coin="BTC", timeframe="1h", *args, **kwargs):
        calls.append(timeframe)
        return real(coin, timeframe, *args, **kwargs)

    monkeypatch.setattr("app.services.indicators.get_market_data", counted)
    run_optimization(OptimizeRequest(
        config={
            **RSI_CONFIG,
            "filters": [{"indicator": "ema", "params": {"period": 50}, "comparator": "<",
                         "value": "price", "timeframe": "1d"}],
        },
        params=[config_spec("stop_loss_pct", [2, 4, 6, 8])],
        metric="roi_pct", min_trades=0,
    ))
    assert calls.count("1d") == 1


# ── Walk-forward validation ──────────────────────────────────────────────────

def oos_windows(res) -> list[tuple[str, str]]:
    return [(f.oos_start, f.oos_end) for f in res.folds]


def test_walk_forward_fixed_mode(market):
    res = run_walk_forward(WalkForwardRequest(
        config=RSI_CONFIG, n_folds=5, in_sample_pct=70, min_trades=1))
    assert res.mode == "fixed" and res.anchored is False
    assert len(res.folds) == 5
    assert all(f.chosen_params == {} for f in res.folds)
    assert res.verdict in ("robust", "moderate", "weak", "overfit")
    assert res.oos_total_trades == sum(f.oos_trades for f in res.folds)
    assert res.profitable_folds == sum(1 for f in res.folds if f.oos_roi_pct > 0)
    assert res.beat_bh_folds == sum(1 for f in res.folds if f.oos_roi_pct > f.oos_buy_hold_roi_pct)


def test_walk_forward_out_of_sample_windows_are_chronological(market):
    res = run_walk_forward(WalkForwardRequest(
        config=RSI_CONFIG, n_folds=5, in_sample_pct=70, min_trades=1))
    windows = oos_windows(res)
    assert windows == sorted(windows)
    for (_, end), (next_start, _) in zip(windows, windows[1:]):
        assert end < next_start  # strictly after: no candle is tested twice
    for fold in res.folds:
        assert fold.is_end < fold.oos_start  # in-sample always ends before out-of-sample opens
    assert res.oos_times == sorted(res.oos_times)
    assert len(set(res.oos_times)) == len(res.oos_times)


def test_walk_forward_anchored_grows_the_in_sample_window(market):
    res = run_walk_forward(WalkForwardRequest(
        config=RSI_CONFIG, n_folds=4, in_sample_pct=70, anchored=True, min_trades=1))
    assert res.anchored is True
    assert len({f.is_start for f in res.folds}) == 1  # every fold starts at the first candle
    assert [f.is_end for f in res.folds] == sorted(f.is_end for f in res.folds)
    assert oos_windows(res) == sorted(oos_windows(res))


def test_stitched_equity_compounds_the_per_fold_returns(market):
    res = run_walk_forward(WalkForwardRequest(
        config=RSI_CONFIG, n_folds=5, in_sample_pct=70, min_trades=1))
    initial = 10000.0
    assert res.oos_equity[0] > 0
    # The benchmark is stitched the same way and starts exactly at the initial balance, which is
    # what lets the frontend hand it straight to EquityChart.
    assert res.oos_benchmark[0] == pytest.approx(initial)

    compounded = 1.0
    for fold in res.folds:
        compounded *= 1.0 + fold.oos_roi_pct / 100.0
    assert res.oos_equity[-1] / initial == pytest.approx(compounded, rel=1e-3)
    assert res.oos_roi_pct == pytest.approx((compounded - 1.0) * 100.0, abs=0.5)


def test_walk_forward_optimized_mode_picks_per_fold_parameters(market):
    res = run_walk_forward(WalkForwardRequest(
        config=RSI_CONFIG, n_folds=4, in_sample_pct=70, min_trades=1,
        params=[spec(kind="rule_value", rule_list="buy_rules", rule_index=0, values=[30, 35, 40, 45])],
        metric="roi_pct",
    ))
    assert res.mode == "optimized"
    assert len(res.folds) == 4
    for fold in res.folds:
        assert list(fold.chosen_params) == ["Buy #1 RSI threshold"]
        assert fold.chosen_params["Buy #1 RSI threshold"] in (30, 35, 40, 45)
    assert oos_windows(res) == sorted(oos_windows(res))


def test_walk_forward_optimization_cannot_see_the_future(market):
    """The whole point: an in-sample choice must not move when its own future changes."""
    request = dict(
        config=RSI_CONFIG, n_folds=5, in_sample_pct=70, min_trades=1,
        params=[spec(kind="rule_value", rule_list="buy_rules", rule_index=0, values=[30, 35, 40, 45])],
        metric="roi_pct",
    )
    before = run_walk_forward(WalkForwardRequest(**request))

    # Rewrite the tail: the last fold's out-of-sample window only, which every in-sample window in
    # the run ends before.
    cut = fold_boundaries(800, 5, 70, anchored=False)[-1].oos_start + 10
    assert cut > max(f.is_end for f in fold_boundaries(800, 5, 70, anchored=False))
    tampered = market["df"].copy()
    for column in ("open", "high", "low", "close"):
        tampered.loc[cut:, column] = tampered.loc[cut:, column] * 3.0
    market["df"] = tampered

    after = run_walk_forward(WalkForwardRequest(**request))
    assert [f.chosen_params for f in after.folds] == [f.chosen_params for f in before.folds]
    # In-sample results are identical too; only the tampered final fold's result moves.
    assert [f.is_roi_pct for f in after.folds] == [f.is_roi_pct for f in before.folds]
    assert [f.oos_roi_pct for f in after.folds[:-1]] == [f.oos_roi_pct for f in before.folds[:-1]]


def test_walk_forward_efficiency_guards_a_flat_in_sample():
    from app.services.optimizer import walk_forward_efficiency as wfe

    assert wfe(0.1, 90, 20.0, 40) is None          # in-sample made nothing to compare against
    assert wfe(20.0, 90, 20.0, 90) == pytest.approx(100.0)  # held up exactly
    assert (wfe(40.0, 90, 10.0, 40) or 0) < 100    # decayed out of sample
    assert wfe(10.0, 0, 5.0, 10) is None


def test_walk_forward_rejects_a_period_that_is_too_short(market):
    market["df"] = make_candles(40)
    with pytest.raises(ValueError, match="at least 60 candles"):
        run_walk_forward(WalkForwardRequest(config=RSI_CONFIG, n_folds=5))


# ── API ──────────────────────────────────────────────────────────────────────

def test_optimize_endpoint(api):
    resp = api.post("/backtest/optimize", json={
        "config": RSI_CONFIG,
        "params": [{"kind": "config", "field": "stop_loss_pct", "values": [2, 4, 6]}],
        "metric": "roi_pct",
        "min_trades": 1,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["metric"] == "roi_pct" and body["x_label"] == "Stop loss (%)"
    assert body["x_values"] == [2, 4, 6] and body["y_values"] == []
    assert len(body["cells"]) == 3 and body["total_combinations"] == 3
    assert body["baseline"]["total_trades"] >= 0
    assert body["best_config"]["stop_loss_pct"] == body["best"]["x"]


def test_optimize_endpoint_rejects_an_oversized_grid(api):
    resp = api.post("/backtest/optimize", json={
        "config": RSI_CONFIG,
        "params": [
            {"kind": "config", "field": "stop_loss_pct", "values": list(range(1, 12))},
            {"kind": "config", "field": "take_profit_pct", "values": list(range(1, 12))},
        ],
    })
    assert resp.status_code == 422
    assert "121" in resp.text


def test_optimize_endpoint_rejects_an_unknown_field(api):
    resp = api.post("/backtest/optimize", json={
        "config": RSI_CONFIG,
        "params": [{"kind": "config", "field": "timeframe", "values": [1, 2]}],
    })
    assert resp.status_code == 422 and "cannot be optimized" in resp.text


def test_optimize_endpoint_rejects_a_missing_rule(api):
    resp = api.post("/backtest/optimize", json={
        "config": RSI_CONFIG,
        "params": [{"kind": "rule_period", "rule_list": "cover_rules", "rule_index": 0,
                    "values": [10, 20]}],
    })
    assert resp.status_code == 422 and "no rule #1" in resp.text


def test_walk_forward_endpoint(api):
    resp = api.post("/backtest/walk-forward", json={
        "config": RSI_CONFIG, "n_folds": 4, "in_sample_pct": 70, "min_trades": 1,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "fixed" and len(body["folds"]) == 4
    assert body["verdict"] in ("robust", "moderate", "weak", "overfit")
    assert len(body["oos_times"]) == len(body["oos_equity"]) == len(body["oos_benchmark"])
    assert body["oos_times"] == sorted(body["oos_times"])


def test_walk_forward_endpoint_rejects_too_few_candles(api, market):
    market["df"] = make_candles(40)
    resp = api.post("/backtest/walk-forward", json={"config": RSI_CONFIG, "n_folds": 5})
    assert resp.status_code == 400 and "60 candles" in resp.json()["detail"]


def test_walk_forward_endpoint_validates_the_grid(api):
    resp = api.post("/backtest/walk-forward", json={
        "config": RSI_CONFIG, "n_folds": 8,
        "params": [
            {"kind": "config", "field": "stop_loss_pct", "values": list(range(1, 9))},
            {"kind": "config", "field": "take_profit_pct", "values": list(range(1, 6))},
        ],
    })
    assert resp.status_code == 422 and "250" in resp.text


def test_research_routes_are_not_read_as_a_strategy_id(api):
    """The literal paths must reach their own handlers, not ``GET /backtest/{strategy_id}``."""
    # A body-less POST reaches the handler and fails validation there; a 404 would mean the route
    # had been shadowed by the stored-results lookup.
    assert api.post("/backtest/optimize", json={}).status_code == 422
    assert api.post("/backtest/walk-forward", json={}).status_code == 422
    # The GET route still treats them as (invalid) ids, which is the only sane reading of a GET.
    assert api.get("/backtest/optimize").json()["detail"] == "Strategy not found"


def test_downsampling_keeps_both_ends(market):
    """A long walk-forward curve is thinned for the wire, but never loses its first or last point."""
    keep = optimizer._downsample(5000)
    assert len(keep) <= optimizer.WF_CURVE_POINTS
    assert keep[0] == 0 and keep[-1] == 4999
    assert np.all(np.diff(keep) > 0)
    assert list(optimizer._downsample(10)) == list(range(10))
