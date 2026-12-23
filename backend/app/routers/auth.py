"""Sign-in, profile and account-linking API.

Sign-in is optional: nothing here is required to backtest, and the only route that *must* answer
``401`` for a stale token is ``GET /auth/me`` (so the frontend knows to clear it). The cryptography
lives in :mod:`app.services.auth_service`; this module is the HTTP skin over it.

``POST /auth/claim-legacy`` is the one privileged route: it moves every unowned strategy into one
account, so once an admin allowlist is configured it is restricted to an admin session or
``BOT_API_SECRET``.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException

from app.config import settings
from app.database import DatabaseNotConfigured
from app.models_auth import (
    AuthConfigResponse,
    AuthSessionResponse,
    ClaimLegacyResponse,
    GoogleAuthRequest,
    ProfileUpdateRequest,
    UserProfileResponse,
    WalletNonceRequest,
    WalletNonceResponse,
    WalletVerifyRequest,
)
from app.services import auth_service, auth_store
from app.services.auth_service import AuthContextDep, CurrentUserDep
from app.services.auth_store import AuthStoreError, IdentityConflictError
from app.services.bot_auth import extract_token, verify_token

log = logging.getLogger(__name__)
router = APIRouter()

UserAgentDep = Annotated[str | None, Header(alias="User-Agent")]
BotTokenDep = Annotated[str | None, Header(alias="X-Bot-Token")]


@contextmanager
def _mapped_errors():
    """Turn service-layer failures into HTTP answers with no stack traces leaking outward."""
    try:
        yield
    except HTTPException:
        raise
    except auth_service.GoogleNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from None
    except IdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except auth_service.IdentityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except auth_service.LastIdentityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except AuthStoreError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


# ── Discovery (public) ───────────────────────────────────────────────────────

@router.get("/config", response_model=AuthConfigResponse)
def auth_config() -> AuthConfigResponse:
    """Which sign-in methods this server supports.

    Read at page load so configuring ``GOOGLE_CLIENT_ID`` on the server activates the Google button
    in an already-deployed frontend — no rebuild, no redeploy. A Google *client id* is public by
    design; nothing else here is sensitive.
    """
    client_id = settings.google_client_id.strip()
    storage_backend = "unavailable"
    try:
        storage_backend = auth_store.get_store().backend
    except Exception as exc:  # noqa: BLE001 - the probe must answer even with a broken store
        log.warning("Auth config probe could not read the store: %s", exc)
    return AuthConfigResponse(
        google_enabled=bool(client_id),
        google_client_id=client_id or None,
        wallet_enabled=True,
        storage_backend=storage_backend,
    )


# ── Wallet sign-in (Rabby / MetaMask / any injected EVM wallet) ──────────────

@router.post("/wallet/nonce", response_model=WalletNonceResponse)
def wallet_nonce(payload: WalletNonceRequest) -> WalletNonceResponse:
    """Issue the single-use EIP-4361 challenge the wallet has to sign."""
    with _mapped_errors():
        return WalletNonceResponse(**auth_service.issue_wallet_nonce(payload.address, payload.origin))


@router.post("/wallet/verify", response_model=AuthSessionResponse)
def wallet_verify(payload: WalletVerifyRequest, user_agent: UserAgentDep = None) -> AuthSessionResponse:
    """Exchange a signed challenge for a session."""
    with _mapped_errors():
        return AuthSessionResponse(**auth_service.authenticate_wallet(
            payload.address, payload.signature, payload.nonce,
            wallet_label=payload.wallet_label, user_agent=user_agent,
        ))


# ── Google sign-in ───────────────────────────────────────────────────────────

@router.post("/google", response_model=AuthSessionResponse)
def google_sign_in(payload: GoogleAuthRequest, user_agent: UserAgentDep = None) -> AuthSessionResponse:
    """Exchange a Google Identity Services ID token for a session."""
    with _mapped_errors():
        return AuthSessionResponse(**auth_service.authenticate_google(
            payload.credential, user_agent=user_agent))


# ── Profile ──────────────────────────────────────────────────────────────────

@router.get("/me", response_model=UserProfileResponse)
def me(user: CurrentUserDep) -> UserProfileResponse:
    """The signed-in profile. ``401`` tells the frontend to drop a stale token."""
    with _mapped_errors():
        return auth_service.build_user_profile(user, user["identities"])


@router.patch("/profile", response_model=UserProfileResponse)
def update_profile(payload: ProfileUpdateRequest, user: CurrentUserDep) -> UserProfileResponse:
    """Update display name, bio, avatar and the defaults the strategy builder pre-fills."""
    with _mapped_errors():
        # exclude_none keeps an omitted field from nulling a NOT NULL column; the avatar is cleared
        # with an explicit "" instead (see ProfileUpdateRequest).
        return auth_service.update_profile(
            user["id"], payload.model_dump(exclude_unset=True, exclude_none=True))


# ── Account linking ──────────────────────────────────────────────────────────

@router.post("/link/wallet", response_model=UserProfileResponse)
def link_wallet(payload: WalletVerifyRequest, user: CurrentUserDep) -> UserProfileResponse:
    """Add a wallet to this account (``409`` if another account already owns it)."""
    with _mapped_errors():
        return auth_service.link_wallet(
            user["id"], payload.address, payload.signature, payload.nonce,
            wallet_label=payload.wallet_label,
        )


@router.post("/link/google", response_model=UserProfileResponse)
def link_google(payload: GoogleAuthRequest, user: CurrentUserDep) -> UserProfileResponse:
    """Add a Google account to this account (``409`` if another account already owns it)."""
    with _mapped_errors():
        return auth_service.link_google(user["id"], payload.credential)


@router.delete("/unlink/{identity_id}", response_model=UserProfileResponse)
def unlink_identity(identity_id: str, user: CurrentUserDep) -> UserProfileResponse:
    """Remove a linked sign-in method. The last one cannot be removed (``400``)."""
    with _mapped_errors():
        return auth_service.unlink_identity(user["id"], identity_id)


# ── Legacy strategies ────────────────────────────────────────────────────────

@router.post("/claim-legacy", response_model=ClaimLegacyResponse)
def claim_legacy(user: CurrentUserDep, x_bot_token: BotTokenDep = None,
                 authorization: Annotated[str | None, Header()] = None) -> ClaimLegacyResponse:
    """Take ownership of every unowned strategy.

    Harmless on a single-operator deployment (which is what the unowned rows are a leftover of),
    but on a server that *has* named its admins it must not let the first visitor to sign in sweep
    up the shared library: there it needs an allowlisted account or ``BOT_API_SECRET``.
    """
    if settings.has_auth_admins and not user.get("is_admin"):
        if not verify_token(extract_token(x_bot_token, authorization)):
            raise HTTPException(
                status_code=403,
                detail="Only an allowlisted admin account can claim unowned strategies",
            )
    with _mapped_errors():
        try:
            claimed = auth_service.claim_legacy_strategies(user["id"])
        except DatabaseNotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502, detail=f"Failed to claim strategies: {exc}") from None
    return ClaimLegacyResponse(claimed=claimed)


# ── Sessions ─────────────────────────────────────────────────────────────────

@router.post("/logout")
def logout(context: AuthContextDep) -> dict:
    """Revoke the session this request authenticated with."""
    with _mapped_errors():
        auth_service.logout(context.session_id)
    return {"detail": "Signed out"}


@router.post("/logout-all")
def logout_all(context: AuthContextDep) -> dict:
    """Revoke every session of this account, on every device."""
    with _mapped_errors():
        auth_service.logout_all(context.user_id)
    return {"detail": "Signed out of all sessions"}
