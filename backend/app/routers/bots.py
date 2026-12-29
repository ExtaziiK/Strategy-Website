"""One-click Hyperliquid trading bot API.

Every route except ``GET /bots/status`` is behind :func:`require_bot_auth`, and everything that can
reach a real venue additionally needs a verified ``BOT_API_SECRET`` (see
:mod:`app.services.bot_auth`). ``GET /bots/status`` exists so a browser can discover *whether* the
server is unlocked without learning anything else: it returns booleans, counts and the storage
backend — never an address, never a key.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Query
from pydantic import ValidationError

from app.config import settings
from app.database import DatabaseNotConfigured, get_supabase
from app.models import StrategyConfigInput
from app.models_bots import (
    MAINNET_CONFIRMATION_DETAIL,
    AccountSnapshotResponse,
    BotChartResponse,
    BotCreate,
    BotEventResponse,
    BotMonitorResponse,
    BotOrderResponse,
    BotResponse,
    BotStartRequest,
    BotStatusResponse,
    BotStopRequest,
    BotSwitchModeRequest,
    BotTickResponse,
    BotUpdate,
    KillAllResponse,
    SignalResponse,
    WalletSaveRequest,
    WalletsResponse,
    WalletStatusResponse,
    WalletTestRequest,
)
from app.services import bot_crypto
from app.services.bot_auth import BotAuthDep, OptionalBotAuthDep, auth_required, ensure_live_allowed
from app.services.bot_crypto import CredentialError, VaultNotConfigured
from app.services.bot_monitor import build_bot_chart, build_bot_monitor
from app.services.bot_runner import (
    BotConfigError,
    BotConflictError,
    BotNotFound,
    EngineState,
    TickOutcome,
    bot_coin,
    credentials_for,
    find_conflicting_live_bot,
    get_runner,
)
from app.services.bot_store import BotStore, BotStoreError, get_store
from app.services.data_fetcher import MarketDataError
from app.services.hyperliquid_client import BrokerError, HyperliquidBroker

log = logging.getLogger(__name__)
router = APIRouter()

LIVE_NETWORKS = ("testnet", "mainnet")


# ── Plumbing ─────────────────────────────────────────────────────────────────

@contextmanager
def _mapped_errors():
    """Turn service-layer failures into HTTP answers with no stack traces leaking outward."""
    try:
        yield
    except HTTPException:
        raise
    except BotNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except BotConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (BotConfigError, CredentialError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except VaultNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except (BrokerError, BotStoreError, MarketDataError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _store() -> BotStore:
    return get_store()


def _bot_or_404(bot_id: str, store: BotStore | None = None) -> dict:
    bot = (store or _store()).get_bot(bot_id)
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    return bot


def _response(bot: dict) -> BotResponse:
    return BotResponse.model_validate(bot)


def _outcome_response(outcome: TickOutcome) -> BotTickResponse:
    signal = None
    if outcome.decision is not None:
        signal = SignalResponse(
            action=outcome.decision.action,
            reason=outcome.decision.reason,
            closed_candle_ms=outcome.decision.closed_candle_ms,
            reference_price=outcome.decision.reference_price,
            stop_loss_price=outcome.decision.stop_loss_price,
            take_profit_price=outcome.decision.take_profit_price,
            breakeven_stop_price=outcome.decision.breakeven_stop_price,
            breakeven_armed=outcome.decision.breakeven_armed,
            effective_stop_price=outcome.decision.effective_stop_price,
            indicators_snapshot=outcome.decision.indicators_snapshot,
            effective_size_pct=outcome.decision.effective_size_pct,
            partial_tp_price=outcome.decision.partial_tp_price,
            partial_tp_taken=outcome.decision.partial_tp_taken,
            consecutive_losses=outcome.decision.consecutive_losses,
            loss_pause_active=outcome.decision.loss_pause_active,
            loss_pause_remaining_candles=outcome.decision.loss_pause_remaining_candles,
        )
    event = outcome.latest_event
    if event is None:
        # A quiet tick (same candle, nothing to say) still shows the bot's last known event.
        recent = _store().list_events(outcome.bot["id"], limit=1)
        event = recent[0] if recent else None
    return BotTickResponse(
        bot=_response(outcome.bot),
        signal=signal,
        orders=[BotOrderResponse.model_validate(o) for o in outcome.orders],
        event=BotEventResponse.model_validate(event) if event else None,
    )


def _valid_strategy_id(strategy_id: str) -> str:
    try:
        return str(uuid.UUID(strategy_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Strategy not found") from None


def _load_saved_config(strategy_id: str) -> StrategyConfigInput:
    """Strategy config straight from the ``strategies`` table (the one-click source)."""
    try:
        rows = (get_supabase().table("strategies").select("config")
                .eq("id", strategy_id).limit(1).execute().data)
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Failed to load strategy: {exc}") from None
    if not rows:
        raise HTTPException(status_code=404, detail="Strategy not found")
    try:
        return StrategyConfigInput.model_validate(rows[0]["config"])
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=("This saved strategy has invalid settings. Open it in the editor, save it "
                    f"again, then create the bot. ({exc.errors()[0].get('msg')})"),
        ) from None


def _require_wallet(mode: str, store: BotStore) -> None:
    """A live bot cannot start without usable credentials for its network."""
    if mode not in LIVE_NETWORKS:
        return
    if credentials_for(mode, store) is None:
        raise HTTPException(
            status_code=400,
            detail=f"No Hyperliquid {mode} API wallet is configured. Save one with PUT /bots/wallet first.",
        )


def _require_no_live_conflict(mode: str | None, store: BotStore,
                              exclude_bot_id: str | None = None,
                              coin: str = "BTC") -> None:
    """Hyperliquid holds one perpetual position per asset per account: one running bot per (network, coin).

    Two running bots on the same network and coin would read each other's position as an external
    change and reconcile over each other's trades. Bots trading different coins (e.g. BTC and ETH)
    or paper bots never conflict.
    """
    other = find_conflicting_live_bot(store, mode, exclude_bot_id=exclude_bot_id, coin=coin)
    if other is not None:
        raise HTTPException(
            status_code=409,
            detail=(f"Bot '{other.get('name')}' is already running {coin} on {mode}. Stop it first: "
                    f"two bots cannot share one Hyperliquid {coin} perpetual position."),
        )


# ── Status (public) ──────────────────────────────────────────────────────────

@router.get("/status", response_model=BotStatusResponse)
def bot_status(auth: OptionalBotAuthDep) -> BotStatusResponse:
    """Non-sensitive readiness probe. Safe to call without a token."""
    storage_backend = "unavailable"
    active = 0
    try:
        store = _store()
        storage_backend = store.backend
        active = sum(1 for bot in store.list_bots() if bot.get("status") == "running")
    except Exception as exc:  # noqa: BLE001 - the probe must answer even with a broken store
        log.warning("Bot status probe could not read the store: %s", exc)
    return BotStatusResponse(
        auth_required=auth_required(),
        auth_configured=bool(settings.bot_api_secret or settings.has_auth_admins),
        authenticated=auth.authenticated,
        admin_unlocked=auth.auth_method == "admin_user",
        auth_method=auth.auth_method,
        insecure_local_allowed=bool(settings.bot_allow_local_insecure),
        runner_alive=get_runner().alive,
        active_bots_count=active,
        env_wallets={net: bot_crypto.env_wallet_configured(net) for net in LIVE_NETWORKS},
        storage_backend=storage_backend,
        poll_interval_sec=int(settings.bot_poll_interval_sec),
    )


# ── Wallet vault ─────────────────────────────────────────────────────────────
# Declared before /{bot_id} so "wallet" is never mistaken for a bot id.

@router.get("/wallet", response_model=WalletsResponse)
def get_wallets(auth: BotAuthDep) -> WalletsResponse:
    """Masked status of both networks' credentials."""
    with _mapped_errors():
        store = _store()
        statuses = {
            net: WalletStatusResponse(**vars(bot_crypto.wallet_status(store.get_wallet(net), net)))
            for net in LIVE_NETWORKS
        }
    return WalletsResponse(
        testnet=statuses["testnet"],
        mainnet=statuses["mainnet"],
        vault_configured=bot_crypto.vault_configured(),
    )


