"""API models.

Two flavours of strategy config:
- ``StrategyConfig`` / ``StrategyRule`` are lenient. They describe data as it is stored, so a
  strategy saved by an older version of the app can always be listed and edited.
- ``StrategyConfigInput`` / ``RuleInput`` are strict. Everything that is created, updated or
  backtested goes through them, so bad input gets a clear 422 instead of a 500 mid-backtest.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# Re-exported so the rule/choice catalogues below all read from one place. The strict Literal on
# ``StrategyConfigInput.coin`` is checked against it by test_models.test_coin_literal_matches_coins.
from app.coins import SUPPORTED_COINS  # noqa: F401

COMPARATORS = (">", "<", "crosses_above", "crosses_below")
DIRECTIONS = ("long", "short", "both")
EXCHANGES = ("binance", "kraken", "hyperliquid")
FUNDING_MODES = ("off", "fixed", "historical")
LOGIC_MODES = ("and", "or")
MAX_LEVERAGE = 20.0
MAX_PERIOD = 1000
MAX_RULES = 20
MAX_SLIPPAGE_PCT = 5.0
# A funding rate per 8h interval, in percent. +1% / 8h is already ~1095% APR, so anything beyond
# that is a typo rather than a market.
MAX_FUNDING_RATE_8H = 1.0
MAX_CONFIRM_BARS = 20
MAX_TIME_STOP_CANDLES = 2000
SIZING_MODES = ("fixed_pct", "volatility_target", "risk_per_trade")

# indicator -> default period. Must stay in sync with indicators.DEFAULT_PERIODS.
PERIOD_INDICATORS = {
    "ema": 20,
    "sma": 50,
    "vwap": 20,
    "supertrend": 10,
    "supertrend_dir": 10,
    "keltner_upper": 20,
    "keltner_lower": 20,
    "ichimoku_tenkan": 9,
    "ichimoku_kijun": 26,
    "rsi": 14,
    "cci": 20,
    "williams_r": 14,
    "mfi": 14,
    "cmf": 20,
    "atr": 14,
    "atr_pct": 14,
    "bb_upper": 20,
    "bb_middle": 20,
    "bb_lower": 20,
    "bb_width": 20,
    "bb_pct_b": 20,
    "zscore": 20,
    "donchian_high": 20,
    "donchian_low": 20,
    "stoch_k": 14,
    "stoch_d": 14,
    "adx": 14,
    "roc": 14,
    "volume_ratio": 20,
    "drawdown": 90,
    # Engine v7
    "hma": 20,
    "ema_slope": 20,
    "keltner_width": 20,
    "obv_ema": 20,
}
# Indicators that are a single series, with no period to choose.
PLAIN_INDICATORS = (
    "price", "macd", "macd_signal", "macd_hist", "fear_greed",
    "funding_rate",
    "news_sentiment", "news_volume", "news_shock",
    "halving_days", "days_since_halving", "days_to_halving",
    "month_of_year", "day_of_week", "day_of_month",
    "obv",
)
INDICATORS = PLAIN_INDICATORS + tuple(PERIOD_INDICATORS)

_REF_HELP = (", ".join(PLAIN_INDICATORS) + ", or <indicator>_<period> "
             "(" + ", ".join(PERIOD_INDICATORS) + ")")
_REF_RE = re.compile(
    r"^(?:" + "|".join(PLAIN_INDICATORS)
    + r"|(" + "|".join(sorted(PERIOD_INDICATORS, key=lambda k: (-len(k), k))) + r")_(\d+))$"
)
_TIMEFRAME_RE = re.compile(r"^(\d+)([hdw])$")
# Milliseconds per timeframe unit, so a rule's timeframe can be compared with the strategy's.
UNIT_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}


# ── Stored shape (lenient) ────────────────────────────────────────────────────

class StrategyRule(BaseModel):
    indicator: str          # anything in INDICATORS, e.g. "price", "rsi", "adx", "fear_greed"
    params: dict = {}       # e.g. {"period": 14}
    comparator: str         # ">", "<", "crosses_above", "crosses_below"
    value: float | str      # numeric threshold or another indicator like "ema_200"
    delta_pct: float = 0.0  # % offset applied to the comparison value (e.g. 1.0 = 1%)
    # Multi-timeframe (engine v5): evaluate this rule on a *higher* timeframe than the strategy's,
    # e.g. a 1d EMA filter on a 4h strategy. None (the default, and every rule saved before v5)
    # means the strategy's own timeframe.
    timeframe: Optional[str] = None
    # Consecutive closed bars this level condition (>, <) must hold before firing (engine v6).
    # 1 = immediate (the default for every rule saved before v6).
    confirm_bars: int = 1


class StrategyConfig(BaseModel):
    # Long side. Empty by default so a short-only strategy serialises cleanly.
    buy_rules: list[StrategyRule] = []
    sell_rules: list[StrategyRule] = []
    filters: list[StrategyRule] = []             # gate long entries only
    # Short side (added in engine v3; absent from every strategy saved before it).
    direction: str = "long"                      # "long", "short" or "both"
    short_rules: list[StrategyRule] = []         # short entry conditions
    cover_rules: list[StrategyRule] = []         # short exit (cover) conditions
    short_filters: list[StrategyRule] = []       # gate short entries only
    short_logic: str = "and"                     # "and" = every short rule, "or" = any short rule
    cover_logic: str = "and"                     # "and" = every cover rule, "or" = any cover rule
    leverage: float = 1.0                        # isolated margin multiplier, 1x = spot
    coin: str = "BTC"                           # BTC, ETH, SOL, DOGE, HYPE or XMR
    timeframe: str = "1h"                       # any N + h/d/w, e.g. "4h", "3d", "2w"
    initial_balance: float = 10000.0
    exchange: str = "binance"                   # "binance", "kraken", "hyperliquid"
    position_size_pct: float = 100.0            # % of available balance per trade (1-100)
    lookback_days: int = 365                    # history to backtest (ignored with start_date)
    start_date: Optional[str] = None            # custom start date, ISO (overrides lookback_days)
    end_date: Optional[str] = None              # custom end date, ISO, inclusive (defaults to now)
    trailing_stop_atr: Optional[float] = None   # ATR multiplier for the trailing stop (e.g. 2.0)
    trailing_stop_atr_period: int = 14
    buy_logic: str = "and"                      # "and" = every buy rule, "or" = any buy rule
    sell_logic: str = "and"                     # "and" = every sell rule, "or" = any sell rule
    stop_loss_pct: Optional[float] = None        # % below the entry price (e.g. 5.0 = -5%)
    take_profit_pct: Optional[float] = None      # % above the entry price (e.g. 10.0 = +10%)
    trailing_stop_pct: Optional[float] = None    # % below the high watermark since entry
    max_drawdown_pct: Optional[float] = None     # portfolio circuit breaker: stop trading below it
    cooldown_candles: int = 0                    # candles to wait after an exit before re-entering
    breakeven_trigger_pct: Optional[float] = None  # % move in favour before arming profit-lock stop
    breakeven_offset_pct: float = 0.0            # % profit from entry where the armed stop sits (0 = breakeven)
    # Perpetual realism (engine v5). Absent from every strategy saved before it, and all three
    # defaults reproduce the v4 engine exactly.
    slippage_pct: float = 0.0                    # % adverse fill offset on every market order
    funding_mode: str = "off"                    # "off", "fixed" or "historical"
    funding_rate_8h: float = 0.01                # % per 8h interval, used when funding_mode="fixed"
    # Volatility-scaled exits & time stop (engine v6). Absent from pre-v6 strategies.
    stop_loss_atr: Optional[float] = None        # fixed SL anchored at entry: N * entry ATR
    take_profit_atr: Optional[float] = None      # fixed TP anchored at entry: N * entry ATR
    time_stop_candles: int = 0                   # exit after N candles in position (0 = off)
    # News Reactor guardrails (engine v6). Absent/None from pre-v6 strategies.
    news_block_long_below: Optional[float] = None      # block new longs when news_sentiment < threshold (-100..100)
    news_block_short_above: Optional[float] = None     # block new shorts when news_sentiment > threshold (-100..100)
    news_emergency_exit_score: Optional[float] = None  # close open position on adverse news shock >= score (0..100)
    # Dynamic position sizing (engine v7). "fixed_pct" (the default, and every pre-v7 strategy)
    # commits ``position_size_pct`` of the balance exactly as before; the other two modes scale the
    # allocation down from it, never above it.
    sizing_mode: str = "fixed_pct"               # "fixed_pct", "volatility_target", "risk_per_trade"
    target_vol_pct: Optional[float] = None       # annualised volatility target in % (volatility_target)
    vol_lookback_bars: int = 20                  # closed bars of log returns behind realised volatility
    risk_per_trade_pct: Optional[float] = None   # % of equity lost if the initial stop is hit (risk_per_trade)
    # Partial take profit / scale-out (engine v7). None = off.
    partial_tp_pct: Optional[float] = None       # % favourable move from entry that closes a slice, once
    partial_tp_size_pct: float = 50.0            # % of the position closed by that partial exit
    partial_tp_move_sl_to_be: bool = False       # arm the breakeven stop on the runner once it fills
    # Consecutive-loss circuit breaker (engine v7). Both 0 = off.
    max_consecutive_losses_pause: int = 0        # losing positions in a row that trigger the pause
    loss_pause_candles: int = 0                  # candles new entries stay blocked once it triggers


# ── Validated input (strict) ─────────────────────────────────────────────────

def _parse_date(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return datetime.combine(date.fromisoformat(value), datetime.min.time())
    except ValueError:
        raise ValueError(f"'{value}' is not a valid date (expected YYYY-MM-DD)") from None


class RuleInput(StrategyRule):
    # Kept in sync with INDICATORS by test_models.test_indicator_literal_matches_indicators.
    indicator: Literal[
        "price", "macd", "macd_signal", "macd_hist", "fear_greed",
        "funding_rate",
        "news_sentiment", "news_volume", "news_shock",
        "halving_days", "days_since_halving", "days_to_halving",
        "month_of_year", "day_of_week", "day_of_month",
        "ema", "sma", "vwap", "supertrend", "supertrend_dir",
        "keltner_upper", "keltner_lower", "ichimoku_tenkan", "ichimoku_kijun",
        "rsi", "cci", "williams_r", "mfi", "cmf",
        "atr", "atr_pct",
        "bb_upper", "bb_middle", "bb_lower", "bb_width", "bb_pct_b", "zscore",
        "donchian_high", "donchian_low",
        "stoch_k", "stoch_d",
        "adx", "roc", "volume_ratio", "drawdown",
        "obv", "hma", "ema_slope", "keltner_width", "obv_ema",
    ]
    comparator: Literal[">", "<", "crosses_above", "crosses_below"]
    delta_pct: float = Field(0.0, ge=0, le=100)
    confirm_bars: int = Field(1, ge=1, le=MAX_CONFIRM_BARS)

    @field_validator("indicator", "comparator", mode="before")
    @classmethod
    def _normalize_choice(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("timeframe", mode="before")
    @classmethod
    def _validate_rule_timeframe(cls, v):
        """``None``, ``""`` and whitespace all mean "the strategy's own timeframe"."""
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Rule timeframe must be a number from 1 to 1000 followed by h, d or w (e.g. 4h, 1d, 1w)")
        text = v.strip().lower()
        if not text:
            return None
        match = _TIMEFRAME_RE.match(text)
        if not match or not 1 <= int(match.group(1)) <= 1000:
            raise ValueError(
                "Rule timeframe must be a number from 1 to 1000 followed by h, d or w (e.g. 4h, 1d, 1w)"
            )
        return f"{int(match.group(1))}{match.group(2)}"

    @model_validator(mode="after")
    def _normalize(self) -> "RuleInput":
        # Period: only meaningful for the indicators that take one; always an integer in range.
        if self.indicator in PERIOD_INDICATORS:
            raw = self.params.get("period", PERIOD_INDICATORS[self.indicator])
            try:
                period = float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{self.indicator.upper()} period must be a number") from None
            if not period.is_integer() or not 1 <= period <= MAX_PERIOD:
                raise ValueError(
                    f"{self.indicator.upper()} period must be a whole number between 1 and {MAX_PERIOD}"
                )
            self.params = {"period": int(period)}
        else:
            self.params = {}

        # Value: a finite number, or a reference to another series.
        value = self.value
        if isinstance(value, str):
            text = value.strip().lower()
            try:
                value = float(text)
            except ValueError:
                match = _REF_RE.match(text)
                if not match:
                    raise ValueError(
                        f"Invalid comparison value '{self.value}'. Use a number or one of: {_REF_HELP}"
                    ) from None
                if match.group(2) is not None and not 1 <= int(match.group(2)) <= MAX_PERIOD:
                    raise ValueError(f"Period in '{self.value}' must be between 1 and {MAX_PERIOD}")
                value = text
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Comparison value must be a finite number")
        self.value = value
        # Crossing rules fire on the single bar that crosses; persistence only applies to > / <.
        if self.comparator in ("crosses_above", "crosses_below"):
            self.confirm_bars = 1
        return self


class StrategyConfigInput(StrategyConfig):
    buy_rules: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    sell_rules: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    filters: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    direction: Literal["long", "short", "both"] = "long"
    short_rules: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    cover_rules: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    short_filters: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    short_logic: Literal["and", "or"] = "and"
    cover_logic: Literal["and", "or"] = "and"
    leverage: float = Field(1.0, ge=1.0, le=MAX_LEVERAGE)
    coin: Literal["BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR"] = "BTC"
    exchange: Literal["binance", "kraken", "hyperliquid"] = "binance"
    initial_balance: float = Field(10000.0, ge=1, le=1e12)
    position_size_pct: float = Field(100.0, ge=1, le=100)
    lookback_days: int = Field(365, ge=1, le=3650)
    trailing_stop_atr: Optional[float] = Field(None, le=50)
    trailing_stop_atr_period: int = Field(14, ge=1, le=MAX_PERIOD)
    buy_logic: Literal["and", "or"] = "and"
    sell_logic: Literal["and", "or"] = "and"
    stop_loss_pct: Optional[float] = Field(None, le=99)
    take_profit_pct: Optional[float] = Field(None, le=10000)
    trailing_stop_pct: Optional[float] = Field(None, le=99)
    max_drawdown_pct: Optional[float] = Field(None, le=99)
    cooldown_candles: int = Field(0, ge=0, le=500)
    breakeven_trigger_pct: Optional[float] = Field(None, le=1000)
    breakeven_offset_pct: float = Field(0.0, ge=0.0, le=999.0)
    slippage_pct: float = Field(0.0, ge=0.0, le=MAX_SLIPPAGE_PCT)
    funding_mode: Literal["off", "fixed", "historical"] = "off"
    funding_rate_8h: float = Field(0.01, ge=-MAX_FUNDING_RATE_8H, le=MAX_FUNDING_RATE_8H)
    stop_loss_atr: Optional[float] = Field(None, le=50)
    take_profit_atr: Optional[float] = Field(None, le=100)
    time_stop_candles: int = Field(0, ge=0, le=MAX_TIME_STOP_CANDLES)
    news_block_long_below: Optional[float] = Field(None, ge=-100.0, le=100.0)
    news_block_short_above: Optional[float] = Field(None, ge=-100.0, le=100.0)
    news_emergency_exit_score: Optional[float] = Field(None, le=100.0)
    sizing_mode: Literal["fixed_pct", "volatility_target", "risk_per_trade"] = "fixed_pct"
    target_vol_pct: Optional[float] = Field(None, gt=0, le=500)
    vol_lookback_bars: int = Field(20, ge=2, le=500)
    risk_per_trade_pct: Optional[float] = Field(None, gt=0, le=50)
    partial_tp_pct: Optional[float] = Field(None, gt=0, le=10000)
    partial_tp_size_pct: float = Field(50.0, ge=5.0, le=95.0)
    partial_tp_move_sl_to_be: bool = False
    max_consecutive_losses_pause: int = Field(0, ge=0, le=50)
    loss_pause_candles: int = Field(0, ge=0, le=500)

    @field_validator("exchange", "buy_logic", "sell_logic",
                     "direction", "short_logic", "cover_logic", mode="before")
    @classmethod
    def _normalize_choice(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("funding_mode", mode="before")
    @classmethod
    def _normalize_funding_mode(cls, v):
        # Legacy strategies (every one saved before engine v5) carry no funding mode at all, and
        # the editor's empty state sends "". Both mean "off".
        if v is None or (isinstance(v, str) and not v.strip()):
            return "off"
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("sizing_mode", mode="before")
    @classmethod
    def _normalize_sizing_mode(cls, v):
        # Every strategy saved before engine v7 carries no sizing mode, and the editor's empty
        # state sends "". Both mean the classic fixed percentage of the balance.
        if v is None or (isinstance(v, str) and not v.strip()):
            return "fixed_pct"
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("target_vol_pct", "risk_per_trade_pct", "partial_tp_pct", mode="before")
    @classmethod
    def _v7_off_when_not_positive(cls, v):
        # Same convention as every other optional risk setting: 0 / negative means "off". It runs
        # *before* the ``gt=0`` bound, so a sweep can include 0 as its "switched off" baseline.
        if v is None or isinstance(v, bool):
            return v
        try:
            return v if float(v) > 0 else None
        except (TypeError, ValueError):
            return v  # let the field's own type check produce the 422

    @field_validator("coin", mode="before")
    @classmethod
    def _normalize_coin(cls, v):
        # Legacy strategies (every one saved before multi-coin support) carry no coin at all, and
        # the editor's empty state sends "". Both mean BTC.
        if v is None or (isinstance(v, str) and not v.strip()):
            return "BTC"
        return v.strip().upper() if isinstance(v, str) else v

    @field_validator("timeframe")
    @classmethod
    def _validate_timeframe(cls, v: str) -> str:
        match = _TIMEFRAME_RE.match(v.strip().lower())
        if not match or not 1 <= int(match.group(1)) <= 1000:
            raise ValueError("timeframe must be a number from 1 to 1000 followed by h, d or w (e.g. 4h, 1d, 2w)")
        return f"{int(match.group(1))}{match.group(2)}"

    @field_validator("trailing_stop_atr", "stop_loss_pct", "take_profit_pct",
                     "trailing_stop_pct", "max_drawdown_pct", "breakeven_trigger_pct",
                     "stop_loss_atr", "take_profit_atr", "news_emergency_exit_score")
    @classmethod
    def _off_when_not_positive(cls, v: Optional[float]) -> Optional[float]:
        # 0 / negative used to mean "off" in older saved configs (and in the editor's empty state).
        return v if v is not None and v > 0 else None

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_date(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        _parse_date(v.strip())
        return v.strip()

    @model_validator(mode="after")
    def _validate_range(self) -> "StrategyConfigInput":
        if self.start_date and self.end_date:
            if _parse_date(self.end_date) < _parse_date(self.start_date):
                raise ValueError("end_date must be on or after start_date")
        # The armed profit-lock stop has to sit *behind* the price that arms it, or it would fire
        # on the very tick that armed it.
        if self.breakeven_trigger_pct is not None \
                and self.breakeven_offset_pct >= self.breakeven_trigger_pct:
            raise ValueError("breakeven_offset_pct must be strictly less than breakeven_trigger_pct")
        # Same reasoning for the stop the partial take profit arms on the runner: it must sit
        # behind the partial fill, or it would close the runner on the tick that armed it.
        if self.partial_tp_pct is not None and self.partial_tp_move_sl_to_be \
                and self.breakeven_offset_pct >= self.partial_tp_pct:
            raise ValueError(
                "breakeven_offset_pct must be strictly less than partial_tp_pct when the partial "
                "take profit moves the stop to breakeven"
            )
        # Multi-timeframe rules may only look *up*. A rule on a finer timeframe than the strategy's
        # would have to be aggregated back down, which cannot be done without lookahead: the 1h bar
        # inside a closed 4h bar is only knowable at a resolution the strategy never sees.
        base_match = _TIMEFRAME_RE.match(self.timeframe)
        base_tf_ms = int(base_match.group(1)) * UNIT_MS[base_match.group(2)] if base_match else 0
        for rules in (self.buy_rules, self.sell_rules, self.filters,
                      self.short_rules, self.cover_rules, self.short_filters):
            for rule in rules:
                if not rule.timeframe:
                    continue
                match = _TIMEFRAME_RE.match(rule.timeframe)
                if not match:
                    continue  # already rejected by RuleInput._validate_rule_timeframe
                rule_tf_ms = int(match.group(1)) * UNIT_MS[match.group(2)]
                if rule_tf_ms < base_tf_ms:
                    raise ValueError(
                        f"Rule timeframe '{rule.timeframe}' cannot be shorter than strategy "
                        f"timeframe '{self.timeframe}'"
                    )
                if rule_tf_ms == base_tf_ms:
                    # Same timeframe: it *is* a base-timeframe rule, so drop the redundant marker
                    # instead of making the engine align a series against itself.
                    rule.timeframe = None
        return self


class StrategyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    config: StrategyConfigInput

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v


# ── Responses ────────────────────────────────────────────────────────────────

class StrategyLastResult(BaseModel):
    final_balance: Optional[float] = None
    roi_pct: Optional[float] = None
    win_rate: Optional[float] = None
    total_trades: Optional[int] = None
    max_drawdown: Optional[float] = None
    total_fees: Optional[float] = None
    created_at: Optional[str] = None


class StrategyResponse(BaseModel):
    id: str
    name: str
    config: StrategyConfig
    # Owner, or None for a legacy/unowned strategy that stays visible to everyone.
    user_id: Optional[str] = None
    created_at: Optional[str] = None
    last_result: Optional[StrategyLastResult] = None


class TradeRecord(BaseModel):
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    pnl: float
    pnl_pct: float
    side: Literal["long", "short"] = "long"
    # Rule exits are named after the side they close: "sell_rule" for a long, "cover_rule" for a
    # short. The rest are "trailing_stop", "stop_loss", "take_profit", "breakeven_stop"
    # (armed profit-lock stop), "max_drawdown", "liquidation" (isolated margin wiped out) and
    # "end_of_data". Engine v7 adds "partial_tp": one scaled-out slice of a position that stays
    # open; its pnl / pnl_pct / funding_pnl cover that slice only.
    exit_reason: Optional[str] = None
    # Human-readable trigger context shown when hovering trade points on the chart.
    entry_reason: Optional[str] = None
    entry_detail: Optional[str] = None
    exit_detail: Optional[str] = None
    # Net funding earned/paid in USD while this position was open (engine v5).
    # Positive = earned, negative = paid. Always 0.0 when funding_mode is "off".
    funding_pnl: float = 0.0
    # Excursion analytics. All three are None on results stored before they existed.
    # Maximum Adverse Excursion: the worst leveraged return the position ever sat at against the
    # entry while it was open; always <= 0, clamped at -100% (a liquidation loses everything).
    mae_pct: Optional[float] = None
    # Maximum Favorable Excursion: the best leveraged return it ever sat at in favour; always >= 0.
    mfe_pct: Optional[float] = None
    duration_hours: Optional[float] = None  # holding time from entry fill to exit fill


class MonthlyReturn(BaseModel):
    """One calendar month of the equity curve, compounded from the previous month's close."""

    year: int
    month: int       # 1..12 (UTC)
    return_pct: float


