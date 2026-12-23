"""Fail-closed authentication for the trading bot API.

This API is published publicly over Tailscale Funnel and ``/strategies`` / ``/backtest`` have no
user login, so the bot endpoints cannot rely on the deployment being private. Three states:

======================================  =============================  ==========================
Server configuration                    Mutating / credential routes   testnet & mainnet
======================================  =============================  ==========================
``BOT_API_SECRET`` set                  token required (401 without)   allowed with a valid token
``AUTH_ADMIN_EMAILS`` / ``_WALLETS``    admin session required (401)   allowed for an admin session
no secret, ``BOT_ALLOW_LOCAL_INSECURE``  paper bots only               **503, always**
no secret, no admins, no flag           **503, always**                **503, always**
======================================  =============================  ==========================

Three ways to authenticate, in order: ``X-Bot-Token``, ``Authorization: Bearer <BOT_API_SECRET>``,
or ``Authorization: Bearer <session JWT>`` belonging to an account on the admin allowlist (see
:func:`app.services.auth_service.is_admin_user`). An allowlisted account is *equivalent* to holding
the secret — it sets ``token_verified``, so it unlocks testnet, mainnet and the wallet vault — which
is safe precisely because membership is decided by server configuration, never by the request.

``BOT_ALLOW_LOCAL_INSECURE`` is a local-development convenience for simulated (paper) bots only.
It can never unlock a real order or the storing of a live private key: that needs a real secret or
an allowlisted account.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Annotated, Literal, Optional

from fastapi import Depends, Header, HTTPException

from app.config import settings

AuthMethod = Literal["secret", "admin_user", "local_insecure"]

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
    # True only when a real BOT_API_SECRET was presented, or an allowlisted admin account signed
    # the request. Live trading needs this; the insecure local flag never sets it.
    token_verified: bool = False
    auth_method: Optional[AuthMethod] = None
    # Set only for auth_method == "admin_user", so the audit trail can name who acted.
    admin_user_id: Optional[str] = None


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


@dataclass(frozen=True)
class _Headers:
    x_bot_token: str | None = None
    authorization: str | None = None


def _auth_headers(
    x_bot_token: Annotated[str | None, Header(alias="X-Bot-Token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> _Headers:
    return _Headers(x_bot_token=x_bot_token, authorization=authorization)


def _resolve(headers: _Headers) -> BotAuth | None:
    """The strongest identity these headers prove, or ``None`` for an anonymous caller."""
    if verify_token(extract_token(headers.x_bot_token, headers.authorization)):
        return BotAuth(authenticated=True, token_verified=True, auth_method="secret")
    if settings.has_auth_admins:
        # Imported here rather than at module scope: the auth router imports *this* module for
        # its token helpers, so keeping the dependency one-directional at import time leaves
        # bot_auth usable on its own (and keeps the bot routes independent of sign-in).
        from app.services import auth_service

        resolved = auth_service.resolve_session_user(headers.authorization)
        if resolved is not None:
            user, identities, _session_id = resolved
            if auth_service.is_admin_user(user, identities):
                return BotAuth(authenticated=True, token_verified=True,
                               auth_method="admin_user", admin_user_id=user["id"])
    return None


def optional_bot_auth(headers: Annotated[_Headers, Depends(_auth_headers)]) -> BotAuth:
    """Never raises — used by the public ``GET /bots/status`` probe."""
    return _resolve(headers) or BotAuth(authenticated=False, token_verified=False)


def require_bot_auth(headers: Annotated[_Headers, Depends(_auth_headers)]) -> BotAuth:
    """Guard every mutating and credential endpoint.

    ``503`` when the server has no way to authenticate anyone (nothing is reachable), ``401`` when
    it has one and the caller did not present it.
    """
    resolved = _resolve(headers)
    if resolved is not None:
        return resolved
    if settings.bot_api_secret or settings.has_auth_admins:
        raise HTTPException(status_code=401, detail=BAD_TOKEN_DETAIL)
    if settings.bot_allow_local_insecure:
        return BotAuth(authenticated=True, token_verified=False, auth_method="local_insecure")
    raise HTTPException(status_code=503, detail=NO_SECRET_DETAIL)


def ensure_live_allowed(auth: BotAuth, mode: str | None) -> None:
    """Block anything touching real venues unless a real secret authenticated the caller."""
    if mode in LIVE_MODES and not auth.token_verified:
        raise HTTPException(status_code=503, detail=LIVE_LOCKED_DETAIL)


def auth_required() -> bool:
    """Can a caller mutate bots without presenting a token? (Never, unless locally unlocked.)"""
    return (bool(settings.bot_api_secret) or settings.has_auth_admins
            or not settings.bot_allow_local_insecure)


BotAuthDep = Annotated[BotAuth, Depends(require_bot_auth)]
OptionalBotAuthDep = Annotated[BotAuth, Depends(optional_bot_auth)]