@router.put("/wallet", response_model=WalletsResponse)
def save_wallet(payload: WalletSaveRequest, auth: BotAuthDep) -> WalletsResponse:
    """Validate and store an encrypted API agent wallet."""
    ensure_live_allowed(auth, payload.network)
    with _mapped_errors():
        account_address = bot_crypto.normalize_address(payload.account_address)
        private_key, agent_address = bot_crypto.validate_private_key(payload.api_private_key)
        store = _store()
        store.save_wallet(
            payload.network,
            account_address=account_address,
            agent_address=agent_address,
            encrypted_key=bot_crypto.encrypt_private_key(private_key),
        )
        store.add_event(
            None, "wallet_saved",
            f"Stored the {payload.network} API agent wallet "
            f"({bot_crypto.mask_address(account_address)})",
            level="warning",
        )
    return get_wallets(auth)


@router.delete("/wallet/{network}", response_model=WalletsResponse)
def delete_wallet(network: str, auth: BotAuthDep) -> WalletsResponse:
    if network not in LIVE_NETWORKS:
        raise HTTPException(status_code=404, detail="Unknown network")
    ensure_live_allowed(auth, network)
    with _mapped_errors():
        store = _store()
        store.delete_wallet(network)
        store.add_event(None, "wallet_deleted",
                        f"Removed the {network} API agent wallet from the vault", level="warning")
    return get_wallets(auth)


