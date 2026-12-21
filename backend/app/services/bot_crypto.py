"""Encrypted credential vault for Hyperliquid API agent wallets.

A private key only ever exists in three places: the process environment, a Fernet-encrypted blob
in the bot store, and a local variable while an order is signed. It is **never** logged, never
embedded in an exception message and never serialised into an API response — the only thing that
leaves this module for the outside world is :class:`WalletStatus` (masked addresses plus booleans).

Keys are validated by actually deriving the agent address with ``eth_account``, so a typo is
caught at save time rather than at order time with real money on the line.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from eth_account import Account

from app.config import settings

log = logging.getLogger(__name__)

Network = Literal["testnet", "mainnet"]
NETWORKS: tuple[Network, ...] = ("testnet", "mainnet")

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_PRIVATE_KEY_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")

# Env settings holding a wallet per network: (account address, api private key).
_ENV_FIELDS: dict[str, tuple[str, str]] = {
    "testnet": ("hyperliquid_testnet_account_address", "hyperliquid_testnet_api_private_key"),
    "mainnet": ("hyperliquid_account_address", "hyperliquid_api_private_key"),
}


class CredentialError(ValueError):
    """Invalid wallet credentials. Deliberately never carries the key material itself."""


class VaultNotConfigured(RuntimeError):
    """No BOT_ENCRYPTION_KEY and no BOT_API_SECRET, so nothing can be encrypted or read back."""


@dataclass(frozen=True)
class WalletCredentials:
    """Usable credentials for one network. Holds a private key: never serialise this."""

    network: str
    account_address: str   # the main account the agent trades for
    agent_address: str     # address derived from the API private key
    private_key: str
    source: Literal["env", "vault"]


@dataclass(frozen=True)
class WalletStatus:
    """Everything the API is allowed to say about a stored wallet."""

    network: str
    configured: bool
    source: Literal["env", "vault", "none"]
    account_address_masked: str | None = None
    agent_address_masked: str | None = None


# ── Key handling ─────────────────────────────────────────────────────────────

def fernet_key(seed: str) -> bytes:
    """Fernet key for ``seed``.

    A seed that already *is* a valid 32-byte urlsafe-base64 Fernet key is used as-is, so an
    operator can rotate in a proper ``Fernet.generate_key()``. Anything else (a passphrase, the
    bot secret) is derived cleanly with SHA-256.
    """
    raw = seed.strip().encode()
    try:
        if len(base64.urlsafe_b64decode(raw)) == 32:
            Fernet(raw)  # rejects anything Fernet itself would not accept
            return raw
    except (ValueError, TypeError, binascii.Error):
        pass
    return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())


def vault_seed() -> str:
    """Configured vault seed: the explicit key, else the bot secret."""
    return (settings.bot_encryption_key or settings.bot_api_secret).strip()


def vault_configured() -> bool:
    return bool(vault_seed())


def _fernet() -> Fernet:
    seed = vault_seed()
    if not seed:
        raise VaultNotConfigured(
            "Set BOT_ENCRYPTION_KEY (or BOT_API_SECRET) on the server to store wallet credentials"
        )
    return Fernet(fernet_key(seed))


def encrypt_private_key(private_key: str) -> str:
    """Encrypt a validated private key for storage."""
    return _fernet().encrypt(private_key.encode()).decode()


def decrypt_private_key(blob: str) -> str:
    """Decrypt a stored blob.

    Raises :class:`CredentialError` when the vault key no longer matches the blob (typically a
    rotated BOT_ENCRYPTION_KEY), without echoing any ciphertext.
    """
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        raise CredentialError(
            "Stored wallet credentials cannot be decrypted with the current BOT_ENCRYPTION_KEY. "
            "Save the API wallet again."
        ) from None


# ── Validation & masking ─────────────────────────────────────────────────────

def normalize_address(address: str) -> str:
    """Validate an Ethereum address (``0x`` + 40 hex) and return it lower-cased."""
    text = (address or "").strip()
    if not _ADDRESS_RE.match(text):
        raise CredentialError(
            "Invalid account address: expected 0x followed by 40 hexadecimal characters"
        )
    return text.lower()


def validate_private_key(private_key: str) -> tuple[str, str]:
    """Validate an API private key and return ``(normalized_key, agent_address)``.

    ``eth_account`` has the final say: the key has to produce a real address. Every failure is
    reported with a fixed message and ``from None`` so neither the key nor a library traceback
    containing it can ever reach a log or an API response.
    """
    text = (private_key or "").strip()
    if not _PRIVATE_KEY_RE.match(text):
        raise CredentialError(
            "Invalid API private key: expected 64 hexadecimal characters (optionally 0x-prefixed)"
        )
    normalized = text if text.startswith("0x") else f"0x{text}"
    try:
        agent_address = Account.from_key(normalized).address
    except Exception:  # noqa: BLE001 - the original message may embed the key
        raise CredentialError("Invalid API private key") from None
    return normalized, agent_address.lower()


def mask_address(address: str | None) -> str | None:
    """``0x1234…abcd`` — enough to recognise a wallet, not enough to identify it."""
    text = (address or "").strip()
    if not text:
        return None
    if len(text) <= 10:
        return text
    return f"{text[:6]}…{text[-4:]}"


# ── Sources ──────────────────────────────────────────────────────────────────

def env_wallet(network: str) -> WalletCredentials | None:
    """Credentials configured through the environment, if both halves are present and valid."""
    fields = _ENV_FIELDS.get(network)
    if fields is None:
        return None
    address = getattr(settings, fields[0], "").strip()
    private_key = getattr(settings, fields[1], "").strip()
    if not (address and private_key):
        return None
    try:
        account_address = normalize_address(address)
        normalized, agent_address = validate_private_key(private_key)
    except CredentialError as exc:
        # Never retry with a broken env wallet, and never print what was wrong with the key.
        log.error("Ignoring the %s env wallet: %s", network, exc)
        return None
    return WalletCredentials(
        network=network,
        account_address=account_address,
        agent_address=agent_address,
        private_key=normalized,
        source="env",
    )


def env_wallet_configured(network: str) -> bool:
    return env_wallet(network) is not None


def vault_wallet(record: dict | None, network: str) -> WalletCredentials | None:
    """Credentials decrypted from a ``bot_wallets`` row."""
    if not record or not record.get("encrypted_key"):
        return None
    private_key = decrypt_private_key(record["encrypted_key"])
    normalized, agent_address = validate_private_key(private_key)
    return WalletCredentials(
        network=network,
        account_address=normalize_address(record["account_address"]),
        agent_address=agent_address,
        private_key=normalized,
        source="vault",
    )


def wallet_status(record: dict | None, network: str) -> WalletStatus:
    """Masked, secret-free status for one network (env wallets always win)."""
    env = env_wallet(network)
    if env is not None:
        return WalletStatus(
            network=network,
            configured=True,
            source="env",
            account_address_masked=mask_address(env.account_address),
            agent_address_masked=mask_address(env.agent_address),
        )
    if record and record.get("encrypted_key"):
        return WalletStatus(
            network=network,
            configured=True,
            source="vault",
            account_address_masked=mask_address(record.get("account_address")),
            agent_address_masked=mask_address(record.get("agent_address")),
        )
    return WalletStatus(network=network, configured=False, source="none")
