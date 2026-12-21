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
    "ema_200", "sma_50", "adx_14", "bb_upper_20", "donchian_low_55",
    "stoch_k_14", "volume_ratio_20", "drawdown_90", "roc_7",
])
def test_every_series_can_be_referenced_as_a_value(ref):
    assert RuleInput(indicator="price", comparator=">", value=ref.upper()).value == ref


@pytest.mark.parametrize("ref", ["vwap", "vwap_20", "fear_greed_20", "adx", "ema_0", "ema_1001"])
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
