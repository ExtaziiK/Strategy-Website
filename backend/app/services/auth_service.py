"""Sign-in: SIWE wallet challenges, Google ID tokens, sessions and the admin allowlist.

Two ways in, one profile out:

- **Wallet (Rabby / MetaMask / any injected EVM wallet).** The server issues a single-use EIP-4361
  challenge, the wallet signs it with EIP-191 ``personal_sign``, and :func:`verify_wallet_signature`
  recovers the signer with ``eth-account`` and compares it to the address the challenge was issued
  to. The nonce is burned by the same conditional write that validates it (see
  :meth:`app.services.auth_store.AuthStore.consume_nonce`), so a captured signature cannot be
  replayed.
- **Google.** The Identity Services ID token is verified here against Google's cached RS256 JWKS
  with ``cryptography`` — signature, ``iss``, ``aud``, ``exp`` and ``email_verified`` — never
  trusted as-is and never forwarded anywhere.

Sessions are stateless HS256 JWTs signed with ``AUTH_SECRET``; ``auth_sessions`` stores only the
session id, so signing out revokes a token that has not expired yet. No password, token or private
key is ever stored.

``AUTH_ADMIN_EMAILS`` / ``AUTH_ADMIN_WALLETS`` make a session equivalent to presenting
``BOT_API_SECRET`` for the trading bot routes (see :mod:`app.services.bot_auth`) — that is the only
privilege a user account can hold, and it is granted by server configuration, never by anything a
request can say about itself.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import to_checksum_address
from fastapi import Depends, Header, HTTPException

from app.config import settings
from app.database import DatabaseNotConfigured, get_supabase
from app.models_auth import (
    LinkedIdentityResponse,
    UserProfileResponse,
    UserStatsResponse,
)
from app.services import auth_store
from app.services.auth_store import IdentityConflictError  # noqa: F401 (re-exported for the router)

log = logging.getLogger(__name__)

NONCE_TTL_SECONDS = 300  # a challenge is valid for 5 minutes
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
JWKS_TTL_SECONDS = 3600
# An unknown ``kid`` on a fresh key set forces a refresh (Google may just have rotated), but at most
# this often: the ``kid`` is attacker-controlled, so forged credentials with random ids must not turn
# every sign-in attempt into an outbound call to Google (and get us rate-limited there).
JWKS_FORCED_REFRESH_SECONDS = 60
CLOCK_SKEW_SECONDS = 60

SIWE_STATEMENT = (
    "Sign in to HyperBacktest. This proves you own this wallet. "
    "It is not a transaction and costs no gas."
)
DEFAULT_SIWE_DOMAIN = "hyperbacktest.app"

MAX_USER_AGENT = 300

SIGN_IN_DETAIL = "Sign in to continue"


# ── Errors ───────────────────────────────────────────────────────────────────

class AuthError(RuntimeError):
    """The caller could not be authenticated (mapped to 401)."""


class GoogleNotConfiguredError(RuntimeError):
    """GOOGLE_CLIENT_ID is not set on this server (mapped to 503)."""


class IdentityNotFound(RuntimeError):
    """No such linked sign-in method on this account (mapped to 404)."""


class LastIdentityError(RuntimeError):
    """Refusing to unlink the only way left into this account (mapped to 400)."""


# ── Signing key ──────────────────────────────────────────────────────────────

_ephemeral_key: bytes | None = None
_key_lock = threading.Lock()


def _signing_key() -> bytes:
    """Key the session JWTs are signed with.

    ``AUTH_SECRET`` first, then ``BOT_API_SECRET`` (one secret is enough to run everything), and
    finally a process-ephemeral key so local development works with no configuration at all — at
    the cost of invalidating every session on restart, which is exactly what you want from a
    deployment that forgot to set a secret.
    """
    global _ephemeral_key
    secret = settings.auth_secret.strip()
    if secret:
        return hashlib.sha256(b"hyperbacktest-auth-v1:" + secret.encode()).digest()
    bot_secret = settings.bot_api_secret.strip()
    if bot_secret:
        return hashlib.sha256(b"hyperbacktest-auth-bot-v1:" + bot_secret.encode()).digest()
    if _ephemeral_key is None:
        with _key_lock:
            if _ephemeral_key is None:
                _ephemeral_key = secrets.token_bytes(32)
                log.warning(
                    "Auth: neither AUTH_SECRET nor BOT_API_SECRET is set; signing sessions with a "
                    "process-ephemeral key (everyone is signed out on restart)")
    return _ephemeral_key


# ── HS256 JWTs (stdlib only) ─────────────────────────────────────────────────

def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64url_decode(segment: str) -> bytes:
    padding_needed = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding_needed)


def mint_session_token(user_id: str, session_id: str, expires_ts: int) -> str:
    """Sign ``{sub, jti, iat, exp}`` as a compact HS256 JWT."""
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"},
                                       separators=(",", ":")).encode())
    payload = _b64url_encode(json.dumps(
        {"sub": user_id, "jti": session_id, "iat": int(time.time()), "exp": int(expires_ts)},
        separators=(",", ":"),
    ).encode())
    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(_signing_key(), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(signature)}"


def decode_session_token(token: str) -> dict | None:
    """Verified claims, or ``None`` for anything tampered with, unsigned, or expired."""
    if not token or token.count(".") != 2:
        return None
    header_b64, payload_b64, signature_b64 = token.split(".")
    try:
        header = json.loads(_b64url_decode(header_b64))
        signature = _b64url_decode(signature_b64)
    except (ValueError, json.JSONDecodeError):
        return None
    # "alg": "none" and an algorithm swap are both rejected before any comparison happens.
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        return None
    expected = hmac.new(_signing_key(), f"{header_b64}.{payload_b64}".encode(),
                        hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("sub") or not payload.get("jti"):
        return None
    try:
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
    except (TypeError, ValueError):
        return None
    return payload


# ── HTTP (Google JWKS) ───────────────────────────────────────────────────────

_client: httpx.Client | None = None
_http_lock = threading.Lock()


def _http() -> httpx.Client:
    """Shared, pooled HTTP client (created on first use, re-created after ``close()``)."""
    global _client
    if _client is None:
        with _http_lock:
            if _client is None:
                _client = httpx.Client(timeout=10.0,
                                       headers={"User-Agent": "hyperbacktest-auth/1.0"})
    return _client


def close() -> None:
    """Release the HTTP client (called on application shutdown)."""
    global _client
    with _http_lock:
        if _client is not None:
            _client.close()
            _client = None


# ── Google ID tokens ─────────────────────────────────────────────────────────

_jwks: dict[str, dict] = {}
_jwks_expiry: float = 0.0
_jwks_forced_at: float = float("-inf")   # last refresh forced by an unknown kid
_jwks_lock = threading.Lock()


def reset_jwks_cache() -> None:
    """Forget the cached Google signing keys (used by tests)."""
    global _jwks, _jwks_expiry, _jwks_forced_at
    with _jwks_lock:
        _jwks = {}
        _jwks_expiry = 0.0
        _jwks_forced_at = float("-inf")


def _cache_seconds(response) -> int:
    """``max-age`` from the response, clamped to a sane window."""
    header = (response.headers.get("Cache-Control") or "")
    for part in header.split(","):
        part = part.strip().lower()
        if part.startswith("max-age="):
            try:
                return max(60, min(int(part.split("=", 1)[1]), 24 * 3600))
            except ValueError:
                break
    return JWKS_TTL_SECONDS


def _fetch_google_keys() -> dict[str, dict]:
    """Google's current RS256 public keys, keyed by ``kid``."""
    global _jwks, _jwks_expiry
    try:
        response = _http().get(GOOGLE_CERTS_URL)
        response.raise_for_status()
        keys = {key["kid"]: key for key in (response.json().get("keys") or []) if key.get("kid")}
    except Exception as exc:  # noqa: BLE001 - any failure here is just "cannot verify right now"
        raise AuthError(f"Could not reach Google to verify this sign-in: {exc}") from exc
    if not keys:
        raise AuthError("Google returned no signing keys")
    with _jwks_lock:
        _jwks = keys
        _jwks_expiry = time.time() + _cache_seconds(response)
    return keys