@router.post("/wallet/test", response_model=AccountSnapshotResponse)
def test_wallet(payload: WalletTestRequest, auth: BotAuthDep) -> AccountSnapshotResponse:
    """Read-only connection test: equity, withdrawable balance, BTC price, open position."""
    ensure_live_allowed(auth, payload.network)
    with _mapped_errors():
        creds = credentials_for(payload.network, _store())
        if creds is None:
            raise HTTPException(
                status_code=400,
                detail=f"No Hyperliquid {payload.network} API wallet is configured",
            )
        broker = HyperliquidBroker(
            payload.network, creds.account_address, creds.private_key, coin=payload.coin,
        )
        snapshot = broker.get_account_snapshot()
    return AccountSnapshotResponse(
        network=snapshot.network,
        coin=snapshot.coin,
        account_value_usd=snapshot.account_value_usd,
        withdrawable_usd=snapshot.withdrawable_usd,
        btc_mid_price=snapshot.btc_mid_price,
        position=vars(snapshot.position) if snapshot.position else None,
    )


# ── Emergency ────────────────────────────────────────────────────────────────

@router.post("/kill-all", response_model=KillAllResponse)
async def kill_all(auth: BotAuthDep) -> KillAllResponse:
    """Flatten and stop every bot. Always available to an authenticated operator."""
    with _mapped_errors():
        outcomes = await get_runner().kill_all()
    return KillAllResponse(stopped=len(outcomes), bots=[_response(o.bot) for o in outcomes])


# ── Bots ─────────────────────────────────────────────────────────────────────

@router.get("/", response_model=list[BotResponse])
def list_bots(auth: BotAuthDep) -> list[BotResponse]:
    with _mapped_errors():
        return [_response(bot) for bot in _store().list_bots()]


@router.post("/", response_model=BotResponse)
async def create_bot(payload: BotCreate, auth: BotAuthDep) -> BotResponse:
    """Create a bot from a saved strategy or an inline config, optionally starting it at once."""
    ensure_live_allowed(auth, payload.mode)
    strategy_id = _valid_strategy_id(payload.strategy_id) if payload.strategy_id else None
    config = _load_saved_config(strategy_id) if strategy_id else payload.strategy_config

    with _mapped_errors():
        store = _store()
        if payload.auto_start:
            _require_wallet(payload.mode, store)
            _require_no_live_conflict(payload.mode, store, coin=config.coin)
        bot = store.create_bot({
            "name": payload.name,
            "strategy_id": strategy_id,
            "mode": payload.mode,
            "status": "running" if payload.auto_start else "stopped",
            "config": config.model_dump(),
            "capital_usd": payload.capital_usd,
            "leverage": payload.leverage,
            "max_position_usd": payload.max_position_usd,
            "max_daily_loss_pct": payload.max_daily_loss_pct,
            "slippage_pct": payload.slippage_pct,
            "sync_native_sl_tp": payload.sync_native_sl_tp,
            "position_size_btc": 0.0,
            "realized_pnl_usd": 0.0,
            "daily_pnl_usd": 0.0,
            # Paper bots start with the configured capital as their free cash balance.
            "paper_equity_usd": payload.capital_usd if payload.mode == "paper" else 0.0,
            "consecutive_errors": 0,
        })
        store.add_event(
            bot["id"], "created",
            f"Created {payload.mode} bot '{payload.name}'"
            + (" and started it" if payload.auto_start else ""),
            level="warning" if payload.mode == "mainnet" else "info",
            data={"mode": payload.mode, "strategy_id": strategy_id,
                  "capital_usd": payload.capital_usd, "leverage": payload.leverage},
        )
    return _response(bot)


