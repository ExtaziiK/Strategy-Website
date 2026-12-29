"""Backtesting engine (long and/or short, one position at a time).

Signals are evaluated once per candle, while price-based protective exits (stop loss, take profit,
ATR and percentage trailing stops, the armed breakeven / profit-lock stop, the isolated-margin
liquidation and the max-drawdown circuit breaker) execute **intrabar** at the exact trigger price —
never waiting for the strategy candle to close.

Direction
``config.direction`` selects which sides trade: ``"long"`` uses ``buy_rules``/``sell_rules``
gated by ``filters``, ``"short"`` uses ``short_rules``/``cover_rules`` gated by ``short_filters``,
and ``"both"`` runs the two side by side and may reverse straight from one into the other. The
rules of a disabled side are never even compiled, so a config can carry both and switch freely.

Isolated-margin leverage
``config.leverage`` multiplies the notional of every position while only ``position_size_pct`` of
the balance is committed as collateral, exactly like an isolated-margin perpetual: the worst case
is losing that collateral. A position is liquidated once price travels
``(1 - MAINT_MARGIN_RATE) / leverage`` against the entry, which pays out nothing and books a clean
-100% of the allocated margin. At 1x the whole accounting collapses back to plain spot trading.

Execution model
- Indicator/level rules (>, <, RSI, EMA vs EMA, MACD, ...) are judged on the candle close and fill
  at the close.
- "Price crosses X" rules can trigger intra-candle: crosses_above when the high reaches the
  threshold, crosses_below when the low does. They fill at the threshold, or at the open if the
  candle gapped through it.
- Crossing state persists across candles: a cross that happened while another rule blocked the
  trade stays "armed" for as long as the condition still holds. This only applies to "and" logic;
  under "or" logic a cross either triggers the trade immediately or is spent.
- Within every bar (and within each finer-resolution sub-bar when ``intrabar`` data is supplied),
  price follows a sequential 3-leg OHLC path:
  - Bullish (close >= open): open -> low -> high -> close
  - Bearish (close < open):  open -> high -> low -> close
  This guarantees trailing stops never falsely trigger against a low that printed before a new
  high, while catching intra-bar spikes followed by reversals at the exact stop price.
- Every protective exit is mirrored for shorts: the adverse direction is up instead of down, the
  take profit sits below the entry, and the trailing watermark tracks the lowest low.
- Intrabar protective exits always execute before candle-close exit rules, so a close-based exit
  rule can never overwrite an earlier stop loss, trailing stop, take profit, liquidation or
  drawdown exit. Nothing ever beats a liquidation on the bar that triggers it.
- Close-filled entries initialise ``watermark = entry_price`` (never the prior wick of the entry
  candle); intrabar entries immediately activate protective exits on the remainder of that candle.
- Filters gate new entries only; exits (exit rules and protective stops) are always evaluated.
- Fees are charged on both sides; trade P&L is measured against the allocated margin.

Perpetual realism (engine v5)
- ``config.slippage_pct`` moves every fill against the trader: a buy (long entry, short cover)
  fills that fraction above the printed level, a sell (long exit, short entry) that fraction
  below. A liquidation is exempt — the exchange closes it at its own level. The drag is reported
  as ``total_slippage``. At ``0.0`` the arithmetic is bit-for-bit identical to engine v4.
- ``config.funding_mode`` books perpetual funding while a position is open: ``"fixed"`` charges
  ``funding_rate_8h`` at every UTC 8h boundary, ``"historical"`` replays the real published
  schedule passed in as ``funding_rates``. A positive rate means longs pay and shorts earn.
  Funding is settled to the candle close before each mark-to-market, and to the exact exit instant
  when a position closes, so it shows up in the equity curve, in ``TradeRecord.funding_pnl`` and in
  ``total_funding``. A position opened *at* a candle's close accrues nothing on that candle: it
  did not exist while the bar was printing.

Multi-timeframe rules (engine v5)
A rule may carry a ``timeframe`` higher than the strategy's own ("enter on 4h, only while the daily
EMA 200 is below price"). Those series are computed on real higher-timeframe candles by
``indicators.compute_mtf_indicators`` and read from ``<column>@<timeframe>`` columns. They are
strictly zero-lookahead — a base candle only sees higher-timeframe candles that had already closed
— and they never fill intrabar: a daily level is only published once the day closes, so comparing
it with a 4h wick inside that day would be meaningless. MTF rules therefore fill at the base
candle's close.

Engine v7: sizing, scale-out and the loss-streak pause
Every v7 setting defaults to off, and off is bit-for-bit the v6 engine.
- ``sizing_mode`` picks how much of the balance a new position commits. ``"fixed_pct"`` is
  ``position_size_pct``. ``"volatility_target"`` scales it by ``target_vol_pct`` over the realised,
  annualised volatility of the last ``vol_lookback_bars`` log returns, and ``"risk_per_trade"`` so
  that the tightest initial stop (fixed % / ATR stop loss, % / ATR trailing stop) loses
  ``risk_per_trade_pct`` of equity. Both are divided by leverage, clamped to
  ``[1%, position_size_pct]`` and fall back to ``position_size_pct`` when they have nothing to size
  on (warm-up, a flat window, no stop). Zero lookahead: an intrabar fill sizes on the previous
  close's volatility / ATR, a close fill on its own candle's.
- ``partial_tp_pct`` closes ``partial_tp_size_pct`` of the position, once, the first time price
  travels that far in favour. It is walked on the same OHLC path (and sub-bars) as every other
  intrabar exit, so it can never fire after a stop or liquidation that printed earlier, nor after
  an intrabar exit rule's level was reached. The slice is a ``TradeRecord`` of its own
  (``exit_reason="partial_tp"``) with its own fee, slippage and share of the funding accrued so far;
  the runner keeps the entry price, liquidation level and leverage. ``partial_tp_move_sl_to_be``
  then arms the breakeven / profit-lock stop (at ``breakeven_offset_pct``) on the runner.
- ``max_consecutive_losses_pause`` losing *positions* in a row (a runner whose partial already
  banked more than it lost counts as a winner) block new entries for ``loss_pause_candles``
  candles after the exit candle, exactly like the cooldown, and then the streak starts again.

Analytics
Beyond the headline numbers the run reports Sortino (downside deviation only), CAGR (suppressed
under 30 days, where annualising says nothing), Calmar (CAGR over max drawdown), per-trade
expectancy, win/loss averages, consecutive win/loss streaks and calendar-month returns. Every
trade also carries its Maximum Adverse / Favorable Excursion: the worst and best leveraged return
it ever sat at while open, measured strictly on price that printed *after* the entry fill and
never past the level a protective exit already closed it at. A liquidated trade reports an MAE of
-100% by definition — the allocated margin was gone whatever level the exchange closed it at.

Zero lookahead
An order can only reference information that already existed when it was placed, so nothing in a
candle's own close may influence an execution that happens before that close:
- "Price crosses <series>" rules (bb_lower_20, ema_200, donchian_high_20, ...) compare against the
  series value of the **previously closed** candle (``rhs[i - 1]``). Candle ``i``'s own indicator
  value embeds its close, which is still in the future while an intrabar order rests at the
  threshold. The shift costs one extra warm-up candle per rule. Numeric thresholds
  ("Price crosses_below 50000") are constants and are never shifted, and indicator-vs-indicator
  crossings (MACD vs signal, EMA vs EMA) are judged on the close, where both sides are known.
- Filters are evaluated on candle ``i`` *and* candle ``i - 1``: a candle-close entry is gated by
  candle ``i`` (its close is known at execution time), an intrabar entry by candle ``i - 1``
  (candle ``i``'s close has not happened yet). Without this split, a candle that dipped to the
  buy threshold and then crashed through its EMA filter would be rejected in hindsight, and one
  that rebounded above it would be accepted in hindsight.
- Exits are strictly chronological: ``exit_date >= entry_date`` always holds, and an exit may only
  use price that printed *after* the entry. On the entry candle the surviving legs follow the
  OHLC path, so e.g. after a crosses_below fill on a bearish candle only ``low -> close`` remains
  and the candle's (earlier) high can no longer trigger a take profit or an upside sell rule.
- A same-candle re-entry or reversal may only fill on price that printed after the exit it
  follows: it inherits ``max(candle_open_ms, exit_ms)`` as its entry timestamp, needs the candle
  to travel its way (up for a long, down for a short), and an intrabar level must sit beyond the
  exit price in that direction.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.coins import format_price_usd, round_price
from app.models import (
    DIRECTIONS,
    BacktestResultResponse,
    MonthlyReturn,
    StrategyConfig,
    TradeRecord,
)
from app.services.indicators import indicator_column, mtf_column, value_column
from app.services.news_fetcher import triggering_headline_at

# One funding interval on every major perpetual venue.
EIGHT_H_MS = 28_800_000

# Taker (market order) fee rates per exchange
EXCHANGE_FEES = {
    "binance": 0.001,       # 0.10%
    "kraken": 0.0026,       # 0.26%
    "hyperliquid": 0.00035,  # 0.035%
}

# Maintenance margin kept by the exchange, matching the Hyperliquid BTC perpetual tier (0.5%).
MAINT_MARGIN_RATE = 0.005

# Rule-based exits are named after the side they close, so a trade log reads unambiguously.
RULE_EXIT_REASON = {"long": "sell_rule", "short": "cover_rule"}
RULE_ENTRY_REASON = {"long": "buy_rule", "short": "short_rule"}

_INDICATOR_NAMES = {
    "price": "Price",
    "close": "Price",
    "ema": "EMA",
    "sma": "SMA",
    "vwap": "VWAP",
    "supertrend": "Supertrend",
    "supertrend_dir": "Supertrend Dir",
    "keltner_upper": "Keltner Upper",
    "keltner_lower": "Keltner Lower",
    "ichimoku_tenkan": "Tenkan-sen",
    "ichimoku_kijun": "Kijun-sen",
    "rsi": "RSI",
    "cci": "CCI",
    "williams_r": "Williams %R",
    "mfi": "MFI",
    "cmf": "CMF",
    "atr": "ATR",
    "atr_pct": "ATR %",
    "bb_upper": "BB Upper",
    "bb_middle": "BB Mid",
    "bb_lower": "BB Lower",
    "bb_width": "BB Width %",
    "bb_pct_b": "BB %B",
    "zscore": "Z-Score",
    "donchian_high": "Donchian High",
    "donchian_low": "Donchian Low",
    "stoch_k": "Stoch %K",
    "stoch_d": "Stoch %D",
    "macd": "MACD",
    "macd_signal": "MACD Signal",
    "macd_hist": "MACD Hist",
    "adx": "ADX",
    "roc": "ROC",
    "volume_ratio": "Volume Ratio",
    "drawdown": "Drawdown",
    "fear_greed": "Fear & Greed",
    "funding_rate": "Funding Rate",
    "news_sentiment": "News Sentiment",
    "news_volume": "News Volume",
    "news_shock": "News Shock",
    "halving_days": "Days from Halving",
    "days_since_halving": "Days since Halving",
    "days_to_halving": "Days to Halving",
    "month_of_year": "Month",
    "day_of_week": "Day of Week",
    "day_of_month": "Day of Month",
    "hma": "HMA",
    "ema_slope": "EMA Slope %",
    "keltner_width": "Keltner Width %",
    "obv": "OBV",
    "obv_ema": "OBV EMA",
}
_PRICE_LIKE = {"price", "close", "ema", "sma", "vwap", "supertrend",
               "keltner_upper", "keltner_lower", "ichimoku_tenkan", "ichimoku_kijun",
               "atr", "bb_upper", "bb_middle", "bb_lower",
               "donchian_high", "donchian_low", "hma"}
_PCT_LIKE = {"roc", "drawdown", "atr_pct", "bb_width", "bb_pct_b", "ema_slope", "keltner_width"}
_CMP_TEXT = {">": ">", "<": "<", "crosses_above": "crossed above", "crosses_below": "crossed below"}
_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _fmt_price(val: float) -> str:
    return format_price_usd(val)


def _base_indicator(name: str) -> str:
    low = name.lower()
    if low in _INDICATOR_NAMES:
        return low
    if "_" in low:
        head, tail = low.rsplit("_", 1)
        if tail.isdigit() and head in _INDICATOR_NAMES:
            return head
    return low


def _series_label(indicator: str, params: dict | None = None) -> str:
    low = indicator.lower()
    if low in _INDICATOR_NAMES:
        base = _INDICATOR_NAMES[low]
        period = (params or {}).get("period")
        return f"{base}({int(period)})" if period is not None else base
    if "_" in low:
        head, tail = low.rsplit("_", 1)
        if tail.isdigit() and head in _INDICATOR_NAMES:
            return f"{_INDICATOR_NAMES[head]}({tail})"
    return indicator


def _fmt_metric(ind: str, val: float, *, threshold: bool = False) -> str:
    if not math.isfinite(val):
        return "n/a"
    base = _base_indicator(ind)
    if base in _PRICE_LIKE:
        return _fmt_price(val)
    if base == "halving_days":
        n = int(round(val))
        return f"{n:+d}d" if n > 0 else f"{n}d"
    if base in ("days_since_halving", "days_to_halving"):
        return f"{int(round(val))}d"
    if base == "month_of_year":
        n = int(round(val))
        if not threshold and 1 <= n <= 12:
            return f"{n} · {_MONTH_NAMES[n - 1]}"
        return str(n)
    if base == "day_of_week":
        n = int(round(val))
        if not threshold and 1 <= n <= 7:
            return f"{n} · {_DAY_NAMES[n - 1]}"
        return str(n)
    if base == "day_of_month":
        return str(int(round(val)))
    if base == "ema_slope":
        # A one-bar EMA slope is a fraction of a percent; one decimal would read as 0.0%.
        return f"{val:g}%" if threshold else f"{val:+.3f}%"
    if base in ("obv", "obv_ema"):
        return f"{val:g}" if threshold else f"{val:,.0f}"
    if base in _PCT_LIKE:
        return f"{val:g}%" if threshold else f"{val:.1f}%"
    if base == "funding_rate":
        return f"{val:+g}%/8h" if threshold else f"{val:+.4f}%/8h"
    if base in ("cmf", "zscore"):
        return f"{val:g}" if threshold else f"{val:.2f}"
    if base == "supertrend_dir":
        return f"{int(round(val)):+d}" if val != 0 else "0"
    if base in ("volume_ratio", "news_volume"):
        return f"{val:g}×" if threshold else f"{val:.2f}×"
    if base in ("news_sentiment", "news_shock"):
        return f"{val:+g}" if threshold else f"{val:+.0f}"
    if base == "fear_greed":
        return str(int(round(val)))
    if base in ("macd", "macd_signal", "macd_hist"):
        if threshold:
            return f"{val:g}"
        return f"{val:.5f}" if 0 < abs(val) < 0.05 else f"{val:.2f}"
    return f"{val:g}" if threshold else f"{val:.1f}"


def _format_rule_trigger(rule, compiled: _Rule, cols: _Columns, i: int) -> str:
    lhs_lbl = _series_label(rule.indicator, rule.params)
    cmp_text = _CMP_TEXT.get(rule.comparator, rule.comparator)
    delta = float(rule.delta_pct or 0.0)
    rule_tf = getattr(rule, "timeframe", None)
    # A multi-timeframe rule reads nothing like a base-timeframe one, so say so up front:
    # "[1D] EMA(50) ($92,100) > EMA(200) ($88,400)".
    tf_prefix = f"[{str(rule_tf).upper()}] " if rule_tf else ""
    rhs_col = value_column(rule.value)
    delta_str = ""
    if delta and rhs_col is not None:
        sign = "-" if rule.comparator in ("<", "crosses_below") else "+"
        delta_str = f" ({sign}{delta:g}%)"

    # Intrabar price crossings compare against the shifted prior-bar threshold (zero lookahead).
    if compiled.threshold is not None:
        thresh = compiled.threshold[i]
        if rhs_col is not None:
            rhs_lbl = _series_label(str(rule.value))
            lvl = f" @ {_fmt_price(thresh)}" if thresh == thresh else ""
            return f"{tf_prefix}{lhs_lbl} {cmp_text} {rhs_lbl}{delta_str}{lvl}"
        return f"{tf_prefix}{lhs_lbl} {cmp_text} {_fmt_price(float(rule.value))}"

    lhs_arr = cols.lhs(rule)
    lhs_val = float(lhs_arr[i]) if 0 <= i < len(lhs_arr) else math.nan
    lhs_text = _fmt_metric(rule.indicator, lhs_val)

    if rhs_col is not None:
        rhs_arr = cols.rhs(rule.value, rule_tf)
        rhs_val = float(rhs_arr[i]) if 0 <= i < len(rhs_arr) else math.nan
        rhs_lbl = _series_label(str(rule.value))
        rhs_text = _fmt_metric(str(rule.value), rhs_val)
        confirm = max(1, int(getattr(rule, "confirm_bars", 1) or 1))
        confirm_str = f" ×{confirm} bars" if confirm > 1 else ""
        return f"{tf_prefix}{lhs_lbl} ({lhs_text}) {cmp_text} {rhs_lbl} ({rhs_text}){delta_str}{confirm_str}"

    thresh_val = float(rule.value)
    confirm = max(1, int(getattr(rule, "confirm_bars", 1) or 1))
    confirm_str = f" ×{confirm} bars" if confirm > 1 else ""
    return (f"{tf_prefix}{lhs_lbl} ({lhs_text}) {cmp_text} "
            f"{_fmt_metric(rule.indicator, thresh_val, threshold=True)}{confirm_str}")

_LEVEL, _CROSS_ABOVE, _CROSS_BELOW = 0, 1, 2
_EPOCH = pd.Timestamp(0, tz="UTC")
_ONE_MS = pd.Timedelta(1, "ms")


@dataclass
class BacktestOutput:
    result: BacktestResultResponse
    equity: np.ndarray             # mark-to-market equity at each candle close (candle-aligned)
    stop_level: np.ndarray         # trailing stop level while in a position, NaN otherwise
    stop_loss_level: np.ndarray    # fixed stop loss level while in a position, NaN otherwise
    take_profit_level: np.ndarray  # take profit level while in a position, NaN otherwise
    breakeven_level: np.ndarray    # armed profit-lock stop level, NaN while unarmed or flat
    # Pending partial take-profit level (engine v7), up to and including the candle it fills on.
    # None only for an output built by code that predates it.
    partial_tp_level: np.ndarray | None = None


class PreparedIntrabar:
    """Sub-candles converted once into the plain lists :func:`run_backtest`'s loop reads.

    Converting ~100k sub-candles costs ~10 ms, which a single backtest pays once and a parameter
    sweep would otherwise pay on every cell over the very same frame. Build one with
    :func:`prepare_intrabar` and pass it as ``intrabar``; the result is identical to passing the
    DataFrame itself. Treat it as read-only.
    """

    __slots__ = ("times", "ms", "o", "h", "l", "c", "has_nan", "_spans")

    def __init__(self, intrabar: pd.DataFrame):
        self.times = _epoch_ms(intrabar["timestamp"])
        self.ms = self.times.tolist()
        cols = [intrabar[c].to_numpy(dtype=np.float64) for c in ("open", "high", "low", "close")]
        self.o, self.h, self.l, self.c = (col.tolist() for col in cols)
        self.has_nan = any(bool(np.isnan(col).any()) for col in cols)
        self._spans: tuple | None = None

    def __len__(self) -> int:
        return len(self.ms)

    def spans(self, open_ms: np.ndarray, close_ms: list) -> tuple[list, list]:
        """``(lo, hi)``: sub-candles ``[lo[i], hi[i])`` fall inside candle ``i``.

        Memoised on the exact candle times it was asked for, so a sweep over one frame resolves
        them once and any other frame simply recomputes.
        """
        memo = self._spans
        if memo is not None and np.array_equal(memo[0], open_ms) and memo[1] == close_ms:
            return memo[2], memo[3]
        lo = np.searchsorted(self.times, open_ms, side="left").tolist()
        hi = np.searchsorted(self.times, np.asarray(close_ms, dtype=np.int64), side="left").tolist()
        self._spans = (np.array(open_ms, copy=True), list(close_ms), lo, hi)
        return lo, hi


def prepare_intrabar(intrabar: pd.DataFrame | PreparedIntrabar | None) -> PreparedIntrabar | None:
    """``intrabar`` ready for repeated :func:`run_backtest` calls; None when there are no sub-bars."""
    if intrabar is None or isinstance(intrabar, PreparedIntrabar):
        return intrabar if intrabar is None or len(intrabar) > 0 else None
    if len(intrabar) == 0:
        return None
    return PreparedIntrabar(intrabar)


@dataclass(slots=True)
class _Rule:
    kind: int
    ok: list | None = None           # level rule: condition holds at this close
    valid: list | None = None        # crossing: threshold and trigger are both defined
    hit: list | None = None          # crossing: trigger reached the threshold on this candle
    close_above: list | None = None  # crossing: close-based value >= threshold (state after candle)
    fill: list | None = None         # price crossing: threshold, or the open on a gap
    threshold: list | None = None    # price crossing: exact threshold level on each candle


@dataclass(slots=True)
class _Position:
    """One open position, long or short, collateralised with isolated margin."""

    side: str             # "long" or "short"
    entry_price: float
    entry_ms: int
    qty: float            # units of the asset controlled (margin x leverage, minus the entry fee)
    margin: float         # cash committed as collateral; the most this position can lose
    entry_fee: float      # already paid out of the margin
    watermark: float      # highest high (long) / lowest low (short) since entry
    # Mirror of ``watermark`` on the losing side: lowest low (long) / highest high (short) that
    # printed *after* the entry fill. Drives Maximum Adverse Excursion and nothing else, so it
    # never influences an exit. Seeded to the entry price in :func:`open_position`.
    adverse_watermark: float = 0.0
    liq_price: float | None = None  # isolated liquidation level, None while unleveraged
    entry_reason: str | None = None
    entry_detail: str | None = None
    # Price the entry order rested at, before slippage. Identical to ``entry_price`` unless
    # ``slippage_pct`` is set, and used only to locate the sub-bar the order actually filled in —
    # a slipped fill never printed on the tape, so it cannot be searched for.
    trigger_price: float = 0.0
    # Perpetual funding settled on this position so far; positive = earned, negative = paid.
    funding_pnl: float = 0.0
    # Instant funding has already been accrued up to. Seeded to the *end* of the entry candle for a
    # close fill (the position did not exist during that candle) and to the fill instant for an
    # intrabar one, which is what keeps accrual free of both double-counting and phantom funding.
    last_funding_ms: int = 0
    # Candle index on which this position opened (used by ``time_stop_candles``).
    entry_index: int = 0
    # ATR reading locked at entry (used by ``stop_loss_atr`` / ``take_profit_atr``).
    entry_atr: float | None = None
    # Engine v7 scale-out state. ``partial_tp_taken`` makes the partial take profit fire at most
    # once; ``be_forced`` is the breakeven stop it armed on the runner (``partial_tp_move_sl_to_be``);
    # ``partial_pnl`` is the realised P&L of the slice it closed, so the loss-streak breaker can
    # judge the *position* rather than only its last leg.
    partial_tp_taken: bool = False
    be_forced: bool = False
    partial_pnl: float = 0.0

    @property
    def basis(self) -> float:
        """Collateral still backing the position. Equals ``qty * entry_price`` at 1x."""
        return self.margin - self.entry_fee


@dataclass(slots=True)
class _Signals:
    """One compiled rule set plus the crossing state it carries between candles.

    ``evaluate`` / ``sync`` run once per rule set per candle, so the two shapes that need no
    crossing state at all are resolved once here instead of on every call: a set of level rules
    only (``_level_ok``) is judged straight off the precomputed verdicts, and ``sync`` only ever
    touches the crossing rules (``_cross``). Both produce exactly what :func:`_evaluate` /
    :func:`_sync_states` would.
    """

    rules: list[_Rule]
    logic: str = "and"
    states: list = None  # type: ignore[assignment]
    _cross: tuple = field(default=(), init=False, repr=False)
    _level_ok: tuple | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.states = [None] * len(self.rules)
        self._cross = tuple(
            (j, r.valid, r.close_above) for j, r in enumerate(self.rules) if r.kind != _LEVEL
        )
        if self.rules and not self._cross:
            self._level_ok = tuple(r.ok for r in self.rules)

    def evaluate(self, i: int) -> tuple[bool, list[int]]:
        """Judge candle ``i`` and advance the crossing state."""
        if not self.rules:
            return False, []
        level_ok = self._level_ok
        if level_ok is not None:
            # No crossing rule, so no state to carry: the verdict is the precomputed one.
            if self.logic == "or":
                fired = [j for j, ok in enumerate(level_ok) if ok[i]]
                return bool(fired), fired
            for ok in level_ok:
                if not ok[i]:
                    return False, []
            return True, list(range(len(level_ok)))
        triggered, self.states, fired = _evaluate(self.rules, self.states, i, self.logic)
        return triggered, fired

    def sync(self, i: int) -> None:
        """Drop any armed crossing and settle on candle ``i``'s end-of-candle side."""
        cross = self._cross
        if not cross:
            return  # level rules carry no state between candles
        # In place: nothing else holds this list (``_evaluate`` / ``_states_at_price`` always
        # hand back a fresh one, which simply replaces it).
        states = self.states
        for j, valid, above in cross:
            if valid[i]:
                states[j] = above[i]


