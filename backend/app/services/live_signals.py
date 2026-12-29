"""Live signal evaluation, sharing the backtester's rule engine candle for candle.

A live bot must agree with the backtest that convinced its owner to run it, so nothing here
re-implements the strategy logic: the indicator columns come from :mod:`app.services.indicators`
and the rule compilation, crossing state machine and protective-stop levels come straight from
:mod:`app.services.backtester` (``_Columns``, ``_compile``, ``_Signals``, ``_logic``,
``_trailing_level``, ``_breakeven_level``, ``_liquidation_price``).

Three rules keep live trading honest:

1. **Only closed candles signal.** The candle currently forming is stripped before anything is
   computed. Given ``tf_ms = timeframe_ms(config.timeframe)``, a candle opening at ``ts_ms`` is
   closed iff ``ts_ms + tf_ms <= now_ms``. Indicators are then computed over the closed candles
   only, so an EMA 200 / RSI / Donchian value is exactly the one a backtest ending at that candle
   would have produced.
2. **One candle fires at most one signal.** ``last_candle_ms`` records the last closed candle whose
   entry/exit rules were evaluated. A tick that sees the same candle again (a restart, a manual
   ``/tick``, a 15 s poll inside a 1 h candle) does not re-judge the rules, so a candle can never
   double-fire an order.
3. **Protective stops never sleep.** Stop loss, take profit, both trailing stops, the armed
   breakeven / profit-lock stop, the isolated-margin liquidation and the drawdown cap are checked
   against the *live* price on every tick, including an idempotent one.

Granularity: stops are evaluated at the poll interval (15 s by default), not tick by tick, and the
watermark only ever advances with a price this process actually observed — never with a historical
candle wick, which would fabricate a trailing-stop trigger the bot could not have acted on.

Engine v7 parity (every setting off is exactly the v6 behaviour):

- **Sizing** — an entry decision carries ``effective_size_pct``, the share of the bot's capital to
  commit as margin, computed by :func:`effective_size_pct` exactly like the backtester's
  ``allocation_frac`` for a candle-close fill (realised volatility / initial stop distance known at
  the signal candle's close).
- **Partial take profit** — like a protective stop it is checked against the live price on every
  tick. Reaching it yields ``scale_out_long`` / ``scale_out_short`` (reason ``partial_tp``) while
  the position stays open; any full exit on the same tick wins. Once taken, and with
  ``partial_tp_move_sl_to_be``, the breakeven stop is armed on the runner whatever the trigger.
- **Loss-streak pause** — while ``loss_pause_until_candle_ms`` covers the latest closed candle, new
  entries (and reversals) are blocked like a cooldown; exits and protective stops are untouched.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from app.coins import round_price
from app.models import StrategyConfig
from app.services.backtester import (
    _breakeven_level,
    _Columns,
    _compile,
    _direction,
    _epoch_ms,
    _fixed_sl_level,
    _fixed_tp_level,
    _leverage,
    _liquidation_price,
    _logic,
    _periods_per_year,
    _Signals,
    _trailing_level,
)
from app.services.data_fetcher import WEEK_ORIGIN_MS, parse_timeframe, timeframe_ms
from app.services.indicators import compute_mtf_indicators
from app.services.news_fetcher import compute_news_metrics_at

LiveAction = Literal[
    "hold",
    "open_long", "open_short",
    "close_long", "close_short",
    "flip_long_to_short", "flip_short_to_long",
    # Engine v7 partial take profit: close a slice of the open position and keep the runner.
    "scale_out_long", "scale_out_short",
]

# Warm-up: enough closed candles for the slowest indicator plus a buffer, so a live EMA 200 or
# Donchian channel equals the backtested one instead of still converging.
WARMUP_BUFFER = 50
MIN_WARMUP_CANDLES = 300
# An EMA seeded from a short window never forgets its seed exactly, it only decays towards the
# true value: after ``k`` periods the seed's weight is ``(1 - 2/(p+1))**(k*p) ≈ e**(-2k)``. One
# period still carries ~13.5% of the seed, two ~1.8%, three ~0.25% — so 3x the slowest period
# brings the live EMA within 0.3% of the backtested one, which no rule can resolve.
WARMUP_MULTIPLIER = 3

# Raw OHLCV columns, excluded from the indicator snapshot sent to the UI.
_OHLCV = ("timestamp", "open", "high", "low", "close", "volume")

# Same tie-break as the backtester's ``_adverse_stop``.
_ADVERSE_PRIORITY = ("liquidation", "stop_loss", "breakeven_stop", "trailing_stop", "max_drawdown")


@dataclass
class LiveSignalDecision:
    """What the bot should do right now, and why."""

    action: LiveAction
    reason: str
    closed_candle_ms: int
    reference_price: float
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    updated_watermark: float | None = None
    # Profit-lock telemetry for an open position: the armed level, whether it is armed at all, and
    # the nearest adverse exit overall. The runner mirrors ``breakeven_stop_price`` onto Hyperliquid
    # as a native reduce-only trigger, so the locked profit survives this process dying.
    breakeven_stop_price: float | None = None
    breakeven_armed: bool = False
    effective_stop_price: float | None = None
    indicators_snapshot: dict[str, float] = field(default_factory=dict)
    # Entry sides whose rules + gates were active on this closed candle, and any pre-launch sides
    # still waiting to reset to False before they may trigger a fresh entry.
    active_entry_sides: tuple[str, ...] = ()
    remaining_reset_sides: tuple[str, ...] = ()
    # Engine v7 telemetry. ``effective_size_pct`` is the % of the bot's capital an entry commits as
    # margin (None on anything but an entry). ``partial_tp_price`` is the pending scale-out level of
    # the open position (None once taken, when off, or when the full take profit sits inside it).
    effective_size_pct: float | None = None
    partial_tp_price: float | None = None
    partial_tp_taken: bool = False
    consecutive_losses: int = 0
    loss_pause_active: bool = False
    loss_pause_remaining_candles: int = 0

    @property
    def opens_position(self) -> bool:
        return self.action in ("open_long", "open_short", "flip_long_to_short", "flip_short_to_long")

    @property
    def closes_position(self) -> bool:
        return self.action in ("close_long", "close_short",
                               "flip_long_to_short", "flip_short_to_long")

    @property
    def scales_out(self) -> bool:
        """A partial take profit: part of the position closes, the runner stays open."""
        return self.action in ("scale_out_long", "scale_out_short")


# ── Candle windowing ─────────────────────────────────────────────────────────

def max_indicator_period(config: StrategyConfig) -> int:
    """Longest indicator period any of the config's rules needs."""
    periods = [int(config.trailing_stop_atr_period or 14)]
    rule_sets = (
        config.buy_rules, config.sell_rules, config.filters,
        config.short_rules, config.cover_rules, config.short_filters,
    )
    for rules in rule_sets:
        for rule in rules:
            period = (rule.params or {}).get("period")
            if period is not None:
                try:
                    periods.append(int(period))
                except (TypeError, ValueError):
                    pass
            # "price crosses above ema_200" carries its period on the value side.
            if isinstance(rule.value, str) and "_" in rule.value:
                tail = rule.value.rsplit("_", 1)[-1]
                if tail.isdigit():
                    periods.append(int(tail))
    return max(periods)


