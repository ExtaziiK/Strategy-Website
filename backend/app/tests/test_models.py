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


@pytest.mark.parametrize("ref", ["vwap", "bogus_20", "fear_greed_20", "halving_days_14", "adx", "ema_0", "ema_1001"])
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


# ── Engine v5: slippage & funding ────────────────────────────────────────────

def test_execution_and_funding_default_to_off():
    cfg = config()
    assert cfg.slippage_pct == 0.0
    assert cfg.funding_mode == "off"
    assert cfg.funding_rate_8h == 0.01


@pytest.mark.parametrize("slippage", [0.0, 0.01, 0.05, 2.5, 5.0])
def test_slippage_in_range_is_accepted(slippage):
    assert config(slippage_pct=slippage).slippage_pct == slippage


@pytest.mark.parametrize("slippage", [-0.01, 5.01, 100])
def test_out_of_range_slippage_is_rejected(slippage):
    with pytest.raises(ValidationError, match="slippage_pct"):
        config(slippage_pct=slippage)


@pytest.mark.parametrize("raw, expected", [
    ("FIXED", "fixed"), (" Historical ", "historical"), ("off", "off"),
    (None, "off"), ("", "off"), ("   ", "off"),
])
def test_funding_mode_is_normalised(raw, expected):
    """Legacy configs carry no funding mode at all, and the editor's empty state sends ""."""
    assert config(funding_mode=raw).funding_mode == expected


def test_unknown_funding_mode_is_rejected():
    with pytest.raises(ValidationError, match="funding_mode"):
        config(funding_mode="quarterly")


@pytest.mark.parametrize("rate", [-1.0, -0.01, 0.0, 0.01, 1.0])
def test_funding_rate_in_range_is_accepted(rate):
    """A negative 8h rate is real: in a bearish funding regime longs are *paid* to hold."""
    assert config(funding_mode="fixed", funding_rate_8h=rate).funding_rate_8h == rate


@pytest.mark.parametrize("rate", [-1.01, 1.01, 50])
def test_out_of_range_funding_rate_is_rejected(rate):
    with pytest.raises(ValidationError, match="funding_rate_8h"):
        config(funding_mode="fixed", funding_rate_8h=rate)


def test_stored_configs_without_v5_settings_still_load():
    """Every strategy saved before engine v5 runs with perfect fills and no funding."""
    from app.models import StrategyConfig

    cfg = StrategyConfig.model_validate({"buy_rules": [], "sell_rules": []})
    assert cfg.slippage_pct == 0.0 and cfg.funding_mode == "off" and cfg.funding_rate_8h == 0.01


def test_stored_results_without_v5_totals_still_load():
    from app.models import BacktestResultResponse, TradeRecord

    trade = TradeRecord.model_validate({
        "entry_date": "2024-01-01T00:00:00Z", "exit_date": "2024-01-02T00:00:00Z",
        "entry_price": 100.0, "exit_price": 110.0, "pnl": 10.0, "pnl_pct": 10.0,
    })
    assert trade.funding_pnl == 0.0
    result = BacktestResultResponse.model_validate({
        "final_balance": 1.0, "roi_pct": 0.0, "win_rate": 0.0, "total_trades": 0,
        "max_drawdown": 0.0, "total_fees": 0.0, "trades": [],
    })
    assert result.total_funding == 0.0 and result.total_slippage == 0.0


# ── Engine v5: multi-timeframe rules ─────────────────────────────────────────

def mtf_rule(timeframe, indicator="ema", period=200, comparator=">", value="ema_50"):
    rule = {"indicator": indicator, "comparator": comparator, "value": value}
    if period is not None:
        rule["params"] = {"period": period}
    if timeframe is not _OMITTED:
        rule["timeframe"] = timeframe
    return rule


_OMITTED = object()


def test_rule_timeframe_defaults_to_none():
    assert config().buy_rules[0].timeframe is None


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_blank_rule_timeframe_means_the_strategy_timeframe(raw):
    cfg = config(timeframe="4h", buy_rules=[mtf_rule(raw)])
    assert cfg.buy_rules[0].timeframe is None


@pytest.mark.parametrize("raw, expected", [
    ("1D", "1d"), (" 4h ", "4h"), ("01w", "1w"), ("3d", "3d"),
])
def test_rule_timeframe_is_normalised(raw, expected):
    cfg = config(timeframe="1h", buy_rules=[mtf_rule(raw)])
    assert cfg.buy_rules[0].timeframe == expected