def _signed_pnl(pos: _Position, price: float) -> float:
    """Unrealised P&L of ``pos`` at ``price``; a short earns what a long loses."""
    if pos.side == "long":
        return pos.qty * (price - pos.entry_price)
    return pos.qty * (pos.entry_price - price)


def _mtm_value(pos: _Position, price: float) -> float:
    """Mark-to-market value of the position: collateral plus P&L and funding, never below zero.

    Isolated margin cannot go negative — once the collateral is gone the position is worth
    nothing and the rest of the balance is untouched.
    """
    return max(0.0, pos.basis + _signed_pnl(pos, price) + pos.funding_pnl)


def _liquidation_price(side: str, entry_price: float, leverage: float) -> float | None:
    """Price at which the isolated margin is exhausted, or None when unleveraged.

    At 1x the position can only be wiped out by price reaching zero, which no exchange calls a
    liquidation, so there is no level to watch.
    """
    if leverage <= 1.0:
        return None
    offset = (1.0 - MAINT_MARGIN_RATE) / leverage
    return entry_price * (1.0 - offset) if side == "long" else entry_price * (1.0 + offset)


class _Columns:
    """float64 arrays for OHLC and indicator columns, resolved once per backtest."""

    def __init__(self, df: pd.DataFrame):
        self._df = df
        self.n = len(df)
        self._cache: dict[str, np.ndarray] = {}

    def get(self, name: str) -> np.ndarray:
        arr = self._cache.get(name)
        if arr is None:
            arr = self._df[name].to_numpy(dtype=np.float64)
            self._cache[name] = arr
        return arr

    def lhs(self, rule) -> np.ndarray:
        col = indicator_column(rule.indicator, rule.params)
        if not col:
            return np.zeros(self.n)
        return self.get(mtf_column(col, getattr(rule, "timeframe", None)))

    def rhs(self, value, timeframe: str | None = None) -> np.ndarray:
        """A rule's right-hand side. ``timeframe`` resolves it on the rule's own higher timeframe."""
        if isinstance(value, str):
            col = value_column(value)
            if col:
                return self.get(mtf_column(col, timeframe))
            try:
                return np.full(self.n, float(value))
            except ValueError:
                return np.zeros(self.n)
        return np.full(self.n, float(value))


def _compile(rule, cols: _Columns) -> _Rule:
    """Precompute everything about a rule that does not depend on simulation state."""
    o, h, l, c = cols.get("open"), cols.get("high"), cols.get("low"), cols.get("close")
    rule_tf = getattr(rule, "timeframe", None)
    lhs, rhs = cols.lhs(rule), cols.rhs(rule.value, rule_tf)
    delta = float(rule.delta_pct or 0.0)
    # A multi-timeframe price rule is judged on *closed higher-timeframe bars*, so it must never
    # fill against this base bar's own high/low wick: it would be comparing a 1-hour extreme with a
    # daily level that was only published once the day closed. It fills at the base candle's close.
    is_price = rule.indicator.lower() == "price" and not rule_tf

    with np.errstate(invalid="ignore"):
        if rule.comparator in ("crosses_above", "crosses_below"):
            above = rule.comparator == "crosses_above"
            if is_price and value_column(rule.value) is not None:
                # Zero lookahead: a resting intrabar order on candle ``i`` can only know the
                # series value of the last *closed* candle, because ``rhs[i]`` embeds ``close[i]``.
                # Shifting here keeps threshold/hit/close_above/fill/valid mutually consistent and
                # preserves the original crossing semantics, just judged one candle later.
                shifted = np.full(cols.n, np.nan)
                shifted[1:] = rhs[:-1]
                rhs = shifted
            if delta == 0.0:
                threshold = rhs
            else:
                threshold = rhs * ((1 + delta / 100) if above else (1 - delta / 100))
            if is_price:
                trigger = np.maximum(o, h) if above else np.minimum(o, l)
                state_value = c
            else:
                trigger = state_value = lhs
            fill = None
            if is_price:
                gap = (o >= threshold) if above else (o <= threshold)
                fill = np.where(gap, o, threshold).tolist()  # NaN threshold -> NaN fill (skipped)
            return _Rule(
                kind=_CROSS_ABOVE if above else _CROSS_BELOW,
                valid=(~(np.isnan(threshold) | np.isnan(trigger))).tolist(),
                hit=((trigger >= threshold) if above else (trigger <= threshold)).tolist(),
                close_above=(state_value >= threshold).tolist(),
                fill=fill,
                threshold=threshold.tolist() if is_price else None,
            )
        if rule.comparator == ">":
            ok = lhs > (rhs if delta == 0.0 else rhs * (1 + delta / 100))
        elif rule.comparator == "<":
            ok = lhs < (rhs if delta == 0.0 else rhs * (1 - delta / 100))
        else:
            ok = np.zeros(cols.n, dtype=bool)
    confirm = max(1, int(getattr(rule, "confirm_bars", 1) or 1))
    if confirm > 1 and cols.n > 0:
        # True at candle i iff the raw condition held for `confirm` consecutive closed candles.
        cs = np.cumsum(ok.astype(np.int64))
        shifted = np.empty_like(cs)
        shifted[:confirm] = 0
        shifted[confirm:] = cs[:-confirm]
        ok = (cs - shifted) == confirm
    return _Rule(kind=_LEVEL, ok=ok.tolist())  # NaN comparisons are already False


