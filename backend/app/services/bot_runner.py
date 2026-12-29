"""Background bot runner: one poll loop, one lock per bot, no double orders.

The runner is a singleton owned by the FastAPI ``lifespan`` in :mod:`app.main`. Every poll cycle it
ticks each ``running`` bot inside its own ``try/except``, so one failing bot can never take the
others down, and inside a per-bot ``asyncio.Lock``, so the poll loop, a manual ``POST /tick`` and an
emergency ``POST /flatten`` can never act on the same bot at the same time.

A tick, in order:

1. **Roll the day** — reset ``daily_pnl_usd`` at the UTC day boundary, before anything books P&L
   onto it.
2. **Reconcile** — for testnet/mainnet, compare the stored position against ``user_state``. A
   position closed by hand or by an exchange-side stop is booked as the close it was (order row,
   estimated P&L, stray triggers cancelled) and logged.
3. **Circuit breaker** — flatten and pause the bot if realised + unrealised loss breaches
   ``max_daily_loss_pct``.
4. **Evaluate** — fetch candles, run :func:`evaluate_live_signal` (closed candles only).
5. **Execute** — place the order, ratchet the native profit-lock stop, record ``bot_orders`` +
   ``bot_events``, persist the new state (including ``last_candle_ms``, which makes a candle fire
   at most once even across restarts).
6. **Back off** — after ``MAX_CONSECUTIVE_ERRORS`` failures in a row the bot goes to ``error`` and
   stops being polled, instead of retrying an order forever.

Engine v7 runs inside the same steps, its runtime state kept in the bot's ``engine_state`` (see
:class:`EngineState`): an entry commits ``decision.effective_size_pct`` of ``capital_usd`` as margin;
a ``scale_out_*`` decision closes a reduce-only slice, marks ``partial_tp_taken``, books the slice
and re-sizes the native SL/TP to the runner (moving the SL to breakeven when configured); and
every position close — rule, protective, circuit breaker or an exchange-side stop found by the
reconcile — feeds the loss streak that arms the consecutive-loss pause.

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

from app.coins import format_price_usd, normalize_coin
from app.config import settings
from app.models import StrategyConfigInput
from app.services.bot_crypto import WalletCredentials, env_wallet, vault_wallet
from app.services.bot_store import BotStore, get_store, now_iso
from app.services.data_fetcher import (
    UNIT_MS,
    get_btc_data,
    get_market_data,
    parse_timeframe,
    timeframe_ms,
)
from app.services.hyperliquid_client import (
    MIN_NOTIONAL_USD,
    TAKER_FEE_RATE,
    AccountSnapshot,
    ExecutionBroker,
    HyperliquidBroker,
    OrderExecutionResult,
    PaperBroker,
    PositionSnapshot,
    capped_leverage,
    liquidation_price,
    plan_partial_close,
    signed_pnl,
    target_notional,
)
from app.services.live_signals import (
    LiveSignalDecision,
    candle_open_ms,
    evaluate_live_signal,
    loss_pause_remaining,
    partial_tp_fraction,
    partial_tp_moves_stop,
    required_warmup_candles,
    stop_loss_price,
    take_profit_price,
)

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_ERRORS = 3   # then the bot parks in "error" instead of retrying forever
SIZE_EPSILON = 1e-8          # BTC size difference that still counts as "the same position"
LIVE_MODES = ("testnet", "mainnet")
ACTIVE_STATUSES = ("running", "paused", "error")
# How far a resting native stop may sit from the level we want before it is worth re-placing.
# Hyperliquid rounds trigger prices to 5 significant figures, so an exact match is not reachable.
SL_SYNC_EPSILON_USD = 0.5
# Live margin is clamped to this fraction of the withdrawable balance, so a few cents of fees can
# never turn a valid signal into a rejected order.
WITHDRAWABLE_MARGIN_FRACTION = 0.995
# Events scanned when reconstructing position history from the audit trail. Every scan filters on
# the kinds it reads (``BotStore.list_events(kinds=...)``), so the per-candle ``tick`` rows of a long
# flat stretch can never push the one event that matters out of the window.
EVENT_SCAN_LIMIT = 50
_EXIT_SCAN_KINDS = ("position_closed", "position_reconciled", "mode_switched")
_ENTRY_SCAN_KINDS = ("position_opened", "position_reconciled", "position_closed", "mode_switched")
_SL_SCAN_KINDS = ("native_sl_synced", "position_opened", "position_closed", "mode_switched")
_RESET_SCAN_KINDS = ("launch_armed", "signal_reset", "position_opened", "position_reconciled",
                     "mode_switched")


class BotNotFound(LookupError):
    """No bot with that id."""


class BotConfigError(RuntimeError):
    """The bot cannot trade as configured (no wallet, unusable strategy config, ...)."""


class BotConflictError(RuntimeError):
    """The request conflicts with the current state (another live bot is running, ...)."""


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


def bot_coin(bot: dict) -> str:
    """Normalised coin symbol for a bot (legacy records default to ``"BTC"``)."""
    raw = (bot.get("config") or {}).get("coin")
    try:
        return normalize_coin(raw)
    except ValueError:
        return "BTC"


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
    """Broker for this bot's mode and coin, wired to its persisted state."""
    mode = bot.get("mode") or "paper"
    coin = bot_coin(bot)
    if mode == "paper":
        return PaperBroker(
            cash_usd=float(bot.get("paper_equity_usd") or 0.0),
            position=bot_position(bot),
            coin=coin,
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
        coin=coin,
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


# ── Engine v7 runtime state ──────────────────────────────────────────────────

def _as_float(value, default: float | None = 0.0) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_candle_ms(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    return None


@dataclass
class EngineState:
    """Per-bot Engine v7 runtime state, persisted as the bot's ``engine_state`` JSON.

    Position-scoped fields describe the position held right now and are cleared whenever it
    closes: ``partial_tp_taken`` (the partial already fired, so it never fires twice and its
    breakeven stop stays armed), ``position_realized_pnl_usd`` (net, fee-inclusive P&L the partial
    exits banked — the backtester's ``partial_pnl``) and ``entry_size_pct``. Bot-scoped fields
    survive closes: the loss streak and the pause it armed. Every field is optional on read, so a
    bot stored before engine v7 simply starts from the defaults.
    """

    partial_tp_taken: bool = False
    position_realized_pnl_usd: float = 0.0
    entry_size_pct: float | None = None
    position_side: str | None = None
    position_entry_price: float | None = None
    # A partial take profit whose native SL/TP re-size the venue refused: retried every tick.
    native_resize_pending: bool = False
    consecutive_losses: int = 0
    loss_pause_until_candle_ms: int | None = None
    loss_pause_started_candle_ms: int | None = None
    loss_pauses: int = 0

    @classmethod
    def from_bot(cls, bot: dict) -> "EngineState":
        raw = bot.get("engine_state")
        raw = raw if isinstance(raw, dict) else {}
        side = raw.get("position_side")
        state = cls(
            partial_tp_taken=bool(raw.get("partial_tp_taken", False)),
            position_realized_pnl_usd=_as_float(raw.get("position_realized_pnl_usd"), 0.0),
            entry_size_pct=_as_float(raw.get("entry_size_pct"), None),
            position_side=side if side in ("long", "short") else None,
            position_entry_price=_as_float(raw.get("position_entry_price"), None),
            native_resize_pending=bool(raw.get("native_resize_pending", False)),
            consecutive_losses=max(int(_as_float(raw.get("consecutive_losses"), 0.0)), 0),
            loss_pause_until_candle_ms=_as_candle_ms(raw.get("loss_pause_until_candle_ms")),
            loss_pause_started_candle_ms=_as_candle_ms(raw.get("loss_pause_started_candle_ms")),
            loss_pauses=max(int(_as_float(raw.get("loss_pauses"), 0.0)), 0),
        )
        state.scope_to(bot)
        return state

    def describes(self, bot: dict) -> bool:
        """Whether the position-scoped fields belong to the position the bot holds right now."""
        side = bot.get("position_side")
        entry = _as_float(bot.get("entry_price"), None)
        if side not in ("long", "short") or self.position_side != side:
            return False
        if entry is None or self.position_entry_price is None:
            return False
        return math.isclose(entry, self.position_entry_price, rel_tol=1e-5, abs_tol=1e-12)

    def scope_to(self, bot: dict) -> None:
        """Forget position-scoped fields that describe a position the bot no longer holds.

        Every close the runner performs clears them itself; this catches whatever bypassed it —
        a position adopted from the venue, or a row edited by hand.
        """
        if not self.describes(bot):
            self.reset_position()

    def reset_position(self) -> None:
        self.partial_tp_taken = False
        self.position_realized_pnl_usd = 0.0
        self.entry_size_pct = None
        self.position_side = None
        self.position_entry_price = None
        self.native_resize_pending = False

    def start_position(self, side: str, entry_price: float, size_pct: float | None) -> None:
        self.reset_position()
        self.position_side = side
        self.position_entry_price = float(entry_price)
        self.entry_size_pct = size_pct

    def bind_to(self, bot: dict) -> None:
        """Claim the position-scoped fields for the position the bot holds right now.

        A position this runner did not open itself (one held since before engine v7, or adopted
        from the venue) has no owner in the state yet; without this, the next tick's
        :meth:`scope_to` would forget a partial take profit it just took and fire it again.
        """
        if self.describes(bot):
            return
        self.reset_position()
        self.position_side = bot.get("position_side")
        self.position_entry_price = _as_float(bot.get("entry_price"), None)

    def to_dict(self) -> dict:
        return {
            "partial_tp_taken": self.partial_tp_taken,
            "position_realized_pnl_usd": round(self.position_realized_pnl_usd, 4),
            "entry_size_pct": self.entry_size_pct,
            "position_side": self.position_side,
            "position_entry_price": self.position_entry_price,
            "native_resize_pending": self.native_resize_pending,
            "consecutive_losses": self.consecutive_losses,
            "loss_pause_until_candle_ms": self.loss_pause_until_candle_ms,
            "loss_pause_started_candle_ms": self.loss_pause_started_candle_ms,
            "loss_pauses": self.loss_pauses,
        }


def engine_state_of(bot: dict) -> EngineState:
    """The Engine v7 runtime state of a stored bot (defaults for a pre-v7 record)."""
    return EngineState.from_bot(bot)


def _entry_fee_excluded(bot: dict) -> bool:
    """Live brokers book realised P&L net of the exit fee only; the paper ledger nets both fees.

    The loss streak judges positions the way the backtester does — net of *both* fees — so on a
    live bot the entry fee still has to come off what the venue reported.
    """
    return (bot.get("mode") or "paper") in LIVE_MODES


# ── Cooldown bookkeeping ─────────────────────────────────────────────────────
#
# The backtester's ``cooldown_candles`` counts *candles* since the exit, so a live bot has to know
# which candle its last position left on. Rather than add a column (and a migration for both
# SQLite and Supabase), the exit candle is written into the event that already records every
# close, and read back from the bot's recent event history.

def _candle_open_ms(ts_ms: int, timeframe: str) -> int:
    """Open of the ``timeframe`` candle containing ``ts_ms`` (weeks open on Mondays)."""
    return candle_open_ms(ts_ms, timeframe)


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

    A ``mode_switched`` event ends the search: each network keeps its own trade history, so the
    flattening close that a switch performs on the *old* network must not hold the new one in
    cooldown for its first ``cooldown_candles``.
    """
    for event in store.list_events(bot_id, limit=30, kinds=_EXIT_SCAN_KINDS):
        kind = event.get("kind")
        data = event.get("data") or {}
        if kind == "mode_switched":
            return None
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


def _last_entry_time_ms(store: BotStore, bot_id: str) -> int | None:
    """When this bot's currently open position was entered, from its event trail.

    Only the position actually held counts: scanning newest-first, a close (or an external
    reconciliation that cleared a position) ends the search, because any entry older than it
    belongs to a trade that is already finished. A ``mode_switched`` event ends it too: entries
    older than it were opened on another network.
    """
    for event in store.list_events(bot_id, limit=EVENT_SCAN_LIMIT, kinds=_ENTRY_SCAN_KINDS):
        kind = event.get("kind")
        data = event.get("data") or {}
        if kind == "position_opened" or (kind == "position_reconciled" and data.get("venue_side")):
            return _parse_iso_ms(event.get("created_at"))
        if kind in ("position_closed", "mode_switched") or (
                kind == "position_reconciled" and data.get("was_side")):
            return None
    return None


def _last_synced_sl_price(store: BotStore, bot_id: str,
                          entry_time_ms: int | None) -> float | None:
    """Native stop-loss price already resting on the venue for the current position.

    Read back from the events that record every placement (``position_opened`` for the entry's own
    stop, ``native_sl_synced`` for each ratchet), so a restart keeps knowing what is armed without
    an extra column or an extra venue round-trip.

    Scanning newest-first stops at a close or a network switch: nothing placed before either is
    still resting for the position held now.
    """
    for event in store.list_events(bot_id, limit=EVENT_SCAN_LIMIT, kinds=_SL_SCAN_KINDS):
        kind = event.get("kind")
        if kind in ("position_closed", "mode_switched"):
            return None
        if kind not in ("native_sl_synced", "position_opened"):
            continue
        when = _parse_iso_ms(event.get("created_at"))
        if entry_time_ms is not None and (when is None or when < entry_time_ms):
            continue
        try:
            price = float((event.get("data") or {}).get("stop_loss_price"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(price) and price > 0:
            return price
    return None


def _awaiting_reset_sides(store: BotStore, bot_id: str) -> frozenset[str]:
    """Entry sides that were already active at launch and must reset to False before firing.

    Read back from ``launch_armed`` / ``signal_reset`` events so a bot launched mid-trend never
    jumps into an ongoing signal even across process restarts, with no extra DB column.
    """
    for event in store.list_events(bot_id, limit=EVENT_SCAN_LIMIT, kinds=_RESET_SCAN_KINDS):
        kind = event.get("kind")
        data = event.get("data") or {}
        if kind in ("launch_armed", "signal_reset"):
            sides = data.get("awaiting_reset_sides") or ()
            return frozenset(s for s in sides if s in ("long", "short"))
        if kind in ("position_opened", "mode_switched") or (
            kind == "position_reconciled" and data.get("venue_side")
        ):
            return frozenset()
    return frozenset()


def find_conflicting_live_bot(store: BotStore, mode: str | None,
                              exclude_bot_id: str | None = None,
                              coin: str | None = None) -> dict | None:
    """Another *running* bot on the same live network and coin, or None.

    Hyperliquid holds one perpetual position per asset per account, so two bots on the same
    network only conflict when they trade the *same* coin (e.g. a BTC bot and an ETH bot can run
    side by side). Paper bots share nothing and never conflict.
    """
    if mode not in LIVE_MODES:
        return None
    target_coin = normalize_coin(coin) if coin is not None else None
    for other in store.list_bots():
        if other.get("id") == exclude_bot_id:
            continue
        if other.get("status") == "running" and other.get("mode") == mode:
            if target_coin is None or bot_coin(other) == target_coin:
                return other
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
    coin = bot_coin(bot)
    broker = build_broker(bot, store)
    # One clock for the whole tick, so every candle the tick stamps agrees with every other.
    eval_now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    tf_ms = timeframe_ms(config.timeframe)
    patch: dict = {"last_heartbeat_at": now_iso()}
    orders: list[dict] = []
    events: list[dict] = []
    live = bot.get("mode") in LIVE_MODES
    # Engine v7 runtime state: loaded once, mutated in place, written back only when it changed
    # (on Supabase without migration 004 every write is an event, so a quiet tick writes none).
    state = engine_state_of(bot)
    saved_state = state.to_dict()

    def apply(**changes) -> None:
        patch.update(changes)
        bot.update(changes)

    def save_state() -> None:
        nonlocal saved_state
        current = state.to_dict()
        if current != saved_state:
            apply(engine_state=current)
            saved_state = current

    def book_position_close(close_pnl_usd: float, exit_candle_ms: int | None,
                            reason: str) -> dict:
        """Feed one finished position into the loss streak; may arm the loss-streak pause.

        ``close_pnl_usd`` is the realised P&L as the broker booked it; the verdict is on the whole
        position, net of both fees, partial exits included — a runner stopped at breakeven after a
        partial take profit banked its gain is a winner, as in the backtester.
        """
        net = float(close_pnl_usd or 0.0) + state.position_realized_pnl_usd
        if _entry_fee_excluded(bot):
            net -= float(bot.get("position_entry_fee_usd") or 0.0)
        pause_after = max(int(getattr(config, "max_consecutive_losses_pause", 0) or 0), 0)
        pause_candles = max(int(getattr(config, "loss_pause_candles", 0) or 0), 0)
        losing = round(net, 2) < 0
        state.consecutive_losses = state.consecutive_losses + 1 if losing else 0
        verdict = {"position_net_pnl_usd": round(net, 2), "losing": losing,
                   "consecutive_losses": state.consecutive_losses, "loss_pause_triggered": False}
        if losing and pause_after > 0 and pause_candles > 0 \
                and state.consecutive_losses >= pause_after:
            exit_ms = exit_candle_ms if exit_candle_ms is not None \
                else _candle_open_ms(eval_now_ms, config.timeframe)
            until = int(exit_ms) + pause_candles * tf_ms
            streak = state.consecutive_losses
            state.loss_pause_started_candle_ms = int(exit_ms)
            state.loss_pause_until_candle_ms = until
            state.loss_pauses += 1
            state.consecutive_losses = 0  # the pause serves the streak; trading resumes fresh
            verdict.update(loss_pause_triggered=True, consecutive_losses=0)
            pending_pause_events.append((
                f"Loss-streak pause: {streak} losing position{'s' if streak != 1 else ''} in a row "
                f"(last: {reason}, ${net:,.2f}); no new entries for {pause_candles} "
                f"{config.timeframe} candle{'s' if pause_candles != 1 else ''}. Exits and "
                f"protective stops keep running.",
                {"losing_streak": streak, "limit": pause_after,
                 "pause_candles": pause_candles, "exit_candle_ms": int(exit_ms),
                 "loss_pause_until_candle_ms": until, "last_reason": reason,
                 "position_net_pnl_usd": round(net, 2), "loss_pauses": state.loss_pauses},
            ))
        state.reset_position()
        save_state()
        return verdict

    pending_pause_events: list[tuple[str, dict]] = []

    def announce_loss_pause() -> None:
        """Log a pause the last close armed, *after* the close event that caused it."""
        while pending_pause_events:
            message, data = pending_pause_events.pop(0)
            record_event("loss_pause", message, level="warning", data=data)

    def record_event(kind: str, message: str, level: str = "info", data: dict | None = None) -> None:
        events.append(store.add_event(bot_id, kind, message, level, data))

    def record_order_row(**fields) -> dict:
        row = store.add_order(bot_id, **fields)
        orders.append(row)
        return row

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

    def close_now(reason: str, exit_candle_ms: int | None = None,
                  note: str | None = None) -> OrderExecutionResult | None:
        """Close the open position and fold the realised P&L into the bot's running totals."""
        position = bot_position(bot)
        if position is None:
            return None
        result = broker.close_position(float(bot.get("slippage_pct") or 0.5), position)
        if note:
            result.warnings.insert(0, note)
        record_order(result, reason)
        realized = result.realized_pnl_usd
        partial_banked = round(state.position_realized_pnl_usd, 2)
        partial_taken = state.partial_tp_taken
        if result.status == "no_position":
            # The venue was already flat, so this close says nothing about how the position did:
            # it must not move the loss streak either way.
            verdict: dict = {}
            state.reset_position()
            save_state()
        else:
            # Judged before the flat patch clears the entry fee the live verdict still needs.
            verdict = book_position_close(realized, exit_candle_ms, reason)
        apply(
            realized_pnl_usd=round(float(bot.get("realized_pnl_usd") or 0.0) + realized, 2),
            daily_pnl_usd=round(float(bot.get("daily_pnl_usd") or 0.0) + realized, 2),
            **_flat_position_patch(),
        )
        if result.cash_usd is not None:
            apply(paper_equity_usd=result.cash_usd)
        record_event(
            "position_closed",
            f"Closed {position.side} {position.size_btc:g} {coin} at {format_price_usd(result.avg_price)} "
            f"({reason}); realised ${realized:,.2f}",
            data={"reason": reason, "realized_pnl_usd": realized,
                  "exit_candle_ms": exit_candle_ms, "coin": coin,
                  "partial_tp_taken": partial_taken, "partial_realized_pnl_usd": partial_banked,
                  **verdict},
        )
        announce_loss_pause()
        return result

    def open_now(side: str, decision: LiveSignalDecision) -> OrderExecutionResult | None:
        leverage = capped_leverage(bot.get("leverage") or 1.0)
        capital = float(bot.get("capital_usd") or 0.0)
        # Engine v7 sizing: the share of the bot's capital (its margin budget) this entry commits,
        # computed by the signal exactly as the backtester's ``allocation_frac`` would. Pre-v7
        # strategies (fixed_pct at the default 100%) commit the whole capital, as before.
        size_pct = decision.effective_size_pct
        if size_pct is None:
            size_pct = float(config.position_size_pct or 100.0)
        size_pct = min(max(float(size_pct), 0.0), 100.0)
        margin_usd = capital if size_pct >= 100.0 else capital * size_pct / 100.0
        # On a reversal the snapshot predates the close leg, so it still counts the old position's
        # collateral as committed: clamping from it would shrink the new leg for no reason.
        if bot.get("mode") in LIVE_MODES and not decision.closes_position:
            # Hyperliquid rejects an order whose margin exceeds the withdrawable balance, and the
            # entry fee alone can put a fully-allocated bot a few cents over. Clamp instead of
            # losing the trade — but only while the clamped size still clears the $10 minimum,
            # since a rejection is more honest than silently trading a token position.
            withdrawable = float(snapshot.withdrawable_usd or 0.0)
            if withdrawable > 0 and margin_usd > withdrawable * WITHDRAWABLE_MARGIN_FRACTION:
                clamped = round(withdrawable * WITHDRAWABLE_MARGIN_FRACTION, 2)
                if clamped * leverage >= MIN_NOTIONAL_USD:
                    record_event(
                        "margin_clamped",
                        f"Clamped margin from ${margin_usd:,.2f} to ${clamped:,.2f} to match "
                        f"withdrawable balance",
                        level="warning",
                        data={"configured_margin_usd": round(margin_usd, 2),
                              "clamped_margin_usd": clamped,
                              "withdrawable_usd": round(withdrawable, 2)},
                    )
                    margin_usd = clamped
        max_position_usd = float(bot.get("max_position_usd") or 0.0)
        if size_pct < 100.0 and target_notional(margin_usd, leverage, max_position_usd) \
                < MIN_NOTIONAL_USD <= target_notional(capital, leverage, max_position_usd):
            # The bot could trade, but this entry's own allocation is too small for the venue. A
            # skipped trade is honest; an error would park a healthy bot after three such signals,
            # and inflating the size would risk more than the strategy asked for.
            sized = target_notional(margin_usd, leverage, max_position_usd)
            record_event(
                "entry_skipped",
                f"Skipped the {side} entry ({decision.reason}): the {config.sizing_mode} allocation "
                f"of {size_pct:.2f}% (${sized:,.2f} notional) is below Hyperliquid's "
                f"${MIN_NOTIONAL_USD:,.0f} minimum",
                level="warning",
                data={"side": side, "reason": decision.reason, "effective_size_pct": size_pct,
                      "sizing_mode": config.sizing_mode, "margin_usd": round(margin_usd, 2),
                      "notional_usd": round(sized, 2), "min_notional_usd": MIN_NOTIONAL_USD},
            )
            return None
        # If an ATR stop/target is active, derive its effective percentage offset from the decision
        # price so HyperliquidBroker re-anchors the tighter level to the real average fill.
        atr_now = (decision.indicators_snapshot or {}).get(f"atr_{config.trailing_stop_atr_period}")
        eff_sl_pct = config.stop_loss_pct
        if getattr(config, "stop_loss_atr", None) and decision.stop_loss_price and decision.reference_price > 0:
            eff_sl_pct = abs(decision.reference_price - decision.stop_loss_price) / decision.reference_price * 100.0
        eff_tp_pct = config.take_profit_pct
        if getattr(config, "take_profit_atr", None) and decision.take_profit_price and decision.reference_price > 0:
            eff_tp_pct = abs(decision.take_profit_price - decision.reference_price) / decision.reference_price * 100.0
        result = broker.open_position(
            side,
            margin_usd=margin_usd,
            leverage=leverage,
            max_position_usd=max_position_usd,
            slippage_pct=float(bot.get("slippage_pct") or 0.5),
            sl_price=decision.stop_loss_price,
            tp_price=decision.take_profit_price,
            # The decision's levels are priced off the mid; the broker re-anchors them to its real
            # average fill so the native stop risks exactly the configured percentage / ATR offset.
            sl_pct=eff_sl_pct,
            tp_pct=eff_tp_pct,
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
        state.start_position(side, result.avg_price, round(size_pct, 4))
        save_state()
        record_order(result, decision.reason)
        # Log the levels that are actually armed on the venue: they hang off the fill, not off the
        # mid price the decision was priced from.
        filled_sl = stop_loss_price(config, side, result.avg_price, atr_now=atr_now)
        filled_tp = take_profit_price(config, side, result.avg_price, atr_now=atr_now)
        record_event(
            "position_opened",
            f"Opened {side} {result.size_btc:g} {coin} at {format_price_usd(result.avg_price)} ({decision.reason})",
            data={"reason": decision.reason, "notional_usd": result.notional_usd,
                  "stop_loss_price": filled_sl,
                  "take_profit_price": filled_tp,
                  "coin": coin,
                  "effective_size_pct": round(size_pct, 4),
                  "sizing_mode": config.sizing_mode,
                  "margin_usd": round(margin_usd, 2)},
        )
        return result

    def scale_out_now(decision: LiveSignalDecision) -> None:
        """Engine v7 partial take profit: close a slice, keep the runner, never fire twice.

        The slice is lot-rounded and both legs must clear the venue minimum (see
        :func:`~app.services.hyperliquid_client.plan_partial_close`); a runner too small to keep
        is closed in full instead. A partial is a protective exit, so it belongs to the candle that
        is forming right now; it never touches the cooldown, which only counts full exits.
        """
        position = bot_position(bot)
        if position is None or state.partial_tp_taken:
            return
        exit_candle_ms = _candle_open_ms(eval_now_ms, config.timeframe)
        fraction = partial_tp_fraction(config)
        price = float(snapshot.btc_mid_price or decision.reference_price or 0.0)
        plan = plan_partial_close(position.size_btc, fraction, price, broker.get_sz_decimals())
        if plan.full_close:
            record_event(
                "partial_tp",
                f"Partial take profit reached at {format_price_usd(price)}, but {plan.note}",
                level="warning",
                data={"full_close": True, "note": plan.note, "price": price,
                      "partial_tp_price": decision.partial_tp_price, "coin": coin,
                      "size_btc": position.size_btc},
            )
            close_now("partial_tp", exit_candle_ms=exit_candle_ms, note=plan.note)
            return

        result = broker.reduce_position(plan.size_btc, float(bot.get("slippage_pct") or 0.5),
                                        position)
        if result.status == "no_position" or not result.size_btc > 0:
            # The venue no longer holds the position: the next reconcile books whatever closed it.
            record_event("order_warning",
                         f"Partial take profit skipped: the exchange reports no {coin} position",
                         level="warning", data={"partial_tp_price": decision.partial_tp_price})
            return
        if plan.note:
            result.warnings.insert(0, plan.note)
        record_order(result, "partial_tp")

        sz_decimals = broker.get_sz_decimals()
        closed = min(result.size_btc, position.size_btc)
        share = closed / position.size_btc
        runner = broker.position  # paper brokers know the runner exactly; live ones do not
        if runner is not None:
            runner_size, runner_margin, runner_fee = (
                round(runner.size_btc, sz_decimals), runner.margin_usd, runner.entry_fee_usd)
        else:
            runner_size = round(position.size_btc - closed, sz_decimals)
            runner_margin = position.margin_usd * (1.0 - share)
            runner_fee = position.entry_fee_usd * (1.0 - share)
        fee_share = position.entry_fee_usd - runner_fee
        realized = result.realized_pnl_usd
        # Net of both fees, like ``backtester.partial_close``'s P&L: a live fill reports its
        # P&L net of the exit fee only, so the slice's share of the entry fee comes off here.
        net = realized - fee_share if _entry_fee_excluded(bot) else realized
        apply(
            realized_pnl_usd=round(float(bot.get("realized_pnl_usd") or 0.0) + realized, 2),
            daily_pnl_usd=round(float(bot.get("daily_pnl_usd") or 0.0) + realized, 2),
            position_size_btc=runner_size,
            position_margin_usd=round(runner_margin, 2),
            position_entry_fee_usd=round(runner_fee, 4),
        )
        if result.cash_usd is not None:
            apply(paper_equity_usd=result.cash_usd)
        state.bind_to(bot)
        state.partial_tp_taken = True
        state.position_realized_pnl_usd += net
        moved = partial_tp_moves_stop(config)
        state.native_resize_pending = bool(live and bot.get("sync_native_sl_tp", True))
        save_state()
        pct = float(config.partial_tp_pct or 0.0)
        record_event(
            "partial_tp",
            f"Partial take profit: closed {closed:g} of {position.size_btc:g} {coin} "
            f"({share * 100:.0f}%) at {format_price_usd(result.avg_price)} "
            f"(+{pct:g}% target); realised ${realized:,.2f}; runner {runner_size:g} {coin}"
            + ("; runner stop moved to breakeven" if moved else ""),
            data={"reason": "partial_tp", "realized_pnl_usd": realized,
                  "position_net_pnl_usd": round(net, 2), "size_btc": closed,
                  "runner_size_btc": runner_size, "price": result.avg_price,
                  "partial_tp_price": decision.partial_tp_price,
                  "partial_tp_size_pct": round(fraction * 100.0, 4),
                  "moved_stop_to_breakeven": moved,
                  "breakeven_stop_price": decision.breakeven_stop_price if moved else None,
                  "exit_candle_ms": exit_candle_ms, "note": plan.note, "coin": coin},
        )
        # The slice is on the books before anything else touches the venue: a failure re-sizing
        # the triggers below must never let the partial fire a second time.
        store.update_bot(bot_id, patch)
        if state.native_resize_pending:
            _resize_native_protection(bot, broker, config, decision, store, record_event,
                                      entry_time_ms, state)
            save_state()

    snapshot: AccountSnapshot = broker.get_account_snapshot()

    # 1. Roll the UTC day over first, so any P&L the steps below book lands on today's ledger
    #    instead of being wiped by the reset.
    today = _utc_date(now_ms)
    if bot.get("daily_pnl_date") != today:
        apply(daily_pnl_usd=0.0, daily_pnl_date=today)

    # 2. Reconcile the venue's truth into local state before deciding anything.
    if live:
        _reconcile(bot, snapshot, apply, record_event,
                   exit_candle_ms=_candle_open_ms(eval_now_ms, config.timeframe),
                   broker=broker, record_order_row=record_order_row,
                   book_close=book_position_close, after_close=announce_loss_pause)
        # An adopted venue position is not the one the v7 state was describing.
        state.scope_to(bot)
        save_state()

    # 3. Daily loss circuit breaker.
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

    # 4. Evaluate the strategy on closed candles only.
    if coin == "BTC":
        df = get_btc_data(config.timeframe, lookback_days=lookback_days(config))
    else:
        df = get_market_data(coin, config.timeframe, lookback_days=lookback_days(config))
    # Only a flat bot with a cooldown needs to know when it last exited; everything else would be
    # a wasted event query on every poll.
    last_exit_candle_ms = (
        _last_exit_candle_ms(store, bot_id, config.timeframe)
        if config.cooldown_candles > 0 and not bot.get("position_side") else None
    )
    # Only an open position needs its entry time: it is what lets the watermark catch up on closed
    # candles the process may have missed, and what scopes the native-stop bookkeeping below.
    entry_time_ms = _last_entry_time_ms(store, bot_id) if bot.get("position_side") else None
    was_fresh_launch = (
        bot.get("last_candle_ms") is None
        and not bot.get("position_side")
        and last_exit_candle_ms is None
    )
    awaiting_reset = (
        _awaiting_reset_sides(store, bot_id)
        if not bot.get("position_side") and not was_fresh_launch else frozenset()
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
        entry_time_ms=entry_time_ms,
        wait_for_fresh_signal=was_fresh_launch,
        awaiting_reset_sides=awaiting_reset,
        partial_tp_taken=state.partial_tp_taken,
        loss_pause_until_candle_ms=state.loss_pause_until_candle_ms,
        consecutive_losses=state.consecutive_losses,
    )
    apply(last_signal_summary=f"{decision.action}: {decision.reason}")
    if decision.updated_watermark is not None and bot.get("position_side"):
        apply(watermark=decision.updated_watermark)
    if decision.reason != "already_evaluated":
        prev_candle_ms = bot.get("last_candle_ms")
        if prev_candle_ms and decision.closed_candle_ms > int(prev_candle_ms):
            # Candles that closed without this bot evaluating them (downtime, a Binance outage, a
            # paused bot that was resumed). The signal they carried is gone; say so out loud.
            gap = (decision.closed_candle_ms - int(prev_candle_ms)) // timeframe_ms(config.timeframe) - 1
            if gap >= 1:
                record_event(
                    "missed_candle",
                    f"{int(gap)} closed {config.timeframe} candle"
                    f"{'s' if gap != 1 else ''} elapsed without being evaluated",
                    level="warning",
                    data={"prev_candle_ms": int(prev_candle_ms),
                          "closed_candle_ms": decision.closed_candle_ms,
                          "missed_candles": int(gap)},
                )
        apply(last_candle_ms=max(int(bot.get("last_candle_ms") or 0), decision.closed_candle_ms))

    # 5. Execute.
    if decision.scales_out:
        scale_out_now(decision)
    elif decision.action == "hold":
        if state.native_resize_pending and bot.get("position_side"):
            # A partial take profit whose native SL/TP re-size the venue refused: try again, so
            # the resting triggers never stay sized for a position that no longer exists.
            _resize_native_protection(bot, broker, config, decision, store, record_event,
                                      entry_time_ms, state)
            save_state()
        _sync_native_stop(bot, broker, decision, entry_time_ms, store, record_event)
        # One event per *candle*, not per poll: at a 15 s interval an hourly bot would otherwise
        # write 240 identical "nothing happened" rows per candle.
        if decision.reason != "already_evaluated":
            if was_fresh_launch and decision.reason == "waiting_for_next_signal":
                active_list = list(decision.active_entry_sides)
                if active_list:
                    sides_label = "/".join(active_list)
                    msg = (
                        f"Launched mid-signal ({sides_label} already active); "
                        f"waiting for next fresh signal"
                    )
                else:
                    msg = "Launched flat; waiting for next closed candle signal"
                record_event(
                    "launch_armed",
                    msg,
                    data={
                        "awaiting_reset_sides": active_list,
                        "closed_candle_ms": decision.closed_candle_ms,
                        "price": decision.reference_price,
                        "indicators": decision.indicators_snapshot,
                    },
                )
            else:
                if awaiting_reset and set(decision.remaining_reset_sides) != awaiting_reset:
                    cleared = sorted(awaiting_reset - set(decision.remaining_reset_sides))
                    record_event(
                        "signal_reset",
                        f"Pre-launch {'/'.join(cleared)} signal cleared; armed for next fresh signal",
                        data={
                            "awaiting_reset_sides": list(decision.remaining_reset_sides),
                            "cleared_sides": cleared,
                            "closed_candle_ms": decision.closed_candle_ms,
                        },
                    )
                record_event("tick", f"No action ({decision.reason})",
                             data={"reason": decision.reason, "price": decision.reference_price,
                                   "indicators": decision.indicators_snapshot})
    else:
        if decision.closes_position:
            # A rule exit belongs to the candle whose rules fired; a protective stop fires on the
            # live price, so it belongs to the candle that is forming right now.
            rule_exit = decision.reason in (
                "sell_rule", "cover_rule", "buy_rule", "short_rule", "time_stop", "news_shock",
            )
            close_exit_candle_ms = (
                decision.closed_candle_ms if rule_exit
                else _candle_open_ms(eval_now_ms, config.timeframe)
            )
            close_now(decision.reason, exit_candle_ms=close_exit_candle_ms)
            if decision.opens_position:
                # Flush the close before submitting the reversal leg so a failure on the open
                # never leaves the DB claiming the closed position is still open.
                store.update_bot(bot_id, patch)
        new_side = "long" if decision.action in ("open_long", "flip_short_to_long") else "short"
        if decision.opens_position and decision.closes_position and loss_pause_remaining(
                state.loss_pause_until_candle_ms, decision.closed_candle_ms, tf_ms) > 0:
            # The close leg of this reversal was the loss that armed the pause, and the backtester
            # checks ``can_open`` right after that very close: the reversal never happens.
            record_event(
                "entry_skipped",
                f"Skipped the reversal into {new_side}: the loss-streak pause it just armed blocks "
                f"new entries",
                level="warning",
                data={"side": new_side, "reason": decision.reason, "blocked_by": "loss_pause",
                      "loss_pause_until_candle_ms": state.loss_pause_until_candle_ms},
            )
        elif decision.opens_position:
            open_now(new_side, decision)

    save_state()
    apply(consecutive_errors=0, last_error=None)
    return TickOutcome(bot=store.update_bot(bot_id, patch) or bot, decision=decision,
                       orders=orders, events=events)


def _sync_native_stop(bot: dict, broker: ExecutionBroker, decision: LiveSignalDecision,
                      entry_time_ms: int | None, store: BotStore, record_event) -> None:
    """Ratchet the venue-side stop loss up to the armed profit-lock level.

    Once the profit lock arms, the locked gain is only real while this process is alive to watch
    it — unless the level also rests on Hyperliquid as a native reduce-only trigger. Moving it
    there costs two API calls, so it only happens when the resting stop is genuinely looser than
    the armed level; the 15 s polls that follow see it is already in place and stay quiet.
    """
    side = bot.get("position_side")
    be_px = decision.breakeven_stop_price
    if not (bot.get("mode") in LIVE_MODES and side in ("long", "short")
            and bot.get("sync_native_sl_tp", True)
            and decision.breakeven_armed and be_px):
        return
    size_btc = float(bot.get("position_size_btc") or 0.0)
    if not size_btc > 0:
        return
    last_synced = _last_synced_sl_price(store, bot["id"], entry_time_ms)
    # Use a price-scaled epsilon on low-priced assets (e.g. DOGE at $0.05) while preserving $0.5
    # on BTC/high-priced coins.
    epsilon = min(SL_SYNC_EPSILON_USD, max(1e-6, float(be_px) * 0.0005))
    looser = last_synced is None or (
        last_synced < be_px - epsilon if side == "long"
        else last_synced > be_px + epsilon
    )
    if not looser:
        return
    warnings = broker.sync_stop_loss(
        side, size_btc, float(be_px), tp_price=decision.take_profit_price,
    ) or []
    be_label = format_price_usd(be_px)
    if any("Native SL" in warning for warning in warnings):
        # The trigger itself was rejected: recording it as synced would make every later tick
        # believe the level is resting on the venue. Leave the bookkeeping untouched so the next
        # 15 s poll sees the stop as still loose and tries again.
        record_event(
            "order_warning",
            f"Could not move the profit-lock stop to {be_label} on Hyperliquid; "
            f"retrying on the next tick",
            level="warning",
            data={"stop_loss_price": float(be_px), "warnings": warnings},
        )
        return
    record_event(
        "native_sl_synced",
        f"Profit-lock stop moved to {be_label} on Hyperliquid, so the locked profit is "
        f"protected even if this process goes offline",
        level="warning" if warnings else "info",
        data={"stop_loss_price": float(be_px), "warnings": warnings},
    )


def _resize_native_protection(bot: dict, broker: ExecutionBroker, config: StrategyConfigInput,
                              decision: LiveSignalDecision, store: BotStore, record_event,
                              entry_time_ms: int | None, state: EngineState) -> None:
    """Re-place the native reduce-only SL/TP at the runner's size after a partial take profit.

    The resting triggers were sized for the whole position. The stop is re-placed at the tightest
    of what already guarded the position (the last synced level, else the fixed stop) and the
    breakeven / profit-lock level when it is armed — which ``partial_tp_move_sl_to_be`` forces.
    A rejected placement leaves ``state.native_resize_pending`` set, so the next tick retries.
    """
    side = bot.get("position_side")
    size_btc = float(bot.get("position_size_btc") or 0.0)
    entry = float(bot.get("entry_price") or 0.0)
    if not (bot.get("mode") in LIVE_MODES and bot.get("sync_native_sl_tp", True)
            and side in ("long", "short") and size_btc > 0 and entry > 0):
        state.native_resize_pending = False
        return
    atr_now = (decision.indicators_snapshot or {}).get(f"atr_{config.trailing_stop_atr_period}")
    resting = _last_synced_sl_price(store, bot["id"], entry_time_ms)
    candidates = [
        resting if resting is not None else stop_loss_price(config, side, entry, atr_now=atr_now),
        decision.breakeven_stop_price if decision.breakeven_armed else None,
    ]
    levels = [float(level) for level in candidates if level is not None and float(level) > 0]
    sl_px = (max(levels) if side == "long" else min(levels)) if levels else None
    tp_px = decision.take_profit_price
    warnings = broker.sync_stop_loss(side, size_btc, sl_px, tp_price=tp_px) or []
    placement_failed = [w for w in warnings if "Native SL" in w or "Native TP" in w]
    if placement_failed:
        state.native_resize_pending = True
        record_event(
            "order_warning",
            f"Could not re-size the native SL/TP to the {size_btc:g} runner after the partial take "
            f"profit; retrying on the next tick",
            level="warning",
            data={"stop_loss_price": sl_px, "take_profit_price": tp_px, "size_btc": size_btc,
                  "warnings": warnings},
        )
        return
    state.native_resize_pending = False
    sl_label = format_price_usd(sl_px) if sl_px else "none"
    record_event(
        "native_sl_synced",
        f"Native stop re-sized to the {size_btc:g} runner after the partial take profit "
        f"(SL {sl_label}, TP {format_price_usd(tp_px) if tp_px else 'none'})",
        level="warning" if warnings else "info",
        data={"stop_loss_price": sl_px, "take_profit_price": tp_px, "size_btc": size_btc,
              "reason": "partial_tp", "warnings": warnings},
    )


def _reconcile(bot: dict, snapshot: AccountSnapshot, apply, record_event,
               exit_candle_ms: int | None = None,
               broker: ExecutionBroker | None = None, record_order_row=None,
               book_close=None, after_close=None) -> None:
    """Adopt the venue's position into local state (it is always the authority).

    ``exit_candle_ms`` stamps the candle an externally closed position (a native Hyperliquid stop,
    a manual close) left on, so the strategy's cooldown counts from it just like a local exit.
    ``book_close(pnl, exit_candle_ms, reason)`` feeds that close into the Engine v7 loss streak
    (a native stop loss filling is the strategy's own stop, so it counts), and ``after_close()``
    logs any pause it armed once the reconcile event is on the record.
    """
    stored_side = bot.get("position_side")
    stored_size = float(bot.get("position_size_btc") or 0.0)
    coin = bot_coin(bot)
    venue = snapshot.position
    if venue is None:
        if stored_side:
            # An exchange-side stop or a manual close happened between two ticks. Book it like the
            # close it was, or the P&L ledger and the orders table would silently lose the trade.
            entry_price = float(bot.get("entry_price") or 0.0)
            exit_price = float(snapshot.btc_mid_price or 0.0)
            warnings: list[str] = []
            cancel_fn = (
                getattr(broker, "cancel_btc_triggers", None)
                or getattr(broker, "cancel_triggers", None)
            ) if broker is not None else None
            if cancel_fn is not None:
                try:
                    warnings = list(cancel_fn() or [])
                except Exception as exc:  # noqa: BLE001 - clearing strays must never break a tick
                    warnings = [f"Could not cancel resting {coin} triggers: {exc}"]
            estimated = 0.0
            if entry_price > 0 and exit_price > 0 and stored_size > 0:
                # A taker close is the only way an exchange stop fills, so the fee is known even
                # though the fill price is not: the mid is the best estimate available.
                estimated = round(
                    signed_pnl(stored_side, entry_price, exit_price, stored_size)
                    - stored_size * exit_price * TAKER_FEE_RATE, 2,
                )
            verdict = (book_close(estimated, exit_candle_ms, "exchange_stop_or_manual")
                       if book_close is not None else {})
            apply(**_flat_position_patch())
            if estimated:
                apply(
                    realized_pnl_usd=round(
                        float(bot.get("realized_pnl_usd") or 0.0) + estimated, 2),
                    daily_pnl_usd=round(float(bot.get("daily_pnl_usd") or 0.0) + estimated, 2),
                )
            if record_order_row is not None and stored_size > 0 and exit_price > 0:
                record_order_row(
                    mode=bot.get("mode") or "paper",
                    action="close",
                    side=stored_side,
                    size_btc=stored_size,
                    price=exit_price,
                    notional_usd=round(stored_size * exit_price, 2),
                    fee_usd=round(stored_size * exit_price * TAKER_FEE_RATE, 4),
                    realized_pnl_usd=estimated,
                    reason="exchange_stop_or_manual",
                    status="reconciled",
                    detail="; ".join(warnings) or None,
                )
            record_event(
                "position_reconciled",
                f"The exchange reports no {coin} position: it was closed manually or by an "
                f"exchange-side stop. Local state has been cleared.",
                level="warning",
                data={"was_side": stored_side, "was_size_btc": stored_size,
                      "exit_candle_ms": exit_candle_ms, "estimated_pnl_usd": estimated,
                      "warnings": warnings, "coin": coin, **verdict},
            )
            if after_close is not None:
                after_close()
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
            f"Adopted the exchange's {coin} position: {venue.side} {venue.size_btc:g} {coin} "
            f"at {format_price_usd(venue.entry_price)}",
            level="warning",
            data={"stored_side": stored_side, "stored_size_btc": stored_size,
                  "venue_side": venue.side, "venue_size_btc": venue.size_btc, "coin": coin},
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


# ── One-click network switch ─────────────────────────────────────────────────

def switch_bot_mode_sync(bot_id: str, target_mode: str, close_position: bool = True,
                         auto_start: bool = True, store: BotStore | None = None,
                         now_ms: int | None = None) -> TickOutcome:
    """Move one bot between paper / testnet / mainnet in a single operation. Blocking.

    The switch is persisted *before* the first tick on the new network, so a transient network
    glitch on that tick leaves the bot correctly configured and simply retried by the poll loop,
    rather than half-switched.
    """
    store = store or get_store()
    bot = store.get_bot(bot_id)
    if bot is None:
        raise BotNotFound(f"Bot {bot_id} not found")
    bot = dict(bot)
    old_mode = bot.get("mode") or "paper"
    eval_now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    orders: list[dict] = []
    events: list[dict] = []

    def require_wallet() -> None:
        if target_mode in LIVE_MODES and credentials_for(target_mode, store) is None:
            raise BotConfigError(
                f"No Hyperliquid {target_mode} API wallet is configured. Save one under "
                f"/bots/wallet before switching this bot to {target_mode}."
            )

    coin = bot_coin(bot)

    def require_no_conflict() -> None:
        other = find_conflicting_live_bot(store, target_mode, exclude_bot_id=bot_id, coin=coin)
        if other is not None:
            raise BotConflictError(
                f"Bot '{other.get('name')}' is already running {coin} on {target_mode}. Stop it first: "
                f"two bots cannot share one Hyperliquid {coin} perpetual position."
            )

    def first_tick(current: dict) -> TickOutcome:
        """Tick once on the new network, never undoing the switch if that tick fails."""
        try:
            tick = _tick(store, dict(current), now_ms)
        except Exception as exc:  # noqa: BLE001 - the switch itself is already persisted
            log.warning("First tick after switching %s to %s failed: %s", bot_id, target_mode, exc)
            events.append(store.add_event(
                bot_id, "error",
                f"The first tick after switching to {target_mode} failed ({exc}); the runner will "
                f"retry on the next poll"[:500],
                level="warning",
            ))
            return TickOutcome(bot=store.get_bot(bot_id) or current, orders=orders, events=events)
        return TickOutcome(bot=tick.bot, decision=tick.decision,
                           orders=orders + tick.orders, events=events + tick.events)

    if old_mode == target_mode:
        # Nothing to switch. Honour ``auto_start`` anyway so one call always leaves the bot in the
        # state the caller asked for.
        if auto_start and bot.get("status") != "running":
            require_wallet()
            require_no_conflict()
            started = store.update_bot(bot_id, {
                "status": "running", "consecutive_errors": 0, "last_error": None,
            }) or bot
            events.append(store.add_event(
                bot_id, "started", f"Bot started in {target_mode} mode",
                level="warning" if target_mode == "mainnet" else "info",
            ))
            return first_tick(started)
        return TickOutcome(bot=bot, orders=orders, events=events)

    require_wallet()
    if auto_start:
        require_no_conflict()

    patch: dict = {"last_heartbeat_at": now_iso()}
    had_position = bool(bot.get("position_side"))
    if had_position:
        if not close_position:
            raise BotConflictError(
                "Close the open position before switching networks, or set close_position=true"
            )
        position = bot_position(bot)
        if position is not None:
            # Closed on the *old* network's broker, and booked under the old mode: the trade
            # happened there, and the new network's ledger must not inherit it.
            result = build_broker(bot, store).close_position(
                float(bot.get("slippage_pct") or 0.5), position)
            orders.append(store.add_order(
                bot_id, mode=old_mode, action=result.action, side=result.side,
                size_btc=result.size_btc, price=result.avg_price,
                notional_usd=result.notional_usd, fee_usd=result.fee_usd,
                realized_pnl_usd=result.realized_pnl_usd, reason="mode_switch",
                order_ref=result.order_ref, status=result.status,
                detail="; ".join(result.warnings) or None,
            ))
            patch.update(
                realized_pnl_usd=round(
                    float(bot.get("realized_pnl_usd") or 0.0) + result.realized_pnl_usd, 2),
                **_flat_position_patch(),
            )
            if result.cash_usd is not None:
                patch["paper_equity_usd"] = result.cash_usd
            exit_candle_ms = None
            try:
                exit_candle_ms = _candle_open_ms(eval_now_ms, bot_config(bot).timeframe)
            except (BotConfigError, ValueError):
                pass
            events.append(store.add_event(
                bot_id, "position_closed",
                f"Closed {position.side} {position.size_btc:g} {coin} at {format_price_usd(result.avg_price)} "
                f"(mode_switch); realised ${result.realized_pnl_usd:,.2f}",
                data={"reason": "mode_switch", "realized_pnl_usd": result.realized_pnl_usd,
                      "exit_candle_ms": exit_candle_ms, "coin": coin},
            ))

    patch.update(
        mode=target_mode,
        status="running" if auto_start else "stopped",
        # A fresh network starts with a fresh day: the old network's P&L must not trip the new
        # one's circuit breaker, and no candle has been evaluated here yet.
        daily_pnl_usd=0.0,
        daily_pnl_date=_utc_date(now_ms),
        consecutive_errors=0,
        last_error=None,
        last_candle_ms=None,
        last_signal_summary=f"switched to {target_mode}",
        # Each network keeps its own trade history, exactly like the cooldown: the old network's
        # loss streak (or a pause it armed) must not hold the new one back.
        engine_state=EngineState().to_dict(),
    )
    if target_mode == "paper":
        patch["paper_equity_usd"] = float(bot.get("capital_usd") or 0.0)
    updated = store.update_bot(bot_id, patch) or bot
    events.append(store.add_event(
        bot_id, "mode_switched",
        f"Switched from {old_mode} to {target_mode}"
        + (" and started it" if auto_start else " (stopped)"),
        level="warning" if target_mode == "mainnet" else "info",
        data={"from_mode": old_mode, "to_mode": target_mode, "auto_started": auto_start,
              "flattened_previous": had_position},
    ))
    if auto_start:
        return first_tick(updated)
    return TickOutcome(bot=updated, orders=orders, events=events)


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
                # The position is gone, so is its partial-take-profit state. An operator's
                # emergency flatten is not a strategy outcome: the loss streak is left as it was.
                state = engine_state_of(bot)
                state.reset_position()
                patch["engine_state"] = state.to_dict()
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

    async def switch_bot_mode(self, bot_id: str, target_mode: str,
                              close_position: bool = True,
                              auto_start: bool = True) -> TickOutcome:
        async with self.lock_for(bot_id):
            return await asyncio.to_thread(
                switch_bot_mode_sync, bot_id, target_mode, close_position, auto_start,
            )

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