@router.get("/{bot_id}", response_model=BotResponse)
def get_bot(bot_id: str, auth: BotAuthDep) -> BotResponse:
    with _mapped_errors():
        return _response(_bot_or_404(bot_id))


@router.patch("/{bot_id}", response_model=BotResponse)
def update_bot(bot_id: str, payload: BotUpdate, auth: BotAuthDep) -> BotResponse:
    """Adjust capital, caps or mode. Only while the bot is stopped and flat."""
    ensure_live_allowed(auth, payload.mode)
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        if bot.get("status") == "running":
            raise HTTPException(status_code=409, detail="Stop the bot before changing its settings")
        if payload.mode and payload.mode != bot.get("mode") and bot.get("position_side"):
            raise HTTPException(
                status_code=409,
                detail="Close the open position before switching this bot to another network",
            )
        patch = payload.model_dump(exclude_none=True, exclude={"confirm_mainnet"})
        if not patch:
            return _response(bot)
        if patch.get("mode") == "paper" and bot.get("mode") != "paper":
            # A bot moving to simulation needs a simulated balance to trade with.
            patch["paper_equity_usd"] = patch.get("capital_usd", bot.get("capital_usd") or 0.0)
        store_patch = dict(patch)
        if patch.get("mode") and patch["mode"] != bot.get("mode"):
            # A new network starts a fresh Engine v7 loss streak, as the one-click switch does.
            store_patch["engine_state"] = EngineState().to_dict()
        updated = store.update_bot(bot_id, store_patch) or bot
        store.add_event(bot_id, "updated", f"Settings updated: {', '.join(sorted(patch))}",
                        data=patch)
    return _response(updated)


@router.delete("/{bot_id}")
def delete_bot(bot_id: str, auth: BotAuthDep, force: bool = Query(False)) -> dict:
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        if not force and (bot.get("status") == "running" or bot.get("position_side")):
            raise HTTPException(
                status_code=409,
                detail=("This bot is running or still holds a position. Stop and flatten it "
                        "first, or repeat with ?force=true."),
            )
        store.delete_bot(bot_id)
    return {"detail": "Bot deleted"}


@router.post("/{bot_id}/start", response_model=BotResponse)
def start_bot(bot_id: str, auth: BotAuthDep,
              payload: BotStartRequest | None = None) -> BotResponse:
    """Start polling. Validates the wallet and re-confirms mainnet before anything trades."""
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        mode = bot.get("mode") or "paper"
        ensure_live_allowed(auth, mode)
        if mode == "mainnet" and not (payload and payload.confirm_mainnet):
            raise HTTPException(status_code=422, detail=MAINNET_CONFIRMATION_DETAIL)
        _require_wallet(mode, store)
        if bot.get("status") == "running":
            return _response(bot)
        _require_no_live_conflict(mode, store, exclude_bot_id=bot_id, coin=bot_coin(bot))
        start_patch: dict = {"status": "running", "consecutive_errors": 0, "last_error": None}
        # Re-launching an intentionally stopped flat bot waits for the next fresh signal instead of
        # firing immediately on a candle that closed while it was stopped.
        if bot.get("status") == "stopped" and not bot.get("position_side"):
            start_patch["last_candle_ms"] = None
        updated = store.update_bot(bot_id, start_patch) or bot
        store.add_event(bot_id, "started", f"Bot started in {mode} mode",
                        level="warning" if mode == "mainnet" else "info")
    return _response(updated)