def _google_key(kid: str) -> dict:
    """One signing key, refreshing the cache once if ``kid`` is unknown (Google rotates them)."""
    global _jwks_forced_at
    with _jwks_lock:
        cached, fresh = dict(_jwks), _jwks_expiry > time.time()
        if fresh and kid not in cached:
            now = time.time()
            if now - _jwks_forced_at < JWKS_FORCED_REFRESH_SECONDS:
                raise AuthError("This Google sign-in was signed with an unknown key")
            _jwks_forced_at = now
    if fresh and kid in cached:
        return cached[kid]
    keys = _fetch_google_keys()
    if kid not in keys:
        raise AuthError("This Google sign-in was signed with an unknown key")
    return keys[kid]


def _rsa_public_key(jwk: dict):
    try:
        n = int.from_bytes(_b64url_decode(jwk["n"]), "big")
        e = int.from_bytes(_b64url_decode(jwk["e"]), "big")
    except (KeyError, ValueError) as exc:
        raise AuthError("Google returned a malformed signing key") from exc
    return rsa.RSAPublicNumbers(e, n).public_key()


def verify_google_id_token(credential: str) -> dict:
    """Fully verified Google ID token claims.

    Checks the RS256 signature against Google's JWKS *and* every claim that makes the token mean
    anything: it was issued by Google, for **this** client id, has not expired, and belongs to a
    verified email address.
    """
    client_id = settings.google_client_id.strip()
    if not client_id:
        raise GoogleNotConfiguredError(
            "Google Sign-In is not configured on this server (set GOOGLE_CLIENT_ID)")
    token = (credential or "").strip()
    if token.count(".") != 2:
        raise AuthError("Malformed Google credential")
    header_b64, payload_b64, signature_b64 = token.split(".")
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        signature = _b64url_decode(signature_b64)
    except (ValueError, json.JSONDecodeError) as exc:
        raise AuthError("Malformed Google credential") from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AuthError("Malformed Google credential")
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise AuthError("Unsupported Google credential signature")

    public_key = _rsa_public_key(_google_key(header["kid"]))
    try:
        public_key.verify(signature, f"{header_b64}.{payload_b64}".encode(),
                          padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise AuthError("Invalid Google credential signature") from exc

    if payload.get("iss") not in GOOGLE_ISSUERS:
        raise AuthError("This credential was not issued by Google")
    if payload.get("aud") != client_id:
        raise AuthError("This Google credential was issued for a different application")
    try:
        if int(payload.get("exp", 0)) <= time.time() - CLOCK_SKEW_SECONDS:
            raise AuthError("This Google sign-in has expired, please try again")
    except (TypeError, ValueError) as exc:
        raise AuthError("Malformed Google credential") from exc
    if not str(payload.get("sub") or "").strip():
        raise AuthError("This Google credential identifies no account")
    email = str(payload.get("email") or "").strip().lower()
    if not email:
        raise AuthError("This Google account has no email address")
    if payload.get("email_verified") is not True:
        raise AuthError("This Google account's email address is not verified")
    return payload


# ── Wallet (SIWE / EIP-4361) ─────────────────────────────────────────────────

def normalize_eth_address(address: str) -> tuple[str, str]:
    """``(checksummed, lowercase)`` for a ``0x…`` address, or :class:`AuthError`."""
    try:
        checksummed = to_checksum_address((address or "").strip())
    except Exception as exc:  # noqa: BLE001 - eth_utils raises several types here
        raise AuthError("Invalid wallet address") from exc
    return checksummed, checksummed.lower()


def _siwe_domain_and_uri(origin: str | None) -> tuple[str, str]:
    """``(domain, uri)`` for the message, from the page the user is signing on."""
    raw = (origin or "").strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        return raw.split("://", 1)[1].split("/", 1)[0], raw
    if raw and "/" not in raw and " " not in raw:
        return raw, f"https://{raw}"
    return DEFAULT_SIWE_DOMAIN, f"https://{DEFAULT_SIWE_DOMAIN}"


def _siwe_message(address: str, nonce: str, issued_at: str, expires_at: str,
                  origin: str | None) -> str:
    domain, uri = _siwe_domain_and_uri(origin)
    return (
        f"{domain} wants you to sign in with your Ethereum account:\n"
        f"{address}\n"
        f"\n"
        f"{SIWE_STATEMENT}\n"
        f"\n"
        f"URI: {uri}\n"
        f"Version: 1\n"
        f"Chain ID: 1\n"
        f"Nonce: {nonce}\n"
        f"Issued At: {issued_at}\n"
        f"Expiration Time: {expires_at}"
    )


def issue_wallet_nonce(address: str, origin: str | None = None) -> dict:
    """Create a single-use challenge for one address and return what the wallet must sign."""
    checksummed, lowercase = normalize_eth_address(address)
    nonce = secrets.token_hex(16)
    issued = datetime.now(timezone.utc)
    expires = issued + timedelta(seconds=NONCE_TTL_SECONDS)
    issued_at, expires_at = issued.isoformat(), expires.isoformat()
    message = _siwe_message(checksummed, nonce, issued_at, expires_at, origin)
    auth_store.get_store().create_nonce(nonce, lowercase, message, expires_at)
    return {"nonce": nonce, "message": message, "expires_at": expires_at}


def verify_wallet_signature(address: str, signature: str, nonce: str) -> tuple[str, str]:
    """Burn the challenge and prove the caller controls ``address``.

    Returns ``(checksummed, lowercase)``. The nonce is consumed *before* the signature is checked,
    so even a failed attempt cannot be retried against the same challenge.
    """
    checksummed, lowercase = normalize_eth_address(address)
    row = auth_store.get_store().consume_nonce(nonce, lowercase, auth_store.now_iso())
    if row is None:
        raise AuthError("Invalid or expired sign-in challenge")
    try:
        recovered = Account.recover_message(encode_defunct(text=row["message"]),
                                            signature=signature)
    except Exception as exc:  # noqa: BLE001 - eth-account raises many shapes for bad input
        raise AuthError("Invalid wallet signature") from exc
    if not hmac.compare_digest(recovered.lower(), lowercase):
        raise AuthError("Invalid wallet signature")
    return checksummed, lowercase


# ── Admin allowlist ──────────────────────────────────────────────────────────

def is_admin_user(user: dict, identities: list[dict]) -> bool:
    """Is this account allowlisted to operate the live trading bots?

    Decided entirely by ``AUTH_ADMIN_EMAILS`` / ``AUTH_ADMIN_WALLETS`` on the server, matched
    against *verified* identities only — a Google email Google itself vouched for, or a wallet
    address proven by signature. ``users.email`` is a denormalised copy of whichever Google identity
    was linked last and is deliberately **not** consulted here: an identity that has been unlinked
    must lose its privileges the moment it is gone, even if the column has not caught up yet.
    """
    emails, wallets = settings.admin_emails_set, settings.admin_wallets_set
    if emails:
        for identity in identities:
            if identity.get("provider") == "google":
                if (identity.get("email") or "").strip().lower() in emails:
                    return True
    if wallets:
        for identity in identities:
            if identity.get("provider") == "wallet":
                if (identity.get("provider_subject") or "").strip().lower() in wallets:
                    return True
    return False


# ── Strategy bookkeeping (best effort: sign-in works without Supabase) ───────

def _count_strategies(query_builder) -> int:
    rows = query_builder.execute().data or []
    return len(rows)


def _strategy_stats(user_id: str) -> UserStatsResponse:
    """Saved / claimable strategy counts, or zeros if the table cannot answer."""
    try:
        db = get_supabase()
        saved = _count_strategies(db.table("strategies").select("id").eq("user_id", user_id))
        legacy = _count_strategies(db.table("strategies").select("id").is_("user_id", "null"))
    except DatabaseNotConfigured:
        return UserStatsResponse()
    except Exception as exc:  # noqa: BLE001 - a profile must render without the user_id column
        log.debug("Strategy stats unavailable (non-fatal): %s", exc)
        return UserStatsResponse()
    return UserStatsResponse(saved_strategies=saved, legacy_strategies=legacy)


def claim_legacy_strategies(user_id: str) -> int:
    """Assign every unowned (``user_id IS NULL``) strategy to ``user_id``; returns how many."""
    db = get_supabase()
    rows = db.table("strategies").update({"user_id": user_id}).is_("user_id", "null").execute().data
    return len(rows or [])


# ── Profiles ─────────────────────────────────────────────────────────────────

def build_user_profile(user: dict, identities: list[dict]) -> UserProfileResponse:
    """The full profile ``/auth/me`` returns, including derived admin status and counts."""
    return UserProfileResponse(
        id=user["id"],
        display_name=user.get("display_name") or "Trader",
        email=user.get("email"),
        avatar_url=user.get("avatar_url"),
        bio=user.get("bio") or "",
        default_coin=user.get("default_coin") or "BTC",
        default_exchange=user.get("default_exchange") or "binance",
        default_timeframe=user.get("default_timeframe") or "1h",
        is_admin=is_admin_user(user, identities),
        created_at=user.get("created_at"),
        last_login_at=user.get("last_login_at"),
        identities=[
            LinkedIdentityResponse(
                id=identity["id"],
                provider=identity["provider"],
                email=identity.get("email"),
                wallet_address=identity.get("wallet_address"),
                wallet_label=identity.get("wallet_label"),
                created_at=identity.get("created_at"),
            )
            for identity in identities
        ],
        stats=_strategy_stats(user["id"]),
    )


def _profile_of(user_id: str) -> UserProfileResponse:
    store = auth_store.get_store()
    user = store.get_user(user_id)
    if user is None:
        raise AuthError("This account no longer exists")
    return build_user_profile(user, store.list_identities(user_id))


# ── Sessions ─────────────────────────────────────────────────────────────────

def _start_session(user: dict, provider: str, user_agent: str | None) -> dict:
    """Mint a token for ``user`` and record it so it can be revoked."""
    store = auth_store.get_store()
    expires = datetime.now(timezone.utc) + timedelta(days=max(1, settings.auth_session_ttl_days))
    expires_at = expires.isoformat()
    session = store.create_session({
        "user_id": user["id"],
        "provider": provider,
        "user_agent": (user_agent or "")[:MAX_USER_AGENT] or None,
        "expires_at": expires_at,
    })
    return {
        "token": mint_session_token(user["id"], session["id"], int(expires.timestamp())),
        "expires_at": expires_at,
        "user": build_user_profile(user, store.list_identities(user["id"])),
    }


def logout(session_id: str) -> None:
    auth_store.get_store().revoke_session(session_id, auth_store.now_iso())


def logout_all(user_id: str) -> None:
    auth_store.get_store().revoke_all_user_sessions(user_id, auth_store.now_iso())


# ── Sign-in ──────────────────────────────────────────────────────────────────

def _display_name_from_email(email: str) -> str:
    local = email.split("@", 1)[0].replace(".", " ").replace("_", " ").strip()
    return local.title() if local else "Trader"


def _display_name_from_address(checksummed: str) -> str:
    return f"{checksummed[:6]}…{checksummed[-4:]}"


def authenticate_wallet(address: str, signature: str, nonce: str,
                        wallet_label: str | None = None,
                        user_agent: str | None = None) -> dict:
    """Verify a SIWE signature, find or create the matching account, and start a session."""
    checksummed, lowercase = verify_wallet_signature(address, signature, nonce)
    store = auth_store.get_store()
    identity = store.find_identity("wallet", lowercase)
    if identity is None:
        user = store.create_user({
            "display_name": _display_name_from_address(checksummed),
            "last_login_at": auth_store.now_iso(),
        })
        store.create_identity({
            "user_id": user["id"], "provider": "wallet", "provider_subject": lowercase,
            "wallet_address": checksummed, "wallet_label": wallet_label,
        })
    else:
        user = store.get_user(identity["user_id"])
        if user is None:  # the account was deleted but its identity row survived
            raise AuthError("This account no longer exists")
        patch = {"wallet_address": checksummed}
        if wallet_label:
            patch["wallet_label"] = wallet_label
        store.update_identity(identity["id"], patch)
        user = store.update_user(user["id"], {"last_login_at": auth_store.now_iso()}) or user
    return _start_session(user, "wallet", user_agent)


def authenticate_google(credential: str, user_agent: str | None = None) -> dict:
    """Verify a Google ID token, find or create the matching account, and start a session."""
    claims = verify_google_id_token(credential)
    subject = str(claims["sub"]).strip()
    email = str(claims.get("email") or "").strip().lower()
    name = str(claims.get("name") or "").strip()
    picture = str(claims.get("picture") or "").strip() or None

    store = auth_store.get_store()
    identity = store.find_identity("google", subject)
    if identity is None:
        user = store.create_user({
            "display_name": name or _display_name_from_email(email),
            "email": email,
            "avatar_url": picture,
            "last_login_at": auth_store.now_iso(),
        })
        store.create_identity({
            "user_id": user["id"], "provider": "google", "provider_subject": subject,
            "email": email,
        })
    else:
        user = store.get_user(identity["user_id"])
        if user is None:
            raise AuthError("This account no longer exists")
        store.update_identity(identity["id"], {"email": email})
        # Google is authoritative for the email; the avatar only fills a gap the user left.
        patch = {"email": email, "last_login_at": auth_store.now_iso()}
        if picture and not user.get("avatar_url"):
            patch["avatar_url"] = picture
        user = store.update_user(user["id"], patch) or user
    return _start_session(user, "google", user_agent)


# ── Linking & unlinking ──────────────────────────────────────────────────────

def link_wallet(user_id: str, address: str, signature: str, nonce: str,
                wallet_label: str | None = None) -> UserProfileResponse:
    """Add a proven wallet to an existing account (409 if another account already owns it)."""
    checksummed, lowercase = verify_wallet_signature(address, signature, nonce)
    store = auth_store.get_store()
    existing = store.find_identity("wallet", lowercase)
    if existing is not None:
        if existing["user_id"] != user_id:
            raise IdentityConflictError("That wallet is already linked to another account")
        patch = {"wallet_address": checksummed}
        if wallet_label:
            patch["wallet_label"] = wallet_label
        store.update_identity(existing["id"], patch)  # idempotent re-link
    else:
        store.create_identity({
            "user_id": user_id, "provider": "wallet", "provider_subject": lowercase,
            "wallet_address": checksummed, "wallet_label": wallet_label,
        })
    return _profile_of(user_id)


def link_google(user_id: str, credential: str) -> UserProfileResponse:
    """Add a verified Google account (409 if another account already owns it)."""
    claims = verify_google_id_token(credential)
    subject = str(claims["sub"]).strip()
    email = str(claims.get("email") or "").strip().lower()
    picture = str(claims.get("picture") or "").strip() or None

    store = auth_store.get_store()
    existing = store.find_identity("google", subject)
    if existing is not None:
        if existing["user_id"] != user_id:
            raise IdentityConflictError("That Google account is already linked to another account")
        store.update_identity(existing["id"], {"email": email})  # idempotent re-link
    else:
        store.create_identity({
            "user_id": user_id, "provider": "google", "provider_subject": subject, "email": email,
        })
    user = store.get_user(user_id)
    if user is None:
        raise AuthError("This account no longer exists")
    patch = {}
    if not user.get("email"):
        patch["email"] = email
    if picture and not user.get("avatar_url"):
        patch["avatar_url"] = picture
    if patch:
        store.update_user(user_id, patch)
    return _profile_of(user_id)


def unlink_identity(user_id: str, identity_id: str) -> UserProfileResponse:
    """Remove a linked sign-in method, never the last one."""
    store = auth_store.get_store()
    identity = store.get_identity(identity_id)
    if identity is None or identity.get("user_id") != user_id:
        raise IdentityNotFound("No such sign-in method on this account")
    identities = store.list_identities(user_id)
    if len(identities) <= 1:
        raise LastIdentityError(
            "This is the only way to sign in to this account. Link another one first.")
    store.delete_identity(identity_id)
    if identity.get("provider") == "google":
        # users.email is only ever a copy of a linked Google identity. Re-point it at whichever
        # Google account is still linked, or clear it when none is — an unlinked address must not
        # keep showing on the profile after the identity that vouched for it is gone.
        remaining_google = [i for i in identities
                            if i["id"] != identity_id and i.get("provider") == "google"]
        store.update_user(user_id, {
            "email": remaining_google[0].get("email") if remaining_google else None,
        })
    return _profile_of(user_id)


def update_profile(user_id: str, patch: dict) -> UserProfileResponse:
    """Apply a validated :class:`~app.models_auth.ProfileUpdateRequest` patch."""
    if "avatar_url" in patch and not patch["avatar_url"]:
        patch["avatar_url"] = None  # "" means "clear it"
    if patch:
        auth_store.get_store().update_user(user_id, patch)
    return _profile_of(user_id)


# ── Session resolution & FastAPI dependencies ────────────────────────────────

@dataclass(frozen=True)
class AuthContext:
    """A resolved session: who it is, how they signed in, and which session to revoke."""

    user: dict
    identities: list[dict]
    session_id: str

    @property
    def user_id(self) -> str:
        return self.user["id"]

    @property
    def is_admin(self) -> bool:
        return is_admin_user(self.user, self.identities)


def _is_expired(iso_str: str | None) -> bool:
    """Has this ISO-8601 instant already passed?

    Postgres, SQLite and Supabase each hand back a slightly different spelling of the same moment
    (``…Z``, ``…+00``, with or without microseconds), so comparing the strings lexicographically
    silently mis-sorts them. Parse first, compare afterwards. An unparseable timestamp is treated as
    expired: a session whose expiry cannot be read is not one to trust.
    """
    raw = (iso_str or "").strip()
    if not raw:
        return False  # no expiry recorded at all — the JWT's own ``exp`` still applies
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    # "+00" / "-05" — a bare-hour offset that fromisoformat only accepts from Python 3.11. The
    # index check keeps the leading "-" of a date-only string from being read as an offset.
    sign_at = len(raw) - 3
    if sign_at > 10 and raw[sign_at] in "+-" and raw[-2:].isdigit():
        raw = f"{raw}:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        log.warning("Auth: unreadable session expiry %r; treating the session as expired", iso_str)
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)  # naive timestamps are stored as UTC
    return parsed <= datetime.now(timezone.utc)


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.strip().lower() == "bearer" and value.strip():
        return value.strip()
    return None


