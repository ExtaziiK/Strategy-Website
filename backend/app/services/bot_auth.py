"""Fail-closed authentication for the trading bot API.

This API is published publicly over Tailscale Funnel and ``/strategies`` / ``/backtest`` have no
user login, so the bot endpoints cannot rely on the deployment being private. Three states:

====================================  =============================  ==========================
Server configuration                  Mutating / credential routes   testnet & mainnet
====================================  =============================  ==========================
``BOT_API_SECRET`` set                token required (401 without)   allowed with a valid token
no secret, ``BOT_ALLOW_LOCAL_INSECURE``  paper bots only              **503, always**
no secret, no flag                    **503, always**                **503, always**
====================================  =============================  ==========================

``BOT_ALLOW_LOCAL_INSECURE`` is a local-development convenience for simulated (paper) bots only.
It can never unlock a real order or the storing of a live private key: that needs a real secret.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException

from app.config import settings

NO_SECRET_DETAIL = "Set BOT_API_SECRET on the server to enable trading bot controls"
LIVE_LOCKED_DETAIL = (
    "Set BOT_API_SECRET on the server to enable testnet or mainnet trading. "
    "BOT_ALLOW_LOCAL_INSECURE only ever unlocks paper bots."
)
BAD_TOKEN_DETAIL = "Invalid or missing bot API token"

LIVE_MODES = ("testnet", "mainnet")


@dataclass(frozen=True)
class BotAuth:
    """Outcome of an authentication check."""

    authenticated: bool = False
    # True only when a real BOT_API_SECRET was presented and matched. Live trading needs this;
    # the insecure local flag never sets it.
    token_verified: bool = False


def extract_token(x_bot_token: str | None, authorization: str | None) -> str | None:
    """Token from ``X-Bot-Token`` or ``Authorization: Bearer <token>``."""
    if x_bot_token and x_bot_token.strip():
        return x_bot_token.strip()
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.strip().lower() == "bearer" and value.strip():
            return value.strip()
    return None


def verify_token(token: str | None) -> bool:
    """Constant-time comparison against the configured secret."""
    secret = settings.bot_api_secret
    if not secret or not token:
        return False
    return hmac.compare_digest(token, secret)


def _auth_headers(
    x_bot_token: Annotated[str | None, Header(alias="X-Bot-Token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> str | None:
    return extract_token(x_bot_token, authorization)


def optional_bot_auth(token: Annotated[str | None, Depends(_auth_headers)]) -> BotAuth:
    """Never raises — used by the public ``GET /bots/status`` probe."""
    if verify_token(token):
        return BotAuth(authenticated=True, token_verified=True)
    return BotAuth(authenticated=False, token_verified=False)


def require_bot_auth(token: Annotated[str | None, Depends(_auth_headers)]) -> BotAuth:
    """Guard every mutating and credential endpoint.

    ``503`` when the server has no secret (nothing is reachable), ``401`` when it has one and the
    caller did not present it.
    """
    if settings.bot_api_secret:
        if not verify_token(token):
            raise HTTPException(status_code=401, detail=BAD_TOKEN_DETAIL)
        return BotAuth(authenticated=True, token_verified=True)
    if settings.bot_allow_local_insecure:
        return BotAuth(authenticated=True, token_verified=False)
    raise HTTPException(status_code=503, detail=NO_SECRET_DETAIL)


def ensure_live_allowed(auth: BotAuth, mode: str | None) -> None:
    """Block anything touching real venues unless a real secret authenticated the caller."""
    if mode in LIVE_MODES and not auth.token_verified:
        raise HTTPException(status_code=503, detail=LIVE_LOCKED_DETAIL)


def auth_required() -> bool:
    """Can a caller mutate bots without presenting a token? (Never, unless locally unlocked.)"""
    return bool(settings.bot_api_secret) or not settings.bot_allow_local_insecure


BotAuthDep = Annotated[BotAuth, Depends(require_bot_auth)]
OptionalBotAuthDep = Annotated[BotAuth, Depends(optional_bot_auth)]
