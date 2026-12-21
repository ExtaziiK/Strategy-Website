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

INDICATORS = ("price", "ema", "rsi", "atr", "macd", "macd_signal", "macd_hist")
COMPARATORS = (">", "<", "crosses_above", "crosses_below")
EXCHANGES = ("binance", "kraken", "hyperliquid")
PERIOD_INDICATORS = {"ema": 20, "rsi": 14, "atr": 14}  # indicator -> default period
MAX_PERIOD = 1000
MAX_RULES = 20

_REF_RE = re.compile(r"^(?:price|macd|macd_signal|macd_hist|(ema|rsi|atr)_(\d+))$")
_TIMEFRAME_RE = re.compile(r"^(\d+)([hdw])$")


# ── Stored shape (lenient) ────────────────────────────────────────────────────

class StrategyRule(BaseModel):
    indicator: str          # "price", "ema", "rsi", "atr", "macd", "macd_signal", "macd_hist"
    params: dict = {}       # e.g. {"period": 14}
    comparator: str         # ">", "<", "crosses_above", "crosses_below"
    value: float | str      # numeric threshold or another indicator like "ema_200"
    delta_pct: float = 0.0  # % offset applied to the comparison value (e.g. 1.0 = 1%)


class StrategyConfig(BaseModel):
    buy_rules: list[StrategyRule]
    sell_rules: list[StrategyRule]
    filters: list[StrategyRule] = []
    timeframe: str = "1h"                       # any N + h/d/w, e.g. "4h", "3d", "2w"
    initial_balance: float = 10000.0
    exchange: str = "binance"                   # "binance", "kraken", "hyperliquid"
    position_size_pct: float = 100.0            # % of available balance per trade (1-100)
    lookback_days: int = 365                    # history to backtest (ignored with start_date)
    start_date: Optional[str] = None            # custom start date, ISO (overrides lookback_days)
    end_date: Optional[str] = None              # custom end date, ISO, inclusive (defaults to now)
    trailing_stop_atr: Optional[float] = None   # ATR multiplier for the trailing stop (e.g. 2.0)
    trailing_stop_atr_period: int = 14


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
    indicator: Literal["price", "ema", "rsi", "atr", "macd", "macd_signal", "macd_hist"]
    comparator: Literal[">", "<", "crosses_above", "crosses_below"]
    delta_pct: float = Field(0.0, ge=0, le=100)

    @field_validator("indicator", "comparator", mode="before")
    @classmethod
    def _normalize_choice(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _normalize(self) -> "RuleInput":
        # Period: only meaningful for EMA / RSI / ATR; always an integer in range.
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
                        f"Invalid comparison value '{self.value}'. Use a number or one of: "
                        "price, ema_N, rsi_N, atr_N, macd, macd_signal, macd_hist"
                    ) from None
                if match.group(2) is not None and not 1 <= int(match.group(2)) <= MAX_PERIOD:
                    raise ValueError(f"Period in '{self.value}' must be between 1 and {MAX_PERIOD}")
                value = text
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Comparison value must be a finite number")
        self.value = value
        return self


class StrategyConfigInput(StrategyConfig):
    buy_rules: list[RuleInput] = Field(max_length=MAX_RULES)
    sell_rules: list[RuleInput] = Field(max_length=MAX_RULES)
    filters: list[RuleInput] = Field(default=[], max_length=MAX_RULES)
    exchange: Literal["binance", "kraken", "hyperliquid"] = "binance"
    initial_balance: float = Field(10000.0, ge=1, le=1e12)
    position_size_pct: float = Field(100.0, ge=1, le=100)
    lookback_days: int = Field(365, ge=1, le=3650)
    trailing_stop_atr: Optional[float] = Field(None, le=50)
    trailing_stop_atr_period: int = Field(14, ge=1, le=MAX_PERIOD)

    @field_validator("exchange", mode="before")
    @classmethod
    def _normalize_exchange(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("timeframe")
    @classmethod
    def _validate_timeframe(cls, v: str) -> str:
        match = _TIMEFRAME_RE.match(v.strip().lower())
        if not match or not 1 <= int(match.group(1)) <= 1000:
            raise ValueError("timeframe must be a number from 1 to 1000 followed by h, d or w (e.g. 4h, 1d, 2w)")
        return f"{int(match.group(1))}{match.group(2)}"

    @field_validator("trailing_stop_atr")
    @classmethod
    def _validate_trailing_stop(cls, v: Optional[float]) -> Optional[float]:
        # 0 / negative used to mean "off" in older saved configs.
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
    created_at: Optional[str] = None
    last_result: Optional[StrategyLastResult] = None


class TradeRecord(BaseModel):
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    pnl: float
    pnl_pct: float
    exit_reason: Optional[str] = None  # "sell_rule", "trailing_stop", "end_of_data"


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
    trades: list[TradeRecord]
    equity_curve: list[EquityPoint] = []    # only populated in stored results