@pytest.mark.parametrize("raw", ["15m", "1y", "0d", "1001h", "banana", 4])
def test_invalid_rule_timeframe_is_rejected(raw):
    with pytest.raises(ValidationError, match="timeframe"):
        config(timeframe="1h", buy_rules=[mtf_rule(raw)])


@pytest.mark.parametrize("field", [
    "buy_rules", "sell_rules", "filters", "short_rules", "cover_rules", "short_filters",
])
def test_a_rule_timeframe_below_the_strategy_timeframe_is_rejected(field):
    """Looking *down* would need to read inside a candle the strategy never sees."""
    patch = {
        "timeframe": "1d",
        "direction": "both",
        "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30}],
        "short_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 70}],
        field: [mtf_rule("4h")],
    }
    with pytest.raises(ValidationError, match="cannot be shorter than strategy timeframe '1d'"):
        config(**patch)


@pytest.mark.parametrize("base, rule_tf", [("1d", "1d"), ("4h", "4h"), ("2w", "2w")])
def test_a_rule_timeframe_equal_to_the_strategy_timeframe_normalises_to_none(base, rule_tf):
    """It *is* a base-timeframe rule, so the engine should not align a series against itself."""
    cfg = config(timeframe=base, buy_rules=[mtf_rule(rule_tf)])
    assert cfg.buy_rules[0].timeframe is None


@pytest.mark.parametrize("base, rule_tf", [("1h", "1d"), ("4h", "1w"), ("1d", "3d"), ("6h", "12h")])
def test_a_higher_rule_timeframe_is_accepted(base, rule_tf):
    cfg = config(timeframe=base, buy_rules=[mtf_rule(rule_tf)])
    assert cfg.buy_rules[0].timeframe == rule_tf


def test_mixed_units_are_compared_by_duration_not_by_unit():
    """36h is longer than 1d, and 25h is longer than 1d, even though "h" < "d" as text."""
    assert config(timeframe="1d", buy_rules=[mtf_rule("36h")]).buy_rules[0].timeframe == "36h"
    with pytest.raises(ValidationError, match="cannot be shorter"):
        config(timeframe="1d", buy_rules=[mtf_rule("23h")])


def test_stored_rules_without_a_timeframe_still_load():
    from app.models import StrategyRule

    rule = StrategyRule.model_validate({
        "indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 30,
    })
    assert rule.timeframe is None
    assert rule.confirm_bars == 1


# ── Engine v6 indicators & execution settings ────────────────────────────────

@pytest.mark.parametrize("ref", [
    "vwap_20", "supertrend_10", "supertrend_dir_10",
    "keltner_upper_20", "keltner_lower_20",
    "ichimoku_tenkan_9", "ichimoku_kijun_26",
    "cci_20", "williams_r_14", "mfi_14", "cmf_20",
    "atr_pct_14", "bb_width_20", "bb_pct_b_20", "zscore_20",
    "funding_rate",
])
def test_v6_series_can_be_referenced_as_a_value(ref):
    assert RuleInput(indicator="price", comparator=">", value=ref.upper()).value == ref


def test_confirm_bars_validation_and_normalisation():
    r = RuleInput(indicator="rsi", params={"period": 14}, comparator="<", value=30, confirm_bars=4)
    assert r.confirm_bars == 4
    # Crossing comparators fire on the single crossing bar, so confirm_bars normalises to 1.
    cross = RuleInput(indicator="price", comparator="crosses_above", value="ema_50", confirm_bars=3)
    assert cross.confirm_bars == 1
    with pytest.raises(ValidationError):
        RuleInput(indicator="rsi", comparator="<", value=30, confirm_bars=0)
    with pytest.raises(ValidationError):
        RuleInput(indicator="rsi", comparator="<", value=30, confirm_bars=21)


def test_v6_risk_settings_validation_and_normalisation():
    cfg = config(stop_loss_atr=2.0, take_profit_atr=4.5, time_stop_candles=24)
    assert cfg.stop_loss_atr == 2.0
    assert cfg.take_profit_atr == 4.5
    assert cfg.time_stop_candles == 24

    off = config(stop_loss_atr=0, take_profit_atr=-1)
    assert off.stop_loss_atr is None and off.take_profit_atr is None

    for bad in ({"stop_loss_atr": 51}, {"take_profit_atr": 101},
                {"time_stop_candles": -1}, {"time_stop_candles": 2001}):
        with pytest.raises(ValidationError):
            config(**bad)