@router.post("/{bot_id}/stop", response_model=BotResponse)
async def stop_bot(bot_id: str, auth: BotAuthDep,
                   payload: BotStopRequest | None = None) -> BotResponse:
    """Stop polling. The open position is left alone unless ``close_position`` is set."""
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        if payload and payload.close_position and bot.get("position_side"):
            outcome = await get_runner().flatten_bot(bot_id)
            return _response(outcome.bot)
        updated = store.update_bot(bot_id, {"status": "stopped"}) or bot
        store.add_event(bot_id, "stopped", "Bot stopped")
    return _response(updated)


@router.post("/{bot_id}/tick", response_model=BotTickResponse)
async def tick_bot(bot_id: str, auth: BotAuthDep) -> BotTickResponse:
    """Run one evaluation cycle immediately (the same code path as the poll loop)."""
    with _mapped_errors():
        bot = _bot_or_404(bot_id)
        ensure_live_allowed(auth, bot.get("mode"))
        outcome = await get_runner().tick_bot(bot_id)
    return _outcome_response(outcome)


@router.post("/{bot_id}/switch-mode", response_model=BotTickResponse)
async def switch_bot_mode(bot_id: str, payload: BotSwitchModeRequest,
                          auth: BotAuthDep) -> BotTickResponse:
    """One click from testnet to mainnet (or back, or to paper).

    Validates the target network's wallet, flattens any open position on the *old* network, resets
    the daily P&L and candle bookkeeping, and — unless ``auto_start`` is off — starts the bot and
    evaluates one candle immediately on the new network.
    """
    ensure_live_allowed(auth, payload.target_mode)
    with _mapped_errors():
        bot = _bot_or_404(bot_id)
        # The *old* mode also has to be unlocked: switching away from mainnet still closes a real
        # position on it.
        ensure_live_allowed(auth, bot.get("mode"))
        outcome = await get_runner().switch_bot_mode(
            bot_id, payload.target_mode,
            close_position=payload.close_position,
            auto_start=payload.auto_start,
        )
    return _outcome_response(outcome)


@router.get("/{bot_id}/monitor", response_model=BotMonitorResponse)
async def monitor_bot(bot_id: str, auth: BotAuthDep) -> BotMonitorResponse:
    """Execution health, strategy parity, live rule progress and performance of one bot."""
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        ensure_live_allowed(auth, bot.get("mode"))
        return await asyncio.to_thread(build_bot_monitor, bot, store)


@router.get("/{bot_id}/chart", response_model=BotChartResponse)
async def chart_bot(
    bot_id: str,
    auth: BotAuthDep,
    bars: int = Query(180, ge=30, le=400),
    timeframe: str | None = Query(None),
) -> BotChartResponse:
    """Recent OHLCV candles, strategy overlays, protection levels and fills for the live bot card chart."""
    with _mapped_errors():
        store = _store()
        bot = _bot_or_404(bot_id, store)
        ensure_live_allowed(auth, bot.get("mode"))
        return await asyncio.to_thread(build_bot_chart, bot, store, bars, timeframe)


@router.post("/{bot_id}/flatten", response_model=BotTickResponse)
async def flatten_bot(bot_id: str, auth: BotAuthDep) -> BotTickResponse:
    """Emergency: close the position, cancel resting triggers and stop the bot."""
    with _mapped_errors():
        _bot_or_404(bot_id)
        outcome = await get_runner().flatten_bot(bot_id)
    return _outcome_response(outcome)


@router.get("/{bot_id}/orders", response_model=list[BotOrderResponse])
def list_orders(bot_id: str, auth: BotAuthDep) -> list[BotOrderResponse]:
    with _mapped_errors():
        store = _store()
        _bot_or_404(bot_id, store)
        return [BotOrderResponse.model_validate(o) for o in store.list_orders(bot_id)]


@router.get("/{bot_id}/events", response_model=list[BotEventResponse])
def list_events(bot_id: str, auth: BotAuthDep) -> list[BotEventResponse]:
    with _mapped_errors():
        store = _store()
        _bot_or_404(bot_id, store)
        return [BotEventResponse.model_validate(e) for e in store.list_events(bot_id)]
