"""Execution monitor: is this bot really trading the strategy it was created from?

A live bot can drift from its backtest in four different ways, and each one needs a different
answer, so :func:`build_bot_monitor` reports them separately:

1. **Execution** — the runner stopped polling, candles closed without being evaluated, errors are
   piling up. Read from the bot's heartbeat, ``last_candle_ms`` and its event trail.
2. **Parity** — the orders on the books disagree with what the strategy would have done. Measured
   by re-running :func:`~app.services.backtester.run_backtest` as a *shadow* over exactly the
   window the bot has been live on this network, and matching its trades against ``bot_orders``.
3. **Progress** — how close every active rule is to firing right now, and where each protective
   level sits, both priced off the live market rather than the last close.
4. **Performance** — realised/unrealised P&L, fees, slippage and the equity curve of the current
   mode only, so switching networks never mixes two ledgers.

Nothing here writes: the whole response is derived state, safe to poll from a dashboard. Every
outside dependency (the live price, Binance candles, sub-candles) is optional — when one is
unavailable the monitor degrades to what it can still compute and raises an alert saying so.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone

import numpy as np

from app.coins import get_coin_spec, round_price
from app.config import settings
from app.models import StrategyConfig
from app.models_bots import (
    BotChartCandles,
    BotChartOrderMarker,
    BotChartResponse,
    BotMonitorResponse,
    BotPerformance,
    EngineV7State,
    ExecutionHealth,
    MissedTradeRecord,
    MonitorAlert,
    MonitorEquityPoint,
    ProtectionLevels,
    RuleProgressItem,
    StrategyParity,
    StrategyProgress,
)
from app.services.backtester import (
    _CMP_TEXT,
    _PCT_LIKE,
    _PRICE_LIKE,
    _base_indicator,
    _breakeven_level,
    _fmt_metric,
    _leverage,
    _series_label,
    _trailing_level,
    run_backtest,
)
from app.services.bot_runner import (
    LIVE_MODES,
    EngineState,
    _awaiting_reset_sides,
    _last_entry_time_ms,
    _last_exit_candle_ms,
    _last_synced_sl_price,
    _parse_iso_ms,
    bot_coin,
    bot_config,
    engine_state_of,
    get_runner,
    lookback_days,
)
from app.services.bot_store import BotStore
from app.services.data_fetcher import (
    get_btc_data,
    get_chart_candles,
    get_intrabar_data,
    get_market_data,
    timeframe_ms,
)
from app.services.hyperliquid_client import (
    get_btc_mid_price,
    get_coin_mid_price,
    liquidation_price,
    signed_pnl,
)
from app.services.indicators import compute_mtf_indicators, rule_columns_for_rule, value_column
from app.services.live_signals import (
    _adverse_level,
    candle_open_ms,
    closed_candles,
    effective_size_pct,
    loss_pause_remaining,
    partial_tp_fraction,
    partial_tp_moves_stop,
    partial_tp_price,
    stop_loss_price,
    take_profit_price,
)

log = logging.getLogger(__name__)

HISTORY_SCAN = 200       # orders / events pulled per bot
DAY_MS = 86_400_000
# Indicators bounded to a percentage or a 0-100 band: their "distance" is a plain difference, not
# a relative one — 30% drawdown versus a 32% threshold is 2 points away, not 6.7% away.
_BOUNDED_INDICATORS = _PCT_LIKE | {"rsi", "stoch_k", "stoch_d", "adx", "mfi", "williams_r"}

# Rule set -> the section label the UI groups it under.
_RULE_SECTIONS = (
    ("buy", "buy_rules", ("long", "both")),
    ("filter", "filters", ("long", "both")),
    ("sell", "sell_rules", ("long", "both")),
    ("short", "short_rules", ("short", "both")),
    ("short_filter", "short_filters", ("short", "both")),
    ("cover", "cover_rules", ("short", "both")),
)


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _active_rules(config: StrategyConfig) -> list:
    """Every rule of the directions this config actually trades."""
    direction = config.direction if config.direction in ("long", "short", "both") else "long"
    rules: list = []
    for _section, attribute, directions in _RULE_SECTIONS:
        if direction in directions:
            rules += list(getattr(config, attribute) or [])
    return rules


# ── Rule progress ────────────────────────────────────────────────────────────

def _rule_label(rule) -> str:
    """Human-readable rendering, e.g. ``Price > EMA(105) (+1%)`` or ``[1D] Drawdown(120) > 30%``."""
    timeframe = getattr(rule, "timeframe", None)
    prefix = f"[{str(timeframe).upper()}] " if timeframe else ""
    lhs = _series_label(rule.indicator, rule.params)
    comparator = _CMP_TEXT.get(rule.comparator, rule.comparator)
    column = value_column(rule.value)
    if column is not None:
        rhs = _series_label(str(rule.value))
    else:
        rhs = _fmt_metric(rule.indicator, float(rule.value), threshold=True)
    delta = float(rule.delta_pct or 0.0)
    suffix = ""
    if delta and column is not None:
        sign = "-" if rule.comparator in ("<", "crosses_below") else "+"
        suffix = f" ({sign}{delta:g}%)"
    confirm = max(1, int(getattr(rule, "confirm_bars", 1) or 1))
    confirm_suffix = f" ×{confirm} bars" if confirm > 1 else ""
    return f"{prefix}{lhs} {comparator} {rhs}{suffix}{confirm_suffix}"


def _rule_progress(section: str, rule, closed_df, index: int,
                   live_price: float | None) -> RuleProgressItem:
    """One rule judged on the latest closed candle, with the live price as the price side."""
    label = _rule_label(rule)
    lhs_column, rhs_column = rule_columns_for_rule(rule)
    # A higher-timeframe rule is judged on closed higher-timeframe bars, so its price side is that
    # bar's close — substituting the live price would show a distance the rule cannot act on.
    live_ok = live_price and not getattr(rule, "timeframe", None)

    lhs = None
    if rule.indicator.lower() == "price" and live_ok:
        # The whole point of this view is live distance: a rule on price is measured against the
        # market as it stands, not against a close that may be hours old.
        lhs = float(live_price)
    elif lhs_column and closed_df is not None and lhs_column in closed_df.columns:
        lhs = _finite(closed_df[lhs_column].iloc[index])

    if value_column(rule.value) is None:
        rhs = _finite(rule.value)
    elif closed_df is not None and rhs_column in closed_df.columns:
        rhs = (float(live_price) if rhs_column == "close" and live_ok
               else _finite(closed_df[rhs_column].iloc[index]))
    else:
        rhs = None

    delta = float(rule.delta_pct or 0.0)
    effective = rhs
    if rhs is not None and delta:
        effective = rhs * (1 + delta / 100.0) if rule.comparator in (">", "crosses_above") \
            else rhs * (1 - delta / 100.0)

    base = _base_indicator(rule.indicator)
    if base in _PRICE_LIKE:
        unit = "price"
    elif base in _BOUNDED_INDICATORS:
        unit = "pct"
    else:
        unit = "number"

    distance = None
    if lhs is not None and effective is not None:
        if unit == "price" and effective != 0:
            distance = round((lhs - effective) / abs(effective) * 100.0, 3)
        else:
            distance = round(lhs - effective, 3)

    met = False
    if lhs is not None and effective is not None:
        if rule.comparator == ">":
            met = lhs > effective
        elif rule.comparator == "<":
            met = lhs < effective
        elif rule.comparator == "crosses_above":
            met = lhs >= effective
        elif rule.comparator == "crosses_below":
            met = lhs <= effective

    return RuleProgressItem(
        section=section,
        label=label,
        lhs_value=round(lhs, 4) if lhs is not None else None,
        rhs_value=round(effective, 4) if effective is not None else None,
        distance_pct=distance,
        unit=unit,
        met=bool(met),
    )


# ── Parity ───────────────────────────────────────────────────────────────────

def _executed_orders(orders: list[dict]) -> list[tuple[str, str, int | None, float]]:
    """``(action, side, created_ms, price)`` for every order that actually moved BTC."""
    out = []
    for order in orders:
        if order.get("status") == "no_position":
            continue
        if not float(order.get("size_btc") or 0.0) > 0:
            continue
        out.append((
            str(order.get("action")),
            str(order.get("side")),
            _parse_iso_ms(order.get("created_at")),
            float(order.get("price") or 0.0),
        ))
    return out


def _shadow_parity(bot: dict, config, closed_df, closed_times, window_start_ms: int | None,
                   window_orders: list[dict], tf_ms: int,
                   awaiting_reset_sides: frozenset[str] = frozenset(),
                   armed_after_ms: int | None = None) -> tuple[StrategyParity, list[MonitorAlert]]:
    """Re-run the strategy over the bot's live window and diff it against the real orders."""
    actual_side = bot.get("position_side") if bot.get("position_side") in ("long", "short") else None
    executed = _executed_orders(window_orders)
    parity = StrategyParity(
        window_start_ms=window_start_ms,
        actual_side=actual_side,
        actual_entry_price=_finite(bot.get("entry_price")),
        executed_orders=len(executed),
    )
    alerts: list[MonitorAlert] = []
    if closed_df is None or closed_times is None or len(closed_times) == 0:
        parity.in_sync = True
        parity.detail = "No market data available for a shadow comparison"
        return parity, alerts

    if awaiting_reset_sides and not executed and actual_side is None:
        parity.expected_side = None
        parity.expected_trades = 0
        parity.in_sync = True
        parity.detail = "Waiting for the pre-launch signal to reset before opening a trade"
        return parity, alerts

    start_ms = window_start_ms if window_start_ms is not None else int(closed_times[0])
    if armed_after_ms is not None:
        start_ms = max(start_ms, armed_after_ms)
    index = int(np.searchsorted(closed_times, start_ms, side="left"))
    first_order_ms = next((ts for _a, _s, ts, _p in executed if ts is not None), None)
    if first_order_ms is not None:
        # A bot that opened on an already-closed candle the instant it started must have that
        # candle inside the shadow window, or its very first entry looks like a phantom order. The
        # order is placed in the candle *after* the one whose rules fired, so step back to the last
        # closed candle at or before it.
        order_index = int(np.searchsorted(
            closed_times, candle_open_ms(first_order_ms, config.timeframe), side="right")) - 1
        index = min(index, max(0, order_index))
    index = max(0, min(index, len(closed_times)))

    parity.window_candles = len(closed_times) - index
    if parity.window_candles < 1:
        # The bot started inside the candle that is still forming: there is nothing it could have
        # acted on yet, so being flat is the only state in sync with the strategy.
        parity.expected_side = None
        parity.expected_trades = 0
        parity.in_sync = actual_side is None
        parity.detail = "No closed candles since this bot started on this network"
        return parity, alerts

    shadow_config = config.model_copy(deep=True)
    shadow_config.initial_balance = max(float(bot.get("capital_usd") or 0.0), 1.0)
    frame = closed_df.iloc[index:].reset_index(drop=True)
    coin = bot_coin(bot)
    intrabar = None
    try:
        if coin == "BTC":
            intrabar = get_intrabar_data(
                config.timeframe, int(closed_times[index]), int(closed_times[-1]) + tf_ms - 1)
        else:
            intrabar = get_intrabar_data(
                config.timeframe, int(closed_times[index]), int(closed_times[-1]) + tf_ms - 1,
                coin=coin)
    except Exception as exc:  # noqa: BLE001 - sub-candles only refine timestamps
        log.debug("Monitor sub-candles unavailable: %s", exc)
    try:
        output = run_backtest(frame, shadow_config, intrabar=intrabar)
    except Exception as exc:  # noqa: BLE001 - a broken shadow must not break the monitor
        parity.detail = f"Shadow backtest unavailable: {exc}"
        return parity, alerts

    trades = list(output.result.trades)
    parity.expected_trades = len(trades)
    if trades and trades[-1].exit_reason == "end_of_data":
        # ``run_backtest`` always flattens at the end of the data, so an "end_of_data" exit is
        # really a position the strategy still holds right now.
        parity.expected_side = trades[-1].side
        parity.expected_entry_price = trades[-1].entry_price

    expected: list[tuple[str, str, int | None, float, str | None]] = []
    for trade in trades:
        # An Engine v7 partial take profit is a trade record of its own, but only its *exit* is
        # an order: its entry is the very entry its runner's record already expects.
        if trade.exit_reason != "partial_tp":
            expected.append(("open", trade.side, _parse_iso_ms(trade.entry_date),
                             trade.entry_price, trade.entry_reason))
        if trade.exit_reason != "end_of_data":
            expected.append(("close", trade.side, _parse_iso_ms(trade.exit_date),
                             trade.exit_price, trade.exit_reason))

    used: set[int] = set()
    slippages: list[float] = []

    def drift_ms(a_ms: int, when: int) -> int:
        """Distance between two executions in *candles*, not wall-clock.

        A live order is placed in the candle that follows the one whose rules fired, while the
        shadow stamps it on the firing candle itself — a whole timeframe apart by construction.
        """
        return abs(candle_open_ms(a_ms, config.timeframe) - candle_open_ms(when, config.timeframe))

    for action, side, when, price, reason in expected:
        match = None
        for position, (a_action, a_side, a_ms, _a_price) in enumerate(executed):
            if position in used or a_action != action or a_side != side or a_ms is None:
                continue
            if when is None or drift_ms(a_ms, when) > tf_ms:
                continue
            if match is None or drift_ms(a_ms, when) < drift_ms(executed[match][2], when):
                match = position
        if match is None:
            parity.missed_trades.append(MissedTradeRecord(
                timestamp=_iso(when) or "",
                action=action,  # type: ignore[arg-type]
                side=side,      # type: ignore[arg-type]
                expected_price=round_price(price, coin) or 0.0,
                reason=reason,
            ))
            continue
        used.add(match)
        parity.matched_orders += 1
        filled = executed[match][3]
        if price > 0 and filled > 0:
            slippages.append(abs(filled - price) / price * 10_000.0)
    if slippages:
        parity.avg_slippage_bps = round(sum(slippages) / len(slippages), 2)

    parity.in_sync = parity.expected_side == actual_side and not parity.missed_trades
    if bot.get("status") == "running" and parity.expected_side != actual_side:
        alerts.append(MonitorAlert(
            severity="critical",
            code="position_drift",
            title="Position does not match the strategy",
            detail=(f"The strategy expects {parity.expected_side or 'no position'} but this bot "
                    f"holds {actual_side or 'no position'}."),
        ))
    if parity.missed_trades:
        first = parity.missed_trades[0]
        alerts.append(MonitorAlert(
            severity="warning",
            code="missed_trade",
            title=f"{len(parity.missed_trades)} strategy order(s) were never executed",
            detail=(f"The strategy would have {first.action}ed {first.side} at "
                    f"{first.expected_price:,.2f}, but no matching order was recorded."),
            timestamp=first.timestamp or None,
        ))
    return parity, alerts


