"""API models for the one-click Hyperliquid trading bot.

Guardrails that protect real money live in the *models*, so a dangerous request is rejected with a
422 before it reaches any trading code:

- the default mode is ``paper``;
- creating or switching a bot to ``mainnet`` requires an explicit ``confirm_mainnet: true``;
- leverage is capped at 20x and every money field has a sane range.

Nothing here can carry a private key outward: :class:`WalletStatusResponse` only ever reports
booleans, a source and masked addresses.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.coins import SUPPORTED_COINS  # noqa: F401
from app.models import MAX_LEVERAGE, StrategyConfig, StrategyConfigInput

BotMode = Literal["paper", "testnet", "mainnet"]
BotStatus = Literal["stopped", "running", "paused", "error"]
Network = Literal["testnet", "mainnet"]
CoinSymbol = Literal["BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR"]

MAINNET_CONFIRMATION_DETAIL = (
    "Mainnet trades real money: resend with confirm_mainnet=true to acknowledge it"
)


class _MainnetGuard(BaseModel):
    """Shared ``confirm_mainnet`` check for anything that can select a live mode."""

    @model_validator(mode="after")
    def _require_mainnet_confirmation(self):
        if getattr(self, "mode", None) == "mainnet" and not getattr(self, "confirm_mainnet", False):
            raise ValueError(MAINNET_CONFIRMATION_DETAIL)
        return self


# ── Requests ─────────────────────────────────────────────────────────────────

class BotCreate(_MainnetGuard):
    """One-click create: either a saved ``strategy_id`` or an inline ``strategy_config``."""

    name: str = Field(min_length=1, max_length=100)
    strategy_id: Optional[str] = None
    strategy_config: Optional[StrategyConfigInput] = None
    mode: BotMode = "paper"
    capital_usd: float = Field(1000.0, ge=10.0, le=1e9)
    leverage: float = Field(1.0, ge=1.0, le=MAX_LEVERAGE)
    max_position_usd: float = Field(1000.0, ge=10.0, le=1e9)
    max_daily_loss_pct: Optional[float] = Field(None, gt=0, le=100)
    slippage_pct: float = Field(0.5, ge=0.01, le=10.0)
    sync_native_sl_tp: bool = True
    confirm_mainnet: bool = False
    auto_start: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _exactly_one_source(self) -> "BotCreate":
        if bool(self.strategy_id) == bool(self.strategy_config):
            raise ValueError("Provide either strategy_id or strategy_config (not both)")
        return self


class BotUpdate(_MainnetGuard):
    """Capital, caps and mode of a stopped bot. The strategy itself is immutable."""

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    mode: Optional[BotMode] = None
    capital_usd: Optional[float] = Field(None, ge=10.0, le=1e9)
    leverage: Optional[float] = Field(None, ge=1.0, le=MAX_LEVERAGE)
    max_position_usd: Optional[float] = Field(None, ge=10.0, le=1e9)
    max_daily_loss_pct: Optional[float] = Field(None, gt=0, le=100)
    slippage_pct: Optional[float] = Field(None, ge=0.01, le=10.0)
    sync_native_sl_tp: Optional[bool] = None
    confirm_mainnet: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v):
        return v.strip() if isinstance(v, str) else v


class BotStartRequest(BaseModel):
    """``confirm_mainnet`` is re-checked at start, not only at creation."""

    confirm_mainnet: bool = False


class BotStopRequest(BaseModel):
    close_position: bool = False


class BotSwitchModeRequest(BaseModel):
    """One-click testnet <-> mainnet (or paper) switch.

    ``confirm_mainnet`` is re-checked here, not only at creation: moving a working testnet bot onto
    mainnet is the single most expensive click in the product.
    """

    target_mode: BotMode
    confirm_mainnet: bool = False
    close_position: bool = True
    auto_start: bool = True

    @model_validator(mode="after")
    def _require_mainnet_confirmation(self):
        if self.target_mode == "mainnet" and not self.confirm_mainnet:
            raise ValueError(MAINNET_CONFIRMATION_DETAIL)
        return self


class WalletSaveRequest(BaseModel):
    """An API **agent** wallet (trade-only, cannot withdraw)."""

    network: Network
    account_address: str = Field(min_length=42, max_length=42)
    # Never logged or echoed: app.main redacts it out of 422 validation responses too.
    api_private_key: str = Field(min_length=64, max_length=66)
    confirm_mainnet: bool = False

    @model_validator(mode="after")
    def _require_mainnet_confirmation(self) -> "WalletSaveRequest":
        if self.network == "mainnet" and not self.confirm_mainnet:
            raise ValueError(MAINNET_CONFIRMATION_DETAIL)
        return self


class WalletTestRequest(BaseModel):
    network: Network
    coin: CoinSymbol = "BTC"

    @field_validator("coin", mode="before")
    @classmethod
    def _norm_coin(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return "BTC"
        return v.strip().upper() if isinstance(v, str) else v


# ── Responses ────────────────────────────────────────────────────────────────

class WalletStatusResponse(BaseModel):
    """Everything the API will say about stored credentials — never the key itself."""

    network: str
    configured: bool
    source: Literal["env", "vault", "none"]
    account_address_masked: Optional[str] = None
    agent_address_masked: Optional[str] = None


class WalletsResponse(BaseModel):
    testnet: WalletStatusResponse
    mainnet: WalletStatusResponse
    vault_configured: bool


class PositionResponse(BaseModel):
    side: Literal["long", "short"]
    size_btc: float
    entry_price: float
    unrealized_pnl_usd: float = 0.0
    leverage: float = 1.0
    liquidation_price: Optional[float] = None


class AccountSnapshotResponse(BaseModel):
    network: str
    coin: str = "BTC"
    account_value_usd: float
    withdrawable_usd: float
    btc_mid_price: float
    position: Optional[PositionResponse] = None


class BotResponse(BaseModel):
    id: str
    name: str
    strategy_id: Optional[str] = None
    mode: str
    status: str
    config: StrategyConfig
    capital_usd: float
    leverage: float
    max_position_usd: float
    max_daily_loss_pct: Optional[float] = None
    slippage_pct: float
    sync_native_sl_tp: bool = True
    position_side: Optional[str] = None
    position_size_btc: float = 0.0
    entry_price: Optional[float] = None
    watermark: Optional[float] = None
    position_margin_usd: float = 0.0
    liquidation_price: Optional[float] = None
    last_candle_ms: Optional[int] = None
    realized_pnl_usd: float = 0.0
    daily_pnl_usd: float = 0.0
    paper_equity_usd: float = 0.0
    consecutive_errors: int = 0
    last_error: Optional[str] = None
    last_signal_summary: Optional[str] = None
    last_heartbeat_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class BotOrderResponse(BaseModel):
    id: str
    bot_id: str
    created_at: Optional[str] = None
    mode: str
    action: str
    side: str
    size_btc: float = 0.0
    price: float = 0.0
    notional_usd: float = 0.0
    fee_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    reason: Optional[str] = None
    order_ref: Optional[str] = None
    status: str = "filled"
    detail: Optional[str] = None


class BotEventResponse(BaseModel):
    id: str
    bot_id: Optional[str] = None
    created_at: Optional[str] = None
    level: str = "info"
    kind: str
    message: str
    data: Optional[dict] = None


class SignalResponse(BaseModel):
    """The decision a tick acted on, for UI transparency."""

    action: str
    reason: str
    closed_candle_ms: int
    reference_price: float
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    breakeven_stop_price: Optional[float] = None
    breakeven_armed: bool = False
    effective_stop_price: Optional[float] = None
    indicators_snapshot: dict[str, float] = {}
    # Engine v7 (see ``LiveSignalDecision``): entry allocation, pending partial take profit and
    # the loss-streak pause, as the tick judged them.
    effective_size_pct: Optional[float] = None
    partial_tp_price: Optional[float] = None
    partial_tp_taken: bool = False
    consecutive_losses: int = 0
    loss_pause_active: bool = False
    loss_pause_remaining_candles: int = 0


class BotTickResponse(BaseModel):
    bot: BotResponse
    signal: Optional[SignalResponse] = None
    orders: list[BotOrderResponse] = []
    event: Optional[BotEventResponse] = None


class BotStatusResponse(BaseModel):
    """Public, deliberately non-sensitive status probe (no token needed)."""

    auth_required: bool          # a token is needed to touch anything mutating
    auth_configured: bool        # BOT_API_SECRET or an admin allowlist is set on the server
    authenticated: bool          # this caller presented a valid token or admin session
    admin_unlocked: bool = False  # unlocked by an allowlisted account, not by the secret
    auth_method: Optional[Literal["secret", "admin_user", "local_insecure"]] = None
    insecure_local_allowed: bool  # BOT_ALLOW_LOCAL_INSECURE (paper bots only, never live)
    runner_alive: bool
    active_bots_count: int
    env_wallets: dict[str, bool]  # {"testnet": bool, "mainnet": bool} — presence only
    storage_backend: str          # "supabase" | "sqlite" | "unavailable"
    poll_interval_sec: int


class KillAllResponse(BaseModel):
    stopped: int
    bots: list[BotResponse] = []


# ── Execution monitor ────────────────────────────────────────────────────────
#
# One read-only snapshot answering "is this bot actually doing what the backtest said it would?".
# Everything is derived from the bot row, its orders/events and a shadow backtest — nothing here
# writes, so it is safe to poll from a dashboard.

class MonitorAlert(BaseModel):
    severity: Literal["info", "warning", "critical"]
    code: str
    title: str
    detail: str
    timestamp: Optional[str] = None


class ExecutionHealth(BaseModel):
    """Is the runner actually running this bot, on time, without errors?"""

    runner_alive: bool = False
    heartbeat_age_sec: Optional[int] = None
    poll_interval_sec: int = 15
    last_candle_ms: Optional[int] = None
    latest_closed_candle_ms: Optional[int] = None
    next_candle_close_ms: Optional[int] = None
    candle_lag_count: int = 0
    missed_candles_logged: int = 0
    error_events_24h: int = 0
    warning_events_24h: int = 0
    reconciliations_count: int = 0
    consecutive_errors: int = 0
    native_sl_synced_price: Optional[float] = None


class MissedTradeRecord(BaseModel):
    """A shadow-backtest entry or exit with no matching executed order."""

    timestamp: str
    action: Literal["open", "close"]
    side: Literal["long", "short"]
    expected_price: float
    reason: Optional[str] = None


class StrategyParity(BaseModel):
    """The bot's real orders against a shadow backtest of the very same window."""

    window_start_ms: Optional[int] = None
    window_candles: int = 0
    expected_side: Optional[Literal["long", "short"]] = None
    expected_entry_price: Optional[float] = None
    actual_side: Optional[Literal["long", "short"]] = None
    actual_entry_price: Optional[float] = None
    expected_trades: int = 0
    executed_orders: int = 0
    matched_orders: int = 0
    missed_trades: list[MissedTradeRecord] = []
    avg_slippage_bps: Optional[float] = None
    in_sync: bool = True
    detail: Optional[str] = None