def resolve_session_user(authorization: str | None) -> tuple[dict, list[dict], str] | None:
    """``(user, identities, session_id)`` for a valid, unrevoked, unexpired session.

    Returns ``None`` — rather than raising — for every way a token can fail, so callers decide
    whether that means "anonymous" or "401".
    """
    token = _bearer(authorization)
    if not token:
        return None
    payload = decode_session_token(token)
    if payload is None:
        return None
    store = auth_store.get_store()
    try:
        session = store.get_session(str(payload["jti"]))
    except Exception as exc:  # noqa: BLE001 - an unreadable store means "not signed in"
        log.warning("Auth: could not read the session store: %s", exc)
        return None
    if session is None or session.get("revoked_at"):
        return None
    if session.get("user_id") != payload["sub"]:
        return None
    expires_at = session.get("expires_at")
    if _is_expired(str(expires_at) if expires_at is not None else None):
        return None
    try:
        user = store.get_user(str(payload["sub"]))
        if user is None:
            return None
        identities = store.list_identities(user["id"])
    except Exception as exc:  # noqa: BLE001
        log.warning("Auth: could not read the user store: %s", exc)
        return None
    return user, identities, str(session["id"])


def _hydrate(user: dict, identities: list[dict], session_id: str) -> dict:
    """The user dict routes see: the stored row plus its derived admin status and identities."""
    return {**user, "is_admin": is_admin_user(user, identities),
            "identities": identities, "session_id": session_id}


