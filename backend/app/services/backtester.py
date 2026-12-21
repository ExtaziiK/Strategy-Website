"""Backtesting engine (long only, one position at a time).

Signals are evaluated once per candle, while price-based protective exits (stop loss, take profit,
ATR and percentage trailing stops, and the max-drawdown circuit breaker) execute **intrabar** at
the exact trigger price — never waiting for the strategy candle to close.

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
- Intrabar protective exits always execute before candle-close sell rules, so a close-based sell
  rule can never overwrite an earlier stop loss, trailing stop, take profit, or drawdown exit.
- Close-filled entries initialise ``highest = entry_price`` (never the prior wick of the entry
  candle); intrabar entries immediately activate protective exits on the remainder of that candle.
- Filters gate new entries only; exits (sell rules and protective stops) are always evaluated.
- Fees are charged on both sides; trade P&L is measured against the full cash outlay.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.models import BacktestResultResponse, StrategyConfig, TradeRecord
from app.services.indicators import indicator_column, value_column

# Taker (market order) fee rates per exchange
EXCHANGE_FEES = {
    "binance": 0.001,       # 0.10%
    "kraken": 0.0026,       # 0.26%
    "hyperliquid": 0.00035,  # 0.035%
}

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
    entry_price: float
    entry_ms: int
    qty: float
    cost: float     # cash committed, entry fee included
    highest: float  # high watermark for the trailing stop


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
        return self.get(col) if col else np.zeros(self.n)

    def rhs(self, value) -> np.ndarray:
        if isinstance(value, str):
            col = value_column(value)
            if col:
                return self.get(col)
            try:
                return np.full(self.n, float(value))
            except ValueError:
                return np.zeros(self.n)
        return np.full(self.n, float(value))


def _compile(rule, cols: _Columns) -> _Rule:
    """Precompute everything about a rule that does not depend on simulation state."""
    o, h, l, c = cols.get("open"), cols.get("high"), cols.get("low"), cols.get("close")
    lhs, rhs = cols.lhs(rule), cols.rhs(rule.value)
    delta = float(rule.delta_pct or 0.0)
    is_price = rule.indicator.lower() == "price"

    with np.errstate(invalid="ignore"):
        if rule.comparator in ("crosses_above", "crosses_below"):
            above = rule.comparator == "crosses_above"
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


def _fill_price(rules: list[_Rule], i: int, fallback: float, fired_indices: list[int] | None = None) -> float:
    """Fill price for candle ``i``, only considering the rules that actually triggered."""
    return _fill_info(rules, i, fallback, fired_indices)[0]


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


def _sharpe(equity: np.ndarray, times_ms: np.ndarray) -> float | None:
    if len(equity) < 3:
        return None
    returns = equity[1:] / equity[:-1] - 1.0
    std = returns.std(ddof=1)
    if not std > 1e-12:
        return None
    spacing_s = float(np.median(np.diff(times_ms))) / 1000.0
    periods_per_year = 365 * 86400 / spacing_s if spacing_s > 0 else 0.0
    return float(returns.mean() / std * math.sqrt(periods_per_year))


def _trailing_level(highest: float, atr_now: float | None, stop_mult: float, trail_pct: float) -> float | None:
    """Active trailing stop level (tightest of ATR and percentage trailing stops)."""
    level = None
    if stop_mult and atr_now is not None and atr_now == atr_now:
        level = highest - stop_mult * atr_now
    if trail_pct:
        pct_level = highest * (1.0 - trail_pct / 100.0)
        level = pct_level if level is None else max(level, pct_level)
    return level


def _downside_stop(
    pos: _Position,
    atr_now: float | None,
    sl_pct: float,
    stop_mult: float,
    trail_pct: float,
    max_dd_pct: float,
    balance: float,
    peak_equity: float,
) -> tuple[float | None, str, float | None, float | None]:
    """Compute ``(tightest_downside_price, reason, sl_level, trail_level)``.

    Because a falling price reaches higher stop levels first, the highest active downside price
    wins. Ties resolve in priority order: ``stop_loss`` > ``trailing_stop`` > ``max_drawdown``.
    """
    sl_level = pos.entry_price * (1.0 - sl_pct / 100.0) if sl_pct else None
    trail_level = _trailing_level(pos.highest, atr_now, stop_mult, trail_pct)

    dd_level = None
    if max_dd_pct and peak_equity > 0 and pos.qty > 0:
        floor_eq = peak_equity * (1.0 - max_dd_pct / 100.0)
        if floor_eq > balance:
            dd_level = (floor_eq - balance) / pos.qty

    best_price: float | None = None
    best_reason = ""
    for level, reason in (
        (sl_level, "stop_loss"),
        (trail_level, "trailing_stop"),
        (dd_level, "max_drawdown"),
    ):
        if level is not None and (best_price is None or level > best_price):
            best_price, best_reason = level, reason
    return best_price, best_reason, sl_level, trail_level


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
) -> tuple[float | None, str, float, float | None, float | None, float | None]:
    """Walk one OHLC bar sequentially for protective stops, take profit, and max drawdown.

    Returns ``(exec_price, reason, updated_peak_equity, sl_level, tp_level, trail_level)``.
    When ``entry_kind`` is set, the position opened intrabar on this same bar, so only the legs
    remaining *after* the entry price are evaluated.
    """
    tp_level = pos.entry_price * (1.0 + tp_pct / 100.0) if tp_pct else None
    sl_level = pos.entry_price * (1.0 - sl_pct / 100.0) if sl_pct else None
    trail_level = _trailing_level(pos.highest, atr_now, stop_mult, trail_pct)

    def check_down(low_target: float, gap_open: bool = False) -> tuple[float | None, str]:
        nonlocal sl_level, trail_level
        down_lvl, down_reason, sl_level, trail_level = _downside_stop(
            pos, atr_now, sl_pct, stop_mult, trail_pct, max_dd_pct, balance, peak_equity,
        )
        if down_lvl is not None and low_target <= down_lvl:
            return (bar_o if gap_open else down_lvl), down_reason
        return None, ""

    def check_up(high_target: float, gap_open: bool = False) -> tuple[float | None, str]:
        nonlocal peak_equity, trail_level
        if tp_level is not None and high_target >= tp_level:
            return (bar_o if gap_open else tp_level), "take_profit"
        if high_target > pos.highest:
            pos.highest = high_target
            trail_level = _trailing_level(pos.highest, atr_now, stop_mult, trail_pct)
        eq_high = balance + pos.qty * high_target
        if eq_high > peak_equity:
            peak_equity = eq_high
        return None, ""

    bearish = bar_c < bar_o

    if entry_kind is None:
        # Step 0: check gap at the open before updating watermarks.
        fill, reason = check_down(bar_o, gap_open=True)
        if fill is not None:
            return fill, reason, peak_equity, sl_level, tp_level, trail_level
        fill, reason = check_up(bar_o, gap_open=True)
        if fill is not None:
            return fill, reason, peak_equity, sl_level, tp_level, trail_level

        if bearish:
            # Bearish path: open -> high -> low -> close
            fill, reason = check_up(bar_h)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_down(bar_l)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_up(bar_c)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
        else:
            # Bullish path: open -> low -> high -> close
            fill, reason = check_down(bar_l)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_up(bar_h)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_down(bar_c)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
    else:
        # Intrabar entry on this same candle: evaluate only legs after the fill.
        if bearish:
            # Entry happened on the open/up-leg: continue up to high, then down to low and close.
            fill, reason = check_up(bar_h)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_down(bar_l)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
        elif entry_kind == _CROSS_BELOW:
            # Bullish candle, dipped to trigger entry on the down-leg: continue low -> high -> close.
            fill, reason = check_down(bar_l)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_up(bar_h)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_down(bar_c)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
        else:
            # Bullish candle, broke upward to trigger entry: continue up to high -> close.
            fill, reason = check_up(bar_h)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level
            fill, reason = check_down(bar_c)
            if fill is not None:
                return fill, reason, peak_equity, sl_level, tp_level, trail_level

    return None, "", peak_equity, sl_level, tp_level, trail_level


def run_backtest(
    df: pd.DataFrame,
    config: StrategyConfig,
    intrabar: pd.DataFrame | None = None,
) -> BacktestOutput:
    """Simulate the strategy over ``df`` (OHLCV + the indicator columns its rules need).

    When ``intrabar`` (finer-resolution OHLC candles covering the same period) is supplied,
    protective exits (stop loss, take profit, trailing stops, and the max-drawdown circuit
    breaker) are stepped through each real sub-bar inside every strategy candle, recording the
    exact sub-bar exit timestamp and price.
    """
    n = len(df)
    fee_rate = EXCHANGE_FEES.get((config.exchange or "binance").lower(), EXCHANGE_FEES["binance"])
    size_frac = (config.position_size_pct or 100.0) / 100.0
    initial = float(config.initial_balance)

    cols = _Columns(df)
    buy = [_compile(r, cols) for r in config.buy_rules]
    sell = [_compile(r, cols) for r in config.sell_rules]
    filters = [_compile(r, cols) for r in config.filters]
    O = cols.get("open").tolist()
    H = cols.get("high").tolist()
    L = cols.get("low").tolist()
    C = cols.get("close").tolist()
    times_ms = _epoch_ms(df["timestamp"])

    stop_mult = config.trailing_stop_atr or 0.0
    atr = None
    if stop_mult:
        atr_col = f"atr_{config.trailing_stop_atr_period}"
        if atr_col in df.columns:
            atr = cols.get(atr_col).tolist()

    buy_logic = _logic(config.buy_logic)
    sell_logic = _logic(config.sell_logic)
    sl_pct = config.stop_loss_pct or 0.0
    tp_pct = config.take_profit_pct or 0.0
    trail_pct = config.trailing_stop_pct or 0.0
    max_dd_pct = config.max_drawdown_pct or 0.0
    cooldown = max(int(config.cooldown_candles or 0), 0)
    has_protective = bool(sl_pct or tp_pct or trail_pct or (stop_mult and atr is not None) or max_dd_pct)

    # Optional finer-resolution sub-bars ("bar magnifier") for real-price intrabar execution.
    sub_ms: np.ndarray | None = None
    sub_O = sub_H = sub_L = sub_C = None
    candle_span_ms = int(np.median(np.diff(times_ms))) if n >= 2 else 3_600_000
    if intrabar is not None and len(intrabar) > 0:
        sub_ms = _epoch_ms(intrabar["timestamp"])
        sub_O = intrabar["open"].to_numpy(dtype=np.float64).tolist()
        sub_H = intrabar["high"].to_numpy(dtype=np.float64).tolist()
        sub_L = intrabar["low"].to_numpy(dtype=np.float64).tolist()
        sub_C = intrabar["close"].to_numpy(dtype=np.float64).tolist()

    balance = initial
    total_fees = 0.0
    pos: _Position | None = None
    trades: list[TradeRecord] = []
    equity = np.empty(n)
    in_position = np.zeros(n, dtype=bool)
    stop_levels = np.full(n, np.nan)
    stop_loss_levels = np.full(n, np.nan)
    take_profit_levels = np.full(n, np.nan)

    last_exit_index: int | None = None
    peak_equity = initial
    halted = False
    halt_date: str | None = None

    buy_states: list = [None] * len(buy)
    sell_states: list = [None] * len(sell)
    filter_states: list = [None] * len(filters)

    def can_open(i: int) -> bool:
        """Entries are blocked after a circuit breaker, and during the cooldown after an exit."""
        if halted:
            return False
        return cooldown == 0 or last_exit_index is None or i - last_exit_index > cooldown

    def open_position(entry_ms: int, price: float) -> _Position:
        nonlocal balance, total_fees
        allocated = balance * size_frac
        fee = allocated * fee_rate
        total_fees += fee
        qty = (allocated - fee) / price
        balance -= allocated
        # Always seed highest at the actual fill price (never a pre-entry candle wick).
        return _Position(entry_price=price, entry_ms=entry_ms, qty=qty, cost=allocated, highest=price)

    def close_position(p: _Position, i: int, exit_ms: int, price: float, reason: str) -> None:
        nonlocal balance, total_fees, last_exit_index
        last_exit_index = i
        gross = p.qty * price
        fee = gross * fee_rate
        total_fees += fee
        proceeds = gross - fee
        balance += proceeds
        pnl = proceeds - p.cost
        pnl_pct = pnl / p.cost * 100
        trades.append(TradeRecord(
            entry_date=_iso(p.entry_ms),
            exit_date=_iso(exit_ms),
            entry_price=round(p.entry_price, 2),
            exit_price=round(price, 2),
            pnl=round(pnl, 2),
            pnl_pct=round(pnl_pct, 2),
            exit_reason=reason,
        ))

    def step_position_in_candle(
        i: int,
        p: _Position,
        atr_now: float | None,
        entry_kind: int | None = None,
    ) -> tuple[float | None, str, int]:
        """Run all protective parameters across candle ``i`` (sub-bar by sub-bar when available)."""
        nonlocal peak_equity
        c_ms = int(times_ms[i])

        # Use finer sub-bars when available for real intrabar chronology & timestamps.
        if sub_ms is not None and sub_O is not None:
            next_ms = int(times_ms[i + 1]) if i + 1 < n else c_ms + candle_span_ms
            lo = int(np.searchsorted(sub_ms, c_ms, side="left"))
            hi = int(np.searchsorted(sub_ms, next_ms, side="left"))
            if lo < hi:
                start_s = lo
                first_kind = entry_kind
                if entry_kind is not None:
                    # Locate the first sub-bar that actually reached the intrabar entry price.
                    found = False
                    for s in range(lo, hi):
                        hit = (
                            (sub_O[s] >= p.entry_price or sub_H[s] >= p.entry_price)
                            if entry_kind == _CROSS_ABOVE
                            else (sub_O[s] <= p.entry_price or sub_L[s] <= p.entry_price)
                        )
                        if hit:
                            start_s = s
                            p.entry_ms = int(sub_ms[s])
                            found = True
                            break
                    if not found:
                        start_s = hi  # entry threshold wasn't in sub-bars; fall through safely
                if start_s < hi:
                    last_sl = last_tp = last_trail = None
                    for s in range(start_s, hi):
                        fill, reason, peak_equity, last_sl, last_tp, last_trail = _eval_protective_bar(
                            p, sub_O[s], sub_H[s], sub_L[s], sub_C[s],
                            atr_now, sl_pct, tp_pct, stop_mult, trail_pct, max_dd_pct,
                            balance, peak_equity,
                            entry_kind=first_kind if s == start_s else None,
                        )
                        if fill is not None:
                            if last_sl is not None:
                                stop_loss_levels[i] = last_sl
                            if last_tp is not None:
                                take_profit_levels[i] = last_tp
                            if last_trail is not None:
                                stop_levels[i] = last_trail
                            return fill, reason, int(sub_ms[s])
                    if last_sl is not None:
                        stop_loss_levels[i] = last_sl
                    if last_tp is not None:
                        take_profit_levels[i] = last_tp
                    if last_trail is not None:
                        stop_levels[i] = last_trail
                    return None, "", c_ms

        fill, reason, peak_equity, sl_lvl, tp_lvl, trail_lvl = _eval_protective_bar(
            p, O[i], H[i], L[i], C[i],
            atr_now, sl_pct, tp_pct, stop_mult, trail_pct, max_dd_pct,
            balance, peak_equity, entry_kind=entry_kind,
        )
        if sl_lvl is not None:
            stop_loss_levels[i] = sl_lvl
        if tp_lvl is not None:
            take_profit_levels[i] = tp_lvl
        if trail_lvl is not None:
            stop_levels[i] = trail_lvl
        return fill, reason, c_ms

    for i in range(n):
        price = C[i]
        c_ms = int(times_ms[i])
        atr_now = atr[i] if atr is not None else None

        # Filters are evaluated on every candle so their crossing state stays current.
        filter_ok = True
        if filters:
            filter_ok, filter_states, _ = _evaluate(filters, filter_states, i)

        bearish = C[i] < O[i]

        if pos is None:
            if filter_ok and can_open(i):
                triggered, buy_states, buy_fired = _evaluate(buy, buy_states, i, buy_logic)
                if triggered:
                    entry_price, entry_kind = _fill_info(buy, i, price, buy_fired)
                    pos = open_position(c_ms, entry_price)
                    sell_states = _states_at_price(sell, sell_states, i, entry_price)

                    # Intrabar entries immediately activate protective stops/TP on the same candle.
                    prot_fill, prot_reason, prot_ms = (None, "", c_ms)
                    if entry_kind is not None and has_protective:
                        prot_fill, prot_reason, prot_ms = step_position_in_candle(i, pos, atr_now, entry_kind=entry_kind)

                    if prot_fill is not None:
                        close_position(pos, i, prot_ms, prot_fill, prot_reason)
                        pos = None
                        buy_states = _sync_states(buy, buy_states, i)
                        sell_states = _sync_states(sell, sell_states, i)
                        if prot_reason == "max_drawdown":
                            halted = True
                            halt_date = _iso(prot_ms)
                    elif bearish:
                        # Bearish candle: the high came first, so the low can still hit a sell rule.
                        triggered, sell_states, sell_fired = _evaluate(sell, sell_states, i, sell_logic)
                        if triggered:
                            close_position(pos, i, c_ms, _fill_price(sell, i, price, sell_fired), "sell_rule")
                            pos = None
                            buy_states = _sync_states(buy, buy_states, i)
                    else:
                        sell_states = _sync_states(sell, sell_states, i)
                else:
                    sell_states = _sync_states(sell, sell_states, i)
            else:
                buy_states = _sync_states(buy, buy_states, i)
                sell_states = _sync_states(sell, sell_states, i)
        else:
            # 1. Step protective parameters intrabar (before candle-close sell rules).
            prot_fill, prot_reason, prot_ms = (None, "", c_ms)
            if has_protective:
                prot_fill, prot_reason, prot_ms = step_position_in_candle(i, pos, atr_now)
            else:
                if H[i] > pos.highest:
                    pos.highest = H[i]

            # 2. Evaluate sell rules so crossing state stays current even if a stop fired.
            triggered, sell_states, sell_fired = _evaluate(sell, sell_states, i, sell_logic)

            exec_price: float | None = None
            reason = ""
            exit_ms = c_ms

            if prot_fill is not None:
                exec_price, reason, exit_ms = prot_fill, prot_reason, prot_ms
                # Only an *intrabar* price-crossing sell rule can beat a protective stop; a
                # candle-close sell rule fires after the candle ends and never overrides a stop.
                if triggered:
                    rule_price, rule_kind = _fill_info(sell, i, price, sell_fired)
                    if rule_kind is not None:
                        if reason != "take_profit" and rule_kind == _CROSS_BELOW and rule_price > exec_price:
                            # Falling price hits the higher downside trigger first.
                            exec_price, reason, exit_ms = rule_price, "sell_rule", c_ms
                        elif reason == "take_profit" and rule_kind == _CROSS_ABOVE and rule_price < exec_price:
                            # Rising price hits the lower upside trigger first.
                            exec_price, reason, exit_ms = rule_price, "sell_rule", c_ms
            elif triggered:
                exec_price, reason, exit_ms = _fill_price(sell, i, price, sell_fired), "sell_rule", c_ms

            if exec_price is not None:
                close_position(pos, i, exit_ms, exec_price, reason)
                pos = None
                if reason == "max_drawdown":
                    halted = True
                    halt_date = _iso(exit_ms)
                # Same-candle re-entry on a bullish candle is only valid after a sell_rule exit
                # (never after a protective stop/TP, which would risk backward timestamps or
                # phantom re-entries while still above the buy threshold).
                if reason == "sell_rule" and not bearish and filter_ok and can_open(i):
                    buy_states = _states_at_price(buy, buy_states, i, exec_price)
                    re_triggered, buy_states, buy_fired = _evaluate(buy, buy_states, i, buy_logic)
                    if re_triggered:
                        re_price, re_kind = _fill_info(buy, i, price, buy_fired)
                        # Only accept intrabar re-entry if its threshold sits at or above the exit.
                        if re_kind is None or re_price >= exec_price:
                            pos = open_position(c_ms, re_price)
                            sell_states = _sync_states(sell, sell_states, i)
                else:
                    buy_states = _sync_states(buy, buy_states, i)
            else:
                buy_states = _sync_states(buy, buy_states, i)

        # Mark to market after this candle's trades.
        equity[i] = balance + (pos.qty * price if pos else 0.0)
        in_position[i] = pos is not None

        # Keep peak_equity current and catch flat/post-fee drawdown breaches too.
        if equity[i] > peak_equity:
            peak_equity = equity[i]
        if max_dd_pct and not halted and peak_equity > 0 \
                and (peak_equity - equity[i]) / peak_equity * 100.0 >= max_dd_pct:
            if pos is not None:
                close_position(pos, i, c_ms, price, "max_drawdown")
                pos = None
                buy_states = _sync_states(buy, buy_states, i)
                equity[i] = balance
                in_position[i] = False
            halted = True
            halt_date = _iso(c_ms)

    # Close anything still open at the last close.
    if pos is not None:
        close_position(pos, n - 1, int(times_ms[n - 1]), C[n - 1], "end_of_data")
        pos = None
        equity[n - 1] = balance

    final_balance = balance
    winning = sum(1 for t in trades if t.pnl > 0)
    losing = sum(1 for t in trades if t.pnl < 0)
    result = BacktestResultResponse(
        final_balance=round(final_balance, 2),
        roi_pct=round((final_balance - initial) / initial * 100, 2),
        win_rate=round(winning / len(trades) * 100, 2) if trades else 0.0,
        total_trades=len(trades),
        max_drawdown=0.0,
        total_fees=round(total_fees, 2),
        winning_trades=winning,
        losing_trades=losing,
        halted_by_drawdown=halted,
        drawdown_halt_date=halt_date,
        trades=trades,
    )

    if n:
        peaks = np.maximum.accumulate(np.maximum(equity, initial))
        result.max_drawdown = round(float(((peaks - equity) / peaks).max()) * 100, 2)
        result.exposure_pct = round(float(in_position.mean()) * 100, 2)
        result.buy_hold_roi_pct = round((C[-1] / C[0] - 1) * 100, 2)
        sharpe = _sharpe(equity, times_ms)
        result.sharpe_ratio = round(sharpe, 2) if sharpe is not None else None
    if trades:
        gross_win = sum(t.pnl for t in trades if t.pnl > 0)
        gross_loss = -sum(t.pnl for t in trades if t.pnl < 0)
        result.profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else None
        result.avg_trade_pct = round(sum(t.pnl_pct for t in trades) / len(trades), 2)
    return BacktestOutput(
        result=result,
        equity=equity,
        stop_level=stop_levels,
        stop_loss_level=stop_loss_levels,
        take_profit_level=take_profit_levels,
    )