class EquityPoint(BaseModel):
    timestamp: str
    equity: float


class BacktestRequest(BaseModel):
    strategy_id: Optional[str] = None
    config: Optional[StrategyConfigInput] = None


class BacktestResultResponse(BaseModel):
    id: Optional[str] = None
    strategy_id: Optional[str] = None
    final_balance: float
    roi_pct: float
    win_rate: float
    total_trades: int
    max_drawdown: float
    total_fees: float
    buy_hold_roi_pct: float = 0.0
    profit_factor: Optional[float] = None   # None when there are no losing trades
    avg_trade_pct: float = 0.0
    exposure_pct: float = 0.0               # % of candles spent in a position
    sharpe_ratio: Optional[float] = None    # annualised, from per-candle equity returns
    winning_trades: int = 0
    losing_trades: int = 0
    long_trades: int = 0
    short_trades: int = 0
    liquidations: int = 0                   # positions wiped out by the isolated-margin liquidation
    # Engine v7. ``trades`` lists every realised slice, so a partial take profit is one record of
    # its own; these two count how often the scale-out and the loss-streak pause actually fired.
    partial_exits: int = 0
    loss_pauses: int = 0
    halted_by_drawdown: bool = False        # the max-drawdown circuit breaker stopped the run
    drawdown_halt_date: Optional[str] = None
    # Net funding P&L across the run in USD (engine v5); positive = earned, negative = paid.
    total_funding: float = 0.0
    # Estimated total slippage drag in USD across every fill (engine v5); always >= 0.
    total_slippage: float = 0.0
    # ── Deeper quant analytics ──────────────────────────────────────────────
    # Every field below is optional or has a neutral default, so a result stored by an older
    # version of the app still validates and renders.
    sortino_ratio: Optional[float] = None      # annualised, downside deviation only (MAR = 0)
    calmar_ratio: Optional[float] = None       # CAGR divided by max drawdown
    cagr_pct: Optional[float] = None           # None for windows shorter than 30 days
    expectancy_pct: Optional[float] = None     # mean return per trade, in % of allocated margin
    avg_win_pct: Optional[float] = None
    avg_loss_pct: Optional[float] = None
    best_trade_pct: Optional[float] = None
    worst_trade_pct: Optional[float] = None
    max_consecutive_wins: int = 0
    max_consecutive_losses: int = 0
    avg_trade_duration_hours: Optional[float] = None
    avg_mae_pct: Optional[float] = None        # mean Maximum Adverse Excursion across trades
    avg_mfe_pct: Optional[float] = None        # mean Maximum Favorable Excursion across trades
    monthly_returns: list[MonthlyReturn] = []
    trades: list[TradeRecord]
    equity_curve: list[EquityPoint] = []    # only populated in stored results
