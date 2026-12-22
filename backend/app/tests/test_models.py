from typing import get_args

import pytest
from pydantic import ValidationError

from app.models import (
    INDICATORS,
    PERIOD_INDICATORS,
    PLAIN_INDICATORS,
    RuleInput,
    StrategyConfigInput,
)

BASE = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}],
    "sell_rules": [],
}


def config(**patch) -> StrategyConfigInput:
    return StrategyConfigInput.model_validate({**BASE, **patch})


# ── Indicator catalogue ──────────────────────────────────────────────────────

def test_indicator_literal_matches_indicators():
    """The strict Literal is written out by hand; it must list exactly INDICATORS."""
    allowed = get_args(RuleInput.model_fields["indicator"].annotation)
    assert sorted(allowed) == sorted(INDICATORS)
    assert len(allowed) == len(INDICATORS)
    assert set(INDICATORS) == set(PLAIN_INDICATORS) | set(PERIOD_INDICATORS)


@pytest.mark.parametrize("indicator", INDICATORS)
def test_every_indicator_is_accepted(indicator):
    rule = RuleInput(indicator=indicator, comparator=">", value=1)
    if indicator in PERIOD_INDICATORS:
        assert rule.params == {"period": PERIOD_INDICATORS[indicator]}
    else:
        assert rule.params == {}  # periods are stripped from indicators that have none


@pytest.mark.parametrize("ref", [
    "price", "macd", "macd_signal", "macd_hist", "fear_greed",
    "halving_days", "days_since_halving", "days_to_halving",
    "month_of_year", "day_of_week", "day_of_month",
    "ema_200", "sma_50", "adx_14", "bb_upper_20", "donchian_low_55",
    "stoch_k_14", "volume_ratio_20", "drawdown_90", "roc_7",
])
def test_every_series_can_be_referenced_as_a_value(ref):
    assert RuleInput(indicator="price", comparator=">", value=ref.upper()).value == ref


def test_event_indicators_accept_negative_thresholds():
    rule = RuleInput(indicator="halving_days", params={"period": 14}, comparator=">", value="-180")
    assert rule.params == {} and rule.value == -180.0


@pytest.mark.parametrize("ref", ["vwap", "vwap_20", "fear_greed_20", "halving_days_14", "adx", "ema_0", "ema_1001"])
def test_bad_references_are_rejected(ref):
    with pytest.raises(ValidationError):
        RuleInput(indicator="price", comparator=">", value=ref)


# ── Risk settings ────────────────────────────────────────────────────────────

def test_risk_settings_default_to_off():
    cfg = config()
    assert cfg.stop_loss_pct is None and cfg.take_profit_pct is None
    assert cfg.trailing_stop_pct is None and cfg.max_drawdown_pct is None
    assert cfg.cooldown_candles == 0
    assert cfg.buy_logic == "and" and cfg.sell_logic == "and"


@pytest.mark.parametrize("field", ["stop_loss_pct", "take_profit_pct",
                                   "trailing_stop_pct", "max_drawdown_pct"])
def test_non_positive_percentages_mean_off(field):
    assert getattr(config(**{field: 0}), field) is None
    assert getattr(config(**{field: -5}), field) is None
    assert getattr(config(**{field: 7.5}), field) == 7.5


@pytest.mark.parametrize("patch", [
    {"stop_loss_pct": 100},
    {"trailing_stop_pct": 150},
    {"max_drawdown_pct": 99.5},
    {"take_profit_pct": 10001},
    {"cooldown_candles": -1},
    {"cooldown_candles": 501},
])
def test_out_of_range_risk_settings_are_rejected(patch):
    with pytest.raises(ValidationError):
        config(**patch)


# ── Breakeven / profit-lock stop ─────────────────────────────────────────────

def test_breakeven_defaults_to_off():
    cfg = config()
    assert cfg.breakeven_trigger_pct is None and cfg.breakeven_offset_pct == 0.0


@pytest.mark.parametrize("trigger, offset", [(5, 1), (2.5, 0.5), (100, 99), (1000, 998)])
def test_valid_breakeven_pairs_are_accepted(trigger, offset):
    cfg = config(breakeven_trigger_pct=trigger, breakeven_offset_pct=offset)
    assert cfg.breakeven_trigger_pct == float(trigger)
    assert cfg.breakeven_offset_pct == float(offset)


def test_a_zero_offset_is_a_plain_breakeven_stop():
    cfg = config(breakeven_trigger_pct=4)
    assert cfg.breakeven_trigger_pct == 4.0 and cfg.breakeven_offset_pct == 0.0


@pytest.mark.parametrize("trigger", [0, -3])
def test_a_non_positive_breakeven_trigger_means_off(trigger):
    """A disabled trigger also disarms the offset check, so an old offset cannot 422 a save."""
    cfg = config(breakeven_trigger_pct=trigger, breakeven_offset_pct=2)
    assert cfg.breakeven_trigger_pct is None


