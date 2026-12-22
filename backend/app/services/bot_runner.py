"""Background bot runner: one poll loop, one lock per bot, no double orders.

The runner is a singleton owned by the FastAPI ``lifespan`` in :mod:`app.main`. Every poll cycle it
ticks each ``running`` bot inside its own ``try/except``, so one failing bot can never take the
others down, and inside a per-bot ``asyncio.Lock``, so the poll loop, a manual ``POST /tick`` and an
emergency ``POST /flatten`` can never act on the same bot at the same time.

A tick, in order:

1. **Reconcile** — for testnet/mainnet, compare the stored position against ``user_state``. A
   position closed by hand or by an exchange-side stop is adopted into local state and logged.
2. **Circuit breaker** — reset ``daily_pnl_usd`` at the UTC day boundary, then flatten and pause
   the bot if realised + unrealised loss breaches ``max_daily_loss_pct``.
3. **Evaluate** — fetch candles, run :func:`evaluate_live_signal` (closed candles only).
4. **Execute** — place the order, record ``bot_orders`` + ``bot_events``, persist the new state
   (including ``last_candle_ms``, which makes a candle fire at most once even across restarts).
5. **Back off** — after ``MAX_CONSECUTIVE_ERRORS`` failures in a row the bot goes to ``error`` and
   stops being polled, instead of retrying an order forever.

The per-tick work is blocking (HTTP to the venue, pandas, SQLite), so it runs in a worker thread via
``asyncio.to_thread`` and the whole tick body is a plain synchronous function — which is also what
the tests drive directly.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.config import settings
from app.models import StrategyConfigInput
from app.services.bot_crypto import WalletCredentials, env_wallet, vault_wallet
from app.services.bot_store import BotStore, get_store, now_iso
from app.services.data_fetcher import (
    UNIT_MS,
    WEEK_ORIGIN_MS,
    get_btc_data,
    parse_timeframe,
    timeframe_ms,
)
from app.services.hyperliquid_client import (
    AccountSnapshot,
    ExecutionBroker,
    HyperliquidBroker,
    OrderExecutionResult,
    PaperBroker,
    PositionSnapshot,
    capped_leverage,
    liquidation_price,
)
from app.services.live_signals import (
    LiveSignalDecision,
    evaluate_live_signal,
    required_warmup_candles,
    stop_loss_price,
    take_profit_price,
)

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_ERRORS = 3   # then the bot parks in "error" instead of retrying forever
SIZE_EPSILON = 1e-8          # BTC size difference that still counts as "the same position"
LIVE_MODES = ("testnet", "mainnet")
ACTIVE_STATUSES = ("running", "paused", "error")


class BotNotFound(LookupError):
    """No bot with that id."""


class BotConfigError(RuntimeError):
    """The bot cannot trade as configured (no wallet, unusable strategy config, ...)."""


@dataclass
class TickOutcome:
    """Result of one evaluation cycle."""

    bot: dict
    decision: LiveSignalDecision | None = None
    orders: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)

    @property
    def latest_event(self) -> dict | None:
        return self.events[-1] if self.events else None


# ── Helpers ──────────────────────────────────────────────────────────────────

def credentials_for(network: str, store: BotStore | None = None) -> WalletCredentials | None:
    """Wallet for ``network``: the environment first, then the encrypted vault."""
    creds = env_wallet(network)
    if creds is not None:
        return creds
    return vault_wallet((store or get_store()).get_wallet(network), network)


def bot_config(bot: dict) -> StrategyConfigInput:
    """Validated strategy config of a stored bot, with the bot's own leverage folded in.

    The bot record — not the saved strategy — owns the leverage a live position actually runs at,
    so every leverage-sensitive calculation downstream (the isolated liquidation level and the
    drawdown cap in :func:`~app.services.live_signals.protective_exit_reason`) has to read the
    bot's value or it would protect a position that does not exist.
    """
    try:
        cfg = StrategyConfigInput.model_validate(bot.get("config") or {})
    except Exception as exc:  # noqa: BLE001 - pydantic ValidationError and friends
        raise BotConfigError(
            f"This bot's strategy settings are no longer valid ({exc}). Recreate the bot."
        ) from None
    if bot.get("leverage") is not None:
        cfg.leverage = capped_leverage(bot["leverage"])
    return cfg


def bot_position(bot: dict) -> PositionSnapshot | None:
    """Stored position of a bot as a broker snapshot, or None when flat."""
    side = bot.get("position_side")
    size = float(bot.get("position_size_btc") or 0.0)
    if side not in ("long", "short") or size <= 0:
        return None
    return PositionSnapshot(
        side=side,
        size_btc=size,
        entry_price=float(bot.get("entry_price") or 0.0),
        leverage=capped_leverage(bot.get("leverage") or 1.0),
        liquidation_price=bot.get("liquidation_price"),
        margin_usd=float(bot.get("position_margin_usd") or 0.0),
        entry_fee_usd=float(bot.get("position_entry_fee_usd") or 0.0),
    )


def build_broker(bot: dict, store: BotStore | None = None) -> ExecutionBroker:
    """Broker for this bot's mode, wired to its persisted state."""
    mode = bot.get("mode") or "paper"
    if mode == "paper":
        return PaperBroker(
            cash_usd=float(bot.get("paper_equity_usd") or 0.0),
            position=bot_position(bot),
        )
    if mode not in LIVE_MODES:
        raise BotConfigError(f"Unknown bot mode '{mode}'")
    creds = credentials_for(mode, store)
    if creds is None:
        raise BotConfigError(
            f"No Hyperliquid {mode} API wallet is configured. Save one under /bots/wallet "
            f"(or set the HYPERLIQUID_* environment variables) before trading."
        )
    return HyperliquidBroker(
        mode,
        creds.account_address,
        creds.private_key,
        sync_native_sl_tp=bool(bot.get("sync_native_sl_tp", True)),
    )