# ── Public API ───────────────────────────────────────────────────────────────

def build_bot_monitor(bot: dict, store: BotStore, now_ms: int | None = None,
                      fetch_live_price: bool = True) -> BotMonitorResponse:
    """Full execution / parity / progress / performance snapshot of one bot."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    bot_id = str(bot.get("id"))
    mode = str(bot.get("mode") or "paper")
    status = str(bot.get("status") or "stopped")
    checked_at = _iso(now_ms) or ""
    alerts: list[MonitorAlert] = []

    config = bot_config(bot)
    coin = bot_coin(bot)
    tf_ms = timeframe_ms(config.timeframe)
    leverage = _leverage(config.leverage)

    # -- live price (never fatal) ----------------------------------------
    btc_price: float | None = None
    if fetch_live_price:
        try:
            net = "testnet" if mode == "testnet" else "mainnet"
            raw_px = get_btc_mid_price(net) if coin == "BTC" else get_coin_mid_price(coin, net)
            btc_price = _finite(raw_px)
        except Exception as exc:  # noqa: BLE001 - a price feed hiccup degrades, never crashes
            alerts.append(MonitorAlert(
                severity="warning", code="price_unavailable",
                title=f"Live {coin} price unavailable",
                detail=f"Falling back to the last closed candle ({exc})"[:300],
            ))

    events = store.list_events(bot_id, limit=HISTORY_SCAN)
    orders = store.list_orders(bot_id, limit=HISTORY_SCAN)

    # -- the window this bot has been live on *this* network -------------
    window_start_ms = _parse_iso_ms(bot.get("created_at"))
    for event in events:  # newest first
        if event.get("kind") != "mode_switched":
            continue
        if (event.get("data") or {}).get("to_mode") != mode:
            continue
        switched_ms = _parse_iso_ms(event.get("created_at"))
        if switched_ms is not None:
            window_start_ms = switched_ms
        break

    def in_window(row: dict) -> bool:
        when = _parse_iso_ms(row.get("created_at"))
        return window_start_ms is None or when is None or when >= window_start_ms

    window_orders = sorted(
        (o for o in orders if (o.get("mode") or "paper") == mode and in_window(o)),
        key=lambda o: _parse_iso_ms(o.get("created_at")) or 0,
    )

    # -- candles & indicators (never fatal) ------------------------------
    closed_df = None
    closed_times = None
    try:
        if coin == "BTC":
            df = get_btc_data(config.timeframe, lookback_days=lookback_days(config))
        else:
            df = get_market_data(coin, config.timeframe, lookback_days=lookback_days(config))
        frame, times = closed_candles(df, config.timeframe, now_ms)
        if len(frame):
            needs_atr = bool(
                config.trailing_stop_atr
                or getattr(config, "stop_loss_atr", None)
                or getattr(config, "take_profit_atr", None)
            )
            needs_news = (
                getattr(config, "news_block_long_below", None) is not None
                or getattr(config, "news_block_short_above", None) is not None
                or bool(getattr(config, "news_emergency_exit_score", None))
            )
            extra = [f"atr_{config.trailing_stop_atr_period}"] if needs_atr else []
            if needs_news:
                extra.append("news_sentiment")
            closed_df = compute_mtf_indicators(
                frame.copy(), _active_rules(config), coin, config.timeframe, extra,
                now_ms=now_ms, exchange=getattr(config, "exchange", "binance"),
            )
            closed_times = np.asarray(times[:len(frame)])
    except Exception as exc:  # noqa: BLE001 - market outages must not blind the whole monitor
        alerts.append(MonitorAlert(
            severity="warning", code="market_data_unavailable",
            title="Market data unavailable",
            detail=f"Rule progress and strategy parity could not be computed ({exc})"[:300],
        ))

    last_index = len(closed_df) - 1 if closed_df is not None else -1
    last_close = _finite(closed_df["close"].iloc[last_index]) if last_index >= 0 else None
    current_price = btc_price or last_close
    latest_closed_candle_ms = (
        int(closed_times[-1]) if closed_times is not None and len(closed_times)
        else candle_open_ms(now_ms, config.timeframe) - tf_ms
    )
    next_candle_close_ms = candle_open_ms(now_ms, config.timeframe) + tf_ms

    # -- execution health -------------------------------------------------
    position_side = bot.get("position_side") if bot.get("position_side") in ("long", "short") else None
    entry_time_ms = _last_entry_time_ms(store, bot_id) if position_side else None
    native_sl_price = (
        _last_synced_sl_price(store, bot_id, entry_time_ms)
        if position_side and mode in LIVE_MODES else None
    )

    heartbeat_ms = _parse_iso_ms(bot.get("last_heartbeat_at"))
    heartbeat_age_sec = max(0, (now_ms - heartbeat_ms) // 1000) if heartbeat_ms is not None else None
    last_candle_ms = int(bot["last_candle_ms"]) if bot.get("last_candle_ms") else None
    candle_lag_count = 0
    if last_candle_ms is not None and latest_closed_candle_ms > last_candle_ms:
        candle_lag_count = max(0, (latest_closed_candle_ms - last_candle_ms) // tf_ms)

    poll_interval_sec = max(1, int(settings.bot_poll_interval_sec))
    day_ago = now_ms - DAY_MS

    def recent(row: dict) -> bool:
        when = _parse_iso_ms(row.get("created_at"))
        return when is None or when >= day_ago

    execution = ExecutionHealth(
        runner_alive=get_runner().alive,
        heartbeat_age_sec=int(heartbeat_age_sec) if heartbeat_age_sec is not None else None,
        poll_interval_sec=poll_interval_sec,
        last_candle_ms=last_candle_ms,
        latest_closed_candle_ms=latest_closed_candle_ms,
        next_candle_close_ms=next_candle_close_ms,
        candle_lag_count=int(candle_lag_count),
        missed_candles_logged=sum(
            1 for e in events if e.get("kind") == "missed_candle" and in_window(e)),
        error_events_24h=sum(1 for e in events if e.get("level") == "error" and recent(e)),
        warning_events_24h=sum(1 for e in events if e.get("level") == "warning" and recent(e)),
        reconciliations_count=sum(
            1 for e in events if e.get("kind") == "position_reconciled" and in_window(e)),
        consecutive_errors=int(bot.get("consecutive_errors") or 0),
        native_sl_synced_price=native_sl_price,
    )

    if status == "error":
        alerts.append(MonitorAlert(
            severity="critical", code="bot_error", title="The bot parked itself in error",
            detail=str(bot.get("last_error") or "Too many consecutive failures")[:300],
        ))
    elif status == "paused":
        alerts.append(MonitorAlert(
            severity="warning", code="bot_paused", title="The bot is paused",
            detail="A circuit breaker paused this bot; it is not evaluating candles.",
        ))
    elif status == "running" and (int(bot.get("consecutive_errors") or 0) > 0
                                  or bool(bot.get("last_error"))):
        # A rejected order leaves the bot *running* with its error still on the record. Without
        # this the card would show a green "Synced ✓" badge straight above a red error box.
        alerts.append(MonitorAlert(
            severity="warning", code="execution_error", title="Recent execution error",
            detail=str(bot.get("last_error") or "A recent tick failed")[:300],
        ))
    if status == "running" and settings.bot_runner_enabled and not execution.runner_alive:
        alerts.append(MonitorAlert(
            severity="critical", code="runner_stopped", title="The poll loop is not running",
            detail="The bot is marked running but the background runner is not alive.",
        ))
    if status == "running" and heartbeat_age_sec is not None:
        if heartbeat_age_sec > poll_interval_sec * 20:
            alerts.append(MonitorAlert(
                severity="critical", code="stale_heartbeat", title="No heartbeat for a long time",
                detail=f"The last tick was {int(heartbeat_age_sec)}s ago, far beyond the "
                       f"{poll_interval_sec}s poll interval.",
                timestamp=bot.get("last_heartbeat_at"),
            ))
        elif heartbeat_age_sec > max(poll_interval_sec * 4, 120):
            alerts.append(MonitorAlert(
                severity="warning", code="stale_heartbeat", title="Heartbeat is late",
                detail=f"The last tick was {int(heartbeat_age_sec)}s ago "
                       f"(poll interval {poll_interval_sec}s).",
                timestamp=bot.get("last_heartbeat_at"),
            ))
    if candle_lag_count >= 1:
        alerts.append(MonitorAlert(
            severity="critical" if candle_lag_count >= 2 else "warning",
            code="candle_lag", title=f"{candle_lag_count} closed candle(s) behind",
            detail=f"The latest closed {config.timeframe} candle has not been evaluated yet.",
        ))
    if execution.missed_candles_logged:
        alerts.append(MonitorAlert(
            severity="warning", code="missed_candle",
            title=f"{execution.missed_candles_logged} missed-candle event(s) logged",
            detail="Closed candles elapsed without this bot evaluating them; their signals are gone.",
        ))

    # -- parity ------------------------------------------------------------
    awaiting_reset = _awaiting_reset_sides(store, bot_id) if position_side is None else frozenset()
    armed_after_ms = None
    for event in events:
        if not in_window(event):
            break
        kind = event.get("kind")
        if kind in ("signal_reset", "launch_armed"):
            closed_ms = (event.get("data") or {}).get("closed_candle_ms")
            if isinstance(closed_ms, int) and not isinstance(closed_ms, bool):
                armed_after_ms = int(closed_ms) + tf_ms
            break
    parity, parity_alerts = _shadow_parity(
        bot, config, closed_df, closed_times, window_start_ms, window_orders, tf_ms,
        awaiting_reset_sides=awaiting_reset,
        armed_after_ms=armed_after_ms,
    )
    alerts.extend(parity_alerts)

    # -- progress ----------------------------------------------------------
    entry_price = _finite(bot.get("entry_price"))
    size_btc = float(bot.get("position_size_btc") or 0.0)
    watermark = _finite(bot.get("watermark")) or entry_price
    unrealized_pnl_usd = 0.0
    unrealized_pnl_pct = 0.0
    if position_side and entry_price and size_btc > 0 and current_price:
        unrealized_pnl_usd = round(
            signed_pnl(position_side, entry_price, current_price, size_btc), 2)
        margin = float(bot.get("position_margin_usd") or 0.0) or (size_btc * entry_price / leverage)
        if margin > 0:
            unrealized_pnl_pct = round(unrealized_pnl_usd / margin * 100.0, 2)

    cooldown_total = max(int(config.cooldown_candles or 0), 0)
    cooldown_remaining = 0
    if cooldown_total > 0 and position_side is None:
        last_exit_ms = _last_exit_candle_ms(store, bot_id, config.timeframe)
        if last_exit_ms is not None:
            elapsed = (latest_closed_candle_ms - last_exit_ms) // tf_ms
            if 0 <= elapsed <= cooldown_total:
                cooldown_remaining = cooldown_total - int(elapsed) + 1

    rules: list[RuleProgressItem] = []
    if closed_df is not None and last_index >= 0:
        direction = config.direction if config.direction in ("long", "short", "both") else "long"
        for section, attribute, directions in _RULE_SECTIONS:
            if direction not in directions:
                continue
            for rule in getattr(config, attribute) or []:
                rules.append(_rule_progress(section, rule, closed_df, last_index, current_price))

    engine_state = engine_state_of(bot)
    protection = _protection_levels(
        config, bot, position_side, entry_price, watermark, current_price, closed_df, last_index,
        leverage, native_sl_price, coin=coin, engine=engine_state,
    )
    engine = _engine_snapshot(config, bot, engine_state, position_side, current_price, closed_df,
                              last_index, latest_closed_candle_ms, tf_ms, coin)
    if engine.loss_pause_active and position_side is None:
        alerts.append(MonitorAlert(
            severity="info", code="loss_pause",
            title=f"Loss-streak pause: {engine.loss_pause_remaining_candles} candle(s) left",
            detail=(f"{engine.max_consecutive_losses_pause} losing positions in a row paused new "
                    f"entries for {engine.loss_pause_candles} {config.timeframe} candles; exits "
                    f"and protective stops keep running."),
        ))
    progress = StrategyProgress(
        coin=coin,
        btc_price=round_price(current_price, coin) if current_price else None,
        position_side=position_side,
        entry_price=entry_price,
        watermark=watermark if position_side else None,
        unrealized_pnl_usd=unrealized_pnl_usd,
        unrealized_pnl_pct=unrealized_pnl_pct,
        cooldown_remaining_candles=cooldown_remaining,
        cooldown_total_candles=cooldown_total,
        rules=rules,
        protection=protection,
    )

    # -- performance -------------------------------------------------------
    performance = _performance(bot, window_orders, window_start_ms, checked_at,
                               unrealized_pnl_usd, parity.avg_slippage_bps)

    severities = {alert.severity for alert in alerts}
    health = "critical" if "critical" in severities else (
        "warning" if "warning" in severities else "healthy")
    return BotMonitorResponse(
        bot_id=bot_id,
        coin=coin,
        mode=mode,
        status=status,
        checked_at=checked_at,
        health=health,  # type: ignore[arg-type]
        alerts=alerts,
        execution=execution,
        parity=parity,
        progress=progress,
        performance=performance,
        engine=engine,
    )


def _protection_levels(config, bot: dict, side: str | None, entry_price: float | None,
                       watermark: float | None, current_price: float | None,
                       closed_df, last_index: int, leverage: float,
                       native_sl_price: float | None, coin: str = "BTC",
                       engine: EngineState | None = None) -> ProtectionLevels:
    """Every level that can close the open position, priced off the live market.

    ``engine`` carries the Engine v7 state: a partial take profit already taken with
    ``partial_tp_move_sl_to_be`` keeps the runner's breakeven stop armed whatever the trigger.
    """
    levels = ProtectionLevels(
        entry_price=entry_price,
        current_price=round_price(current_price, coin) if current_price else None,
        watermark=watermark if side else None,
        native_sl_synced_price=native_sl_price,
        liquidation_price=_finite(bot.get("liquidation_price")),
    )
    if not (side and entry_price and entry_price > 0):
        return levels

    atr_now = None
    needs_atr = bool(
        config.trailing_stop_atr
        or getattr(config, "stop_loss_atr", None)
        or getattr(config, "take_profit_atr", None)
    )
    if needs_atr and closed_df is not None and last_index >= 0:
        column = f"atr_{config.trailing_stop_atr_period}"
        if column in closed_df.columns:
            atr_now = _finite(closed_df[column].iloc[last_index])

    mark = watermark if watermark is not None else entry_price
    # The watermark is a persisted extreme, but a live price beyond it is already real.
    if current_price:
        mark = max(mark, current_price) if side == "long" else min(mark, current_price)

    sign = 1.0 if side == "long" else -1.0
    trigger_pct = float(config.breakeven_trigger_pct or 0.0)
    offset_pct = float(config.breakeven_offset_pct or 0.0)
    taken = bool(engine is not None and engine.partial_tp_taken)
    be_forced = taken and partial_tp_moves_stop(config)
    armed_level = _breakeven_level(entry_price, mark, trigger_pct, offset_pct, side,
                                   force_armed=be_forced)
    effective, _reason = _adverse_level(config, side, entry_price, mark, atr_now, leverage,
                                        be_forced=be_forced)

    levels.watermark = _round(mark, coin)
    if not taken:
        levels.partial_tp_price = _round(
            partial_tp_price(config, side, entry_price, atr_now=atr_now), coin)
    levels.stop_loss_price = _round(stop_loss_price(config, side, entry_price, atr_now=atr_now), coin)
    levels.take_profit_price = _round(take_profit_price(config, side, entry_price, atr_now=atr_now), coin)
    levels.trailing_stop_price = _round(_trailing_level(
        mark, atr_now, config.trailing_stop_atr or 0.0, config.trailing_stop_pct or 0.0, side), coin)
    levels.liquidation_price = levels.liquidation_price or _round(
        liquidation_price(side, entry_price, leverage), coin)
    levels.effective_stop_price = _round(effective, coin)
    if trigger_pct > 0:
        levels.breakeven_trigger_price = _round(entry_price * (1.0 + sign * trigger_pct / 100.0), coin)
        levels.breakeven_lock_price = _round(entry_price * (1.0 + sign * offset_pct / 100.0), coin)
        levels.breakeven_armed = armed_level is not None
        # How far the trade has travelled towards arming the lock, as 0-100%.
        moved_pct = (mark / entry_price - 1.0) * 100.0 * sign
        levels.breakeven_progress_pct = round(
            min(100.0, max(0.0, moved_pct / trigger_pct * 100.0)), 2)
    if be_forced:
        # Armed by the partial take profit itself, not by the trigger.
        levels.breakeven_lock_price = _round(entry_price * (1.0 + sign * offset_pct / 100.0), coin)
        levels.breakeven_armed = True
        levels.breakeven_progress_pct = 100.0
    return levels


def _engine_snapshot(config, bot: dict, engine: EngineState, side: str | None,
                     current_price: float | None, closed_df, last_index: int,
                     latest_closed_candle_ms: int, tf_ms: int, coin: str) -> EngineV7State:
    """Engine v7 sizing / partial take profit / loss-pause state, for the dashboard."""
    ptp_pct = float(getattr(config, "partial_tp_pct", None) or 0.0)
    atr_now = None
    column = f"atr_{config.trailing_stop_atr_period}"
    if closed_df is not None and last_index >= 0 and column in closed_df.columns:
        atr_now = _finite(closed_df[column].iloc[last_index])
    size_pct = engine.entry_size_pct if side else None
    if side is None and current_price:
        # Flat: what the next entry would commit if it fired on the latest closed candle.
        next_side = "short" if config.direction == "short" else "long"
        try:
            size_pct = round(effective_size_pct(config, next_side, float(current_price),
                                                closed_df, atr_now), 4)
        except Exception as exc:  # noqa: BLE001 - a preview must never break the monitor
            log.debug("Monitor sizing preview unavailable: %s", exc)
    level = None
    entry = _finite(bot.get("entry_price"))
    if side and entry and not engine.partial_tp_taken:
        level = _round(partial_tp_price(config, side, entry, atr_now=atr_now), coin)
    remaining = loss_pause_remaining(engine.loss_pause_until_candle_ms, latest_closed_candle_ms,
                                     tf_ms)
    return EngineV7State(
        sizing_mode=str(getattr(config, "sizing_mode", "fixed_pct") or "fixed_pct"),
        effective_size_pct=size_pct,
        partial_tp_enabled=ptp_pct > 0,
        partial_tp_pct=ptp_pct or None,
        partial_tp_size_pct=round(partial_tp_fraction(config) * 100.0, 4) if ptp_pct > 0 else None,
        partial_tp_move_sl_to_be=partial_tp_moves_stop(config),
        partial_tp_price=level,
        partial_tp_taken=bool(side and engine.partial_tp_taken),
        position_realized_pnl_usd=round(engine.position_realized_pnl_usd, 2) if side else 0.0,
        consecutive_losses=engine.consecutive_losses,
        max_consecutive_losses_pause=max(int(config.max_consecutive_losses_pause or 0), 0),
        loss_pause_candles=max(int(config.loss_pause_candles or 0), 0),
        loss_pause_active=remaining > 0,
        loss_pause_remaining_candles=remaining,
        loss_pause_until_candle_ms=engine.loss_pause_until_candle_ms,
        loss_pauses=engine.loss_pauses,
    )


def _round(value: float | None, coin: str | None = None) -> float | None:
    return round_price(value, coin)


_PRICE_OVERLAY_PREFIXES = (
    "ema_", "sma_", "bb_upper_", "bb_middle_", "bb_lower_", "donchian_high_", "donchian_low_",
    "vwap_", "supertrend_", "keltner_upper_", "keltner_lower_",
    "ichimoku_tenkan_", "ichimoku_kijun_",
)


def _is_price_overlay(col: str) -> bool:
    base = col.split("@", 1)[0]
    return base.startswith(_PRICE_OVERLAY_PREFIXES) and not base.startswith("supertrend_dir_")


def build_bot_chart(bot: dict, store: BotStore, bars: int = 180,
                    timeframe: str | None = None,
                    now_ms: int | None = None) -> BotChartResponse:
    """Lightweight cached candle + overlay + level + order snapshot for a bot card's live chart."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    bot_id = str(bot.get("id"))
    mode = str(bot.get("mode") or "paper")
    config = bot_config(bot)
    coin = bot_coin(bot)
    spec = get_coin_spec(coin)
    px_dec = spec.price_decimals
    bars = max(30, min(int(bars), 400))
    chart_tf = (timeframe or config.timeframe).strip().lower()
    on_strategy_tf = chart_tf == config.timeframe.strip().lower()

    # Fetch candles (including the live forming bar). When on the strategy's own timeframe, pull
    # enough warmup bars so EMAs/SMAs/Bollinger bands match the bot's live indicator values.
    if on_strategy_tf:
        if coin == "BTC":
            raw_df = get_btc_data(config.timeframe, lookback_days=lookback_days(config))
        else:
            raw_df = get_market_data(coin, config.timeframe, lookback_days=lookback_days(config))
        needs_atr = bool(
            config.trailing_stop_atr
            or getattr(config, "stop_loss_atr", None)
            or getattr(config, "take_profit_atr", None)
        )
        extra = [f"atr_{config.trailing_stop_atr_period}"] if needs_atr else []
        full_df = compute_mtf_indicators(
            raw_df.copy(), _active_rules(config), coin, config.timeframe, extra,
            now_ms=now_ms, exchange=getattr(config, "exchange", "binance"),
        )
    else:
        full_df = get_chart_candles(coin, chart_tf, bars=bars)

    window_df = full_df.iloc[-bars:].reset_index(drop=True) if len(full_df) > bars else full_df.reset_index(drop=True)
    times_sec = (window_df["timestamp"].astype("int64") // 1_000_000_000).to_numpy()

    def _clean_series(arr: np.ndarray, decimals: int) -> list[float | None]:
        out: list[float | None] = []
        for val in arr:
            f = float(val)
            out.append(round(f, decimals) if math.isfinite(f) else None)
        return out

    overlays: dict[str, list[float | None]] = {}
    if on_strategy_tf:
        for col in window_df.columns:
            if _is_price_overlay(col):
                overlays[col] = _clean_series(window_df[col].to_numpy(dtype=np.float64), px_dec)

    # Protection levels anchored to the bot's current open position (if any).
    position_side = bot.get("position_side") if bot.get("position_side") in ("long", "short") else None
    entry_price = _finite(bot.get("entry_price"))
    watermark = _finite(bot.get("watermark")) or entry_price
    current_price = _finite(window_df["close"].iloc[-1]) if len(window_df) else None
    entry_time_ms = _last_entry_time_ms(store, bot_id) if position_side else None
    native_sl_price = (
        _last_synced_sl_price(store, bot_id, entry_time_ms)
        if position_side and mode in LIVE_MODES else None
    )
    levels = _protection_levels(
        config, bot, position_side, entry_price, watermark, current_price,
        full_df if on_strategy_tf else None, len(full_df) - 1 if on_strategy_tf else -1,
        _leverage(config.leverage), native_sl_price, coin=coin, engine=engine_state_of(bot),
    )

    # Recent executed orders for this mode that fall inside the visible candle range.
    first_sec = int(times_sec[0]) if len(times_sec) else 0
    raw_orders = store.list_orders(bot_id, limit=HISTORY_SCAN)
    markers: list[BotChartOrderMarker] = []
    for row in reversed(raw_orders):
        if (row.get("mode") or "paper") != mode:
            continue
        if row.get("status") == "no_position" or not float(row.get("size_btc") or 0.0) > 0:
            continue
        ts_ms = _parse_iso_ms(row.get("created_at"))
        if ts_ms is None:
            continue
        ts_sec = ts_ms // 1000
        if first_sec and ts_sec < first_sec:
            continue
        markers.append(BotChartOrderMarker(
            time=ts_sec,
            action=str(row.get("action") or "open"),
            side=str(row.get("side") or "long"),
            price=round_price(float(row.get("price") or 0.0), coin) or 0.0,
            size=float(row.get("size_btc") or 0.0),
            reason=row.get("reason"),
            realized_pnl_usd=float(row.get("realized_pnl_usd") or 0.0),
        ))

    candles = BotChartCandles(
        time=[int(t) for t in times_sec],
        open=[round(float(v), px_dec) for v in window_df["open"].to_numpy(dtype=np.float64)],
        high=[round(float(v), px_dec) for v in window_df["high"].to_numpy(dtype=np.float64)],
        low=[round(float(v), px_dec) for v in window_df["low"].to_numpy(dtype=np.float64)],
        close=[round(float(v), px_dec) for v in window_df["close"].to_numpy(dtype=np.float64)],
        volume=[round(float(v), 2) for v in window_df["volume"].to_numpy(dtype=np.float64)],
    )
    return BotChartResponse(
        bot_id=bot_id,
        coin=coin,
        timeframe=chart_tf,
        strategy_timeframe=config.timeframe,
        price_precision=px_dec,
        position_side=position_side,
        candles=candles,
        overlays=overlays,
        levels=levels,
        orders=markers,
    )


def _performance(bot: dict, window_orders: list[dict], window_start_ms: int | None,
                 checked_at: str, unrealized_pnl_usd: float,
                 avg_slippage_bps: float | None) -> BotPerformance:
    """Realised/unrealised P&L and the equity curve of the current mode's window."""
    capital = float(bot.get("capital_usd") or 0.0)
    closes = [o for o in window_orders
              if o.get("action") == "close" and o.get("status") != "no_position"]
    pnls = [float(o.get("realized_pnl_usd") or 0.0) for o in closes]
    realized = round(sum(pnls), 2)
    winning = sum(1 for p in pnls if p > 0)
    losing = sum(1 for p in pnls if p <= 0)
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = -sum(p for p in pnls if p < 0)
    total_pnl = round(realized + unrealized_pnl_usd, 2)
    equity = round(capital + realized + unrealized_pnl_usd, 2)

    points = [MonitorEquityPoint(
        timestamp=_iso(window_start_ms) or checked_at, equity=round(capital, 2))]
    running = capital
    for order, pnl in zip(closes, pnls):
        running += pnl
        points.append(MonitorEquityPoint(
            timestamp=str(order.get("created_at") or checked_at), equity=round(running, 2)))
    points.append(MonitorEquityPoint(timestamp=checked_at, equity=equity))

    peak = max(capital, 1e-9)
    max_drawdown = 0.0
    for point in points:
        peak = max(peak, point.equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - point.equity) / peak * 100.0)

    return BotPerformance(
        capital_usd=round(capital, 2),
        current_equity_usd=equity,
        realized_pnl_usd=realized,
        unrealized_pnl_usd=unrealized_pnl_usd,
        total_pnl_usd=total_pnl,
        roi_pct=round(total_pnl / capital * 100.0, 2) if capital > 0 else 0.0,
        total_orders=len(window_orders),
        closed_trades=len(closes),
        winning_trades=winning,
        losing_trades=losing,
        win_rate=round(winning / len(closes) * 100.0, 2) if closes else 0.0,
        profit_factor=round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        total_fees_usd=round(sum(float(o.get("fee_usd") or 0.0) for o in window_orders), 2),
        max_drawdown_pct=round(max_drawdown, 2),
        avg_slippage_bps=avg_slippage_bps,
        equity_curve=points,
    )
