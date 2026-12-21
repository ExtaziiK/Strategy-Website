"""Backtesting engine (long only, one position at a time).

Signals are evaluated once per candle. Everything that does not depend on the simulation state
(indicator values, thresholds, rule truth values, fill prices) is precomputed with numpy; the
per-candle loop only runs the small state machine (crossing states, position, cash) over plain
Python lists, which keeps a multi-year hourly backtest well under a second.

Execution model
- Level rules (>, <) are judged on the candle close and fill at the close.
- "Price crosses X" rules can trigger intra-candle: crosses_above when the high reaches the
  threshold, crosses_below when the low does. They fill at the threshold, or at the open if the
  candle gapped through it.
- Crossings of other indicators (EMA vs EMA, MACD vs signal, RSI vs 30, ...) are only known at
  the close, so they fill at the close.
- Crossing state persists across candles: a cross that happened while another rule blocked the
  trade stays "armed" for as long as the condition still holds. This only applies to "and" logic;
  under "or" logic a cross either triggers the trade immediately or is spent.
- Within one candle, a bearish candle is assumed to print its high before its low (so a buy can
  be followed by a sell on the same candle) and a bullish candle its low before its high (so a
  sell can be followed by a re-entry).
- Filters gate new entries only; exits (sell rules and the protective stops) are always evaluated.
- Fees are charged on both sides; trade P&L is measured against the full cash outlay.

Risk management
- A fixed stop loss and take profit are measured from the entry price; the trailing stop (ATR
  multiple, percentage, or the tighter of the two) trails the high watermark since entry. They
  are evaluated from the candle after the entry onwards.
- If a protective stop and the take profit fall inside the same candle, a gapped open decides;
  otherwise the assumed candle path does (a bullish candle prints its low first).
- ``cooldown_candles`` blocks new entries for N candles after an exit.
- ``max_drawdown_pct`` is a portfolio circuit breaker: once mark-to-market equity falls that far
  below its peak, any open position is closed at that candle's close and trading stops for good.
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


@dataclass(slots=True)
class _Position:
    entry_price: float
    entry_index: int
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


def _fill_price(rules: list[_Rule], i: int, fallback: float, fired_indices: list[int] | None = None) -> float:
    """Fill price for candle ``i``, only considering the rules that actually triggered."""
    for j in (range(len(rules)) if fired_indices is None else fired_indices):
        rule = rules[j]
        if rule.fill is not None:
            price = rule.fill[i]
            if price == price:  # not NaN
                return price
    return fallback


def _seed_states(rules: list[_Rule]) -> list:
    """Crossing states right after a trade on the other side.

    After a buy the price is above any crosses_below sell level (state True) and needs to dip
    and come back for a crosses_above sell (state False); symmetrically for buys after a sell.
    """
    return [True if r.kind == _CROSS_BELOW else False if r.kind == _CROSS_ABOVE else None for r in rules]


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


def run_backtest(df: pd.DataFrame, config: StrategyConfig) -> BacktestOutput:
    """Simulate the strategy over ``df`` (OHLCV + the indicator columns its rules need)."""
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

    def open_position(i: int, price: float) -> _Position:
        nonlocal balance, total_fees
        allocated = balance * size_frac
        fee = allocated * fee_rate
        total_fees += fee
        qty = (allocated - fee) / price
        balance -= allocated
        return _Position(entry_price=price, entry_index=i, qty=qty, cost=allocated, highest=H[i])

    def close_position(p: _Position, i: int, price: float, reason: str) -> None:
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
            entry_date=_iso(int(times_ms[p.entry_index])),
            exit_date=_iso(int(times_ms[i])),
            entry_price=round(p.entry_price, 2),
            exit_price=round(price, 2),
            pnl=round(pnl, 2),
            pnl_pct=round(pnl_pct, 2),
            exit_reason=reason,
        ))

    for i in range(n):
        price = C[i]

        # Filters are evaluated on every candle so their crossing state stays current.
        filter_ok = True
        if filters:
            filter_ok, filter_states, _ = _evaluate(filters, filter_states, i)

        bearish = C[i] < O[i]

        if pos is None:
            if filter_ok and can_open(i):
                triggered, buy_states, buy_fired = _evaluate(buy, buy_states, i, buy_logic)
                if triggered:
                    pos = open_position(i, _fill_price(buy, i, price, buy_fired))
                    sell_states = _seed_states(sell)
                    # Bearish candle: the high came first, so the low can still hit a sell.
                    if bearish:
                        triggered, sell_states, sell_fired = _evaluate(sell, sell_states, i, sell_logic)
                        if triggered:
                            close_position(pos, i, _fill_price(sell, i, price, sell_fired), "sell_rule")
                            pos = None
                            buy_states = _seed_states(buy)
        else:
            if H[i] > pos.highest:
                pos.highest = H[i]

            # Protective levels for this candle.
            sl_level = pos.entry_price * (1.0 - sl_pct / 100.0) if sl_pct else None
            tp_level = pos.entry_price * (1.0 + tp_pct / 100.0) if tp_pct else None
            trail_level = None
            if atr is not None:
                atr_now = atr[i]
                if atr_now == atr_now:  # not NaN
                    trail_level = pos.highest - stop_mult * atr_now
            if trail_pct:
                pct_trail = pos.highest * (1.0 - trail_pct / 100.0)
                trail_level = pct_trail if trail_level is None else max(trail_level, pct_trail)
            if sl_level is not None:
                stop_loss_levels[i] = sl_level
            if tp_level is not None:
                take_profit_levels[i] = tp_level
            if trail_level is not None:
                stop_levels[i] = trail_level

            # The tightest (highest) downside protection wins; a tie reports as the stop loss.
            if sl_level is not None and (trail_level is None or sl_level >= trail_level):
                downside_level, downside_reason = sl_level, "stop_loss"
            elif trail_level is not None:
                downside_level, downside_reason = trail_level, "trailing_stop"
            else:
                downside_level, downside_reason = None, ""

            down_fill = None
            if downside_level is not None and L[i] <= downside_level:
                down_fill = O[i] if O[i] <= downside_level else downside_level
            tp_fill = None
            if tp_level is not None and H[i] >= tp_level:
                tp_fill = O[i] if O[i] >= tp_level else tp_level

            # Both protective levels inside one candle: a gapped open decides, otherwise the
            # assumed candle path does (a bullish candle prints its low before its high).
            if down_fill is not None and tp_fill is not None:
                if O[i] <= downside_level:
                    tp_fill = None
                elif O[i] >= tp_level:
                    down_fill = None
                elif C[i] >= O[i]:
                    tp_fill = None
                else:
                    down_fill = None

            triggered, sell_states, sell_fired = _evaluate(sell, sell_states, i, sell_logic)
            exec_price, reason = None, ""
            if down_fill is not None:
                exec_price, reason = down_fill, downside_reason
            elif tp_fill is not None:
                exec_price, reason = tp_fill, "take_profit"
            if triggered:
                rule_price = _fill_price(sell, i, price, sell_fired)
                if exec_price is None:
                    exec_price, reason = rule_price, "sell_rule"
                elif reason != "take_profit" and rule_price < exec_price:
                    # Both are downside exits: whichever is worse was reached first.
                    exec_price, reason = rule_price, "sell_rule"

            if exec_price is not None:
                close_position(pos, i, exec_price, reason)
                pos = None
                buy_states = _seed_states(buy)
                # Bullish candle: the low came first, so the high can still trigger a re-entry.
                if not bearish and filter_ok and can_open(i):
                    triggered, buy_states, buy_fired = _evaluate(buy, buy_states, i, buy_logic)
                    if triggered:
                        pos = open_position(i, _fill_price(buy, i, price, buy_fired))
                        sell_states = _seed_states(sell)

        # Mark to market after this candle's trades.
        equity[i] = balance + (pos.qty * price if pos else 0.0)
        in_position[i] = pos is not None

        # Portfolio circuit breaker: liquidate at this close and stop trading for good.
        if equity[i] > peak_equity:
            peak_equity = equity[i]
        if max_dd_pct and not halted and peak_equity > 0 \
                and (peak_equity - equity[i]) / peak_equity * 100.0 >= max_dd_pct:
            if pos is not None:
                close_position(pos, i, price, "max_drawdown")
                pos = None
                buy_states = _seed_states(buy)
                equity[i] = balance
                in_position[i] = False
            halted = True
            halt_date = _iso(int(times_ms[i]))

    # Close anything still open at the last close.
    if pos is not None:
        close_position(pos, n - 1, C[n - 1], "end_of_data")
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