def required_warmup_candles(config: StrategyConfig) -> int:
    """Closed candles to fetch before a live evaluation matches the backtester.

    ``WARMUP_MULTIPLIER`` periods, not one: a recursive indicator (EMA, RSI, ATR) converges on its
    true value instead of reaching it, and only ~3x its period drives the seeding error below 0.3%.
    Volatility-target sizing needs ``vol_lookback_bars`` closes plus the one before them; that is a
    plain rolling window, exact as soon as it is full, so it needs no multiplier.
    """
    candles = max(MIN_WARMUP_CANDLES, max_indicator_period(config) * WARMUP_MULTIPLIER + WARMUP_BUFFER)
    if _sizing_mode(config) == "volatility_target":
        candles = max(candles, _vol_lookback(config) + 1 + WARMUP_BUFFER)
    return candles


def candle_open_ms(ts_ms: int, timeframe: str) -> int:
    """Open of the ``timeframe`` candle containing ``ts_ms`` (weeks open on Mondays)."""
    _amount, unit = parse_timeframe(timeframe)
    tf_ms = timeframe_ms(timeframe)
    origin = WEEK_ORIGIN_MS if unit == "w" else 0
    return origin + ((int(ts_ms) - origin) // tf_ms) * tf_ms


def closed_candles(df: pd.DataFrame, timeframe: str, now_ms: int) -> tuple[pd.DataFrame, np.ndarray]:
    """Drop the candle that is still forming. Returns ``(closed_df, open_times_ms)``.

    A candle opening at ``ts_ms`` is closed iff ``ts_ms + tf_ms <= now_ms``, i.e.
    ``ts_ms <= now_ms - tf_ms``; candles arrive sorted, so that is a single binary search.
    """
    times_ms = _epoch_ms(df["timestamp"])
    kept = int(np.searchsorted(times_ms, now_ms - timeframe_ms(timeframe), side="right"))
    if kept >= len(df):
        return df.reset_index(drop=True), times_ms
    return df.iloc[:kept].reset_index(drop=True), times_ms[:kept]


# ── Engine v7: sizing, partial take profit, loss-streak pause ────────────────

def _sizing_mode(config: StrategyConfig) -> str:
    mode = str(getattr(config, "sizing_mode", "fixed_pct") or "fixed_pct").strip().lower()
    return mode if mode in ("volatility_target", "risk_per_trade") else "fixed_pct"


def _vol_lookback(config: StrategyConfig) -> int:
    return max(2, int(getattr(config, "vol_lookback_bars", 20) or 20))


def _position_size_pct(config: StrategyConfig) -> float:
    """``position_size_pct`` exactly as the backtester reads it (``or 100``)."""
    return float(getattr(config, "position_size_pct", None) or 100.0)


def realized_volatility_pct(closed_df: pd.DataFrame, lookback: int) -> float | None:
    """Annualised realised volatility (%) at the last closed candle, or None while warming up.

    The backtester's ``ann_vol[j]`` for the last candle: the sample standard deviation of the last
    ``lookback`` log close-to-close returns, annualised at the frame's own candle spacing. A
    non-positive close (no return) inside the window leaves it undefined, as a NaN does there.
    """
    if closed_df is None or len(closed_df) < lookback + 1:
        return None
    closes = closed_df["close"].to_numpy(dtype=float)[-(lookback + 1):]
    prev, cur = closes[:-1], closes[1:]
    if not (np.all(prev > 0) and np.all(cur > 0)):
        return None
    log_ret = np.log(cur / prev)
    per_year = _periods_per_year(_epoch_ms(closed_df["timestamp"]))
    if not per_year > 0:
        return None
    vol = float(np.std(log_ret, ddof=1)) * math.sqrt(per_year) * 100.0
    return vol if math.isfinite(vol) else None


def initial_stop_distance_pct(config: StrategyConfig, side: str, price: float,
                              atr_now: float | None = None) -> float | None:
    """Distance (%) from an entry fill to the tightest stop that will guard the new position.

    The backtester's ``initial_stop_distance_pct``: fixed % / ATR stop loss and the % / ATR
    trailing stop as it stands at entry, anchored at the fill slipped by the strategy's simulated
    ``slippage_pct``. None when no stop is configured (there is no risk to size against).
    """
    slip = max(0.0, float(getattr(config, "slippage_pct", 0.0) or 0.0)) / 100.0
    # Opening a long buys (pays up); opening a short sells (gets hit down).
    fill = price * (1.0 + slip) if side == "long" else price * (1.0 - slip)
    if not fill > 0:
        return None
    entry_atr = atr_now if atr_now is not None and math.isfinite(atr_now) and atr_now > 0 else None
    levels = (
        _fixed_sl_level(fill, side, config.stop_loss_pct or 0.0,
                        getattr(config, "stop_loss_atr", None) or 0.0, entry_atr),
        _trailing_level(fill, entry_atr, config.trailing_stop_atr or 0.0,
                        config.trailing_stop_pct or 0.0, side),
    )
    dists = [abs(fill - level) / fill * 100.0 for level in levels if level is not None]
    dists = [d for d in dists if math.isfinite(d) and d > 0]
    return min(dists) if dists else None


def effective_size_pct(config: StrategyConfig, side: str, price: float,
                       closed_df: pd.DataFrame | None = None,
                       atr_now: float | None = None) -> float:
    """Share of the bot's capital (%) a new ``side`` position commits as margin (engine v7).

    The backtester's ``allocation_frac`` for a candle-close fill, in percent: ``fixed_pct`` is
    ``position_size_pct``; ``volatility_target`` scales it by ``target_vol_pct`` over the realised
    volatility at the signal candle's close; ``risk_per_trade`` sizes the notional so the tightest
    initial stop loses ``risk_per_trade_pct`` of capital. Both dynamic modes are divided by
    leverage, clamped to ``[1, position_size_pct]`` and fall back to ``position_size_pct`` when they
    have nothing to size on (warm-up, a flat window, no stop configured).
    """
    size_pct = _position_size_pct(config)
    mode = _sizing_mode(config)
    if mode == "fixed_pct":
        return size_pct
    leverage = _leverage(config.leverage)
    if mode == "volatility_target":
        target = float(getattr(config, "target_vol_pct", None) or 0.0)
        if not target > 0:
            return size_pct
        vol = realized_volatility_pct(closed_df, _vol_lookback(config))
        if vol is None or not vol > 0:
            return size_pct
        pct = target / vol * 100.0 / leverage
    else:  # risk_per_trade
        risk = float(getattr(config, "risk_per_trade_pct", None) or 0.0)
        if not risk > 0:
            return size_pct
        dist = initial_stop_distance_pct(config, side, price, atr_now)
        if dist is None:
            return size_pct
        pct = risk / dist * 100.0 / leverage
    return min(max(pct, 1.0), size_pct)


def partial_tp_fraction(config: StrategyConfig) -> float:
    """Fraction of the position a partial take profit closes, clamped like the backtester's."""
    try:
        size_pct = float(getattr(config, "partial_tp_size_pct", 50.0))
    except (TypeError, ValueError):
        size_pct = 50.0
    size_pct = size_pct if math.isfinite(size_pct) else 50.0
    return min(max(size_pct, 5.0), 95.0) / 100.0


def partial_tp_moves_stop(config: StrategyConfig) -> bool:
    """Whether a filled partial arms the breakeven stop on the runner (``ptp_move_be``)."""
    ptp_pct = float(getattr(config, "partial_tp_pct", None) or 0.0)
    return (bool(getattr(config, "partial_tp_move_sl_to_be", False)) and ptp_pct > 0
            and float(config.breakeven_offset_pct or 0.0) < ptp_pct)


def partial_tp_price(config: StrategyConfig, side: str, entry_price: float,
                     atr_now: float | None = None) -> float | None:
    """Pending partial take profit level of an open ``side`` position, or None.

    ``entry * (1 ± partial_tp_pct / 100)``, and only while it sits strictly before the full take
    profit: a partial at or beyond the full target can never fire in the backtester either.
    """
    ptp_pct = float(getattr(config, "partial_tp_pct", None) or 0.0)
    if not (math.isfinite(ptp_pct) and ptp_pct > 0 and entry_price and entry_price > 0):
        return None
    long_side = side == "long"
    level = entry_price * ((1.0 + ptp_pct / 100.0) if long_side else (1.0 - ptp_pct / 100.0))
    tp_level = take_profit_price(config, side, entry_price, atr_now=atr_now)
    if tp_level is not None and not ((level < tp_level) if long_side else (level > tp_level)):
        return None
    return level


def loss_pause_remaining(until_candle_ms: int | None, latest_closed_ms: int, tf_ms: int) -> int:
    """Closed candles a loss-streak pause still blocks entries for (0 once it has expired).

    ``until_candle_ms`` is the last candle the pause covers (exit candle + ``loss_pause_candles``
    candles), so an entry on a candle closing at or before it is blocked — the backtester's
    ``i - pause_index <= pause_candles``.
    """
    if until_candle_ms is None or latest_closed_ms > int(until_candle_ms):
        return 0
    return int((int(until_candle_ms) - int(latest_closed_ms)) // tf_ms) + 1


# ── Protective exits ─────────────────────────────────────────────────────────

def stop_loss_price(
    config: StrategyConfig,
    side: str,
    entry_price: float,
    atr_now: float | None = None,
) -> float | None:
    """Native-SL level for ``side`` (tightest of fixed % and ATR stop), or None."""
    return _fixed_sl_level(
        entry_price,
        side,
        sl_pct=config.stop_loss_pct or 0.0,
        sl_atr=getattr(config, "stop_loss_atr", None) or 0.0,
        entry_atr=atr_now,
    )


def take_profit_price(
    config: StrategyConfig,
    side: str,
    entry_price: float,
    atr_now: float | None = None,
) -> float | None:
    """Native-TP level for ``side`` (nearest of fixed % and ATR target), or None."""
    return _fixed_tp_level(
        entry_price,
        side,
        tp_pct=config.take_profit_pct or 0.0,
        tp_atr=getattr(config, "take_profit_atr", None) or 0.0,
        entry_atr=atr_now,
    )


def _adverse_level(
    config: StrategyConfig,
    side: str,
    entry_price: float,
    watermark: float,
    atr_now: float | None,
    leverage: float,
    be_forced: bool = False,
) -> tuple[float | None, str]:
    """Nearest adverse exit level and its reason.

    Mirrors the backtester's ``_adverse_stop``: price reaches the nearest level first, so the
    highest wins for a long and the lowest for a short, with ties resolved
    ``liquidation`` > ``stop_loss`` > ``breakeven_stop`` > ``trailing_stop`` > ``max_drawdown``.

    The drawdown cap has no equity curve to watch live, so it is expressed as the price at which
    the open position's unrealised loss reaches ``max_drawdown_pct`` of its own isolated margin —
    the live analogue of the backtester's portfolio circuit breaker.

    ``be_forced`` is the breakeven stop a filled partial take profit armed on the runner
    (``partial_tp_move_sl_to_be``): armed at ``breakeven_offset_pct`` whatever the trigger.
    """
    long_side = side == "long"
    sign = 1.0 if long_side else -1.0
    levels: dict[str, float | None] = {
        "liquidation": _liquidation_price(side, entry_price, leverage),
        "stop_loss": stop_loss_price(config, side, entry_price, atr_now=atr_now),
        # The watermark is persisted on every tick, so the armed level survives restarts exactly
        # as the backtester's in-memory one does.
        "breakeven_stop": _breakeven_level(
            entry_price, watermark, config.breakeven_trigger_pct or 0.0,
            float(config.breakeven_offset_pct or 0.0), side, force_armed=be_forced,
        ),
        "trailing_stop": _trailing_level(
            watermark, atr_now, config.trailing_stop_atr or 0.0,
            config.trailing_stop_pct or 0.0, side,
        ),
        "max_drawdown": (
            entry_price * (1.0 - sign * (config.max_drawdown_pct or 0.0) / (100.0 * leverage))
            if config.max_drawdown_pct else None
        ),
    }
    best_price: float | None = None
    best_reason = ""
    for reason in _ADVERSE_PRIORITY:
        level = levels[reason]
        if level is None or not math.isfinite(level):
            continue
        if best_price is None or ((level > best_price) if long_side else (level < best_price)):
            best_price, best_reason = level, reason
    return best_price, best_reason


def protective_exit_reason(
    config: StrategyConfig,
    side: str,
    entry_price: float,
    watermark: float,
    price: float,
    atr_now: float | None = None,
    be_forced: bool = False,
) -> str | None:
    """Protective exit triggered by ``price``, or None.

    Only one price is known per tick (there is no sub-candle path to walk live), so when both a
    take profit and an adverse stop would be reached the adverse one wins: closing a losing
    position can never be the more damaging mistake.
    """
    if not (entry_price > 0 and price > 0):
        return None
    long_side = side == "long"
    leverage = _leverage(config.leverage)
    level, reason = _adverse_level(config, side, entry_price, watermark, atr_now, leverage,
                                   be_forced=be_forced)
    if level is not None and ((price <= level) if long_side else (price >= level)):
        return reason
    tp_level = take_profit_price(config, side, entry_price, atr_now=atr_now)
    if tp_level is not None and ((price >= tp_level) if long_side else (price <= tp_level)):
        return "take_profit"
    return None


# ── Rule evaluation ──────────────────────────────────────────────────────────

@dataclass(slots=True)
class _CandleVerdict:
    """Which rule sets fired on the latest closed candle."""

    entry: dict[str, bool]
    exit: dict[str, bool]
    gate: dict[str, bool]
    has_exit_rules: dict[str, bool]


def _run_state_machine(
    df: pd.DataFrame, config: StrategyConfig, current_side: str | None,
) -> _CandleVerdict:
    """Replay the compiled rule sets over the whole warm-up window.

    Crossing state is carried candle by candle exactly as ``run_backtest`` does, so the verdict on
    the final candle sees the same armed/spent crossings a backtest would have at that point.
    Every rule set is advanced on every candle; the live position is supplied by the caller rather
    than simulated, which is the one place this cannot mirror a historical run.
    """
    direction = _direction(config.direction)
    long_on = direction in ("long", "both")
    short_on = direction in ("short", "both")
    cols = _Columns(df)

    def signals(rules, enabled: bool, logic=None) -> _Signals:
        return _Signals([_compile(r, cols) for r in rules] if enabled else [], _logic(logic))

    entries = {
        "long": signals(config.buy_rules, long_on, config.buy_logic),
        "short": signals(config.short_rules, short_on, config.short_logic),
    }
    # A position is always closeable: the exit rules of the side actually held are compiled even
    # when the strategy's direction no longer enables that side.
    exits = {
        "long": signals(config.sell_rules, long_on or current_side == "long", config.sell_logic),
        "short": signals(config.cover_rules, short_on or current_side == "short", config.cover_logic),
    }
    gates = {
        "long": signals(config.filters, long_on),
        "short": signals(config.short_filters, short_on),
    }

    entry_fired = {"long": False, "short": False}
    exit_fired = {"long": False, "short": False}
    gate_ok = {"long": True, "short": True}
    for i in range(len(df)):
        for side in ("long", "short"):
            gate_ok[side] = gates[side].evaluate(i)[0] if gates[side].rules else True
            if gate_ok[side]:
                entry_fired[side] = entries[side].evaluate(i)[0]
            else:
                # ``backtester.try_entry`` *syncs* a blocked side instead of evaluating it, so the
                # crossing is spent at this candle's close rather than left falsely armed for a
                # later candle the gate happens to allow.
                entries[side].sync(i)
                entry_fired[side] = False
            exit_fired[side] = exits[side].evaluate(i)[0]
    return _CandleVerdict(
        entry=entry_fired,
        exit=exit_fired,
        gate=gate_ok,
        has_exit_rules={side: bool(exits[side].rules) for side in ("long", "short")},
    )


def _snapshot(df: pd.DataFrame, i: int, coin: str = "BTC") -> dict[str, float]:
    """Latest value of every computed indicator column, for UI transparency."""
    px = round_price(float(df["close"].iloc[i]), coin)
    snapshot: dict[str, float] = {"price": px if px is not None else round(float(df["close"].iloc[i]), 2)}
    for col in df.columns:
        if col in _OHLCV:
            continue
        value = df[col].iloc[i]
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            snapshot[col] = round(value, 6 if abs(value) < 1 else 4)
    return snapshot


# ── Public API ───────────────────────────────────────────────────────────────

def evaluate_live_signal(
    df: pd.DataFrame,
    config: StrategyConfig,
    current_side: Literal["long", "short"] | None,
    current_entry_price: float | None,
    current_watermark: float | None,
    last_candle_ms: int | None,
    live_price: float | None = None,
    now_ms: int | None = None,
    last_exit_candle_ms: int | None = None,
    entry_time_ms: int | None = None,
    wait_for_fresh_signal: bool = False,
    awaiting_reset_sides: set[str] | frozenset[str] | None = None,
    partial_tp_taken: bool = False,
    loss_pause_until_candle_ms: int | None = None,
    consecutive_losses: int = 0,
) -> LiveSignalDecision:
    """Decide what an open bot should do, from raw OHLCV candles.

    ``df`` is raw market data (``timestamp``/OHLCV); the indicator columns the rules need are
    computed here, over the closed candles only. ``now_ms`` exists for deterministic tests and
    defaults to the wall clock.

    ``last_exit_candle_ms`` is the open of the candle the last position exited on. It reproduces
    the backtester's ``cooldown_candles`` gate (``can_open``): entries stay blocked until strictly
    more than ``cooldown`` candles have passed since that exit.

    ``entry_time_ms`` is when the open position was entered. It lets the watermark catch up on
    closed candles that printed *strictly after* the entry candle, so a poll the process missed
    (a VPS reboot during a spike) can never lose an armed profit-lock stop. The entry candle's own
    wick is never used: half of it printed before the fill, so it would be lookahead.

    Engine v7 runtime state comes from the bot: ``partial_tp_taken`` (the open position already
    scaled out, so the partial never fires twice and its breakeven stop stays armed),
    ``loss_pause_until_candle_ms`` (the last candle a loss-streak pause blocks entries on) and
    ``consecutive_losses`` (reported back as telemetry only).
    """
    if len(df) == 0:
        raise ValueError("No candles to evaluate")
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    cooldown = max(int(config.cooldown_candles or 0), 0)
    tf_ms = timeframe_ms(config.timeframe)

    closed_df, closed_times = closed_candles(df, config.timeframe, now_ms)
    if len(closed_df) == 0:
        raise ValueError("No closed candles yet for this timeframe")
    closed_times = np.asarray(closed_times[:len(closed_df)])

    rules = list(config.buy_rules) + list(config.sell_rules) + list(config.filters) \
        + list(config.short_rules) + list(config.cover_rules) + list(config.short_filters)
    needs_atr = bool(
        config.trailing_stop_atr
        or getattr(config, "stop_loss_atr", None)
        or getattr(config, "take_profit_atr", None)
    )
    news_block_long_below = getattr(config, "news_block_long_below", None)
    news_block_short_above = getattr(config, "news_block_short_above", None)
    news_exit_score = float(getattr(config, "news_emergency_exit_score", None) or 0.0)
    needs_news = (
        news_block_long_below is not None
        or news_block_short_above is not None
        or news_exit_score > 0.0
    )
    extra = [f"atr_{config.trailing_stop_atr_period}"] if needs_atr else []
    if needs_news:
        extra.append("news_sentiment")
    # ``now_ms`` also strips the *higher*-timeframe candle that is still forming: a 4h bar can
    # close at 12:00 while the 1d bar containing it has eight hours left to run, and a live bot
    # must read exactly the daily value a backtest would have read at that 4h close.
    closed_df = compute_mtf_indicators(
        closed_df.copy(), rules, getattr(config, "coin", "BTC"), config.timeframe, extra,
        now_ms=now_ms, exchange=getattr(config, "exchange", "binance"),
    )

    last = len(closed_df) - 1
    last_closed_ms = int(_epoch_ms(closed_df["timestamp"])[last])
    close_price = float(closed_df["close"].iloc[last])
    reference_price = (
        float(live_price) if live_price is not None and math.isfinite(live_price) and live_price > 0
        else close_price
    )
    atr_now = None
    if needs_atr:
        atr_col = f"atr_{config.trailing_stop_atr_period}"
        if atr_col in closed_df.columns:
            value = float(closed_df[atr_col].iloc[last])
            atr_now = value if math.isfinite(value) else None

    entry_price = float(current_entry_price) if current_entry_price else None
    watermark = float(current_watermark) if current_watermark else entry_price
    if current_side is not None and watermark is not None:
        if entry_time_ms is not None:
            # Catch up on the extremes of candles that *fully* printed after the entry candle, so
            # an offline stretch cannot swallow the high that should have armed the profit lock.
            # Strictly after: ``>= entry candle open + tf_ms`` never includes the entry candle.
            first_post_ms = candle_open_ms(entry_time_ms, config.timeframe) + tf_ms
            post = closed_times >= first_post_ms
            if post.any():
                if current_side == "long":
                    watermark = max(watermark, float(closed_df["high"].to_numpy()[post].max()))
                else:
                    watermark = min(watermark, float(closed_df["low"].to_numpy()[post].min()))
        # The watermark otherwise only tracks prices this process has seen.
        watermark = max(watermark, reference_price) if current_side == "long" \
            else min(watermark, reference_price)

    # Engine v7 state of the open position and of the loss-streak pause.
    moves_stop = partial_tp_moves_stop(config)
    ptp_taken = bool(partial_tp_taken) and current_side is not None
    be_forced = ptp_taken and moves_stop
    ptp_level = (
        partial_tp_price(config, current_side, entry_price, atr_now=atr_now)
        if current_side is not None and entry_price and not ptp_taken else None
    )
    pause_left = loss_pause_remaining(loss_pause_until_candle_ms, last_closed_ms, tf_ms)

    def decide(
        action: LiveAction,
        reason: str,
        active_entry_sides: tuple[str, ...] = (),
        remaining_reset_sides: tuple[str, ...] = (),
    ) -> LiveSignalDecision:
        side = current_side
        if action in ("open_long", "flip_short_to_long"):
            side = "long"
        elif action in ("open_short", "flip_long_to_short"):
            side = "short"
        # An entry prices its native SL/TP off the price it is about to fill at; a position
        # already open keeps the levels anchored to its real entry.
        anchor = reference_price if action in (
            "open_long", "open_short", "flip_long_to_short", "flip_short_to_long",
        ) else entry_price
        # Profit-lock telemetry only describes a position that stays open on this tick: a close or
        # a flip has no level left to protect, and an entry has not filled yet. A scale-out keeps
        # the runner open, so it reports the stop that guards the runner *after* the partial.
        stays_open = action in ("hold", "scale_out_long", "scale_out_short")
        forced = be_forced or (moves_stop and action in ("scale_out_long", "scale_out_short"))
        be_px = adv_px = None
        if stays_open and current_side is not None and entry_price:
            be_px = _breakeven_level(
                entry_price, watermark or entry_price, config.breakeven_trigger_pct or 0.0,
                float(config.breakeven_offset_pct or 0.0), current_side, force_armed=forced,
            )
            adv_px, _reason = _adverse_level(
                config, current_side, entry_price, watermark or entry_price, atr_now,
                _leverage(config.leverage), be_forced=forced,
            )
        coin = getattr(config, "coin", "BTC")
        ref_px = round_price(reference_price, coin)
        size_pct = None
        if action in ("open_long", "open_short", "flip_long_to_short", "flip_short_to_long"):
            size_pct = round(effective_size_pct(config, side, reference_price, closed_df, atr_now), 4)
        return LiveSignalDecision(
            action=action,
            reason=reason,
            closed_candle_ms=last_closed_ms,
            reference_price=ref_px if ref_px is not None else round(reference_price, 2),
            stop_loss_price=stop_loss_price(config, side, anchor, atr_now=atr_now) if side and anchor else None,
            take_profit_price=take_profit_price(config, side, anchor, atr_now=atr_now) if side and anchor else None,
            updated_watermark=watermark,
            breakeven_stop_price=round_price(be_px, coin) if be_px is not None else None,
            breakeven_armed=be_px is not None,
            effective_stop_price=round_price(adv_px, coin) if adv_px is not None else None,
            indicators_snapshot=_snapshot(closed_df, last, coin=coin),
            active_entry_sides=active_entry_sides,
            remaining_reset_sides=remaining_reset_sides,
            effective_size_pct=size_pct,
            partial_tp_price=(round_price(ptp_level, coin) if ptp_level is not None
                              and stays_open else None),
            partial_tp_taken=ptp_taken,
            consecutive_losses=max(int(consecutive_losses or 0), 0),
            loss_pause_active=pause_left > 0,
            loss_pause_remaining_candles=pause_left,
        )

    # Protective exits (and emergency news-shock exits) run on every tick, idempotent or not.
    protective = None
    if current_side is not None and entry_price:
        protective = protective_exit_reason(
            config, current_side, entry_price, watermark or entry_price, reference_price, atr_now,
            be_forced=be_forced,
        )
        if protective is None and news_exit_score > 0.0:
            c_sent = float(closed_df["news_sentiment"].iloc[last]) if "news_sentiment" in closed_df.columns else 0.0
            c_shock = float(closed_df["news_shock"].iloc[last]) if "news_shock" in closed_df.columns else 0.0
            c_sent = c_sent if math.isfinite(c_sent) else 0.0
            c_shock = c_shock if math.isfinite(c_shock) else 0.0
            live_items = list(closed_df.attrs.get("news_items") or [])
            l_sent, _l_vol, l_shock = compute_news_metrics_at(
                live_items, now_ms, getattr(config, "coin", "BTC"),
            ) if live_items else (0.0, 0.0, 0.0)
            if current_side == "long" and min(c_sent, c_shock, l_sent, l_shock) <= -news_exit_score:
                protective = "news_shock"
            elif current_side == "short" and max(c_sent, c_shock, l_sent, l_shock) >= news_exit_score:
                protective = "news_shock"

    # Partial take profit (engine v7): judged on the live price on every tick, exactly like a stop,
    # but only while nothing closes the whole position on this tick — a full exit takes it all.
    partial_hit = protective is None and ptp_level is not None and (
        reference_price >= ptp_level if current_side == "long" else reference_price <= ptp_level
    )
    scale_out: LiveAction = "scale_out_long" if current_side == "long" else "scale_out_short"

    already_evaluated = last_candle_ms is not None and last_closed_ms <= int(last_candle_ms)
    if already_evaluated:
        if protective:
            return decide("close_long" if current_side == "long" else "close_short", protective)
        if partial_hit:
            return decide(scale_out, "partial_tp")
        return decide("hold", "already_evaluated")

    verdict = _run_state_machine(closed_df, config, current_side)
    direction = _direction(config.direction)

    # News Reactor entry guardrails mirror the backtester's zero-lookahead gate on closed candles.
    news_sent_val = (
        float(closed_df["news_sentiment"].iloc[last])
        if "news_sentiment" in closed_df.columns else math.nan
    )
    long_news_ok = (
        news_block_long_below is None
        or not math.isfinite(news_sent_val)
        or news_sent_val >= news_block_long_below
    )
    short_news_ok = (
        news_block_short_above is None
        or not math.isfinite(news_sent_val)
        or news_sent_val <= news_block_short_above
    )

    if current_side is None:
        long_raw = verdict.entry["long"] and verdict.gate["long"]
        short_raw = verdict.entry["short"] and verdict.gate["short"]
        active_sides = tuple(
            side for side, active in (("long", long_raw), ("short", short_raw)) if active
        )
        # On a fresh launch (no candle evaluated yet), never enter on the stale candle that closed
        # before the bot started; record any already-active sides so they must reset before firing.
        if wait_for_fresh_signal and last_candle_ms is None:
            return decide(
                "hold",
                "waiting_for_next_signal",
                active_entry_sides=active_sides,
                remaining_reset_sides=active_sides,
            )
        awaiting = frozenset(awaiting_reset_sides or ())
        remaining_reset = tuple(
            side for side in ("long", "short")
            if side in awaiting and (long_raw if side == "long" else short_raw)
        )
        if pause_left > 0:
            # Engine v7 loss-streak pause, checked before the cooldown as ``can_open`` does.
            return decide(
                "hold",
                f"loss_pause ({pause_left} candle{'s' if pause_left != 1 else ''} left)",
                active_entry_sides=active_sides,
                remaining_reset_sides=remaining_reset,
            )
        if cooldown > 0 and last_exit_candle_ms is not None:
            # ``backtester.can_open``: ``i - last_exit_index > cooldown``, so the exit candle
            # itself counts as elapsed 0 and the gate opens on elapsed == cooldown + 1.
            elapsed = (last_closed_ms - int(last_exit_candle_ms)) // tf_ms
            if elapsed <= cooldown:
                remaining = cooldown - elapsed + 1
                return decide(
                    "hold",
                    f"cooldown ({remaining} candle{'s' if remaining != 1 else ''} left)",
                    active_entry_sides=active_sides,
                    remaining_reset_sides=remaining_reset,
                )
        long_suppressed = long_raw and "long" in awaiting
        short_suppressed = short_raw and "short" in awaiting
        long_fired = long_raw and not long_suppressed and long_news_ok
        short_fired = short_raw and not short_suppressed and short_news_ok
        if long_fired:
            # Both sides on one candle resolves to long, deterministically, as in the backtester.
            return decide("open_long", "buy_rule", active_entry_sides=active_sides)
        if short_fired:
            return decide("open_short", "short_rule", active_entry_sides=active_sides)
        if long_suppressed or short_suppressed:
            return decide(
                "hold",
                "waiting_for_next_signal",
                active_entry_sides=active_sides,
                remaining_reset_sides=remaining_reset,
            )
        if long_raw and not long_news_ok:
            return decide(
                "hold", "news_guard_long",
                active_entry_sides=active_sides, remaining_reset_sides=remaining_reset,
            )
        if short_raw and not short_news_ok:
            return decide(
                "hold", "news_guard_short",
                active_entry_sides=active_sides, remaining_reset_sides=remaining_reset,
            )
        return decide(
            "hold", "no_signal",
            active_entry_sides=active_sides, remaining_reset_sides=remaining_reset,
        )

    if protective:
        return decide("close_long" if current_side == "long" else "close_short", protective)

    opposite = "short" if current_side == "long" else "long"
    exit_reason = "sell_rule" if current_side == "long" else "cover_rule"
    entry_reason = "short_rule" if opposite == "short" else "buy_rule"
    flip_action: LiveAction = "flip_long_to_short" if current_side == "long" else "flip_short_to_long"
    close_action: LiveAction = "close_long" if current_side == "long" else "close_short"

    # Reversals need both sides live at once, exactly like ``direction == "both"`` in a backtest.
    opp_news_ok = long_news_ok if opposite == "long" else short_news_ok
    flip_fired = (
        direction == "both" and verdict.entry[opposite] and verdict.gate[opposite] and opp_news_ok
    )
    # ``close_position`` sets ``last_exit_index = i``, so on the exit candle itself ``can_open(i)``
    # is ``i - i > cooldown`` — false for any cooldown at all. A reversal therefore only exists
    # when the strategy has no cooldown; otherwise the position merely closes and the flat branch
    # above serves out the wait. At ``cooldown == 0`` this is the previous behaviour exactly.
    # A loss-streak pause already running (a venue position adopted mid-pause) gates it the same
    # way; a pause the close leg itself triggers is caught by the runner, which knows the P&L.
    reverse_ok = cooldown == 0 and pause_left == 0
    can_flip = flip_fired and reverse_ok
    if verdict.exit[current_side]:
        return decide(flip_action if can_flip else close_action, exit_reason)
    # Time stop: exit at candle close once the position has been held for ``time_stop_candles`` bars.
    time_stop = max(int(getattr(config, "time_stop_candles", 0) or 0), 0)
    if time_stop > 0 and entry_time_ms is not None:
        entry_bar_ms = candle_open_ms(entry_time_ms, config.timeframe)
        bars_held = (last_closed_ms - entry_bar_ms) // tf_ms
        if bars_held >= time_stop:
            return decide(flip_action if can_flip else close_action, "time_stop")
    if flip_fired and not verdict.has_exit_rules[current_side]:
        # With no exit rules of its own, the opposite entry signal *is* this side's exit — the
        # cooldown gates the reversal into the opposite side, never the exit.
        return decide(flip_action if reverse_ok else close_action, entry_reason)
    if partial_hit:
        return decide(scale_out, "partial_tp")
    return decide("hold", "no_signal")