@pytest.mark.parametrize("patch", [
    {"breakeven_trigger_pct": 5, "breakeven_offset_pct": 5},      # equal: fires on arming
    {"breakeven_trigger_pct": 5, "breakeven_offset_pct": 7},      # beyond the trigger
    {"breakeven_trigger_pct": 5, "breakeven_offset_pct": -1},     # negative lock
    {"breakeven_trigger_pct": 1001},                              # out of range
    {"breakeven_trigger_pct": 1000, "breakeven_offset_pct": 1000},
])
def test_invalid_breakeven_settings_are_rejected(patch):
    with pytest.raises(ValidationError):
        config(**patch)


def test_logic_modes_are_normalised():
    cfg = config(buy_logic="  OR  ", sell_logic="And")
    assert (cfg.buy_logic, cfg.sell_logic) == ("or", "and")
    with pytest.raises(ValidationError):
        config(buy_logic="xor")


def test_stored_configs_without_risk_settings_still_load():
    """Older saved strategies have none of these keys; the lenient model fills them in."""
    from app.models import StrategyConfig

    cfg = StrategyConfig.model_validate({"buy_rules": [], "sell_rules": []})
    assert cfg.buy_logic == "and" and cfg.cooldown_candles == 0
    assert cfg.stop_loss_pct is None and cfg.max_drawdown_pct is None
    assert cfg.breakeven_trigger_pct is None and cfg.breakeven_offset_pct == 0.0


# ── Direction & leverage ─────────────────────────────────────────────────────

def test_direction_and_leverage_default_to_long_spot():
    cfg = config()
    assert cfg.direction == "long" and cfg.leverage == 1.0
    assert cfg.short_rules == [] and cfg.cover_rules == [] and cfg.short_filters == []
    assert cfg.short_logic == "and" and cfg.cover_logic == "and"


def test_direction_and_short_logic_modes_are_normalised():
    cfg = config(direction="  BOTH ", short_logic="OR", cover_logic=" Or ")
    assert (cfg.direction, cfg.short_logic, cfg.cover_logic) == ("both", "or", "or")


@pytest.mark.parametrize("patch", [
    {"direction": "sideways"},
    {"short_logic": "nand"},
    {"cover_logic": "xor"},
    {"leverage": 0.5},
    {"leverage": 0},
    {"leverage": 20.5},
])
def test_invalid_direction_and_leverage_are_rejected(patch):
    with pytest.raises(ValidationError):
        config(**patch)


@pytest.mark.parametrize("leverage", [1, 2.5, 10, 20])
def test_leverage_in_range_is_accepted(leverage):
    assert config(leverage=leverage).leverage == float(leverage)


def test_a_short_only_config_needs_no_long_rules():
    """Short-only strategies serialise with empty buy/sell rules, and stay valid."""
    cfg = StrategyConfigInput.model_validate({
        "direction": "short",
        "short_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 70}],
        "cover_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}],
    })
    assert cfg.buy_rules == [] and cfg.sell_rules == []
    assert cfg.short_rules[0].value == 70.0 and cfg.cover_rules[0].value == 30.0


def test_short_rule_lists_are_capped_like_the_long_ones():
    from app.models import MAX_RULES

    many = [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 70}] * (MAX_RULES + 1)
    for field in ("short_rules", "cover_rules", "short_filters"):
        with pytest.raises(ValidationError):
            config(**{field: many})


def test_stored_configs_without_a_direction_still_load():
    """Every strategy saved before engine v3 is long-only, unleveraged spot."""
    from app.models import StrategyConfig

    cfg = StrategyConfig.model_validate({"buy_rules": [], "sell_rules": []})
    assert cfg.direction == "long" and cfg.leverage == 1.0
    assert cfg.short_rules == [] and cfg.cover_rules == [] and cfg.short_filters == []


def test_stored_trade_records_without_a_side_still_load():
    """Older stored results have no ``side``; they were all long."""
    from app.models import BacktestResultResponse, TradeRecord

    trade = TradeRecord.model_validate({
        "entry_date": "2024-01-01T00:00:00Z", "exit_date": "2024-01-02T00:00:00Z",
        "entry_price": 100.0, "exit_price": 110.0, "pnl": 10.0, "pnl_pct": 10.0,
    })
    assert trade.side == "long"
    result = BacktestResultResponse.model_validate({
        "final_balance": 1.0, "roi_pct": 0.0, "win_rate": 0.0, "total_trades": 0,
        "max_drawdown": 0.0, "total_fees": 0.0, "trades": [],
    })
    assert (result.long_trades, result.short_trades, result.liquidations) == (0, 0, 0)
