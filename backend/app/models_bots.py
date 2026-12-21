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

from app.models import MAX_LEVERAGE, StrategyConfig, StrategyConfigInput

BotMode = Literal["paper", "testnet", "mainnet"]
BotStatus = Literal["stopped", "running", "paused", "error"]
Network = Literal["testnet", "mainnet"]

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
    indicators_snapshot: dict[str, float] = {}


class BotTickResponse(BaseModel):
    bot: BotResponse
    signal: Optional[SignalResponse] = None
    orders: list[BotOrderResponse] = []
    event: Optional[BotEventResponse] = None


class BotStatusResponse(BaseModel):
    """Public, deliberately non-sensitive status probe (no token needed)."""

    auth_required: bool          # a token is needed to touch anything mutating
    auth_configured: bool        # BOT_API_SECRET is set on the server
    authenticated: bool          # this caller presented a valid token
    insecure_local_allowed: bool  # BOT_ALLOW_LOCAL_INSECURE (paper bots only, never live)
    runner_alive: bool
    active_bots_count: int
    env_wallets: dict[str, bool]  # {"testnet": bool, "mainnet": bool} — presence only
    storage_backend: str          # "supabase" | "sqlite" | "unavailable"
    poll_interval_sec: int


class KillAllResponse(BaseModel):
    stopped: int
    bots: list[BotResponse] = []