def _authorization_header(authorization: Annotated[Optional[str], Header()] = None) -> Optional[str]:
    return authorization


def get_optional_user(
    authorization: Annotated[Optional[str], Depends(_authorization_header)],
) -> Optional[dict]:
    """The signed-in user, or ``None``.

    Deliberately silent about *why* a token did not resolve: a stale token must not break a public
    page. ``GET /auth/me`` is the route that answers ``401`` so the frontend knows to clear it.
    """
    resolved = resolve_session_user(authorization)
    return _hydrate(*resolved) if resolved else None


def require_current_user(
    authorization: Annotated[Optional[str], Depends(_authorization_header)],
) -> dict:
    resolved = resolve_session_user(authorization)
    if resolved is None:
        raise HTTPException(status_code=401, detail=SIGN_IN_DETAIL)
    return _hydrate(*resolved)


def require_auth_context(
    authorization: Annotated[Optional[str], Depends(_authorization_header)],
) -> AuthContext:
    resolved = resolve_session_user(authorization)
    if resolved is None:
        raise HTTPException(status_code=401, detail=SIGN_IN_DETAIL)
    user, identities, session_id = resolved
    return AuthContext(user=user, identities=identities, session_id=session_id)


OptionalUserDep = Annotated[Optional[dict], Depends(get_optional_user)]
CurrentUserDep = Annotated[dict, Depends(require_current_user)]
AuthContextDep = Annotated[AuthContext, Depends(require_auth_context)]