class RuleProgressItem(BaseModel):
    """How close one rule is to firing, measured against the live price."""

    section: Literal["buy", "sell", "filter", "short", "cover", "short_filter"]
    label: str
    lhs_value: Optional[float] = None
    rhs_value: Optional[float] = None
    distance_pct: Optional[float] = None
    unit: Literal["price", "pct", "number"] = "number"
    met: bool = False


class ProtectionLevels(BaseModel):
    """Every level that can close the open position, and how near each one is."""

    entry_price: Optional[float] = None
    current_price: Optional[float] = None
    watermark: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    trailing_stop_price: Optional[float] = None
    liquidation_price: Optional[float] = None
    breakeven_trigger_price: Optional[float] = None
    breakeven_lock_price: Optional[float] = None
    breakeven_armed: bool = False
    breakeven_progress_pct: Optional[float] = None
    effective_stop_price: Optional[float] = None
    native_sl_synced_price: Optional[float] = None
    # Engine v7: the pending scale-out level (None once taken, when off, or beyond the full TP).
    partial_tp_price: Optional[float] = None


class EngineV7State(BaseModel):
    """Engine v7 live state of one bot: sizing, partial take profit and the loss-streak pause.

    ``effective_size_pct`` is the allocation the open position was entered with, or — while flat —
    the one the next entry would commit if it fired on the latest closed candle.
    """

    sizing_mode: str = "fixed_pct"
    effective_size_pct: Optional[float] = None
    partial_tp_enabled: bool = False
    partial_tp_pct: Optional[float] = None
    partial_tp_size_pct: Optional[float] = None
    partial_tp_move_sl_to_be: bool = False
    partial_tp_price: Optional[float] = None
    partial_tp_taken: bool = False
    position_realized_pnl_usd: float = 0.0
    consecutive_losses: int = 0
    max_consecutive_losses_pause: int = 0
    loss_pause_candles: int = 0
    loss_pause_active: bool = False
    loss_pause_remaining_candles: int = 0
    loss_pause_until_candle_ms: Optional[int] = None
    loss_pauses: int = 0