def lookback_days(config: StrategyConfigInput) -> int:
    """History to fetch so indicators are fully warmed up at the latest closed candle."""
    amount, unit = parse_timeframe(config.timeframe)
    candle_days = amount * UNIT_MS[unit] / 86_400_000
    days = math.ceil(required_warmup_candles(config) * candle_days) + 2
    return max(1, min(days, 3650))


def _flat_position_patch() -> dict:
    return {
        "position_side": None,
        "position_size_btc": 0.0,
        "entry_price": None,
        "watermark": None,
        "position_margin_usd": 0.0,
        "position_entry_fee_usd": 0.0,
        "liquidation_price": None,
    }


def _utc_date(now_ms: int | None = None) -> str:
    when = datetime.now(timezone.utc) if now_ms is None \
        else datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
    return when.date().isoformat()


# ── Cooldown bookkeeping ─────────────────────────────────────────────────────
#
# The backtester's ``cooldown_candles`` counts *candles* since the exit, so a live bot has to know
# which candle its last position left on. Rather than add a column (and a migration for both
# SQLite and Supabase), the exit candle is written into the event that already records every
# close, and read back from the bot's recent event history.

def _candle_open_ms(ts_ms: int, timeframe: str) -> int:
    """Open of the ``timeframe`` candle containing ``ts_ms`` (weeks open on Mondays)."""
    _amount, unit = parse_timeframe(timeframe)
    tf_ms = timeframe_ms(timeframe)
    origin = WEEK_ORIGIN_MS if unit == "w" else 0
    return origin + ((int(ts_ms) - origin) // tf_ms) * tf_ms


def _parse_iso_ms(value: str | None) -> int | None:
    """Epoch ms of a stored ISO-8601 UTC timestamp, or None when it cannot be read."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        when = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp() * 1000)


def _last_exit_candle_ms(store: BotStore, bot_id: str, timeframe: str) -> int | None:
    """Candle open of this bot's most recent exit, or None when it has never closed a position.

    Newer events record ``exit_candle_ms`` explicitly; older rows (anything written before this
    existed) fall back to the candle their ``created_at`` lands in, which is the same candle for
    every close the runner itself performed.
    """
    for event in store.list_events(bot_id, limit=30):
        kind = event.get("kind")
        data = event.get("data") or {}
        is_exit = kind == "position_closed" or (
            kind == "position_reconciled" and data.get("was_side")
        )
        if not is_exit:
            continue
        recorded = data.get("exit_candle_ms")
        if isinstance(recorded, int) and not isinstance(recorded, bool):
            return int(recorded)
        ts_ms = _parse_iso_ms(event.get("created_at"))
        if ts_ms is not None:
            return _candle_open_ms(ts_ms, timeframe)
    return None


# ── One tick ─────────────────────────────────────────────────────────────────

def tick_bot_sync(bot_id: str, store: BotStore | None = None,
                  now_ms: int | None = None) -> TickOutcome:
    """Run one full evaluation cycle for a bot. Blocking; call it off the event loop."""
    store = store or get_store()
    bot = store.get_bot(bot_id)
    if bot is None:
        raise BotNotFound(f"Bot {bot_id} not found")
    try:
        return _tick(store, dict(bot), now_ms)
    except Exception as exc:
        _record_failure(store, bot, exc)
        raise


def _record_failure(store: BotStore, bot: dict, exc: BaseException) -> None:
    """Count the failure and park the bot once it keeps failing."""
    message = str(exc)[:500] or type(exc).__name__
    errors = int(bot.get("consecutive_errors") or 0) + 1
    patch = {"consecutive_errors": errors, "last_error": message,
             "last_heartbeat_at": now_iso()}
    if errors >= MAX_CONSECUTIVE_ERRORS and bot.get("status") == "running":
        patch["status"] = "error"
    try:
        store.update_bot(bot["id"], patch)
        store.add_event(
            bot["id"], "error", message, level="error",
            data={"consecutive_errors": errors, "paused": patch.get("status") == "error"},
        )
    except Exception as store_exc:  # noqa: BLE001 - never mask the original failure
        log.error("Could not record a bot failure for %s: %s", bot["id"], store_exc)


def _tick(store: BotStore, bot: dict, now_ms: int | None) -> TickOutcome:
    bot_id = bot["id"]
    config = bot_config(bot)
    broker = build_broker(bot, store)
    # One clock for the whole tick, so every candle the tick stamps agrees with every other.
    eval_now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    patch: dict = {"last_heartbeat_at": now_iso()}
    orders: list[dict] = []
    events: list[dict] = []

    def apply(**changes) -> None:
        patch.update(changes)
        bot.update(changes)

    def record_event(kind: str, message: str, level: str = "info", data: dict | None = None) -> None:
        events.append(store.add_event(bot_id, kind, message, level, data))

    def record_order(result: OrderExecutionResult, reason: str) -> None:
        orders.append(store.add_order(
            bot_id,
            mode=bot.get("mode") or "paper",
            action=result.action,
            side=result.side,
            size_btc=result.size_btc,
            price=result.avg_price,
            notional_usd=result.notional_usd,
            fee_usd=result.fee_usd,
            realized_pnl_usd=result.realized_pnl_usd,
            reason=reason,
            order_ref=result.order_ref,
            status=result.status,
            detail="; ".join(result.warnings) or None,
        ))
        for warning in result.warnings:
            record_event("order_warning", warning, level="warning")

    def close_now(reason: str, exit_candle_ms: int | None = None) -> OrderExecutionResult | None:
        """Close the open position and fold the realised P&L into the bot's running totals."""
        position = bot_position(bot)
        if position is None:
            return None
        result = broker.close_position(float(bot.get("slippage_pct") or 0.5), position)
        record_order(result, reason)
        realized = result.realized_pnl_usd
        apply(
            realized_pnl_usd=round(float(bot.get("realized_pnl_usd") or 0.0) + realized, 2),
            daily_pnl_usd=round(float(bot.get("daily_pnl_usd") or 0.0) + realized, 2),
            **_flat_position_patch(),
        )
        if result.cash_usd is not None:
            apply(paper_equity_usd=result.cash_usd)
        record_event(
            "position_closed",
            f"Closed {position.side} {position.size_btc:g} BTC at {result.avg_price:,.2f} "
            f"({reason}); realised ${realized:,.2f}",
            data={"reason": reason, "realized_pnl_usd": realized,
                  "exit_candle_ms": exit_candle_ms},
        )
        return result

    def open_now(side: str, decision: LiveSignalDecision) -> OrderExecutionResult:
        leverage = capped_leverage(bot.get("leverage") or 1.0)
        result = broker.open_position(
            side,
            margin_usd=float(bot.get("capital_usd") or 0.0),
            leverage=leverage,
            max_position_usd=float(bot.get("max_position_usd") or 0.0),
            slippage_pct=float(bot.get("slippage_pct") or 0.5),
            sl_price=decision.stop_loss_price,
            tp_price=decision.take_profit_price,
            # The decision's levels are priced off the mid; the broker re-anchors them to its real
            # average fill so the native stop risks exactly the configured percentage.
            sl_pct=config.stop_loss_pct,
            tp_pct=config.take_profit_pct,
        )
        opened = broker.position  # paper brokers know their exact margin; live ones do not
        margin = opened.margin_usd if opened is not None else result.notional_usd / leverage
        entry_fee = opened.entry_fee_usd if opened is not None else result.fee_usd
        apply(
            position_side=side,
            position_size_btc=result.size_btc,
            entry_price=result.avg_price,
            watermark=result.avg_price,
            position_margin_usd=round(margin, 2),
            position_entry_fee_usd=round(entry_fee, 4),
            liquidation_price=liquidation_price(side, result.avg_price, leverage),
        )
        if result.cash_usd is not None:
            apply(paper_equity_usd=result.cash_usd)
        record_order(result, decision.reason)
        # Log the levels that are actually armed on the venue: they hang off the fill, not off the
        # mid price the decision was priced from.
        filled_sl = stop_loss_price(config, side, result.avg_price)
        filled_tp = take_profit_price(config, side, result.avg_price)
        record_event(
            "position_opened",
            f"Opened {side} {result.size_btc:g} BTC at {result.avg_price:,.2f} ({decision.reason})",
            data={"reason": decision.reason, "notional_usd": result.notional_usd,
                  "stop_loss_price": filled_sl,
                  "take_profit_price": filled_tp},
        )
        return result

    snapshot: AccountSnapshot = broker.get_account_snapshot()

    # 1. Reconcile the venue's truth into local state before deciding anything.
    if (bot.get("mode") in LIVE_MODES):
        _reconcile(bot, snapshot, apply, record_event,
                   exit_candle_ms=_candle_open_ms(eval_now_ms, config.timeframe))

    # 2. Daily loss circuit breaker (resets at 00:00 UTC).
    today = _utc_date(now_ms)
    if bot.get("daily_pnl_date") != today:
        apply(daily_pnl_usd=0.0, daily_pnl_date=today)
    breached, loss_pct = _daily_loss_breached(bot, snapshot)
    if breached:
        close_now("circuit_breaker",
                  exit_candle_ms=_candle_open_ms(eval_now_ms, config.timeframe))
        apply(status="paused")
        record_event(
            "circuit_breaker",
            f"Daily loss {loss_pct:.2f}% reached the {bot.get('max_daily_loss_pct')}% limit; "
            f"the position was closed and the bot paused",
            level="warning",
            data={"loss_pct": round(loss_pct, 2), "limit_pct": bot.get("max_daily_loss_pct")},
        )
        apply(consecutive_errors=0, last_error=None,
              last_signal_summary=f"circuit_breaker: daily loss {loss_pct:.2f}%")
        return TickOutcome(bot=store.update_bot(bot_id, patch) or bot, orders=orders, events=events)

    # 3. Evaluate the strategy on closed candles only.
    df = get_btc_data(config.timeframe, lookback_days=lookback_days(config))
    # Only a flat bot with a cooldown needs to know when it last exited; everything else would be
    # a wasted event query on every poll.
    last_exit_candle_ms = (
        _last_exit_candle_ms(store, bot_id, config.timeframe)
        if config.cooldown_candles > 0 and not bot.get("position_side") else None
    )
    decision = evaluate_live_signal(
        df,
        config,
        bot.get("position_side"),
        bot.get("entry_price"),
        bot.get("watermark"),
        bot.get("last_candle_ms"),
        live_price=snapshot.btc_mid_price,
        now_ms=now_ms,
        last_exit_candle_ms=last_exit_candle_ms,
    )
    apply(last_signal_summary=f"{decision.action}: {decision.reason}")
    if decision.updated_watermark is not None and bot.get("position_side"):
        apply(watermark=decision.updated_watermark)
    if decision.reason != "already_evaluated":
        apply(last_candle_ms=max(int(bot.get("last_candle_ms") or 0), decision.closed_candle_ms))

    # 4. Execute.
    if decision.action == "hold":
        # One event per *candle*, not per poll: at a 15 s interval an hourly bot would otherwise
        # write 240 identical "nothing happened" rows per candle.
        if decision.reason != "already_evaluated":
            record_event("tick", f"No action ({decision.reason})",
                         data={"reason": decision.reason, "price": decision.reference_price,
                               "indicators": decision.indicators_snapshot})
    else:
        if decision.closes_position:
            # A rule exit belongs to the candle whose rules fired; a protective stop fires on the
            # live price, so it belongs to the candle that is forming right now.
            rule_exit = decision.reason in ("sell_rule", "cover_rule", "buy_rule", "short_rule")
            close_exit_candle_ms = (
                decision.closed_candle_ms if rule_exit
                else _candle_open_ms(eval_now_ms, config.timeframe)
            )
            close_now(decision.reason, exit_candle_ms=close_exit_candle_ms)
            if decision.opens_position:
                # Flush the close before submitting the reversal leg so a failure on the open
                # never leaves the DB claiming the closed position is still open.
                store.update_bot(bot_id, patch)
        if decision.opens_position:
            open_now("long" if decision.action in ("open_long", "flip_short_to_long") else "short",
                     decision)

    apply(consecutive_errors=0, last_error=None)
    return TickOutcome(bot=store.update_bot(bot_id, patch) or bot, decision=decision,
                       orders=orders, events=events)


def _reconcile(bot: dict, snapshot: AccountSnapshot, apply, record_event,
               exit_candle_ms: int | None = None) -> None:
    """Adopt the venue's position into local state (it is always the authority).

    ``exit_candle_ms`` stamps the candle an externally closed position (a native Hyperliquid stop,
    a manual close) left on, so the strategy's cooldown counts from it just like a local exit.
    """
    stored_side = bot.get("position_side")
    stored_size = float(bot.get("position_size_btc") or 0.0)
    venue = snapshot.position
    if venue is None:
        if stored_side:
            apply(**_flat_position_patch())
            record_event(
                "position_reconciled",
                "The exchange reports no BTC position: it was closed manually or by an "
                "exchange-side stop. Local state has been cleared.",
                level="warning",
                data={"was_side": stored_side, "was_size_btc": stored_size,
                      "exit_candle_ms": exit_candle_ms},
            )
        return
    if stored_side != venue.side or abs(stored_size - venue.size_btc) > SIZE_EPSILON:
        apply(
            position_side=venue.side,
            position_size_btc=venue.size_btc,
            entry_price=venue.entry_price or bot.get("entry_price"),
            watermark=bot.get("watermark") or venue.entry_price,
            position_margin_usd=venue.margin_usd,
            liquidation_price=venue.liquidation_price,
        )
        record_event(
            "position_reconciled",
            f"Adopted the exchange's BTC position: {venue.side} {venue.size_btc:g} BTC "
            f"at {venue.entry_price:,.2f}",
            level="warning",
            data={"stored_side": stored_side, "stored_size_btc": stored_size,
                  "venue_side": venue.side, "venue_size_btc": venue.size_btc},
        )


def _daily_loss_breached(bot: dict, snapshot: AccountSnapshot) -> tuple[bool, float]:
    """``(breached, loss_pct)`` for the daily loss cap, counting unrealised P&L too."""
    limit = bot.get("max_daily_loss_pct")
    capital = float(bot.get("capital_usd") or 0.0)
    if not limit or capital <= 0:
        return False, 0.0
    unrealized = snapshot.position.unrealized_pnl_usd if snapshot.position else 0.0
    total = float(bot.get("daily_pnl_usd") or 0.0) + unrealized
    loss_pct = -total / capital * 100.0
    return loss_pct >= float(limit), loss_pct


# ── Emergency controls ───────────────────────────────────────────────────────

def flatten_bot_sync(bot_id: str, store: BotStore | None = None) -> TickOutcome:
    """Close any open position, cancel resting triggers and stop the bot. Blocking."""
    store = store or get_store()
    bot = store.get_bot(bot_id)
    if bot is None:
        raise BotNotFound(f"Bot {bot_id} not found")
    bot = dict(bot)
    bot_id = bot["id"]
    patch: dict = {"status": "stopped", "last_heartbeat_at": now_iso()}
    orders: list[dict] = []
    events: list[dict] = []
    problems: list[str] = []

    position = bot_position(bot)
    is_live = (bot.get("mode") or "paper") in LIVE_MODES
    had_position = position is not None
    if position is not None or is_live:
        try:
            broker = build_broker(bot, store)
            if position is None and is_live:
                # Re-check the exchange so emergency flatten catches desynced positions or stray triggers.
                snapshot = broker.get_account_snapshot()
                position = snapshot.position
                had_position = position is not None
            if position is not None:
                result = broker.close_position(float(bot.get("slippage_pct") or 0.5), position)
                orders.append(store.add_order(
                    bot_id, mode=bot.get("mode") or "paper", action=result.action, side=result.side,
                    size_btc=result.size_btc, price=result.avg_price, notional_usd=result.notional_usd,
                    fee_usd=result.fee_usd, realized_pnl_usd=result.realized_pnl_usd,
                    reason="emergency_flatten", order_ref=result.order_ref, status=result.status,
                    detail="; ".join(result.warnings) or None,
                ))
                problems.extend(result.warnings)
                patch.update(
                    realized_pnl_usd=round(
                        float(bot.get("realized_pnl_usd") or 0.0) + result.realized_pnl_usd, 2),
                    daily_pnl_usd=round(
                        float(bot.get("daily_pnl_usd") or 0.0) + result.realized_pnl_usd, 2),
                    **_flat_position_patch(),
                )
                if result.cash_usd is not None:
                    patch["paper_equity_usd"] = result.cash_usd
            elif is_live and hasattr(broker, "cancel_btc_triggers"):
                problems.extend(broker.cancel_btc_triggers())
        except Exception as exc:  # noqa: BLE001 - stopping the bot matters more than the reason
            # Polling stops either way, but the position stays on the books so the UI keeps
            # showing it instead of pretending it is gone.
            problems.append(str(exc))
            patch["last_error"] = str(exc)[:500]

    message = "Emergency flatten: position closed and bot stopped" if had_position \
        else "Emergency flatten: no open position, bot stopped"
    if problems:
        message = f"Emergency flatten finished with problems: {'; '.join(problems)[:400]}"
    events.append(store.add_event(bot_id, "emergency_flatten", message,
                                  level="warning" if problems else "info",
                                  data={"problems": problems} if problems else None))
    patch["last_signal_summary"] = "emergency_flatten"
    return TickOutcome(bot=store.update_bot(bot_id, patch) or bot, orders=orders, events=events)


def kill_all_sync(store: BotStore | None = None) -> list[TickOutcome]:
    """Flatten and stop every bot that is active or still holding a position."""
    store = store or get_store()
    outcomes: list[TickOutcome] = []
    for bot in store.list_bots():
        if bot.get("status") in ACTIVE_STATUSES or bot.get("position_side"):
            try:
                outcomes.append(flatten_bot_sync(bot["id"], store))
            except Exception as exc:  # noqa: BLE001 - one bot must not block the kill switch
                log.error("kill-all could not flatten %s: %s", bot["id"], exc)
                store.add_event(bot["id"], "emergency_flatten",
                                f"kill-all failed: {exc}"[:500], level="error")
    return outcomes


# ── Async runner ─────────────────────────────────────────────────────────────

class BotRunner:
    """Owns the poll loop and the per-bot locks."""

    def __init__(self):
        self._task: asyncio.Task | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    def lock_for(self, bot_id: str) -> asyncio.Lock:
        lock = self._locks.get(bot_id)
        if lock is None:
            lock = self._locks[bot_id] = asyncio.Lock()
        return lock

    async def start(self) -> None:
        if self.alive:
            return
        self._task = asyncio.create_task(self._loop(), name="bot-runner")
        log.info("Bot runner started (polling every %ss)", settings.bot_poll_interval_sec)

    async def stop(self) -> None:
        """Cancel the loop and wait for it, so SIGTERM leaves nothing half-done."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("Bot runner stopped with an error: %s", exc)
        log.info("Bot runner stopped")

    async def tick_bot(self, bot_id: str) -> TickOutcome:
        async with self.lock_for(bot_id):
            return await asyncio.to_thread(tick_bot_sync, bot_id)

    async def flatten_bot(self, bot_id: str) -> TickOutcome:
        async with self.lock_for(bot_id):
            return await asyncio.to_thread(flatten_bot_sync, bot_id)

    async def kill_all(self) -> list[TickOutcome]:
        bots = await asyncio.to_thread(lambda: get_store().list_bots())
        outcomes: list[TickOutcome] = []
        for bot in bots:
            if bot.get("status") not in ACTIVE_STATUSES and not bot.get("position_side"):
                continue
            try:
                outcomes.append(await self.flatten_bot(bot["id"]))
            except Exception as exc:  # noqa: BLE001
                log.error("kill-all could not flatten %s: %s", bot["id"], exc)
        return outcomes

    async def _loop(self) -> None:
        while True:
            try:
                bots = await asyncio.to_thread(_running_bots)
                for bot in bots:
                    try:
                        await self.tick_bot(bot["id"])
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate every bot from every other
                        log.warning("Bot %s tick failed: %s", bot["id"], exc)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop itself must survive anything
                log.exception("Bot runner cycle failed")
            await asyncio.sleep(max(1, int(settings.bot_poll_interval_sec)))


def _running_bots() -> list[dict]:
    return [bot for bot in get_store().list_bots() if bot.get("status") == "running"]


_runner: BotRunner | None = None


def get_runner() -> BotRunner:
    global _runner
    if _runner is None:
        _runner = BotRunner()
    return _runner


def reset_runner() -> None:
    """Drop the singleton (used by tests)."""
    global _runner
    _runner = None