def _evaluate(rules: list[_Rule], states: list, i: int, logic: str = "and") -> tuple[bool, list, list[int]]:
    """Evaluate all rules on candle ``i``.

    Returns (triggered, new crossing states, indices of the rules that are satisfied). Under
    "and" logic every rule must hold, so the satisfied indices are either all of them or none.
    """
    if not rules:
        return False, states, []
    new_states = list(states)
    if logic == "or":
        fired: list[int] = []
        for j, rule in enumerate(rules):
            if rule.kind == _LEVEL:
                if rule.ok[i]:
                    fired.append(j)
                continue
            if not rule.valid[i]:
                continue  # undefined values: no signal, keep the previous state
            prev = states[j]
            new_states[j] = rule.close_above[i]
            # Nothing can block an "or" rule, so a cross is never left armed for later.
            if prev is None:
                continue  # the first defined candle only initialises the state
            if (rule.hit[i] and not prev) if rule.kind == _CROSS_ABOVE else (rule.hit[i] and prev):
                fired.append(j)
        return bool(fired), new_states, fired

    all_true = True
    crossed: list[int] = []
    for j, rule in enumerate(rules):
        if rule.kind == _LEVEL:
            if not rule.ok[i]:
                all_true = False
            continue
        if not rule.valid[i]:
            all_true = False  # undefined values: no signal, keep the previous state
            continue
        prev = states[j]
        new_states[j] = rule.close_above[i]
        if prev is None:
            all_true = False  # first defined candle only initialises the state
        elif (rule.hit[i] and not prev) if rule.kind == _CROSS_ABOVE else (rule.hit[i] and prev):
            crossed.append(j)
        else:
            all_true = False
    # A cross that fired while another rule blocked the trade stays armed.
    if crossed and not all_true:
        for j in crossed:
            new_states[j] = states[j]
    return all_true, new_states, list(range(len(rules))) if all_true else []


def _fill_info(
    rules: list[_Rule],
    i: int,
    fallback: float,
    fired_indices: list[int] | None = None,
) -> tuple[float, int | None]:
    """Return ``(fill_price, intrabar_kind)`` for the rules that fired on candle ``i``.

    ``intrabar_kind`` is ``_CROSS_ABOVE`` / ``_CROSS_BELOW`` when a price-crossing rule supplied
    the fill (meaning execution happened intrabar), or ``None`` for candle-close fills.
    """
    indices = range(len(rules)) if fired_indices is None else fired_indices
    for j in indices:
        rule = rules[j]
        if rule.fill is not None:
            price = rule.fill[i]
            if price == price:  # not NaN
                return price, rule.kind
    return fallback, None


def _sync_states(rules: list[_Rule], states: list, i: int) -> list:
    """Advance crossing states to the true end-of-candle side on candle ``i``."""
    out = list(states)
    for j, r in enumerate(rules):
        if r.kind != _LEVEL and r.valid[i]:
            out[j] = r.close_above[i]
    return out


def _states_at_price(rules: list[_Rule], states: list, i: int, ref_price: float) -> list:
    """True crossing states right after an intrabar fill at ``ref_price`` on candle ``i``.

    For price-crossing rules, compares the actual fill price against the threshold (never
    fabricating a false opposite side that would trigger phantom crossings). For indicator
    rules, keeps their real tracked state.
    """
    out = list(states)
    for j, r in enumerate(rules):
        if r.kind == _LEVEL or not r.valid[i]:
            continue
        if r.threshold is not None:
            thr = r.threshold[i]
            if thr == thr:  # not NaN
                out[j] = ref_price >= thr
        elif out[j] is None:
            out[j] = r.close_above[i]
    return out


def _logic(mode: str | None) -> str:
    """"or" only when it is explicitly asked for; stored configs may predate the setting."""
    return "or" if isinstance(mode, str) and mode.strip().lower() == "or" else "and"


