"""API models for sign-in, user profiles and linked identities.

Sign-in is *optional* everywhere: anonymous visitors keep the public backtest preview, and a signed
-in user additionally gets private saved strategies and stored defaults. Nothing here can carry a
secret outward — :class:`UserProfileResponse` reports a display name, an email, linked providers and
preferences, never a token, a nonce or a signature (``app.main`` redacts ``credential`` and
``signature`` out of 422 validation responses too).
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.coins import SUPPORTED_COINS

AuthProvider = Literal["google", "wallet"]
CoinSymbol = Literal["BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR"]
ExchangeName = Literal["binance", "kraken", "hyperliquid"]

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_TIMEFRAME_RE = re.compile(r"^\d+[hdw]$")

MAX_WALLET_LABEL = 32


def _validate_address(value):
    if not isinstance(value, str) or not _ADDRESS_RE.match(value.strip()):
        raise ValueError("address must be a 0x-prefixed 40-hex-character EVM address")
    return value.strip()


# ── Requests ─────────────────────────────────────────────────────────────────

class WalletNonceRequest(BaseModel):
    """Ask for a single-use SIWE challenge for one wallet address."""

    address: str
    # The page the user is signing on, shown inside the message for transparency.
    origin: Optional[str] = None

    _check_address = field_validator("address", mode="before")(_validate_address)


class WalletVerifyRequest(BaseModel):
    """The signature of a previously issued challenge."""

    address: str
    signature: str = Field(min_length=1)
    nonce: str = Field(min_length=1)
    wallet_label: Optional[str] = None

    _check_address = field_validator("address", mode="before")(_validate_address)

    @field_validator("wallet_label", mode="before")
    @classmethod
    def _norm_label(cls, v):
        if not isinstance(v, str):
            return None
        label = v.strip().lower()[:MAX_WALLET_LABEL]
        return label or None


class GoogleAuthRequest(BaseModel):
    """A Google Identity Services ID token (``credential``), verified server-side."""

    credential: str = Field(min_length=1)


class ProfileUpdateRequest(BaseModel):
    """Partial profile update: every field is optional and only what is sent is written."""

    display_name: Optional[str] = Field(None, min_length=1, max_length=60)
    bio: Optional[str] = Field(None, max_length=280)
    # "" clears the avatar; anything else must be an http(s) URL.
    avatar_url: Optional[str] = None
    default_coin: Optional[CoinSymbol] = None
    default_exchange: Optional[ExchangeName] = None
    default_timeframe: Optional[str] = None

    @field_validator("display_name", "bio", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("avatar_url", mode="before")
    @classmethod
    def _check_avatar(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("avatar_url must be a URL")
        url = v.strip()
        if not url:
            return ""  # an explicit clear; the service turns it into NULL
        if not url.startswith(("https://", "http://")):
            raise ValueError("avatar_url must start with https:// or http://")
        return url

    @field_validator("default_coin", mode="before")
    @classmethod
    def _norm_coin(cls, v):
        if v is None:
            return None
        coin = v.strip().upper() if isinstance(v, str) else v
        if coin not in SUPPORTED_COINS:
            raise ValueError(f"default_coin must be one of {', '.join(SUPPORTED_COINS)}")
        return coin

    @field_validator("default_exchange", mode="before")
    @classmethod
    def _norm_exchange(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("default_timeframe", mode="before")
    @classmethod
    def _norm_timeframe(cls, v):
        if v is None:
            return None
        tf = v.strip().lower() if isinstance(v, str) else v
        if not isinstance(tf, str) or not _TIMEFRAME_RE.match(tf):
            raise ValueError("default_timeframe must look like 1h, 4h, 1d or 1w")
        return tf


# ── Responses ────────────────────────────────────────────────────────────────

class AuthConfigResponse(BaseModel):
    """What this server supports, so the frontend can render the right buttons.

    Published unauthenticated and deliberately non-sensitive: a Google *client id* is public by
    design (it ships in every GIS page), and nothing else here identifies a user.
    """

    google_enabled: bool
    google_client_id: Optional[str] = None
    wallet_enabled: bool = True
    storage_backend: str


class WalletNonceResponse(BaseModel):
    nonce: str
    message: str
    expires_at: str


class LinkedIdentityResponse(BaseModel):
    id: str
    provider: AuthProvider
    email: Optional[str] = None
    wallet_address: Optional[str] = None
    wallet_label: Optional[str] = None
    created_at: Optional[str] = None


class UserStatsResponse(BaseModel):
    saved_strategies: int = 0
    # Unowned (user_id IS NULL) strategies, claimable with POST /auth/claim-legacy.
    legacy_strategies: int = 0


class UserProfileResponse(BaseModel):
    id: str
    display_name: str
    email: Optional[str] = None
    avatar_url: Optional[str] = None
    bio: str = ""
    default_coin: str = "BTC"
    default_exchange: str = "binance"
    default_timeframe: str = "1h"
    # Derived from AUTH_ADMIN_EMAILS / AUTH_ADMIN_WALLETS, never stored on the row.
    is_admin: bool = False
    created_at: Optional[str] = None
    last_login_at: Optional[str] = None
    identities: list[LinkedIdentityResponse] = []
    stats: UserStatsResponse = UserStatsResponse()


class AuthSessionResponse(BaseModel):
    token: str
    expires_at: str
    user: UserProfileResponse


class ClaimLegacyResponse(BaseModel):
    claimed: int