class StrategyProgress(BaseModel):
    coin: str = "BTC"
    btc_price: Optional[float] = None
    position_side: Optional[Literal["long", "short"]] = None
    entry_price: Optional[float] = None
    watermark: Optional[float] = None
    unrealized_pnl_usd: float = 0.0
    unrealized_pnl_pct: float = 0.0
    cooldown_remaining_candles: int = 0
    cooldown_total_candles: int = 0
    rules: list[RuleProgressItem] = []
    protection: ProtectionLevels = ProtectionLevels()


class MonitorEquityPoint(BaseModel):
    timestamp: str
    equity: float


class BotPerformance(BaseModel):
    capital_usd: float = 0.0
    current_equity_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    total_pnl_usd: float = 0.0
    roi_pct: float = 0.0
    total_orders: int = 0
    closed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    profit_factor: Optional[float] = None
    total_fees_usd: float = 0.0
    max_drawdown_pct: float = 0.0
    avg_slippage_bps: Optional[float] = None
    equity_curve: list[MonitorEquityPoint] = []


class BotMonitorResponse(BaseModel):
    bot_id: str
    coin: str = "BTC"
    mode: str
    status: str
    checked_at: str
    health: Literal["healthy", "warning", "critical"] = "healthy"
    alerts: list[MonitorAlert] = []
    execution: ExecutionHealth = ExecutionHealth()
    parity: StrategyParity = StrategyParity()
    progress: StrategyProgress = StrategyProgress()
    performance: BotPerformance = BotPerformance()
    engine: EngineV7State = EngineV7State()


class BotChartOrderMarker(BaseModel):
    time: int
    action: str
    side: str
    price: float
    size: float = 0.0
    reason: Optional[str] = None
    realized_pnl_usd: float = 0.0


class BotChartCandles(BaseModel):
    time: list[int]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    volume: list[float]


class BotChartResponse(BaseModel):
    bot_id: str
    coin: str = "BTC"
    timeframe: str
    strategy_timeframe: str
    price_precision: int = 2
    position_side: Optional[Literal["long", "short"]] = None
    candles: BotChartCandles
    overlays: dict[str, list[Optional[float]]] = {}
    levels: ProtectionLevels = ProtectionLevels()
    orders: list[BotChartOrderMarker] = []