def _epoch_ms(timestamps: pd.Series) -> np.ndarray:
    return ((timestamps - _EPOCH) // _ONE_MS).to_numpy(dtype=np.int64)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _periods_per_year(times_ms: np.ndarray) -> float:
    """Candles per year at this run's spacing, used to annualise per-candle returns."""
    spacing_s = float(np.median(np.diff(times_ms))) / 1000.0
    return 365 * 86400 / spacing_s if spacing_s > 0 else 0.0


def _sharpe(equity: np.ndarray, times_ms: np.ndarray) -> float | None:
    if len(equity) < 3:
        return None
    # A balance of zero (a liquidation that took everything) has no return to annualise.
    priced = equity[:-1] > 0
    if priced.sum() < 2:
        return None
    returns = equity[1:][priced] / equity[:-1][priced] - 1.0
    std = returns.std(ddof=1)
    if not std > 1e-12:
        return None
    return float(returns.mean() / std * math.sqrt(_periods_per_year(times_ms)))


def _sortino(equity: np.ndarray, times_ms: np.ndarray) -> float | None:
    """Annualised return per unit of *downside* deviation (minimum acceptable return = 0).

    Sharpe punishes upside volatility just as hard as downside; Sortino only counts the candles
    that lost money, which is what a trader actually cares about.
    """
    if len(equity) < 3:
        return None
    # A balance of zero (a liquidation that took everything) has no return to annualise.
    priced = equity[:-1] > 0
    if priced.sum() < 2:
        return None
    returns = equity[1:][priced] / equity[:-1][priced] - 1.0
    downside_dev = math.sqrt(float(np.mean(np.minimum(0.0, returns) ** 2)))
    if not downside_dev > 1e-12:
        return None
    periods_per_year = _periods_per_year(times_ms)
    if periods_per_year <= 0:
        return None
    return float(returns.mean() / downside_dev * math.sqrt(periods_per_year))


def _cagr(initial: float, final_balance: float, times_ms: np.ndarray) -> float | None:
    """Compound annual growth rate in percent, or None when the window is too short to annualise.

    Annualising a two-week run produces a number that says nothing about a year, so anything under
    30 days reports nothing at all rather than a fantasy.
    """
    if len(times_ms) < 2 or not (initial > 0 and final_balance > 0):
        return None
    span_days = (int(times_ms[-1]) - int(times_ms[0])) / 86_400_000.0
    if span_days < 30.0:
        return None
    try:
        value = ((final_balance / initial) ** (365.0 / span_days) - 1.0) * 100.0
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _streaks(trades: list[TradeRecord]) -> tuple[int, int]:
    """Longest run of consecutive winners and of consecutive losers. A flat trade breaks both."""
    best_win = best_loss = run_win = run_loss = 0
    for t in trades:
        run_win = run_win + 1 if t.pnl > 0 else 0
        run_loss = run_loss + 1 if t.pnl < 0 else 0
        best_win = max(best_win, run_win)
        best_loss = max(best_loss, run_loss)
    return best_win, best_loss


def _monthly_returns(
    equity: np.ndarray, times_ms: np.ndarray, initial: float,
) -> list[MonthlyReturn]:
    """Calendar-month (UTC) returns of the equity curve, compounded month after month.

    Each month is measured from the previous month's closing equity, so multiplying
    ``1 + return/100`` across a year reproduces that year's return exactly.
    """
    if len(equity) == 0:
        return []
    # Calendar months since 1970-01 (UTC), straight from numpy: a tenth of the cost of building a
    # DatetimeIndex just to read its year and month back.
    month_index = (np.asarray(times_ms, dtype=np.int64).astype("datetime64[ms]")
                   .astype("datetime64[M]").astype(np.int64))
    years = month_index // 12 + 1970
    months = month_index % 12 + 1
    # Candles are chronological, so the last index of each (year, month) run closes that month.
    keys = years * 12 + months
    ends = np.append(np.flatnonzero(np.diff(keys) != 0), len(keys) - 1)

    out: list[MonthlyReturn] = []
    prev_eq = float(initial)
    for idx in ends:
        end_eq = float(equity[idx])
        out.append(MonthlyReturn(
            year=int(years[idx]),
            month=int(months[idx]),
            return_pct=round((end_eq / prev_eq - 1.0) * 100.0, 2) if prev_eq > 0 else 0.0,
        ))
        prev_eq = end_eq
    return out


def _trailing_level(
    watermark: float, atr_now: float | None, stop_mult: float, trail_pct: float, side: str = "long",
) -> float | None:
    """Active trailing stop level (tightest of the ATR and percentage trailing stops).

    A long trails below its highest high, a short above its lowest low, so "tightest" means the
    highest level for a long and the lowest one for a short.
    """
    long_side = side == "long"
    level = None
    if stop_mult and atr_now is not None and atr_now == atr_now:
        offset = stop_mult * atr_now
        level = watermark - offset if long_side else watermark + offset
    if trail_pct:
        pct_level = watermark * (1.0 - trail_pct / 100.0) if long_side \
            else watermark * (1.0 + trail_pct / 100.0)
        if level is None:
            level = pct_level
        else:
            level = max(level, pct_level) if long_side else min(level, pct_level)
    return level


def _breakeven_level(
    entry_price: float,
    watermark: float,
    trigger_pct: float,
    offset_pct: float,
    side: str = "long",
    force_armed: bool = False,
) -> float | None:
    """Armed breakeven / profit-lock stop level once ``watermark`` clears ``trigger_pct`` in favour.

    ``force_armed`` (engine v7) is the stop a filled partial take profit armed on the runner: it
    sits at ``offset_pct`` from entry whatever the trigger, or even with no trigger configured.
    """
    long_side = side == "long"
    sign = 1.0 if long_side else -1.0
    if force_armed:
        if not entry_price > 0:
            return None
        return entry_price * (1.0 + sign * max(offset_pct, 0.0) / 100.0)
    if not (trigger_pct and trigger_pct > 0 and entry_price > 0):
        return None
    trigger_price = entry_price * (1.0 + sign * trigger_pct / 100.0)
    armed = (watermark >= trigger_price) if long_side else (watermark <= trigger_price)
    if not armed:
        return None
    return entry_price * (1.0 + sign * max(offset_pct, 0.0) / 100.0)


def _first_touch(start: float, targets: list[float], level: float, above: bool,
                 start_counts: bool) -> float:
    """Fractional position along a bar's price path where ``level`` is first reached.

    The path runs from ``start`` through each leg target in turn; leg ``j`` spans positions
    ``[j, j + 1]``. ``above`` means "price >= level" (else "<="). ``start_counts`` is whether the
    starting point itself is a print (a bar's open) or only where a fill left off. ``inf`` when the
    level is never reached on this path.
    """
    if start_counts and ((start >= level) if above else (start <= level)):
        return 0.0
    a = start
    for j, b in enumerate(targets):
        if (b >= level) if above else (b <= level):
            span = b - a
            frac = (level - a) / span if span != 0 else 0.0
            return j + min(max(frac, 0.0), 1.0)
        a = b
    return math.inf


def _fixed_sl_level(
    entry_price: float,
    side: str,
    sl_pct: float = 0.0,
    sl_atr: float = 0.0,
    entry_atr: float | None = None,
) -> float | None:
    """Tightest fixed stop loss across percentage and entry-ATR stops."""
    if not entry_price > 0:
        return None
    long_side = side == "long"
    sign = 1.0 if long_side else -1.0
    level = entry_price * (1.0 - sign * sl_pct / 100.0) if sl_pct else None
    if sl_atr and entry_atr is not None and math.isfinite(entry_atr) and entry_atr > 0:
        atr_level = entry_price - sign * sl_atr * entry_atr
        if atr_level > 0:
            if level is None:
                level = atr_level
            else:
                level = max(level, atr_level) if long_side else min(level, atr_level)
    return level


def _fixed_tp_level(
    entry_price: float,
    side: str,
    tp_pct: float = 0.0,
    tp_atr: float = 0.0,
    entry_atr: float | None = None,
) -> float | None:
    """Nearest fixed take profit across percentage and entry-ATR targets."""
    if not entry_price > 0:
        return None
    long_side = side == "long"
    sign = 1.0 if long_side else -1.0
    level = entry_price * (1.0 + sign * tp_pct / 100.0) if tp_pct else None
    if tp_atr and entry_atr is not None and math.isfinite(entry_atr) and entry_atr > 0:
        atr_level = entry_price + sign * tp_atr * entry_atr
        if atr_level > 0:
            if level is None:
                level = atr_level
            else:
                level = min(level, atr_level) if long_side else max(level, atr_level)
    return level


def _adverse_stop(
    pos: _Position,
    atr_now: float | None,
    sl_pct: float,
    stop_mult: float,
    trail_pct: float,
    max_dd_pct: float,
    balance: float,
    peak_equity: float,
    be_trigger_pct: float = 0.0,
    be_offset_pct: float = 0.0,
    sl_atr: float = 0.0,
) -> tuple[float | None, str, float | None, float | None, float | None]:
    """Compute ``(first_adverse_price, reason, sl_level, trail_level, be_level)``.

    "Adverse" is down for a long and up for a short. Price reaches the nearest level first, so
    the highest active level wins for a long and the lowest one for a short. Ties resolve in
    priority order: ``liquidation`` > ``stop_loss`` > ``breakeven_stop`` > ``trailing_stop`` >
    ``max_drawdown``.
    """
    long_side = pos.side == "long"
    sign = 1.0 if long_side else -1.0
    sl_level = _fixed_sl_level(pos.entry_price, pos.side, sl_pct, sl_atr, pos.entry_atr)
    trail_level = _trailing_level(pos.watermark, atr_now, stop_mult, trail_pct, pos.side)
    be_level = _breakeven_level(
        pos.entry_price, pos.watermark, be_trigger_pct, be_offset_pct, pos.side,
        force_armed=pos.be_forced,
    )

    dd_level = None
    if max_dd_pct and peak_equity > 0 and pos.qty > 0:
        floor_eq = peak_equity * (1.0 - max_dd_pct / 100.0)
        # Below that the position could go to zero without breaching the floor, so no price does.
        if floor_eq > balance:
            # Solves ``balance + _mtm_value(pos, price) == floor_eq``, funding included.
            dd_level = pos.entry_price + sign * (
                floor_eq - balance - pos.basis - pos.funding_pnl) / pos.qty

    best_price: float | None = None
    best_reason = ""
    for level, reason in (
        (pos.liq_price, "liquidation"),
        (sl_level, "stop_loss"),
        (be_level, "breakeven_stop"),
        (trail_level, "trailing_stop"),
        (dd_level, "max_drawdown"),
    ):
        if level is None:
            continue
        if best_price is None or ((level > best_price) if long_side else (level < best_price)):
            best_price, best_reason = level, reason
    return best_price, best_reason, sl_level, trail_level, be_level


def _bar_legs(
    bar_o: float, bar_h: float, bar_l: float, bar_c: float, entry_kind: int | None = None,
) -> list[tuple[float, bool]]:
    """One bar's sequential OHLC path as ``(target_price, moving_up)`` legs, after the open.

    Bullish bars (``close >= open``) walk open -> low -> high -> close, bearish ones
    open -> high -> low -> close. ``entry_kind`` drops the legs that printed *before* an intrabar
    entry: such an order fills on the first leg travelling in its own crossing direction.
    """
    legs = ([(bar_h, True), (bar_l, False), (bar_c, True)] if bar_c < bar_o
            else [(bar_l, False), (bar_h, True), (bar_c, False)])
    if entry_kind is None:
        return legs
    fills_going_up = entry_kind == _CROSS_ABOVE
    for k, (_, up) in enumerate(legs):
        if up == fills_going_up:
            return legs[k:]
    return legs


def _post_entry_extremes(
    bar_o: float, bar_h: float, bar_l: float, bar_c: float, entry_kind: int | None,
) -> tuple[float, float]:
    """``(highest, lowest)`` price that printed *after* an intrabar entry on this bar.

    Mirrors the leg order walked by :func:`_eval_protective_bar`. ``entry_kind`` of ``None`` means
    the position was already open before the bar, so the full range counts.
    """
    if entry_kind is None:
        return bar_h, bar_l
    prices = [target for target, _ in _bar_legs(bar_o, bar_h, bar_l, bar_c, entry_kind)]
    return max(prices), min(prices)


def _rule_beats_stop(
    reason: str, stop_price: float, rule_price: float, rule_kind: int, side: str = "long",
) -> bool:
    """Does an intrabar exit rule's level come before the protective exit on the same bar?"""
    if reason == "liquidation":
        return False  # the exchange closes the position itself; no order of ours can get ahead
    # Price rises when a long takes profit or a short is stopped out, and falls the other way
    # around; whichever way it travels, the nearer level is reached first.
    moving_up = (reason == "take_profit") == (side == "long")
    if moving_up:
        return rule_kind == _CROSS_ABOVE and rule_price < stop_price
    return rule_kind == _CROSS_BELOW and rule_price > stop_price


def _eval_protective_bar(
    pos: _Position,
    bar_o: float,
    bar_h: float,
    bar_l: float,
    bar_c: float,
    atr_now: float | None,
    sl_pct: float,
    tp_pct: float,
    stop_mult: float,
    trail_pct: float,
    max_dd_pct: float,
    balance: float,
    peak_equity: float,
    entry_kind: int | None = None,
    be_trigger_pct: float = 0.0,
    be_offset_pct: float = 0.0,
    sl_atr: float = 0.0,
    tp_atr: float = 0.0,
    ptp_level: float | None = None,
    on_partial: Callable[[float], float] | None = None,
    rule_price: float | None = None,
    rule_kind: int | None = None,
) -> tuple[float | None, str, float, float | None, float | None, float | None, float | None]:
    """Walk one OHLC bar sequentially for protective stops, take profit, and max drawdown.

    Returns ``(exec_price, reason, updated_peak_equity, sl_level, tp_level, trail_level, be_level)``.
    When ``entry_kind`` is set, the position opened intrabar on this same bar, so only the legs
    remaining *after* the entry price are evaluated. Long and short walk the same path; only
    which direction counts as adverse differs.

    Partial take profit (engine v7): ``ptp_level`` is checked on the favourable legs, in path
    order, and only while ``pos.partial_tp_taken`` is false. Reaching it calls
    ``on_partial(fill_price)``, which realises the slice and returns the cash it credited; the walk
    then carries on with the smaller runner. It never fires once a full exit already happened on
    the path (the walk has returned by then), never when the full take profit sits at or inside
    it, and never at or after the point an intrabar exit rule (``rule_price``/``rule_kind``) was
    reached on this bar — that rule closes the whole position first.
    """
    long_side = pos.side == "long"
    tp_level = _fixed_tp_level(pos.entry_price, pos.side, tp_pct, tp_atr, pos.entry_atr)
    sl_level = _fixed_sl_level(pos.entry_price, pos.side, sl_pct, sl_atr, pos.entry_atr)
    trail_level = _trailing_level(pos.watermark, atr_now, stop_mult, trail_pct, pos.side)
    be_level = _breakeven_level(
        pos.entry_price, pos.watermark, be_trigger_pct, be_offset_pct, pos.side,
        force_armed=pos.be_forced,
    )

    legs = _bar_legs(bar_o, bar_h, bar_l, bar_c, entry_kind)
    # Where this bar's path starts: its open, or (on the entry bar) the price the order filled at.
    path_start = bar_o if entry_kind is None else (pos.trigger_price or pos.entry_price)
    partial_live = (
        ptp_level is not None and on_partial is not None and not pos.partial_tp_taken
        and (tp_level is None or ((ptp_level < tp_level) if long_side else (ptp_level > tp_level)))
    )
    rule_touch = math.inf
    if partial_live and rule_price is not None and rule_kind is not None:
        rule_touch = _first_touch(path_start, [t for t, _ in legs], rule_price,
                                  rule_kind == _CROSS_ABOVE, entry_kind is None)
    # (leg index, leg start price) of the leg being walked; None while checking the open's gap.
    cur_leg: tuple[int, float] | None = None

    def record_adverse(reach: float) -> None:
        """Track how far price travelled against the position (Maximum Adverse Excursion)."""
        pos.adverse_watermark = (
            min(pos.adverse_watermark, reach) if long_side else max(pos.adverse_watermark, reach)
        )

    def check_adverse(target: float, gap_open: bool = False) -> tuple[float | None, str]:
        nonlocal sl_level, trail_level, be_level
        level, reason, sl_level, trail_level, be_level = _adverse_stop(
            pos, atr_now, sl_pct, stop_mult, trail_pct, max_dd_pct, balance, peak_equity,
            be_trigger_pct, be_offset_pct, sl_atr=sl_atr,
        )
        if level is None or not ((target <= level) if long_side else (target >= level)):
            record_adverse(target)
            return None, ""
        if gap_open and pos.liq_price is not None and (
                (bar_o <= pos.liq_price) if long_side else (bar_o >= pos.liq_price)):
            # The bar opened straight through the liquidation level: the exchange closes the
            # position at the open, before any resting stop of ours could have filled.
            record_adverse(bar_o)
            return bar_o, "liquidation"
        fill = bar_o if gap_open else level
        # The stop closed the trade *at* ``fill``; a wick printed beyond it happened when the
        # position no longer existed, so it is not part of this trade's adverse excursion.
        record_adverse(fill)
        return fill, reason

    def check_partial(target: float, gap_open: bool) -> None:
        """Scale out once, at the partial level, if this favourable move reaches it first."""
        nonlocal balance, be_level, partial_live
        if not partial_live or not ((target >= ptp_level) if long_side else (target <= ptp_level)):
            return
        if gap_open or cur_leg is None:
            touch = 0.0
        else:
            j, start = cur_leg
            span = target - start
            frac = (ptp_level - start) / span if span != 0 else 0.0
            touch = j + min(max(frac, 0.0), 1.0)
        if not touch < rule_touch:
            return  # the exit rule's level printed first and closes the whole position there
        partial_live = False
        balance += on_partial(bar_o if gap_open else ptp_level)
        # The runner may now carry a breakeven stop the partial armed; it guards every later leg.
        be_level = _breakeven_level(
            pos.entry_price, pos.watermark, be_trigger_pct, be_offset_pct, pos.side,
            force_armed=pos.be_forced,
        )

    def check_favorable(target: float, gap_open: bool = False) -> tuple[float | None, str]:
        nonlocal peak_equity, trail_level, be_level
        check_partial(target, gap_open)
        if tp_level is not None and ((target >= tp_level) if long_side else (target <= tp_level)):
            return (bar_o if gap_open else tp_level), "take_profit"
        if (target > pos.watermark) if long_side else (target < pos.watermark):
            pos.watermark = target
            trail_level = _trailing_level(pos.watermark, atr_now, stop_mult, trail_pct, pos.side)
            # Strictly chronological: the profit-lock stop only exists from the leg that armed it
            # onwards, never against a low that printed before the high reached the trigger.
            be_level = _breakeven_level(
                pos.entry_price, pos.watermark, be_trigger_pct, be_offset_pct, pos.side,
                force_armed=pos.be_forced,
            )
        best_eq = balance + _mtm_value(pos, target)
        if best_eq > peak_equity:
            peak_equity = best_eq
        return None, ""

    if entry_kind is None:
        # Step 0: check the gap at the open before updating watermarks.
        for check in (check_adverse, check_favorable):
            fill, reason = check(bar_o, gap_open=True)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level, be_level

    leg_start = path_start
    for j, (target, up) in enumerate(legs):
        cur_leg = (j, leg_start)
        fill, reason = (check_favorable if up == long_side else check_adverse)(target)
        if fill is not None:
            return fill, reason, peak_equity, sl_level, tp_level, trail_level, be_level
        leg_start = target

    return None, "", peak_equity, sl_level, tp_level, trail_level, be_level


def _direction(value) -> str:
    """Trading direction of a stored config; anything older or unknown trades long only."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in DIRECTIONS else "long"


def _leverage(value) -> float:
    """Isolated-margin multiplier of a stored config, never below 1x (plain spot)."""
    try:
        lev = float(value if value is not None else 1.0)
    except (TypeError, ValueError):
        return 1.0
    return lev if math.isfinite(lev) and lev > 1.0 else 1.0


def run_backtest(
    df: pd.DataFrame,
    config: StrategyConfig,
    intrabar: pd.DataFrame | PreparedIntrabar | None = None,
    funding_rates: tuple[np.ndarray, np.ndarray] | None = None,
    *,
    lightweight: bool = False,
) -> BacktestOutput:
    """Simulate the strategy over ``df`` (OHLCV + the indicator columns its rules need).

    When ``intrabar`` (finer-resolution OHLC candles covering the same period) is supplied,
    protective exits (stop loss, take profit, trailing stops, the isolated-margin liquidation and
    the max-drawdown circuit breaker) are stepped through each real sub-bar inside every strategy
    candle, recording the exact sub-bar exit timestamp and price. A :class:`PreparedIntrabar`
    (see :func:`prepare_intrabar`) is accepted too, for callers that reuse one frame many times.

    ``funding_rates`` is ``(event_times_ms, decimal_rates)`` from
    :func:`app.services.funding_fetcher.get_funding_rates`, used when
    ``config.funding_mode == "historical"``.

    ``lightweight`` is for callers that only score the run (optimizer cells, walk-forward folds):
    it skips the human-readable ``entry_detail`` / ``exit_detail`` strings, the per-candle
    protective level arrays (returned all-NaN) and ``monthly_returns`` (returned empty). Trades,
    every other metric and the equity curve are exactly what a full run produces.
    """
    n = len(df)
    fee_rate = EXCHANGE_FEES.get((config.exchange or "binance").lower(), EXCHANGE_FEES["binance"])
    size_frac = (config.position_size_pct or 100.0) / 100.0
    initial = float(config.initial_balance)
    direction = _direction(config.direction)
    leverage = _leverage(config.leverage)
    long_on = direction in ("long", "both")
    short_on = direction in ("short", "both")
    # Reversals need both sides live at once; one-directional runs never look at the other side.
    flip_on = direction == "both"

    cols = _Columns(df)

    def signals(rules, enabled: bool, logic=None) -> _Signals:
        """Compile one rule set. A disabled side compiles to nothing, so it cannot signal."""
        return _Signals([_compile(r, cols) for r in rules] if enabled else [], _logic(logic))

    entry_rule_defs = {
        "long": list(config.buy_rules) if long_on else [],
        "short": list(config.short_rules) if short_on else [],
    }
    exit_rule_defs = {
        "long": list(config.sell_rules) if long_on else [],
        "short": list(config.cover_rules) if short_on else [],
    }
    filter_rule_defs = {
        "long": list(config.filters) if long_on else [],
        "short": list(config.short_filters) if short_on else [],
    }
    entries = {
        "long": signals(config.buy_rules, long_on, config.buy_logic),
        "short": signals(config.short_rules, short_on, config.short_logic),
    }
    exits = {
        "long": signals(config.sell_rules, long_on, config.sell_logic),
        "short": signals(config.cover_rules, short_on, config.cover_logic),
    }
    gates = {
        "long": signals(config.filters, long_on),
        "short": signals(config.short_filters, short_on),
    }

    O = cols.get("open").tolist()
    H = cols.get("high").tolist()
    L = cols.get("low").tolist()
    C = cols.get("close").tolist()
    times_ms = _epoch_ms(df["timestamp"])

    stop_mult = config.trailing_stop_atr or 0.0
    sl_atr = getattr(config, "stop_loss_atr", None) or 0.0
    tp_atr = getattr(config, "take_profit_atr", None) or 0.0
    time_stop = max(int(getattr(config, "time_stop_candles", 0) or 0), 0)
    news_block_long_below = getattr(config, "news_block_long_below", None)
    news_block_short_above = getattr(config, "news_block_short_above", None)
    news_exit_score = float(getattr(config, "news_emergency_exit_score", None) or 0.0)
    news_sent = cols.get("news_sentiment").tolist() if "news_sentiment" in df.columns else None
    news_shock = cols.get("news_shock").tolist() if "news_shock" in df.columns else None
    news_items = list(df.attrs.get("news_items") or [])
    coin_sym = getattr(config, "coin", "BTC")
    atr = None
    if stop_mult or sl_atr or tp_atr:
        atr_col = f"atr_{config.trailing_stop_atr_period}"
        if atr_col in df.columns:
            atr = cols.get(atr_col).tolist()

    sl_pct = config.stop_loss_pct or 0.0
    tp_pct = config.take_profit_pct or 0.0
    trail_pct = config.trailing_stop_pct or 0.0
    max_dd_pct = config.max_drawdown_pct or 0.0
    be_trigger_pct = config.breakeven_trigger_pct or 0.0
    be_offset_pct = float(config.breakeven_offset_pct or 0.0)
    cooldown = max(int(config.cooldown_candles or 0), 0)

    # ── Engine v7: partial take profit, loss-streak pause, dynamic sizing ────
    # Every default below switches the feature off, which leaves the v6 arithmetic untouched.
    ptp_pct = float(getattr(config, "partial_tp_pct", None) or 0.0)
    if not (math.isfinite(ptp_pct) and ptp_pct > 0):
        ptp_pct = 0.0
    try:
        ptp_size_pct = float(getattr(config, "partial_tp_size_pct", 50.0))
    except (TypeError, ValueError):
        ptp_size_pct = 50.0
    # A stored config is lenient: never let a "partial" close all of a position (or none of it).
    ptp_size_pct = min(max(ptp_size_pct if math.isfinite(ptp_size_pct) else 50.0, 5.0), 95.0)
    ptp_frac = ptp_size_pct / 100.0
    # The runner's stop has to sit behind the partial fill or it would close the runner on the
    # tick that armed it, at a level the market is not at. StrategyConfigInput already rejects that
    # pairing; a lenient stored config simply does not arm it.
    ptp_move_be = bool(getattr(config, "partial_tp_move_sl_to_be", False)) and be_offset_pct < ptp_pct
    pause_after = max(int(getattr(config, "max_consecutive_losses_pause", 0) or 0), 0)
    pause_candles = max(int(getattr(config, "loss_pause_candles", 0) or 0), 0)
    pause_on = pause_after > 0 and pause_candles > 0

    # Leverage always needs intrabar stepping: a liquidation can print long before a candle closes.
    has_protective = bool(sl_pct or tp_pct or trail_pct
                          or ((stop_mult or sl_atr or tp_atr) and atr is not None)
                          or max_dd_pct or be_trigger_pct or leverage > 1.0
                          or ptp_pct)

    sizing_mode = str(getattr(config, "sizing_mode", "fixed_pct") or "fixed_pct").strip().lower()
    if sizing_mode not in ("volatility_target", "risk_per_trade"):
        sizing_mode = "fixed_pct"
    target_vol = float(getattr(config, "target_vol_pct", None) or 0.0)
    risk_pct = float(getattr(config, "risk_per_trade_pct", None) or 0.0)
    # Realised volatility, annualised, known at each candle's close: ``ann_vol[j]`` reads the log
    # returns of candles ``j - lookback + 1 .. j`` and nothing later (NaN until that many exist).
    ann_vol: list | None = None
    if sizing_mode == "volatility_target" and target_vol > 0 and n >= 2:
        lookback = max(2, int(getattr(config, "vol_lookback_bars", 20) or 20))
        close_arr = cols.get("close")
        log_ret = np.full(n, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            prev_c, cur_c = close_arr[:-1], close_arr[1:]
            log_ret[1:] = np.where((prev_c > 0) & (cur_c > 0), np.log(cur_c / prev_c), np.nan)
        per_year = _periods_per_year(times_ms)
        ann_vol = (
            pd.Series(log_ret).rolling(lookback, min_periods=lookback).std(ddof=1)
            * math.sqrt(per_year) * 100.0
        ).tolist() if per_year > 0 else None

    # Optional finer-resolution sub-bars ("bar magnifier") for real-price intrabar execution.
    sub_ms: list | None = None
    sub_O = sub_H = sub_L = sub_C = None
    # ``[sub_lo[i], sub_hi[i])`` are the sub-bars inside candle ``i``, resolved for every candle in
    # one vectorised pass instead of two binary searches per candle visited.
    sub_lo: list | None = None
    sub_hi: list | None = None
    candle_span_ms = int(np.median(np.diff(times_ms))) if n >= 2 else 3_600_000
    # Plain Python ints: the loop below reads a candle's open/close instant several times.
    T = times_ms.tolist()
    T_close = T[1:] + [T[-1] + candle_span_ms] if n else []
    sub = prepare_intrabar(intrabar)
    if sub is not None:
        sub_ms, sub_O, sub_H, sub_L, sub_C = sub.ms, sub.o, sub.h, sub.l, sub.c
        sub_lo, sub_hi = sub.spans(times_ms, T_close)
    # The protective walk's fast paths reason on price extremes, which a NaN would silently drop;
    # a frame carrying any NaN price is checked bar by bar instead.
    nan_in_ohlc = any(bool(np.isnan(cols.get(c)).any()) for c in ("open", "high", "low", "close"))
    nan_in_sub = sub is not None and sub.has_nan
    nan_in_bars = nan_in_ohlc or nan_in_sub
    # Mark prices: a missing close (NaN) is "no new print", not a price of zero. Marking a position
    # at NaN read as a total loss (``_mtm_value`` floors at 0), which faked a drawdown that could trip
    # the drawdown halt, and closing at NaN settled it for nothing. Positions are therefore marked and
    # settled at the last printed close; entries already refuse a missing price. Without any NaN this
    # is ``C`` itself, so clean data is untouched.
    M = pd.Series(C, dtype="float64").ffill().tolist() if nan_in_ohlc else C

    # ── Simulated slippage ──────────────────────────────────────────────────
    # A market order never fills at the printed level: it walks the book. ``slippage_pct`` moves
    # every fill against the trader by that fraction. At 0 (the default, and every pre-v5 config)
    # the arithmetic below is bit-for-bit the v4 engine's.
    slip_frac = max(0.0, float(getattr(config, "slippage_pct", 0.0) or 0.0)) / 100.0

    def _apply_slippage(raw_price: float, side: str, is_entry: bool) -> float:
        """``raw_price`` moved in the direction that costs this order money."""
        if slip_frac <= 0.0:
            return raw_price
        # Buying (long entry, short cover) pays up; selling (long exit, short entry) gets hit down.
        buying = (side == "long") == is_entry
        return raw_price * (1.0 + slip_frac) if buying else raw_price * (1.0 - slip_frac)

    # ── Perpetual funding ───────────────────────────────────────────────────
    funding_mode = str(getattr(config, "funding_mode", "off") or "off").strip().lower()
    if funding_mode not in ("fixed", "historical"):
        funding_mode = "off"
    fixed_rate = float(getattr(config, "funding_rate_8h", 0.0) or 0.0) / 100.0
    f_times, f_rates = (funding_rates if funding_rates is not None else (None, None))
    total_funding = 0.0
    total_slippage = 0.0

    def accrue_funding(p: _Position, seg_start_ms: int, seg_end_ms: int, mark_price: float) -> None:
        """Settle funding over ``(seg_start_ms, seg_end_ms]`` at ``mark_price``.

        A positive rate means longs pay shorts, which is the usual state of a bull market: the
        long's margin shrinks by ``notional * rate`` at each 8h settlement and the short's grows.
        """
        nonlocal total_funding
        if funding_mode == "off" or seg_end_ms <= seg_start_ms:
            return
        if not (p.qty > 0 and mark_price > 0):
            return
        if funding_mode == "fixed":
            # Settlements land on UTC 8h boundaries; count the ones strictly inside the segment.
            k = (seg_end_ms // EIGHT_H_MS) - (seg_start_ms // EIGHT_H_MS)
            if k <= 0:
                return
            rate_sum = k * fixed_rate
        else:
            if f_times is None or len(f_times) == 0:
                return
            lo = int(np.searchsorted(f_times, seg_start_ms, side="right"))
            hi = int(np.searchsorted(f_times, seg_end_ms, side="right"))
            if hi <= lo:
                return
            rate_sum = float(np.sum(f_rates[lo:hi]))
        if rate_sum == 0.0:
            return
        delta = (-1.0 if p.side == "long" else 1.0) * (p.qty * mark_price) * rate_sum
        p.funding_pnl += delta
        total_funding += delta

    def accrue_to(p: _Position, upto_ms: int, mark_price: float) -> None:
        """Advance ``p``'s funding clock to ``upto_ms``, never backwards and never twice."""
        if upto_ms > p.last_funding_ms:
            accrue_funding(p, p.last_funding_ms, upto_ms, mark_price)
            p.last_funding_ms = upto_ms

    balance = initial
    total_fees = 0.0
    pos: _Position | None = None
    trades: list[TradeRecord] = []
    equity = np.empty(n)
    in_position = np.zeros(n, dtype=bool)
    stop_levels = np.full(n, np.nan)
    stop_loss_levels = np.full(n, np.nan)
    take_profit_levels = np.full(n, np.nan)
    breakeven_levels = np.full(n, np.nan)
    partial_tp_levels = np.full(n, np.nan)

    last_exit_index: int | None = None
    loss_streak = 0                  # losing positions in a row (engine v7 loss-streak pause)
    pause_index: int | None = None   # candle the current loss-streak pause started on
    loss_pauses = 0
    partial_exits = 0
    peak_equity = initial
    halted = False
    halt_date: str | None = None

    # Filter verdict of the previous candle; intrabar entries on candle 0 have no filter data yet.
    prev_gate_ok = {side: not gates[side].rules for side in ("long", "short")}
    gate_ok = dict(prev_gate_ok)
    # Resolved once: which sides have filter rules to evaluate, and which have a News Reactor
    # threshold that can actually veto an entry (``news_gate_ok`` is True for every other side).
    gate_long = gates["long"] if gates["long"].rules else None
    gate_short = gates["short"] if gates["short"].rules else None
    news_gates_long = news_sent is not None and news_block_long_below is not None
    news_gates_short = news_sent is not None and news_block_short_above is not None

    def can_open(i: int) -> bool:
        """Entries are blocked after a circuit breaker, during the cooldown after an exit, and
        while a loss-streak pause (engine v7) is running."""
        if halted:
            return False
        if pause_index is not None and i - pause_index <= pause_candles:
            return False
        return cooldown == 0 or last_exit_index is None or i - last_exit_index > cooldown

    def allocation_frac(side: str, raw_price: float, i: int, intrabar_fill: bool,
                        entry_atr: float | None) -> float:
        """Fraction of the balance committed as margin by a new position (engine v7 sizing).

        ``fixed_pct`` is ``position_size_pct`` exactly. The dynamic modes only ever scale *down*
        from it, never below 1%, and fall back to it whenever they have nothing to scale on. The
        engine holds one position at a time, so at entry the balance *is* the equity.
        """
        if sizing_mode == "fixed_pct":
            return size_frac
        if sizing_mode == "volatility_target":
            if ann_vol is None:
                return size_frac
            # Zero lookahead: an intrabar order only knows the previous close's volatility.
            j = i - 1 if intrabar_fill else i
            vol = ann_vol[j] if 0 <= j < n else math.nan
            if not (vol == vol and vol > 0):
                return size_frac  # still warming up, or a perfectly flat window
            pct = target_vol / vol * 100.0 / leverage
        else:  # risk_per_trade
            if not risk_pct > 0:
                return size_frac
            dist = initial_stop_distance_pct(side, raw_price, entry_atr)
            if dist is None:
                return size_frac  # no stop configured: there is no risk to size against
            # notional = equity * risk / stop distance; margin = notional / leverage.
            pct = risk_pct / dist * 100.0 / leverage
        return min(max(pct / 100.0, 0.01), size_frac)

    def initial_stop_distance_pct(side: str, raw_price: float,
                                  entry_atr: float | None) -> float | None:
        """Distance in % from the fill to the tightest stop that will guard the new position.

        Uses the very level functions the walk will use (fixed % / ATR stop loss, and the % / ATR
        trailing stop as it stands at entry), anchored at the slipped fill price.
        """
        price = _apply_slippage(raw_price, side, True)
        if not price > 0:
            return None
        levels = (
            _fixed_sl_level(price, side, sl_pct, sl_atr, entry_atr),
            _trailing_level(price, entry_atr, stop_mult, trail_pct, side),
        )
        dists = [abs(price - lvl) / price * 100.0 for lvl in levels if lvl is not None]
        dists = [d for d in dists if math.isfinite(d) and d > 0]
        return min(dists) if dists else None

    def news_gate_ok(side: str, idx: int) -> bool:
        if news_sent is None or not (0 <= idx < n):
            return True
        val = news_sent[idx]
        if not math.isfinite(val):
            return True
        if side == "long" and news_block_long_below is not None and val < news_block_long_below:
            return False
        if side == "short" and news_block_short_above is not None and val > news_block_short_above:
            return False
        return True

    def check_news_shock(side: str, idx: int) -> tuple[bool, float]:
        if news_exit_score <= 0.0 or not (0 <= idx < n):
            return False, 0.0
        if news_sent is None and news_shock is None:
            return False, 0.0
        s_val = news_sent[idx] if (news_sent is not None and math.isfinite(news_sent[idx])) else 0.0
        k_val = news_shock[idx] if (news_shock is not None and math.isfinite(news_shock[idx])) else 0.0
        if side == "long":
            worst = min(s_val, k_val)
            return (True, worst) if worst <= -news_exit_score else (False, 0.0)
        worst = max(s_val, k_val)
        return (True, worst) if worst >= news_exit_score else (False, 0.0)

    def format_news_shock_detail(side: str, close_ts_ms: int, score: float) -> str | None:
        if lightweight:
            return None
        headline = triggering_headline_at(news_items, close_ts_ms, coin_sym, side)
        if headline is not None:
            return f"News shock ({score:+.0f}): {headline.title} [{headline.source}]"
        return f"News shock ({score:+.0f}, threshold ±{news_exit_score:g})"

    def format_rules(rule_defs: list, compiled_rules: list[_Rule], fired: list[int],
                     i: int) -> str | None:
        if lightweight:
            return None
        indices = fired if fired else list(range(len(rule_defs)))
        parts = [
            _format_rule_trigger(rule_defs[j], compiled_rules[j], cols, i)
            for j in indices
            if 0 <= j < len(rule_defs)
        ]
        return " & ".join(parts)

    def format_entry_detail(side: str, i: int, fired: list[int], intrabar_fill: bool) -> str | None:
        if lightweight:
            return None
        primary = format_rules(entry_rule_defs[side], entries[side].rules, fired, i)
        f_defs = filter_rule_defs[side]
        if not f_defs:
            return primary
        fi = max(0, i - 1) if intrabar_fill else i
        filters_text = format_rules(f_defs, gates[side].rules, list(range(len(f_defs))), fi)
        return f"{primary}\nFilter: {filters_text}" if primary else f"Filter: {filters_text}"

    def format_protective_detail(p: _Position, reason: str, exec_price: float,
                                 atr_now: float | None) -> str | None:
        if lightweight:
            return None
        long_side = p.side == "long"
        if reason == "stop_loss":
            sign = "-" if long_side else "+"
            if sl_atr and (not sl_pct or (p.entry_atr is not None and _fixed_sl_level(p.entry_price, p.side, 0.0, sl_atr, p.entry_atr) == _fixed_sl_level(p.entry_price, p.side, sl_pct, sl_atr, p.entry_atr))):
                return f"Stop loss ({sl_atr:g}× ATR({config.trailing_stop_atr_period}) from {_fmt_price(p.entry_price)} → {_fmt_price(exec_price)})"
            return f"Stop loss ({sign}{sl_pct:g}% from {_fmt_price(p.entry_price)} → {_fmt_price(exec_price)})"
        if reason == "take_profit":
            sign = "+" if long_side else "-"
            if tp_atr and (not tp_pct or (p.entry_atr is not None and _fixed_tp_level(p.entry_price, p.side, 0.0, tp_atr, p.entry_atr) == _fixed_tp_level(p.entry_price, p.side, tp_pct, tp_atr, p.entry_atr))):
                return f"Take profit ({tp_atr:g}× ATR({config.trailing_stop_atr_period}) from {_fmt_price(p.entry_price)} → {_fmt_price(exec_price)})"
            return f"Take profit ({sign}{tp_pct:g}% from {_fmt_price(p.entry_price)} → {_fmt_price(exec_price)})"
        if reason == "trailing_stop":
            extreme_lbl = "peak" if long_side else "trough"
            atr_lvl = None
            if stop_mult and atr_now is not None and atr_now == atr_now:
                offset = stop_mult * atr_now
                atr_lvl = p.watermark - offset if long_side else p.watermark + offset
            pct_lvl = (
                p.watermark * (1.0 - trail_pct / 100.0) if long_side else p.watermark * (1.0 + trail_pct / 100.0)
            ) if trail_pct else None
            use_atr = atr_lvl is not None and (
                pct_lvl is None or (atr_lvl >= pct_lvl if long_side else atr_lvl <= pct_lvl)
            )
            if use_atr:
                return (
                    f"Trailing stop ({stop_mult:g}× ATR({config.trailing_stop_atr_period}) "
                    f"from {extreme_lbl} {_fmt_price(p.watermark)} → {_fmt_price(exec_price)})"
                )
            sign = "-" if long_side else "+"
            return (
                f"Trailing stop ({sign}{trail_pct:g}% from {extreme_lbl} "
                f"{_fmt_price(p.watermark)} → {_fmt_price(exec_price)})"
            )
        if reason == "breakeven_stop":
            sign = "+" if long_side else "-"
            if be_offset_pct > 0:
                return (
                    f"Profit-lock stop ({sign}{be_offset_pct:g}% from {_fmt_price(p.entry_price)} "
                    f"→ {_fmt_price(exec_price)}; armed at {sign}{be_trigger_pct:g}%)"
                )
            return (
                f"Breakeven stop (entry {_fmt_price(p.entry_price)} → {_fmt_price(exec_price)}; "
                f"armed at {sign}{be_trigger_pct:g}%)"
            )
        if reason == "max_drawdown":
            return f"Max drawdown limit (-{max_dd_pct:g}% from equity peak)"
        if reason == "liquidation":
            lvl = f" at {_fmt_price(p.liq_price)}" if p.liq_price is not None else ""
            return f"Isolated margin liquidation ({leverage:g}× leverage{lvl})"
        if reason == "partial_tp":
            sign = "+" if long_side else "-"
            detail = (f"Partial TP ({sign}{ptp_pct:g}% · {ptp_size_pct:g}% closed "
                      f"→ {_fmt_price(exec_price)})")
            if ptp_move_be:
                lock = (f"{sign}{be_offset_pct:g}% profit lock" if be_offset_pct > 0
                        else "breakeven")
                detail += f"; runner stop → {lock}"
            return detail
        if reason == "time_stop":
            return f"Time stop (held {time_stop} candles without exit)"
        if reason == "end_of_data":
            return "Closed at end of backtest period"
        return reason

    def _entry_atr_for(i: int, intrabar_fill: bool) -> float | None:
        if atr is None:
            return None
        idx = max(0, i - 1) if intrabar_fill else i
        val = atr[idx]
        return float(val) if val is not None and math.isfinite(val) and val > 0 else None

    def open_position(
        side: str,
        entry_ms: int,
        price: float,
        entry_reason: str | None = None,
        entry_detail: str | None = None,
        entry_index: int = 0,
        entry_atr: float | None = None,
        intrabar_fill: bool = False,
    ) -> _Position | None:
        """Commit isolated margin and open ``side``, or None when there is nothing left to risk.

        ``intrabar_fill`` tells the dynamic sizing modes what the order could know when it filled:
        an intrabar fill sizes on the previous close, a close fill on its own candle's close.
        """
        nonlocal balance, total_fees, total_slippage
        margin = balance * allocation_frac(side, price, entry_index, intrabar_fill, entry_atr)
        if not margin > 0 or not price > 0:
            return None
        raw_price = price
        price = _apply_slippage(raw_price, side, True)
        if not price > 0:
            return None
        notional = margin * leverage
        entry_fee = notional * fee_rate
        qty = (notional - entry_fee) / price
        if not qty > 0:
            return None
        total_fees += entry_fee
        total_slippage += abs(price - raw_price) * qty
        balance -= margin
        # Always seed the watermark at the actual fill price (never a pre-entry candle wick).
        # Funding starts from the fill instant; the caller moves the clock to the end of the
        # entry candle for a close fill, where the position did not exist during the bar at all.
        return _Position(
            side=side, entry_price=price, entry_ms=entry_ms, qty=qty,
            margin=margin, entry_fee=entry_fee, watermark=price, adverse_watermark=price,
            liq_price=_liquidation_price(side, price, leverage),
            entry_reason=entry_reason or RULE_ENTRY_REASON[side],
            entry_detail=entry_detail,
            trigger_price=raw_price,
            last_funding_ms=entry_ms,
            entry_index=entry_index,
            entry_atr=entry_atr,
        )

    def start_funding_clock(p: _Position | None, fill_kind: int | None, bar_close_ms: int) -> None:
        """A candle-close fill opens *at* the close, so its own bar accrues no funding at all."""
        if p is not None and fill_kind is None:
            p.last_funding_ms = bar_close_ms

    def close_position(
        p: _Position,
        i: int,
        exit_ms: int,
        price: float,
        reason: str,
        exit_detail: str | None = None,
        funding_end_ms: int | None = None,
    ) -> None:
        """Realise ``p`` and append its :class:`TradeRecord`.

        ``funding_end_ms`` is the instant funding is actually owed up to, which only differs from
        ``exit_ms`` for a **candle-close** exit: ``TradeRecord.exit_date`` names the exit candle by
        its *open* timestamp, yet the position was held through that whole bar. Without it the
        exit candle's settlements would silently vanish, because the previous candle already
        advanced the funding clock to this bar's open.
        """
        nonlocal balance, total_fees, last_exit_index, total_slippage
        nonlocal loss_streak, pause_index, loss_pauses
        if price != price:
            price = M[i]  # no print on this candle: settle at the last one (see ``M``)
        last_exit_index = i
        # Hard invariant: a trade can never exit before it was opened. Entry timestamps are
        # refined to sub-bar precision, so candle-close exits can land on the entry's own candle.
        exit_ms = max(exit_ms, p.entry_ms)
        # Funding is owed right up to the instant the position is closed, marked at the price the
        # market actually printed (slippage is the broker's cut, not the index the venue marks on).
        accrue_to(p, funding_end_ms if funding_end_ms is not None else exit_ms, price)
        if reason != "liquidation":
            # A liquidation is the exchange closing the position at its own level; the trader's
            # own fill quality no longer applies, and the margin is gone either way.
            raw_price = price
            price = _apply_slippage(raw_price, p.side, False)
            total_slippage += abs(price - raw_price) * p.qty
        exit_fee = p.qty * price * fee_rate
        total_fees += exit_fee
        if reason == "liquidation":
            # The maintenance margin is consumed by the liquidation itself: isolated margin loses
            # exactly 100% of what was allocated, and not a cent of the rest of the balance.
            proceeds = 0.0
        else:
            proceeds = max(0.0, p.basis + _signed_pnl(p, price) + p.funding_pnl - exit_fee)
        balance += proceeds
        pnl = proceeds - p.margin
        coin = getattr(config, "coin", "BTC")

        # ── Excursion analytics ─────────────────────────────────────────────
        # The realised fill is itself part of the path the position travelled, so folding it in
        # keeps ``mae_pct <= pnl_pct <= mfe_pct`` true up to the fees and funding it also paid.
        if p.side == "long":
            p.watermark = max(p.watermark, price)
            p.adverse_watermark = min(p.adverse_watermark, price)
            fav = (max(p.watermark, p.entry_price) / p.entry_price - 1.0) * 100.0 * leverage
            adv = (min(p.adverse_watermark, p.entry_price) / p.entry_price - 1.0) * 100.0 * leverage
        else:
            p.watermark = min(p.watermark, price)
            p.adverse_watermark = max(p.adverse_watermark, price)
            fav = (1.0 - min(p.watermark, p.entry_price) / p.entry_price) * 100.0 * leverage
            adv = (1.0 - max(p.adverse_watermark, p.entry_price) / p.entry_price) * 100.0 * leverage
        # A liquidation is a total loss of the allocated margin by definition, whatever level the
        # exchange happened to close it at.
        mae_pct = -100.0 if reason == "liquidation" else round(max(-100.0, min(0.0, adv)), 2)

        # ── Loss-streak pause (engine v7) ──────────────────────────────────────
        # Counted per *position*: a runner stopped at breakeven after a partial take profit banked
        # its gain is a winner, so the slice it already realised is part of the verdict.
        if pause_on:
            if round(pnl + p.partial_pnl, 2) < 0:
                loss_streak += 1
                if loss_streak >= pause_after:
                    pause_index = i
                    loss_streak = 0  # the pause serves the streak; trading resumes from scratch
                    loss_pauses += 1
                    note = (f"Loss-streak pause: {pause_after} losing trade"
                            f"{'s' if pause_after != 1 else ''} in a row → no new entries for "
                            f"{pause_candles} candle{'s' if pause_candles != 1 else ''}")
                    if not lightweight:
                        exit_detail = f"{exit_detail} · {note}" if exit_detail else note
            else:
                loss_streak = 0  # a winner (or a flat trade) breaks the streak, as in _streaks

        trades.append(TradeRecord(
            entry_date=_iso(p.entry_ms),
            exit_date=_iso(exit_ms),
            entry_price=round_price(p.entry_price, coin) or 0.0,
            exit_price=round_price(price, coin) or 0.0,
            pnl=round(pnl, 2),
            pnl_pct=round(pnl / p.margin * 100 if p.margin > 0 else 0.0, 2),
            side=p.side,
            exit_reason=reason,
            entry_reason=p.entry_reason,
            entry_detail=p.entry_detail,
            exit_detail=exit_detail,
            funding_pnl=round(p.funding_pnl, 2),
            mae_pct=mae_pct,
            mfe_pct=round(max(0.0, fav), 2),
            duration_hours=round(max(0.0, (exit_ms - p.entry_ms) / 3_600_000.0), 2),
        ))

    def partial_close(p: _Position, exit_ms: int, price: float) -> float:
        """Realise ``ptp_frac`` of ``p`` at ``price`` (the partial take profit); returns the cash.

        Funding is settled on the whole position up to the fill instant first, so the slice takes
        exactly its share of everything accrued so far and the runner keeps the rest. Taker fee and
        slippage apply to the slice alone. The runner keeps its entry price, liquidation level and
        leverage; only its size (qty, margin, entry fee) shrinks. Never touches the cooldown.
        """
        nonlocal balance, total_fees, total_slippage, partial_exits
        exit_ms = max(exit_ms, p.entry_ms)
        accrue_to(p, exit_ms, price)
        raw_price = price
        price = _apply_slippage(raw_price, p.side, False)
        qty = p.qty * ptp_frac
        margin = p.margin * ptp_frac
        entry_fee = p.entry_fee * ptp_frac
        funding = p.funding_pnl * ptp_frac
        total_slippage += abs(price - raw_price) * qty
        exit_fee = qty * price * fee_rate
        total_fees += exit_fee
        move = (price - p.entry_price) if p.side == "long" else (p.entry_price - price)
        proceeds = max(0.0, (margin - entry_fee) + qty * move + funding - exit_fee)
        balance += proceeds
        pnl = proceeds - margin

        # The runner: whatever the slice did not take.
        p.qty -= qty
        p.margin -= margin
        p.entry_fee -= entry_fee
        p.funding_pnl -= funding
        p.partial_tp_taken = True
        p.partial_pnl += pnl
        if ptp_move_be:
            p.be_forced = True

        # Excursions of the slice: the path up to (and including) its own fill.
        if p.side == "long":
            fav = (max(p.watermark, price, p.entry_price) / p.entry_price - 1.0) * 100.0 * leverage
            adv = (min(p.adverse_watermark, price, p.entry_price) / p.entry_price - 1.0) * 100.0 * leverage
        else:
            fav = (1.0 - min(p.watermark, price, p.entry_price) / p.entry_price) * 100.0 * leverage
            adv = (1.0 - max(p.adverse_watermark, price, p.entry_price) / p.entry_price) * 100.0 * leverage
        coin = getattr(config, "coin", "BTC")
        partial_exits += 1
        trades.append(TradeRecord(
            entry_date=_iso(p.entry_ms),
            exit_date=_iso(exit_ms),
            entry_price=round_price(p.entry_price, coin) or 0.0,
            exit_price=round_price(price, coin) or 0.0,
            pnl=round(pnl, 2),
            pnl_pct=round(pnl / margin * 100 if margin > 0 else 0.0, 2),
            side=p.side,
            exit_reason="partial_tp",
            entry_reason=p.entry_reason,
            entry_detail=p.entry_detail,
            exit_detail=format_protective_detail(p, "partial_tp", price, None),
            funding_pnl=round(funding, 2),
            mae_pct=round(max(-100.0, min(0.0, adv)), 2),
            mfe_pct=round(max(0.0, fav), 2),
            duration_hours=round(max(0.0, (exit_ms - p.entry_ms) / 3_600_000.0), 2),
        ))
        return proceeds

    def sub_bar_span(i: int) -> tuple[int, int] | None:
        """``[lo, hi)`` sub-bar indices covering candle ``i``, or None when it has none."""
        if sub_lo is None:
            return None
        lo, hi = sub_lo[i], sub_hi[i]
        return (lo, hi) if lo < hi else None

    def first_touch(span: tuple[int, int], price: float, kind: int) -> int:
        """First sub-bar in ``span`` that reached ``price``, or ``hi`` when none of them did."""
        lo, hi = span
        for s in range(lo, hi):
            reached = (
                (sub_O[s] >= price or sub_H[s] >= price) if kind == _CROSS_ABOVE
                else (sub_O[s] <= price or sub_L[s] <= price)
            )
            if reached:
                return s
        return hi

    def fills_first(i: int, price: float, kind: int | None) -> tuple[int, int]:
        """Sort key for how early an entry fills inside candle ``i`` — earlier sorts smaller.

        Candle-close fills come last by definition. Intrabar fills are ranked by the sub-bar that
        reached them, falling back to the bar's own OHLC path when there are no sub-bars (both
        sides of a race are ranked the same way, so the two keys are always comparable).
        """
        if kind is None:
            return (1, 0)
        span = sub_bar_span(i)
        if span is not None:
            return (0, first_touch(span, price, kind))
        path = [O[i]] + [target for target, _ in _bar_legs(O[i], H[i], L[i], C[i])]
        for k, level in enumerate(path):
            if (level >= price) if kind == _CROSS_ABOVE else (level <= price):
                return (0, k)
        return (0, len(path))

    def step_position_in_candle(
        i: int,
        p: _Position,
        atr_now: float | None,
        entry_kind: int | None = None,
        rule_price: float | None = None,
        rule_kind: int | None = None,
    ) -> tuple[float | None, str, int]:
        """Walk candle ``i`` chronologically, sub-bar by sub-bar when sub-bars are available.

        Protective exits and an optional intrabar price-crossing exit rule
        (``rule_price``/``rule_kind``, already gap-adjusted by :func:`_fill_info`) compete bar by
        bar; the first one the price path reaches wins, and ties inside one bar are resolved by
        :func:`_rule_beats_stop`.

        ``entry_kind`` marks an intrabar entry on this very candle: ``p.entry_ms`` is refined to
        the sub-bar that actually reached the fill price, and only the price path *after* that
        fill can trigger an exit.

        Returns ``(exec_price, reason, exit_ms)``.
        """
        nonlocal peak_equity
        c_ms = T[i]
        sl_lvl = tp_lvl = trail_lvl = be_lvl = None
        idle = not has_protective and rule_price is None  # nothing on this candle can exit
        long_side = p.side == "long"
        # Partial take profit still pending on this position (engine v7): its level is fixed off
        # the entry price, so it is known before the candle starts.
        ptp_lvl = None
        if ptp_pct and not p.partial_tp_taken and p.entry_price > 0:
            ptp_lvl = p.entry_price * ((1.0 + ptp_pct / 100.0) if long_side
                                       else (1.0 - ptp_pct / 100.0))
        # Levels anchored at the entry never move while the position is open, so they are resolved
        # once per candle rather than on every leg of every sub-bar.
        sl_fixed = _fixed_sl_level(p.entry_price, p.side, sl_pct, sl_atr, p.entry_atr)
        tp_fixed = _fixed_tp_level(p.entry_price, p.side, tp_pct, tp_atr, p.entry_atr)
        # What makes ``_eval_protective_bar`` consider the partial at all, bar the "not taken yet".
        ptp_in_play = ptp_lvl is not None and (
            tp_fixed is None or ((ptp_lvl < tp_fixed) if long_side else (ptp_lvl > tp_fixed)))
        dd_sign = 1.0 if long_side else -1.0

        def settle_quiet(fav_px: float, adv_px: float) -> bool:
            """Settle a stretch of price on which provably nothing can fire, without walking it.

            ``fav_px`` / ``adv_px`` are the most favourable and most adverse prices the stretch
            printed (one bar, or every remaining sub-bar of a candle). Applies exactly the state
            :func:`_eval_protective_bar` would leave behind there (watermark, adverse watermark,
            peak equity and the levels it reports) and returns True; returns False, touching
            nothing, whenever any exit *might* fire, so the full walk runs instead.

            Sound because everything the walk compares against only ever tightens along the path:
            the watermark only rises (long) / falls (short), the equity peak only rises, and every
            adverse level is monotone in both. The levels computed from the stretch's *final* state
            therefore bound every level the walk could meet on the way, and a stretch whose adverse
            extreme stays beyond that bound — while its favourable extreme stays short of the take
            profit and the pending partial — cannot trigger anything. Marking to market is monotone
            in price too, so the equity peak the walk would reach is the one at ``fav_px``.
            Callers guarantee there is no NaN among the prices.
            """
            nonlocal peak_equity, sl_lvl, tp_lvl, trail_lvl, be_lvl
            wm = p.watermark
            if (fav_px > wm) if long_side else (fav_px < wm):
                wm = fav_px
            peak = peak_equity
            eq = balance + _mtm_value(p, fav_px)
            if eq > peak:
                peak = eq
            trail = _trailing_level(wm, atr_now, stop_mult, trail_pct, p.side)
            be = _breakeven_level(p.entry_price, wm, be_trigger_pct, be_offset_pct, p.side,
                                  force_armed=p.be_forced)
            dd = None
            if max_dd_pct and peak > 0 and p.qty > 0:
                floor_eq = peak * (1.0 - max_dd_pct / 100.0)
                if floor_eq > balance:
                    dd = p.entry_price + dd_sign * (
                        floor_eq - balance - p.basis - p.funding_pnl) / p.qty
            bound = None
            for level in (p.liq_price, sl_fixed, be, trail, dd):
                if level is not None and (
                        bound is None or ((level > bound) if long_side else (level < bound))):
                    bound = level
            partial_live = ptp_in_play and not p.partial_tp_taken
            if long_side:
                if (bound is not None and not adv_px > bound) \
                        or (tp_fixed is not None and not fav_px < tp_fixed) \
                        or (partial_live and not fav_px < ptp_lvl):
                    return False
                p.adverse_watermark = min(p.adverse_watermark, adv_px)
            else:
                if (bound is not None and not adv_px < bound) \
                        or (tp_fixed is not None and not fav_px > tp_fixed) \
                        or (partial_live and not fav_px > ptp_lvl):
                    return False
                p.adverse_watermark = max(p.adverse_watermark, adv_px)
            p.watermark = wm
            peak_equity = peak
            sl_lvl, tp_lvl, trail_lvl, be_lvl = sl_fixed, tp_fixed, trail, be
            return True

        def quiet_bar(bar_o: float, bar_h: float, bar_l: float, bar_c: float,
                      nan_possible: bool) -> bool:
            """:func:`settle_quiet` for one whole bar that opened with the position already held.

            The walk visits the open and the three leg targets. Whatever the bar's direction, the
            highest of those prints is ``max(open, high)`` and the lowest ``min(open, low)``: the
            close only joins the favourable side of a long on a bearish bar (where it sits below
            the open) and the adverse side on a bullish one (where it sits above it).
            """
            if nan_possible and not (bar_o == bar_o and bar_h == bar_h
                                     and bar_l == bar_l and bar_c == bar_c):
                return False
            hi_px = bar_h if bar_h > bar_o else bar_o
            lo_px = bar_l if bar_l < bar_o else bar_o
            return settle_quiet(hi_px, lo_px) if long_side else settle_quiet(lo_px, hi_px)

        def quiet_span(lo: int, hi: int) -> bool:
            """:func:`settle_quiet` for sub-bars ``[lo, hi)`` at once, none of them an entry bar."""
            hi_px = max(max(sub_O[lo:hi]), max(sub_H[lo:hi]))
            lo_px = min(min(sub_O[lo:hi]), min(sub_L[lo:hi]))
            if rule_price is not None and (
                    (hi_px >= rule_price) if rule_kind == _CROSS_ABOVE else (lo_px <= rule_price)):
                return False  # the exit rule's level printed somewhere: find out where, bar by bar
            return settle_quiet(hi_px, lo_px) if long_side else settle_quiet(lo_px, hi_px)

        def walk(bar_o: float, bar_h: float, bar_l: float, bar_c: float,
                 kind: int | None, bar_ms: int) -> tuple[float | None, str]:
            """Resolve one bar: the earlier of a protective exit and the exit-rule level."""
            nonlocal peak_equity, sl_lvl, tp_lvl, trail_lvl, be_lvl
            if kind is None and quiet_bar(bar_o, bar_h, bar_l, bar_c, nan_in_bars):
                fill, reason = None, ""
            else:
                fill, reason, peak_equity, sl_lvl, tp_lvl, trail_lvl, be_lvl = _eval_protective_bar(
                    p, bar_o, bar_h, bar_l, bar_c,
                    atr_now, sl_pct, tp_pct, stop_mult, trail_pct, max_dd_pct,
                    balance, peak_equity, entry_kind=kind,
                    be_trigger_pct=be_trigger_pct, be_offset_pct=be_offset_pct,
                    sl_atr=sl_atr, tp_atr=tp_atr,
                    ptp_level=ptp_lvl,
                    on_partial=(lambda px: partial_close(p, bar_ms, px)) if ptp_lvl is not None else None,
                    rule_price=rule_price, rule_kind=rule_kind,
                )
            if rule_price is not None:
                high_px, low_px = _post_entry_extremes(bar_o, bar_h, bar_l, bar_c, kind)
                reached = high_px >= rule_price if rule_kind == _CROSS_ABOVE else low_px <= rule_price
                if reached and (fill is None
                                or _rule_beats_stop(reason, fill, rule_price, rule_kind, p.side)):
                    return rule_price, RULE_EXIT_REASON[p.side]
            return fill, reason

        def track_extremes(high_px: float, low_px: float) -> None:
            """Record a candle that cannot exit, so MFE/MAE still see the range it travelled.

            Only the price path *after* an intrabar entry counts — a wick that printed before the
            order filled belongs to no trade at all.
            """
            fav, adv = (high_px, low_px) if p.side == "long" else (low_px, high_px)
            if (fav > p.watermark) if p.side == "long" else (fav < p.watermark):
                p.watermark = fav
            if (adv < p.adverse_watermark) if p.side == "long" else (adv > p.adverse_watermark):
                p.adverse_watermark = adv

        def record_levels() -> None:
            if lightweight:
                return  # nobody draws a scored-only run's levels
            if ptp_lvl is not None:
                partial_tp_levels[i] = ptp_lvl
            if sl_lvl is not None:
                stop_loss_levels[i] = sl_lvl
            if tp_lvl is not None:
                take_profit_levels[i] = tp_lvl
            if trail_lvl is not None:
                stop_levels[i] = trail_lvl
            if be_lvl is not None:
                breakeven_levels[i] = be_lvl

        # Use finer sub-bars when available for real intrabar chronology & timestamps.
        span = sub_bar_span(i)
        if span is not None:
            lo, hi = span
            start_s = lo
            if entry_kind is not None:
                # Locate the first sub-bar that actually reached the intrabar entry price.
                # Falls through safely to ``hi`` when the threshold wasn't in the sub-bars.
                start_s = first_touch(span, p.trigger_price or p.entry_price, entry_kind)
                if start_s < hi:
                    p.entry_ms = sub_ms[start_s]
                    # Funding only runs from the instant the order actually filled.
                    p.last_funding_ms = max(p.last_funding_ms, p.entry_ms)
            if start_s < hi:
                if idle:
                    # The refined entry timestamp was all that was needed, but the surviving
                    # sub-bars still printed a range this trade lived through.
                    track_extremes(max(sub_H[start_s:hi]), min(sub_L[start_s:hi]))
                    return None, "", c_ms
                first = start_s
                if entry_kind is not None:
                    # The entry's own sub-bar: only the path after the fill may exit.
                    fill, reason = walk(sub_O[first], sub_H[first], sub_L[first], sub_C[first],
                                        entry_kind, sub_ms[first])
                    if fill is not None:
                        record_levels()
                        return fill, reason, sub_ms[first]
                    first += 1
                # The usual case by far: nothing fires on the rest of the candle, which then
                # settles in one step instead of one walk per sub-bar.
                if first < hi and not nan_in_sub and quiet_span(first, hi):
                    record_levels()
                    return None, "", c_ms
                for s in range(first, hi):
                    fill, reason = walk(sub_O[s], sub_H[s], sub_L[s], sub_C[s], None, sub_ms[s])
                    if fill is not None:
                        record_levels()
                        return fill, reason, sub_ms[s]
                record_levels()
                # Sub-bars are the authority on what printed when: a level the candle's own
                # aggregate OHLC reached but no sub-bar did stays untriggered here.
                return None, "", c_ms

        if idle:
            track_extremes(*_post_entry_extremes(O[i], H[i], L[i], C[i], entry_kind))
            return None, "", c_ms
        fill, reason = walk(O[i], H[i], L[i], C[i], entry_kind, c_ms)
        record_levels()
        return fill, reason, c_ms

    def exit_after_intrabar_entry(
        i: int,
        p: _Position,
        atr_now: float | None,
        entry_kind: int,
    ) -> tuple[float | None, str, int, list[int], bool]:
        """Same-candle exit for a position that filled *intrabar* on candle ``i``.

        Exit rules are evaluated once so their crossing state stays current, but only the price
        path after the fill may execute them: an intrabar price-crossing rule competes with the
        protective exits bar by bar, while a candle-close rule can only fill at ``C[i]``.

        Returns ``(exec_price, reason, exit_ms, fired, at_candle_close)``; the last flag tells the
        caller to settle funding through the whole bar rather than only up to ``exit_ms``.
        """
        ex = exits[p.side]
        triggered, fired = ex.evaluate(i)
        rule_price, rule_kind = _fill_info(ex.rules, i, C[i], fired) if triggered else (None, None)
        exec_price, reason, exit_ms = step_position_in_candle(
            i, p, atr_now, entry_kind=entry_kind,
            rule_price=rule_price if rule_kind is not None else None, rule_kind=rule_kind,
        )
        close_exit = False
        if exec_price is None and triggered and rule_kind is None:
            # Candle-close exit rule: it fills at the close, which comes after the intrabar entry.
            exec_price, reason, exit_ms = rule_price, RULE_EXIT_REASON[p.side], T[i]
            close_exit = True
        return exec_price, reason, max(exit_ms, p.entry_ms), fired, close_exit

    def try_entry(side: str, i: int, blocked: bool) -> tuple[float | None, int | None, list[int]]:
        """Entry signal for ``side`` on candle ``i`` as ``(fill_price, intrabar_kind, fired)``.

        A candle-close fill is gated by candle ``i``'s own filters (its close is known when the
        order executes), an intrabar fill by candle ``i - 1``'s (candle ``i``'s close has not
        happened yet). Either way the crossing state is advanced exactly once per candle.
        """
        sig = entries[side]
        if blocked or not (gate_ok[side] or prev_gate_ok[side]):
            sig.sync(i)
            return None, None, []
        triggered, fired = sig.evaluate(i)
        if not triggered:
            return None, None, []
        fill_price, fill_kind = _fill_info(sig.rules, i, C[i], fired)
        if prev_gate_ok[side] if fill_kind is not None else gate_ok[side]:
            return fill_price, fill_kind, fired
        # Rejected by the filter state this order could actually see: spend the crossing at the
        # candle close instead of leaving a phantom armed trigger.
        sig.sync(i)
        return None, None, []

    def rides_the_exit(side: str, i: int, exit_price: float, price: float,
                       kind: int | None, exit_at_close: bool) -> bool:
        """May a same-candle entry on ``side`` still fill after the exit it follows?

        A long needs the rest of the candle to travel up and a short needs it to travel down, so
        the candle's own direction has to agree. Candle-close fills happen last of all and need
        nothing more; a resting intrabar order has to sit beyond the exit price in the direction
        of travel, and can never follow an exit that happened at the close — every price it could
        have filled at printed *before* that close.
        """
        up = side == "long"
        if (C[i] < O[i]) if up else (C[i] > O[i]):
            return False
        if kind is None:
            return True
        return not exit_at_close and ((price >= exit_price) if up else (price <= exit_price))

    for i in range(n):
        price = C[i]
        c_ms = T[i]
        c_close_ms = T_close[i]
        atr_now = atr[i] if atr is not None else None

        # Filters are evaluated on every candle so their crossing state stays current. Each side
        # has its own: ``filters`` gate long entries, ``short_filters`` gate short entries, and
        # the News Reactor entry guardrails layer right on top with the exact same zero-lookahead
        # prev_gate_ok / gate_ok semantics.
        gate_ok["long"] = (gate_long.evaluate(i)[0] if gate_long is not None else True) and (
            not news_gates_long or news_gate_ok("long", i))
        gate_ok["short"] = (gate_short.evaluate(i)[0] if gate_short is not None else True) and (
            not news_gates_short or news_gate_ok("short", i))

        if pos is None:
            entry_side = entry_price = entry_kind = None
            entry_fired: list[int] = []
            blocked = not can_open(i)
            long_px, long_kind, long_fired = try_entry("long", i, blocked)
            short_px, short_kind, short_fired = try_entry("short", i, blocked)
            if long_px is not None and short_px is not None:
                # Both sides fired on the same candle: the one the price path reaches first takes
                # the slot, and an exact tie resolves to long deterministically.
                if fills_first(i, short_px, short_kind) < fills_first(i, long_px, long_kind):
                    long_px = None
                else:
                    short_px = None
            if long_px is not None:
                entry_side, entry_price, entry_kind, entry_fired = "long", long_px, long_kind, long_fired
            elif short_px is not None:
                entry_side, entry_price, entry_kind, entry_fired = "short", short_px, short_kind, short_fired

            if entry_price is not None:
                pos = open_position(
                    entry_side,
                    c_ms,
                    entry_price,
                    entry_reason=RULE_ENTRY_REASON[entry_side],
                    entry_detail=format_entry_detail(entry_side, i, entry_fired, entry_kind is not None),
                    entry_index=i,
                    entry_atr=_entry_atr_for(i, entry_kind is not None),
                    intrabar_fill=entry_kind is not None,
                )
                start_funding_clock(pos, entry_kind, c_close_ms)
            if pos is None:
                exits["long"].sync(i)
                exits["short"].sync(i)
            else:
                ex = exits[pos.side]
                exits["short" if pos.side == "long" else "long"].sync(i)
                ex.states = _states_at_price(ex.rules, ex.states, i, entry_price)
                if entry_kind is None:
                    # Candle-close entry: nothing on candle ``i`` happens after the fill, so
                    # neither a protective exit nor an exit rule can act before candle ``i + 1``.
                    ex.sync(i)
                else:
                    # Intrabar entry: protective exits and exit rules act on the remainder of the
                    # candle only, and the entry timestamp is refined to its real sub-bar.
                    exec_price, reason, exit_ms, exit_fired, close_exit = \
                        exit_after_intrabar_entry(i, pos, atr_now, entry_kind)
                    if exec_price is not None:
                        detail = (
                            format_rules(exit_rule_defs[pos.side], ex.rules, exit_fired, i)
                            if reason == RULE_EXIT_REASON[pos.side]
                            else format_protective_detail(pos, reason, exec_price, atr_now)
                        )
                        close_position(pos, i, exit_ms, exec_price, reason, exit_detail=detail,
                                       funding_end_ms=c_close_ms if close_exit else None)
                        pos = None
                        entries["long"].sync(i)
                        entries["short"].sync(i)
                        exits["long"].sync(i)
                        exits["short"].sync(i)
                        if reason == "max_drawdown":
                            halted = True
                            halt_date = _iso(exit_ms)
        else:
            cur = pos.side
            opp = "short" if cur == "long" else "long"
            ex = exits[cur]
            rule_reason = RULE_EXIT_REASON[cur]

            # 1. Evaluate this side's exit rules first so their crossing state stays current
            #    either way; the idle side's state is simply carried forward.
            triggered, fired = ex.evaluate(i)
            rule_price, rule_kind = _fill_info(ex.rules, i, price, fired) if triggered else (None, None)
            exits[opp].sync(i)

            # 2. Long & Short only: the opposite side's entry signal, evaluated once. It reverses
            #    the position after a rule exit and, when this side has no exit rules of its own,
            #    it *is* the exit signal (the cooldown gates the reversal, never the exit).
            flip_px = flip_kind = None
            flip_fired: list[int] = []
            flip_is_exit = False
            if flip_on:
                flip_px, flip_kind, flip_fired = try_entry(opp, i, blocked=False)
                if not ex.rules and flip_px is not None:
                    triggered, rule_price, rule_kind = True, flip_px, flip_kind
                    flip_is_exit = True

            # 3. Walk the candle: intrabar protective exits and intrabar price-crossing exit rules
            #    compete chronologically (a close-only exit rule fills at C[i], so it can never
            #    overwrite an exit that already happened inside the candle).
            exec_price: float | None = None
            reason = ""
            exit_ms = c_ms
            # A candle-close exit holds the position through the whole bar, so its funding runs to
            # ``c_close_ms`` even though ``exit_ms`` names the candle by its open.
            close_exit = False
            if has_protective or rule_kind is not None:
                exec_price, reason, exit_ms = step_position_in_candle(
                    i, pos, atr_now,
                    rule_price=rule_price if rule_kind is not None else None, rule_kind=rule_kind,
                )
            else:
                extreme = H[i] if cur == "long" else L[i]
                if (extreme > pos.watermark) if cur == "long" else (extreme < pos.watermark):
                    pos.watermark = extreme
                adverse = L[i] if cur == "long" else H[i]
                if (adverse < pos.adverse_watermark) if cur == "long" \
                        else (adverse > pos.adverse_watermark):
                    pos.adverse_watermark = adverse

            shock_hit, shock_val = check_news_shock(cur, i)
            if exec_price is None and shock_hit:
                exec_price, reason, exit_ms = price, "news_shock", c_ms
                close_exit = True
            elif exec_price is None and triggered and rule_kind is None:
                exec_price, reason, exit_ms = rule_price, rule_reason, c_ms
                close_exit = True
            elif exec_price is None and time_stop > 0 and (i - pos.entry_index) >= time_stop:
                exec_price, reason, exit_ms = price, "time_stop", c_ms
                close_exit = True

            # 4. Close, then consider what may still open on the remainder of this candle. Only a
            #    rule exit leaves room for that: after a protective stop, take profit, liquidation,
            #    news shock, time stop, or drawdown exit the candle is done.
            reused_entry = False
            if exec_price is not None:
                if reason == "news_shock":
                    detail = format_news_shock_detail(cur, c_close_ms, shock_val)
                elif reason == rule_reason:
                    if flip_is_exit:
                        opp_label = "Short" if opp == "short" else "Long"
                        opp_text = format_entry_detail(opp, i, flip_fired, flip_kind is not None)
                        detail = None if lightweight else f"Reversed to {opp_label}: {opp_text}"
                    else:
                        detail = format_rules(exit_rule_defs[cur], ex.rules, fired, i)
                else:
                    detail = format_protective_detail(pos, reason, exec_price, atr_now)
                close_position(pos, i, exit_ms, exec_price, reason, exit_detail=detail,
                               funding_end_ms=c_close_ms if close_exit else None)
                pos = None
                if reason == "max_drawdown":
                    halted = True
                    halt_date = _iso(exit_ms)
                if reason == rule_reason and can_open(i):
                    at_close = rule_kind is None
                    if flip_is_exit:
                        # The opposite entry signal is what closed this position: reverse into it
                        # at the very same price and instant.
                        pos = open_position(
                            opp,
                            max(c_ms, exit_ms),
                            exec_price,
                            entry_reason=RULE_ENTRY_REASON[opp],
                            entry_detail=format_entry_detail(opp, i, flip_fired, flip_kind is not None),
                            entry_index=i,
                            entry_atr=_entry_atr_for(i, flip_kind is not None),
                            intrabar_fill=flip_kind is not None,
                        )
                        start_funding_clock(pos, flip_kind, c_close_ms)
                    else:
                        # Re-entry on the side just closed (its rules are re-judged from the exit
                        # price, so a level it already sits beyond cannot fire a phantom entry),
                        # and otherwise the reversal into the opposite side.
                        if rides_the_exit(cur, i, exec_price, exec_price, None, at_close) \
                                and (gate_ok[cur] or prev_gate_ok[cur]):
                            reused_entry = True
                            sig = entries[cur]
                            sig.states = _states_at_price(sig.rules, sig.states, i, exec_price)
                            re_px, re_kind, re_fired = try_entry(cur, i, blocked=False)
                            if re_px is not None:
                                if rides_the_exit(cur, i, exec_price, re_px, re_kind, at_close):
                                    pos = open_position(
                                        cur,
                                        max(c_ms, exit_ms),
                                        re_px,
                                        entry_reason=RULE_ENTRY_REASON[cur],
                                        entry_detail=format_entry_detail(cur, i, re_fired, re_kind is not None),
                                        entry_index=i,
                                        entry_atr=_entry_atr_for(i, re_kind is not None),
                                        intrabar_fill=re_kind is not None,
                                    )
                                    start_funding_clock(pos, re_kind, c_close_ms)
                                if pos is None:
                                    sig.sync(i)
                        if pos is None and flip_px is not None and (
                                (at_close and flip_kind is None)
                                or rides_the_exit(opp, i, exec_price, flip_px,
                                                  flip_kind, at_close)):
                            # Close-to-close reversal: both fills are the very same price, so the
                            # candle's own direction is irrelevant — there is no distance left to
                            # travel between the exit and the entry.
                            pos = open_position(
                                opp,
                                max(c_ms, exit_ms),
                                flip_px,
                                entry_reason=RULE_ENTRY_REASON[opp],
                                entry_detail=format_entry_detail(opp, i, flip_fired, flip_kind is not None),
                                entry_index=i,
                                entry_atr=_entry_atr_for(i, flip_kind is not None),
                                intrabar_fill=flip_kind is not None,
                            )
                            start_funding_clock(pos, flip_kind, c_close_ms)
                if pos is not None:
                    # A fresh position cannot be closed again by this candle's exit rules.
                    exits[pos.side].sync(i)
            if not reused_entry:
                entries[cur].sync(i)

        # Settle funding through this candle's close before marking to market, so the equity
        # curve carries the cost of holding the position through the bar.
        if pos is not None:
            accrue_to(pos, c_close_ms, M[i])

        # Mark to market after this candle's trades.
        eq_now = balance + (_mtm_value(pos, M[i]) if pos else 0.0)
        equity[i] = eq_now
        in_position[i] = pos is not None

        # Keep peak_equity current and catch flat/post-fee drawdown breaches too.
        if eq_now > peak_equity:
            peak_equity = equity[i]  # the stored float64, exactly as the curve holds it
        if max_dd_pct and not halted and peak_equity > 0 \
                and (peak_equity - eq_now) / peak_equity * 100.0 >= max_dd_pct:
            if pos is not None:
                close_position(
                    pos,
                    i,
                    c_ms,
                    M[i],
                    "max_drawdown",
                    exit_detail=format_protective_detail(pos, "max_drawdown", M[i], atr_now),
                    funding_end_ms=c_close_ms,  # the breach is measured on this candle's close
                )
                pos = None
                entries["long"].sync(i)
                entries["short"].sync(i)
                equity[i] = balance
                in_position[i] = False
            halted = True
            halt_date = _iso(c_ms)

        # Every key of ``gate_ok`` is rewritten at the top of the next candle before anything reads
        # it, so swapping the two dicts is the copy without the allocation.
        prev_gate_ok, gate_ok = gate_ok, prev_gate_ok

    # Close anything still open at the last close.
    if pos is not None:
        close_position(
            pos,
            n - 1,
            int(times_ms[n - 1]),
            M[n - 1],
            "end_of_data",
            exit_detail=format_protective_detail(pos, "end_of_data", M[n - 1], None),
            # Already settled by the final mark-to-market; passing it again is idempotent.
            funding_end_ms=int(times_ms[n - 1]) + candle_span_ms,
        )
        pos = None
        equity[n - 1] = balance

    final_balance = balance
    winning = sum(1 for t in trades if t.pnl > 0)
    losing = sum(1 for t in trades if t.pnl < 0)
    long_trades = sum(1 for t in trades if t.side == "long")
    result = BacktestResultResponse(
        final_balance=round(final_balance, 2),
        roi_pct=round((final_balance - initial) / initial * 100, 2),
        win_rate=round(winning / len(trades) * 100, 2) if trades else 0.0,
        total_trades=len(trades),
        max_drawdown=0.0,
        total_fees=round(total_fees, 2),
        winning_trades=winning,
        losing_trades=losing,
        long_trades=long_trades,
        short_trades=len(trades) - long_trades,
        liquidations=sum(1 for t in trades if t.exit_reason == "liquidation"),
        partial_exits=partial_exits,
        loss_pauses=loss_pauses,
        halted_by_drawdown=halted,
        drawdown_halt_date=halt_date,
        total_funding=round(total_funding, 2),
        total_slippage=round(total_slippage, 2),
        trades=trades,
    )

    if n:
        peaks = np.maximum.accumulate(np.maximum(equity, initial))
        result.max_drawdown = round(float(((peaks - equity) / peaks).max()) * 100, 2)
        result.exposure_pct = round(float(in_position.mean()) * 100, 2)
        # First and last *printed* closes: a leading/trailing NaN (or a zero) used to make this NaN
        # or raise ZeroDivisionError. On clean data these are C[0] and C[-1], exactly as before.
        first_px = next((c for c in C if c > 0), None)
        last_px = next((c for c in reversed(C) if c > 0), None)
        if first_px is not None and last_px is not None:
            result.buy_hold_roi_pct = round((last_px / first_px - 1) * 100, 2)
        sharpe = _sharpe(equity, times_ms)
        result.sharpe_ratio = round(sharpe, 2) if sharpe is not None else None
        sortino = _sortino(equity, times_ms)
        result.sortino_ratio = round(sortino, 2) if sortino is not None else None
        cagr = _cagr(initial, final_balance, times_ms)
        result.cagr_pct = round(cagr, 2) if cagr is not None else None
        if result.cagr_pct is not None and result.max_drawdown > 0:
            result.calmar_ratio = round(result.cagr_pct / result.max_drawdown, 2)
        if not lightweight:
            result.monthly_returns = _monthly_returns(equity, times_ms, initial)
    if trades:
        gross_win = sum(t.pnl for t in trades if t.pnl > 0)
        gross_loss = -sum(t.pnl for t in trades if t.pnl < 0)
        result.profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else None
        result.avg_trade_pct = round(sum(t.pnl_pct for t in trades) / len(trades), 2)
        wins = [t.pnl_pct for t in trades if t.pnl > 0]
        losses = [t.pnl_pct for t in trades if t.pnl < 0]
        result.avg_win_pct = round(sum(wins) / len(wins), 2) if wins else None
        result.avg_loss_pct = round(sum(losses) / len(losses), 2) if losses else None
        result.best_trade_pct = round(max(t.pnl_pct for t in trades), 2)
        result.worst_trade_pct = round(min(t.pnl_pct for t in trades), 2)
        result.expectancy_pct = result.avg_trade_pct
        result.max_consecutive_wins, result.max_consecutive_losses = _streaks(trades)
        result.avg_trade_duration_hours = round(
            sum(t.duration_hours for t in trades if t.duration_hours is not None) / len(trades), 2)
        maes = [t.mae_pct for t in trades if t.mae_pct is not None]
        mfes = [t.mfe_pct for t in trades if t.mfe_pct is not None]
        result.avg_mae_pct = round(sum(maes) / len(maes), 2) if maes else None
        result.avg_mfe_pct = round(sum(mfes) / len(mfes), 2) if mfes else None
    return BacktestOutput(
        result=result,
        equity=equity,
        stop_level=stop_levels,
        stop_loss_level=stop_loss_levels,
        take_profit_level=take_profit_levels,
        breakeven_level=breakeven_levels,
        partial_tp_level=partial_tp_levels,
    )
