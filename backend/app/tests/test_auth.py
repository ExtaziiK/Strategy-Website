"""Sign-in, profiles, per-user strategy scoping and the admin bot allowlist.

Nothing here is faked at the cryptography layer: wallet logins are signed by a real
``eth_account`` keypair and Google ID tokens by a real RSA-2048 key whose public half is served
through a stand-in JWKS endpoint. Only the *network* is faked, so a regression in the signature
verification itself cannot pass these tests.
"""
import base64
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services import auth_service, auth_store

GOOGLE_CLIENT_ID = "1234567890-test.apps.googleusercontent.com"
ADMIN_EMAIL = "admin@example.com"

RSI_CONFIG = {
    "buy_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": "<", "value": 40}],
    "sell_rules": [{"indicator": "rsi", "params": {"period": 14}, "comparator": ">", "value": 60}],
    "filters": [],
    "timeframe": "1h",
}


# ── Fixtures & helpers ───────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def api(client, fake_db, fake_market):
    """A client whose `strategies` table is the in-memory fake (the auth store stays on SQLite)."""
    return client


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _hex(signature) -> str:
    return "0x" + bytes(signature).hex()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def wallet_nonce(client, address: str, origin: str | None = None) -> dict:
    payload = {"address": address}
    if origin:
        payload["origin"] = origin
    resp = client.post("/auth/wallet/nonce", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def sign_nonce(account, challenge: dict) -> str:
    return _hex(account.sign_message(encode_defunct(text=challenge["message"])).signature)


def wallet_login(client, account=None, wallet_label="rabby"):
    """A full SIWE round trip. Returns ``(account, response)``."""
    account = account or Account.create()
    challenge = wallet_nonce(client, account.address)
    resp = client.post("/auth/wallet/verify", json={
        "address": account.address,
        "signature": sign_nonce(account, challenge),
        "nonce": challenge["nonce"],
        "wallet_label": wallet_label,
    })
    return account, resp


def wallet_token(client, account=None, wallet_label="rabby"):
    account, resp = wallet_login(client, account, wallet_label)
    assert resp.status_code == 200, resp.text
    return account, resp.json()["token"]


class FakeGoogle:
    """A real RSA signer plus the JWKS endpoint that vouches for it."""

    def __init__(self, kid="test-kid-1"):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = kid
        self.requests = 0

    def jwk(self) -> dict:
        numbers = self.key.public_key().public_numbers()
        to_bytes = lambda v: v.to_bytes((v.bit_length() + 7) // 8, "big")  # noqa: E731
        return {"kid": self.kid, "kty": "RSA", "alg": "RS256", "use": "sig",
                "n": _b64u(to_bytes(numbers.n)), "e": _b64u(to_bytes(numbers.e))}

    def token(self, *, kid=None, alg="RS256", tamper=False, **claims) -> str:
        payload = {
            "iss": "https://accounts.google.com",
            "aud": GOOGLE_CLIENT_ID,
            "sub": "google-sub-1",
            "email": "trader@example.com",
            "email_verified": True,
            "name": "Ada Trader",
            "picture": "https://lh3.googleusercontent.com/ada",
            "iat": int(time.time()),
            "exp": int(time.time()) + 3600,
        }
        payload.update(claims)
        header = {"alg": alg, "typ": "JWT", "kid": kid or self.kid}
        head_b64 = _b64u(json.dumps(header, separators=(",", ":")).encode())
        body_b64 = _b64u(json.dumps(payload, separators=(",", ":")).encode())
        signature = self.key.sign(f"{head_b64}.{body_b64}".encode(),
                                  padding.PKCS1v15(), hashes.SHA256())
        if tamper:
            signature = bytes([signature[0] ^ 0xFF]) + signature[1:]
        return f"{head_b64}.{body_b64}.{_b64u(signature)}"


@pytest.fixture
def google(monkeypatch):
    """Configure GOOGLE_CLIENT_ID and serve this test's public key as Google's JWKS."""
    issuer = FakeGoogle()

    class _Response:
        headers = {"Cache-Control": "public, max-age=3600"}

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return {"keys": [issuer.jwk()]}

    class _Client:
        @staticmethod
        def get(url):
            assert url == auth_service.GOOGLE_CERTS_URL
            issuer.requests += 1
            return _Response()

    monkeypatch.setattr(auth_service, "_http", lambda: _Client())
    monkeypatch.setattr(settings, "google_client_id", GOOGLE_CLIENT_ID)
    auth_service.reset_jwks_cache()
    return issuer


def google_login(client, issuer, **claims):
    return client.post("/auth/google", json={"credential": issuer.token(**claims)})


def google_token(client, issuer, **claims):
    resp = google_login(client, issuer, **claims)
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def create_strategy(client, name="RSI", token=None):
    resp = client.post("/strategies/", json={"name": name, "config": RSI_CONFIG},
                       headers=auth_header(token) if token else {})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── GET /auth/config ─────────────────────────────────────────────────────────

def test_config_reports_wallet_only_until_google_is_configured(client):
    body = client.get("/auth/config").json()
    assert body["google_enabled"] is False
    assert body["google_client_id"] is None
    assert body["wallet_enabled"] is True
    assert body["storage_backend"] == "sqlite"


def test_config_publishes_the_google_client_id_once_set(client, google):
    body = client.get("/auth/config").json()
    assert body["google_enabled"] is True
    assert body["google_client_id"] == GOOGLE_CLIENT_ID


# ── Wallet (SIWE) sign-in ────────────────────────────────────────────────────

def test_wallet_nonce_message_is_a_siwe_challenge(client):
    account = Account.create()
    challenge = wallet_nonce(client, account.address, origin="https://extaziik.github.io")
    assert "extaziik.github.io wants you to sign in with your Ethereum account:" in challenge["message"]
    assert account.address in challenge["message"]
    assert f"Nonce: {challenge['nonce']}" in challenge["message"]
    assert len(challenge["nonce"]) == 32  # 16 bytes of hex


def test_wallet_nonce_rejects_a_malformed_address(client):
    assert client.post("/auth/wallet/nonce", json={"address": "0xnope"}).status_code == 422


def test_wallet_login_creates_a_profile(client):
    account, resp = wallet_login(client, wallet_label="  RABBY  ")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token"] and body["expires_at"]
    user = body["user"]
    assert user["display_name"] == f"{account.address[:6]}…{account.address[-4:]}"
    assert user["email"] is None and user["is_admin"] is False
    assert user["default_coin"] == "BTC" and user["default_timeframe"] == "1h"
    identity = user["identities"][0]
    assert identity["provider"] == "wallet"
    assert identity["wallet_address"] == account.address  # checksummed EIP-55
    assert identity["wallet_label"] == "rabby"            # normalised


def test_wallet_nonce_is_single_use(client):
    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    body = {"address": account.address, "signature": sign_nonce(account, challenge),
            "nonce": challenge["nonce"]}
    assert client.post("/auth/wallet/verify", json=body).status_code == 200
    replay = client.post("/auth/wallet/verify", json=body)
    assert replay.status_code == 401
    assert "challenge" in replay.json()["detail"]


def test_wallet_rejects_a_signature_from_another_wallet(client):
    victim, attacker = Account.create(), Account.create()
    challenge = wallet_nonce(client, victim.address)
    resp = client.post("/auth/wallet/verify", json={
        "address": victim.address,
        "signature": sign_nonce(attacker, challenge),  # right message, wrong signer
        "nonce": challenge["nonce"],
    })
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid wallet signature"


def test_wallet_rejects_a_tampered_signature(client):
    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    signature = sign_nonce(account, challenge)
    # Flip a byte of r. (Editing only the trailing recovery byte would not be tampering: it is
    # normalised during recovery and still yields the same signer.)
    raw = bytearray(bytes.fromhex(signature[2:]))
    raw[4] ^= 0xFF
    resp = client.post("/auth/wallet/verify", json={
        "address": account.address, "signature": "0x" + raw.hex(), "nonce": challenge["nonce"]})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid wallet signature"


def test_wallet_rejects_an_unknown_nonce(client):
    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    resp = client.post("/auth/wallet/verify", json={
        "address": account.address, "signature": sign_nonce(account, challenge),
        "nonce": "0" * 32})
    assert resp.status_code == 401


def test_wallet_rejects_an_expired_nonce(client, monkeypatch):
    monkeypatch.setattr(auth_service, "NONCE_TTL_SECONDS", -1)  # already expired when issued
    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    resp = client.post("/auth/wallet/verify", json={
        "address": account.address, "signature": sign_nonce(account, challenge),
        "nonce": challenge["nonce"]})
    assert resp.status_code == 401
    assert "expired" in resp.json()["detail"]


def test_wallet_rejects_a_nonce_issued_to_another_address(client):
    """A challenge is bound to its address, so it cannot be redirected to a wallet you do control."""
    victim, attacker = Account.create(), Account.create()
    challenge = wallet_nonce(client, victim.address)
    resp = client.post("/auth/wallet/verify", json={
        "address": attacker.address,
        "signature": sign_nonce(attacker, challenge),
        "nonce": challenge["nonce"],
    })
    assert resp.status_code == 401


def test_wallet_login_is_idempotent_per_address(client):
    account, first = wallet_login(client)
    _, second = wallet_login(client, account, wallet_label="metamask")
    assert second.status_code == 200
    assert second.json()["user"]["id"] == first.json()["user"]["id"]  # not a second account
    assert len(second.json()["user"]["identities"]) == 1
    assert second.json()["user"]["identities"][0]["wallet_label"] == "metamask"
    assert second.json()["token"] != first.json()["token"]  # a new session each time


# ── Google sign-in ───────────────────────────────────────────────────────────

def test_google_is_503_until_configured(client):
    resp = client.post("/auth/google", json={"credential": "x.y.z"})
    assert resp.status_code == 503
    assert "GOOGLE_CLIENT_ID" in resp.json()["detail"]


def test_google_login_creates_a_profile(client, google):
    resp = google_login(client, google)
    assert resp.status_code == 200, resp.text
    user = resp.json()["user"]
    assert user["display_name"] == "Ada Trader"
    assert user["email"] == "trader@example.com"
    assert user["avatar_url"] == "https://lh3.googleusercontent.com/ada"
    assert [i["provider"] for i in user["identities"]] == ["google"]
    assert user["identities"][0]["email"] == "trader@example.com"


def test_google_login_is_idempotent_per_subject(client, google):
    first = google_login(client, google).json()["user"]
    second = google_login(client, google).json()["user"]
    assert first["id"] == second["id"]


def test_google_caches_the_jwks(client, google):
    google_login(client, google)
    google_login(client, google)
    assert google.requests == 1  # the second login reused the cached key


def test_google_refetches_for_an_unknown_kid(client, google):
    google_login(client, google)
    resp = client.post("/auth/google", json={"credential": google.token(kid="rotated-kid")})
    assert resp.status_code == 401
    assert google.requests == 2  # refreshed once before giving up


@pytest.mark.parametrize("claims, fragment", [
    ({"aud": "someone-elses-client-id"}, "different application"),
    ({"iss": "https://evil.example.com"}, "not issued by Google"),
    ({"exp": int(time.time()) - 600}, "expired"),
    ({"email_verified": False}, "not verified"),
    ({"email": ""}, "no email address"),
    ({"sub": ""}, "identifies no account"),
])
def test_google_rejects_bad_claims(client, google, claims, fragment):
    resp = client.post("/auth/google", json={"credential": google.token(**claims)})
    assert resp.status_code == 401
    assert fragment in resp.json()["detail"]


def test_google_rejects_a_tampered_signature(client, google):
    resp = client.post("/auth/google", json={"credential": google.token(tamper=True)})
    assert resp.status_code == 401
    assert "signature" in resp.json()["detail"]


def test_google_rejects_an_unsigned_token(client, google):
    """"alg": "none" must never be accepted, however well-formed the claims are."""
    resp = client.post("/auth/google", json={"credential": google.token(alg="none")})
    assert resp.status_code == 401


def test_google_rejects_a_malformed_credential(client, google):
    assert client.post("/auth/google", json={"credential": "not-a-jwt"}).status_code == 401
    assert client.post("/auth/google", json={"credential": ""}).status_code == 422


# ── Sessions & /auth/me ──────────────────────────────────────────────────────

def test_me_requires_a_valid_token(client):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers=auth_header("garbage")).status_code == 401
    assert client.get("/auth/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_me_rejects_a_token_signed_with_another_key(client, monkeypatch):
    _, token = wallet_token(client)
    assert client.get("/auth/me", headers=auth_header(token)).status_code == 200
    monkeypatch.setattr(settings, "auth_secret", "a-completely-different-secret")
    assert client.get("/auth/me", headers=auth_header(token)).status_code == 401


def test_me_returns_the_profile(client):
    account, token = wallet_token(client)
    body = client.get("/auth/me", headers=auth_header(token)).json()
    assert body["identities"][0]["wallet_address"] == account.address
    assert body["stats"] == {"saved_strategies": 0, "legacy_strategies": 0}


def test_logout_revokes_only_this_session(client):
    account, first = wallet_token(client)
    _, second = wallet_token(client, account)
    assert client.post("/auth/logout", headers=auth_header(first)).json() == {"detail": "Signed out"}
    assert client.get("/auth/me", headers=auth_header(first)).status_code == 401
    assert client.get("/auth/me", headers=auth_header(second)).status_code == 200


def test_logout_all_revokes_every_session(client):
    account, first = wallet_token(client)
    _, second = wallet_token(client, account)
    _, third = wallet_token(client, account)
    resp = client.post("/auth/logout-all", headers=auth_header(second))
    assert resp.json() == {"detail": "Signed out of all sessions"}
    for token in (first, second, third):
        assert client.get("/auth/me", headers=auth_header(token)).status_code == 401


def test_logout_requires_a_session(client):
    assert client.post("/auth/logout").status_code == 401
    assert client.post("/auth/logout-all").status_code == 401


def test_an_expired_session_is_rejected(client):
    """The JWT and the session row both carry the expiry; neither alone may keep a session alive."""
    _, token = wallet_token(client)
    session_id = auth_service.decode_session_token(token)["jti"]
    store = auth_store.get_store()
    store._sqlite_write(  # noqa: SLF001 - reaching in beats sleeping for a month
        "UPDATE auth_sessions SET expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", session_id),
    )
    assert client.get("/auth/me", headers=auth_header(token)).status_code == 401


def _set_session_expiry(token: str, expires_at: str) -> None:
    session_id = auth_service.decode_session_token(token)["jti"]
    auth_store.get_store()._sqlite_write(  # noqa: SLF001 - no public API for forging an expiry
        "UPDATE auth_sessions SET expires_at = ? WHERE id = ?", (expires_at, session_id))


def _offset_iso(delta: timedelta, hours: int, *, microseconds: bool = False) -> str:
    """``now + delta``, spelled in a ``±HH:00`` offset — the same instant, a different string."""
    moment = (datetime.now(timezone.utc) + delta).astimezone(timezone(timedelta(hours=hours)))
    return moment.isoformat(timespec="microseconds" if microseconds else "seconds")


@pytest.mark.parametrize("expires_at", [
    "2000-01-01T00:00:00Z",             # Postgres `timestamptz` rendered with a Zulu suffix
    "2000-01-01T00:00:00+00",           # PostgREST's short UTC offset
    "2000-01-01 00:00:00+00:00",        # space-separated, as psql prints it
    "2000-01-01T00:00:00",              # naive: stored as UTC
    "2000-01-01T00:00:00.123456+00:00",
    "not-a-timestamp",                  # unreadable expiry ⇒ not a session to trust
])
def test_an_expired_session_is_rejected_in_every_timestamp_spelling(client, expires_at):
    _, token = wallet_token(client)
    _set_session_expiry(token, expires_at)
    assert client.get("/auth/me", headers=auth_header(token)).status_code == 401


@pytest.mark.parametrize("expires_at", [
    "2999-01-01T00:00:00Z",
    "2999-01-01T00:00:00+00",
    "2999-01-01 00:00:00+00:00",
    "2999-01-01T00:00:00",
])
def test_a_live_session_survives_every_timestamp_spelling(client, expires_at):
    _, token = wallet_token(client)
    _set_session_expiry(token, expires_at)
    assert client.get("/auth/me", headers=auth_header(token)).status_code == 200


def test_expiry_is_compared_as_an_instant_not_as_a_string(client):
    """A non-UTC offset sorts nothing like UTC, so the two must be parsed before comparing."""
    _, live = wallet_token(client)
    # 10 minutes in the future, but written as "…T<hour-1>:…-01:00", which sorts *below* now.
    _set_session_expiry(live, _offset_iso(timedelta(minutes=10), -1))
    assert client.get("/auth/me", headers=auth_header(live)).status_code == 200

    _, dead = wallet_token(client)
    # 10 minutes in the past, but written as "…T<hour+1>:…+01:00", which sorts *above* now.
    _set_session_expiry(dead, _offset_iso(timedelta(minutes=-10), 1))
    assert client.get("/auth/me", headers=auth_header(dead)).status_code == 401


def test_is_expired_handles_second_precision_either_side_of_now():
    """``now_iso()`` carries microseconds; an expiry without them must not round the wrong way."""
    assert auth_service._is_expired(_offset_iso(timedelta(seconds=30), 0)) is False  # noqa: SLF001
    assert auth_service._is_expired(_offset_iso(timedelta(seconds=-30), 0)) is True  # noqa: SLF001
    assert auth_service._is_expired(None) is False  # noqa: SLF001 - the JWT's own exp still applies
    assert auth_service._is_expired("") is False  # noqa: SLF001


# ── Profile updates ──────────────────────────────────────────────────────────

def test_profile_update_writes_every_field(client):
    _, token = wallet_token(client)
    resp = client.patch("/auth/profile", headers=auth_header(token), json={
        "display_name": "  Satoshi  ",
        "bio": "  Long only.  ",
        "avatar_url": "https://example.com/a.png",
        "default_coin": "sol",
        "default_exchange": "hyperliquid",
        "default_timeframe": " 4H ",
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["display_name"] == "Satoshi" and body["bio"] == "Long only."
    assert body["avatar_url"] == "https://example.com/a.png"
    assert body["default_coin"] == "SOL"
    assert body["default_exchange"] == "hyperliquid"
    assert body["default_timeframe"] == "4h"
    # Persisted, not just echoed.
    assert client.get("/auth/me", headers=auth_header(token)).json()["default_coin"] == "SOL"


def test_profile_update_is_partial(client):
    _, token = wallet_token(client)
    client.patch("/auth/profile", headers=auth_header(token), json={"bio": "First"})
    body = client.patch("/auth/profile", headers=auth_header(token),
                        json={"default_coin": "ETH"}).json()
    assert body["bio"] == "First" and body["default_coin"] == "ETH"


def test_profile_can_clear_the_avatar(client):
    _, token = wallet_token(client)
    client.patch("/auth/profile", headers=auth_header(token),
                 json={"avatar_url": "https://example.com/a.png"})
    assert client.patch("/auth/profile", headers=auth_header(token),
                        json={"avatar_url": ""}).json()["avatar_url"] is None


@pytest.mark.parametrize("patch", [
    {"default_coin": "DOGECOIN"},
    {"default_exchange": "ftx"},
    {"default_timeframe": "15m"},
    {"default_timeframe": "hourly"},
    {"avatar_url": "javascript:alert(1)"},
    {"display_name": ""},
    {"bio": "x" * 281},
])
def test_profile_update_rejects_invalid_values(client, patch):
    _, token = wallet_token(client)
    assert client.patch("/auth/profile", headers=auth_header(token),
                        json=patch).status_code == 422


def test_profile_update_requires_a_session(client):
    assert client.patch("/auth/profile", json={"bio": "hi"}).status_code == 401


# ── Account linking ──────────────────────────────────────────────────────────

def test_wallet_user_links_google(client, google):
    _, token = wallet_token(client)
    resp = client.post("/auth/link/google", headers=auth_header(token),
                       json={"credential": google.token()})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert sorted(i["provider"] for i in body["identities"]) == ["google", "wallet"]
    assert body["email"] == "trader@example.com"  # filled from Google


def test_google_user_links_a_wallet(client, google):
    token = google_token(client, google)
    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    resp = client.post("/auth/link/wallet", headers=auth_header(token), json={
        "address": account.address, "signature": sign_nonce(account, challenge),
        "nonce": challenge["nonce"], "wallet_label": "metamask",
    })
    assert resp.status_code == 200, resp.text
    identities = {i["provider"]: i for i in resp.json()["identities"]}
    assert identities["wallet"]["wallet_address"] == account.address
    assert identities["wallet"]["wallet_label"] == "metamask"
    # Both methods now sign in to the same account.
    assert wallet_login(client, account)[1].json()["user"]["id"] == resp.json()["id"]


def test_linking_a_wallet_without_a_signature_fails(client, google):
    token = google_token(client, google)
    account, other = Account.create(), Account.create()
    challenge = wallet_nonce(client, account.address)
    resp = client.post("/auth/link/wallet", headers=auth_header(token), json={
        "address": account.address, "signature": sign_nonce(other, challenge),
        "nonce": challenge["nonce"],
    })
    assert resp.status_code == 401


def test_linking_a_claimed_wallet_is_409(client, google):
    owner, _ = wallet_token(client)          # user A already owns this wallet
    token = google_token(client, google)     # user B tries to take it
    challenge = wallet_nonce(client, owner.address)
    resp = client.post("/auth/link/wallet", headers=auth_header(token), json={
        "address": owner.address, "signature": sign_nonce(owner, challenge),
        "nonce": challenge["nonce"],
    })
    assert resp.status_code == 409
    assert "another account" in resp.json()["detail"]


def test_linking_a_claimed_google_account_is_409(client, google):
    google_login(client, google)             # user A already owns this Google account
    _, token = wallet_token(client)          # user B tries to take it
    resp = client.post("/auth/link/google", headers=auth_header(token),
                       json={"credential": google.token()})
    assert resp.status_code == 409


def test_relinking_your_own_identity_is_idempotent(client, google):
    token = google_token(client, google)
    resp = client.post("/auth/link/google", headers=auth_header(token),
                       json={"credential": google.token()})
    assert resp.status_code == 200
    assert len(resp.json()["identities"]) == 1


# ── Unlinking ────────────────────────────────────────────────────────────────

def test_unlinking_the_last_identity_is_400(client):
    _, token = wallet_token(client)
    identity_id = client.get("/auth/me", headers=auth_header(token)).json()["identities"][0]["id"]
    resp = client.delete(f"/auth/unlink/{identity_id}", headers=auth_header(token))
    assert resp.status_code == 400
    assert "only way to sign in" in resp.json()["detail"]


def test_unlinking_a_secondary_identity_succeeds(client, google):
    _, token = wallet_token(client)
    linked = client.post("/auth/link/google", headers=auth_header(token),
                         json={"credential": google.token()}).json()
    google_id = next(i["id"] for i in linked["identities"] if i["provider"] == "google")
    resp = client.delete(f"/auth/unlink/{google_id}", headers=auth_header(token))
    assert resp.status_code == 200
    assert [i["provider"] for i in resp.json()["identities"]] == ["wallet"]


def test_unlinking_someone_elses_identity_is_404(client):
    _, victim_token = wallet_token(client)
    victim_identity = client.get("/auth/me", headers=auth_header(victim_token)) \
        .json()["identities"][0]["id"]
    _, attacker_token = wallet_token(client)
    assert client.delete(f"/auth/unlink/{victim_identity}",
                         headers=auth_header(attacker_token)).status_code == 404
    assert client.delete(f"/auth/unlink/{uuid.uuid4()}",
                         headers=auth_header(attacker_token)).status_code == 404


def test_unlinking_google_clears_the_email_and_admin_status(client, google, monkeypatch):
    """A revoked Google address must not keep unlocking the trading bots."""
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    token = google_token(client, google, email=ADMIN_EMAIL)
    assert client.get("/auth/me", headers=auth_header(token)).json()["is_admin"] is True
    assert client.get("/bots/status", headers=auth_header(token)).json()["admin_unlocked"] is True

    account = Account.create()
    challenge = wallet_nonce(client, account.address)
    linked = client.post("/auth/link/wallet", headers=auth_header(token), json={
        "address": account.address, "signature": sign_nonce(account, challenge),
        "nonce": challenge["nonce"]}).json()
    google_id = next(i["id"] for i in linked["identities"] if i["provider"] == "google")

    after = client.delete(f"/auth/unlink/{google_id}", headers=auth_header(token)).json()
    assert after["email"] is None and after["is_admin"] is False
    assert client.get("/bots/status", headers=auth_header(token)).json()["authenticated"] is False
    assert client.get("/bots/", headers=auth_header(token)).status_code == 401


def test_unlinking_an_admin_google_falls_back_to_the_other_google_account(client, google,
                                                                         monkeypatch):
    """Two Google accounts, one of them an admin: unlinking it must revoke the privilege at once."""
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    token = google_token(client, google, email=ADMIN_EMAIL)
    linked = client.post("/auth/link/google", headers=auth_header(token), json={
        "credential": google.token(sub="google-sub-2", email="second@example.com")}).json()
    assert linked["email"] == ADMIN_EMAIL  # the admin address is still the denormalised one
    assert linked["is_admin"] is True
    admin_identity = next(i["id"] for i in linked["identities"] if i["email"] == ADMIN_EMAIL)

    after = client.delete(f"/auth/unlink/{admin_identity}", headers=auth_header(token)).json()
    # users.email now points at the Google account that is actually still linked...
    assert after["email"] == "second@example.com"
    assert [i["email"] for i in after["identities"]] == ["second@example.com"]
    # ...and the admin privilege went with the identity that carried it.
    assert after["is_admin"] is False
    assert client.get("/auth/me", headers=auth_header(token)).json()["is_admin"] is False
    assert client.get("/bots/status", headers=auth_header(token)).json()["admin_unlocked"] is False
    assert client.get("/bots/", headers=auth_header(token)).status_code == 401


def test_a_stale_email_column_alone_never_grants_admin(client, monkeypatch):
    """``users.email`` is a denormalised copy, not evidence: only a linked identity counts."""
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    _, token = wallet_token(client)
    user_id = client_user_id(client, token)
    auth_store.get_store().update_user(user_id, {"email": ADMIN_EMAIL})
    assert client.get("/auth/me", headers=auth_header(token)).json()["is_admin"] is False
    assert client.get("/bots/", headers=auth_header(token)).status_code == 401


# ── Per-user strategy scoping ────────────────────────────────────────────────

def test_a_saved_strategy_is_private_to_its_owner(api):
    _, token_a = wallet_token(api)
    _, token_b = wallet_token(api)
    mine = create_strategy(api, "Private", token=token_a)
    assert mine["user_id"] == client_user_id(api, token_a)

    # Owner sees it.
    assert [s["name"] for s in api.get("/strategies/", headers=auth_header(token_a)).json()] == ["Private"]
    assert api.get(f"/strategies/{mine['id']}", headers=auth_header(token_a)).status_code == 200

    # Nobody else does — not another user, not an anonymous visitor.
    for headers in ({}, auth_header(token_b)):
        assert api.get("/strategies/", headers=headers).json() == []
        assert api.get(f"/strategies/{mine['id']}", headers=headers).status_code == 404
        assert api.get(f"/backtest/{mine['id']}", headers=headers).status_code == 404
        assert api.post("/backtest/", json={"strategy_id": mine["id"]},
                        headers=headers).status_code == 404


def client_user_id(client, token: str) -> str:
    return client.get("/auth/me", headers=auth_header(token)).json()["id"]


def test_only_the_owner_can_modify_a_saved_strategy(api):
    _, token_a = wallet_token(api)
    _, token_b = wallet_token(api)
    mine = create_strategy(api, "Private", token=token_a)
    body = {"name": "Hijacked", "config": RSI_CONFIG}

    assert api.put(f"/strategies/{mine['id']}", json=body).status_code == 401
    assert api.delete(f"/strategies/{mine['id']}").status_code == 401
    assert api.put(f"/strategies/{mine['id']}", json=body,
                   headers=auth_header(token_b)).status_code == 403
    assert api.delete(f"/strategies/{mine['id']}",
                      headers=auth_header(token_b)).status_code == 403
    # Still intact, still the owner's.
    assert api.get(f"/strategies/{mine['id']}", headers=auth_header(token_a)).json()["name"] == "Private"

    assert api.put(f"/strategies/{mine['id']}", json=body,
                   headers=auth_header(token_a)).status_code == 200
    assert api.delete(f"/strategies/{mine['id']}", headers=auth_header(token_a)).status_code == 200


def test_the_owner_can_backtest_their_own_strategy(api):
    _, token = wallet_token(api)
    mine = create_strategy(api, "Mine", token=token)
    resp = api.post("/backtest/", json={"strategy_id": mine["id"]}, headers=auth_header(token))
    assert resp.status_code == 200
    assert api.get(f"/backtest/{mine['id']}", headers=auth_header(token)).status_code == 200


def test_legacy_strategies_stay_visible_to_everyone(api):
    legacy = create_strategy(api, "Legacy")  # saved anonymously
    assert legacy["user_id"] is None
    _, token = wallet_token(api)
    for headers in ({}, auth_header(token)):
        assert [s["name"] for s in api.get("/strategies/", headers=headers).json()] == ["Legacy"]
        assert api.get(f"/strategies/{legacy['id']}", headers=headers).status_code == 200
    # And they stay editable without a session, as they were before sign-in existed.
    assert api.put(f"/strategies/{legacy['id']}",
                   json={"name": "Still legacy", "config": RSI_CONFIG}).status_code == 200


def test_a_signed_in_user_sees_their_own_plus_the_legacy_strategies(api):
    create_strategy(api, "Legacy")
    _, token_a = wallet_token(api)
    _, token_b = wallet_token(api)
    create_strategy(api, "Mine", token=token_a)
    create_strategy(api, "Theirs", token=token_b)

    assert sorted(s["name"] for s in api.get("/strategies/", headers=auth_header(token_a)).json()) \
        == ["Legacy", "Mine"]
    assert [s["name"] for s in api.get("/strategies/").json()] == ["Legacy"]


def test_profile_stats_count_saved_and_legacy_strategies(api):
    create_strategy(api, "Legacy")
    _, token = wallet_token(api)
    create_strategy(api, "Mine", token=token)
    create_strategy(api, "Mine too", token=token)
    assert client_profile(api, token)["stats"] == {"saved_strategies": 2, "legacy_strategies": 1}


def client_profile(client, token: str) -> dict:
    return client.get("/auth/me", headers=auth_header(token)).json()


def test_claim_legacy_assigns_unowned_strategies(api):
    create_strategy(api, "Legacy A")
    create_strategy(api, "Legacy B")
    _, token = wallet_token(api)
    resp = api.post("/auth/claim-legacy", headers=auth_header(token))
    assert resp.status_code == 200
    assert resp.json() == {"claimed": 2}
    assert client_profile(api, token)["stats"] == {"saved_strategies": 2, "legacy_strategies": 0}
    # They are private now: an anonymous visitor no longer sees them.
    assert api.get("/strategies/").json() == []


def test_claim_legacy_requires_an_admin_once_an_allowlist_exists(api, monkeypatch, secret):
    create_strategy(api, "Legacy")
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    _, token = wallet_token(api)
    resp = api.post("/auth/claim-legacy", headers=auth_header(token))
    assert resp.status_code == 403
    assert "admin" in resp.json()["detail"]
    # BOT_API_SECRET is still an escape hatch for the operator.
    assert api.post("/auth/claim-legacy", headers={**auth_header(token), "X-Bot-Token": secret},
                    ).json() == {"claimed": 1}


def test_claim_legacy_requires_a_session(client):
    assert client.post("/auth/claim-legacy").status_code == 401


# ── Un-migrated database (migration 003 not applied yet) ─────────────────────

class _PreMigrationDb:
    """A ``strategies`` table from before migration 003: any write naming ``user_id`` is rejected."""

    def __init__(self, db):
        self._db = db

    def table(self, name):
        query = self._db.table(name)
        if name != "strategies":
            return query
        insert = query.insert

        def guarded(payload):
            items = payload if isinstance(payload, list) else [payload]
            if any("user_id" in item for item in items):
                raise RuntimeError(
                    "Could not find the 'user_id' column of 'strategies' in the schema cache")
            return insert(payload)

        query.insert = guarded
        return query


@pytest.fixture
def pre_migration_db(fake_db, monkeypatch):
    import app.routers.strategies as strategies_router

    monkeypatch.setattr(strategies_router, "get_supabase", lambda: _PreMigrationDb(fake_db))
    return fake_db


def test_saving_a_strategy_falls_back_when_user_id_does_not_exist_yet(client, pre_migration_db):
    """A signed-in user can still save on an un-migrated database — the row is just unowned."""
    _, token = wallet_token(client)
    saved = create_strategy(client, "Pre-migration", token=token)
    assert saved["user_id"] is None  # nowhere to record the owner, so it is a legacy row

    # It really was written, and it behaves exactly like every other legacy strategy.
    assert [s["name"] for s in client.get("/strategies/").json()] == ["Pre-migration"]
    assert client.get(f"/strategies/{saved['id']}").status_code == 200
    assert client_profile(client, token)["stats"] == {"saved_strategies": 0, "legacy_strategies": 1}

    # And `POST /auth/claim-legacy` takes ownership of it once the column exists.
    assert client.post("/auth/claim-legacy", headers=auth_header(token)).json() == {"claimed": 1}


def test_an_anonymous_save_still_fails_loudly_on_a_real_insert_error(client, fake_db, monkeypatch):
    """The fallback is scoped to the missing column: any other write failure is still a 502."""
    import app.routers.strategies as strategies_router

    class _Broken:
        @staticmethod
        def table(name):
            query = fake_db.table(name)
            query.insert = lambda payload: (_ for _ in ()).throw(RuntimeError("disk is on fire"))
            return query

    monkeypatch.setattr(strategies_router, "get_supabase", lambda: _Broken())
    _, token = wallet_token(client)
    resp = client.post("/strategies/", json={"name": "Nope", "config": RSI_CONFIG},
                       headers=auth_header(token))
    assert resp.status_code == 502
    assert "disk is on fire" in resp.json()["detail"]


# ── Admin allowlist unlocking the trading bots ───────────────────────────────

@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setattr(settings, "bot_api_secret", "test-bot-secret")
    return "test-bot-secret"


def assert_bots_unlocked(client, token):
    status = client.get("/bots/status", headers=auth_header(token)).json()
    assert status["authenticated"] is True
    assert status["admin_unlocked"] is True
    assert status["auth_method"] == "admin_user"
    assert status["auth_required"] is True and status["auth_configured"] is True

    assert client.get("/bots/", headers=auth_header(token)).status_code == 200
    assert client.get("/bots/wallet", headers=auth_header(token)).status_code == 200
    # token_verified, so even mainnet is unlocked — without BOT_API_SECRET.
    for mode, extra in (("paper", {}), ("testnet", {}), ("mainnet", {"confirm_mainnet": True})):
        resp = client.post("/bots/", headers=auth_header(token), json={
            "name": f"{mode} bot", "strategy_config": RSI_CONFIG, "mode": mode, **extra})
        assert resp.status_code == 200, resp.text
        assert resp.json()["mode"] == mode


def test_admin_email_unlocks_the_bots(client, google, monkeypatch):
    monkeypatch.setattr(settings, "auth_admin_emails", f" Other@x.io , {ADMIN_EMAIL.upper()} ")
    assert_bots_unlocked(client, google_token(client, google, email=ADMIN_EMAIL))


def test_admin_wallet_unlocks_the_bots(client, monkeypatch):
    account = Account.create()
    monkeypatch.setattr(settings, "auth_admin_wallets", account.address.upper())
    _, token = wallet_token(client, account)
    assert_bots_unlocked(client, token)


def test_a_non_admin_session_unlocks_nothing(client, google, monkeypatch):
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    token = google_token(client, google, email="nobody@example.com")
    status = client.get("/bots/status", headers=auth_header(token)).json()
    assert status["authenticated"] is False and status["admin_unlocked"] is False
    assert status["auth_method"] is None
    assert client.get("/bots/", headers=auth_header(token)).status_code == 401
    assert client.get("/bots/wallet", headers=auth_header(token)).status_code == 401
    assert client.post("/bots/", headers=auth_header(token), json={
        "name": "nope", "strategy_config": RSI_CONFIG}).status_code == 401


def test_an_allowlist_alone_makes_the_bots_401_not_503(client, monkeypatch):
    """Without BOT_API_SECRET but with admins named, an anonymous caller is unauthorised."""
    monkeypatch.setattr(settings, "auth_admin_emails", ADMIN_EMAIL)
    assert client.get("/bots/").status_code == 401
    assert client.get("/bots/status").json()["auth_configured"] is True


def test_the_bot_secret_still_works_unchanged(client, secret):
    for headers in ({"X-Bot-Token": secret}, auth_header(secret)):
        status = client.get("/bots/status", headers=headers).json()
        assert status["authenticated"] is True
        assert status["admin_unlocked"] is False
        assert status["auth_method"] == "secret"
        assert client.get("/bots/", headers=headers).status_code == 200


def test_a_session_token_is_not_a_bot_token(client, secret):
    """A valid session for a non-allowlisted user must not be mistaken for the secret."""
    _, token = wallet_token(client)
    assert client.get("/bots/", headers=auth_header(token)).status_code == 401
    assert client.get("/bots/status", headers=auth_header(token)).json()["authenticated"] is False


def test_unknown_kids_cannot_force_a_google_fetch_per_request(client, google):
    """Regression: every credential naming an unknown ``kid`` re-downloaded Google's keys, so a
    stream of forged tokens with random kids became one outbound request each."""
    google_login(client, google)
    for i in range(5):
        resp = client.post("/auth/google", json={"credential": google.token(kid=f"forged-{i}")})
        assert resp.status_code == 401
    assert google.requests == 2      # the first unknown kid refreshed once; the rest were refused
    assert google_login(client, google).status_code == 200   # real sign-ins still work
