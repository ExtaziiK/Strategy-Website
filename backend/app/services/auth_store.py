"""Persistent state for sign-in: Supabase first, local SQLite as an automatic fallback.

User profiles, their linked Google/wallet identities, the single-use SIWE challenges and the
session revocation records all live here. The store probes ``users`` once: when the Supabase
migration (``deploy/supabase/003_auth_profiles.sql``) has been applied it uses Supabase, and until
then it transparently falls back to a thread-safe SQLite file (``backend/data/auth.db`` by default,
kept out of git) so sign-in works on a fresh deployment without any manual SQL step. The active
backend is reported as ``storage_backend`` by ``GET /auth/config``.

Both backends return identical row dicts, so nothing above this module needs to know which one is
live. The one method that is *not* a plain CRUD call is :meth:`AuthStore.consume_nonce`: it marks a
challenge used with a single conditional write on both backends, so a replayed signature can never
authenticate twice even under concurrency.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings
from app.database import DatabaseNotConfigured, get_supabase

log = logging.getLogger(__name__)

USERS_TABLE = "users"
IDENTITIES_TABLE = "user_identities"
NONCES_TABLE = "auth_nonces"
SESSIONS_TABLE = "auth_sessions"

# PostgREST / Postgres signatures for "the migration has not been run yet".
_MISSING_TABLE_MARKERS = ("pgrst205", "pgrst202", "42p01", "could not find the table",
                          "does not exist", "undefined_table")
# Postgres / PostgREST signatures for "that (provider, provider_subject) is already taken".
_DUPLICATE_MARKERS = ("23505", "duplicate key", "unique constraint", "already exists")

USER_FIELDS = (
    "id", "display_name", "email", "avatar_url", "bio",
    "default_coin", "default_exchange", "default_timeframe",
    "created_at", "updated_at", "last_login_at",
)
IDENTITY_FIELDS = (
    "id", "user_id", "provider", "provider_subject",
    "email", "wallet_address", "wallet_label", "created_at",
)
NONCE_FIELDS = ("nonce", "address", "message", "expires_at", "used_at", "created_at")
SESSION_FIELDS = ("id", "user_id", "provider", "user_agent", "created_at", "expires_at", "revoked_at")

_USER_DEFAULTS = {
    "bio": "",
    "default_coin": "BTC",
    "default_exchange": "binance",
    "default_timeframe": "1h",
}

_FIELDS = {
    USERS_TABLE: USER_FIELDS,
    IDENTITIES_TABLE: IDENTITY_FIELDS,
    NONCES_TABLE: NONCE_FIELDS,
    SESSIONS_TABLE: SESSION_FIELDS,
}

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {USERS_TABLE} (
    id                TEXT PRIMARY KEY,
    display_name      TEXT NOT NULL,
    email             TEXT,
    avatar_url        TEXT,
    bio               TEXT NOT NULL DEFAULT '',
    default_coin      TEXT NOT NULL DEFAULT 'BTC',
    default_exchange  TEXT NOT NULL DEFAULT 'binance',
    default_timeframe TEXT NOT NULL DEFAULT '1h',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    last_login_at     TEXT
);
CREATE TABLE IF NOT EXISTS {IDENTITIES_TABLE} (
    id               TEXT PRIMARY KEY,
    user_id          TEXT NOT NULL,
    provider         TEXT NOT NULL,
    provider_subject TEXT NOT NULL,
    email            TEXT,
    wallet_address   TEXT,
    wallet_label     TEXT,
    created_at       TEXT NOT NULL,
    UNIQUE (provider, provider_subject)
);
CREATE INDEX IF NOT EXISTS idx_user_identities_user ON {IDENTITIES_TABLE}(user_id);
CREATE TABLE IF NOT EXISTS {NONCES_TABLE} (
    nonce      TEXT PRIMARY KEY,
    address    TEXT NOT NULL,
    message    TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at    TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_nonces_expires ON {NONCES_TABLE}(expires_at);
CREATE TABLE IF NOT EXISTS {SESSIONS_TABLE} (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    provider   TEXT NOT NULL,
    user_agent TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON {SESSIONS_TABLE}(user_id);
"""


class AuthStoreError(RuntimeError):
    """The auth state could not be read or written."""


class IdentityConflictError(RuntimeError):
    """That (provider, provider_subject) is already linked to an account."""


def now_iso() -> str:
    """UTC timestamp with microseconds, so it sorts and compares lexicographically."""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def _is_missing_table(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _MISSING_TABLE_MARKERS)


def _is_duplicate(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _DUPLICATE_MARKERS)


def _normalize(table: str, row: dict) -> dict:
    """One row, in the shape the rest of the app expects, whichever backend produced it."""
    return {key: row.get(key) for key in _FIELDS[table]}


class AuthStore:
    """Users, identities, challenges and sessions, backed by Supabase or SQLite."""

    def __init__(self, db_path: str | Path | None = None):
        self._lock = threading.RLock()
        self._db_path = Path(db_path) if db_path else None
        self._backend: str | None = None
        self._sqlite_ready = False

    # -- backend selection ------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self._db_path or settings.auth_database_path

    @property
    def backend(self) -> str:
        """``"supabase"`` or ``"sqlite"`` (probing Supabase at most once)."""
        return self._resolve()[0]

    def _resolve(self) -> tuple[str, object | None]:
        """``(backend, supabase_client)``; the decision is cached once it is definitive."""
        with self._lock:
            if self._backend == "supabase":
                return "supabase", get_supabase()
            if self._backend == "sqlite":
                return "sqlite", None
            if not settings.supabase_configured:
                self._backend = "sqlite"
                log.info("Auth: Supabase is not configured, using SQLite at %s", self.db_path)
                return "sqlite", None
            try:
                client = get_supabase()
                client.table(USERS_TABLE).select("id").limit(1).execute()
            except DatabaseNotConfigured:
                self._backend = "sqlite"
                return "sqlite", None
            except Exception as exc:  # noqa: BLE001
                if _is_missing_table(exc):
                    self._backend = "sqlite"
                    log.info(
                        "Auth: the Supabase tables are missing (run "
                        "deploy/supabase/003_auth_profiles.sql); using SQLite at %s", self.db_path,
                    )
                else:
                    # Possibly transient: serve this call from SQLite but probe again next time.
                    log.warning("Auth: probing Supabase failed (%s); using SQLite for now", exc)
                return "sqlite", None
            self._backend = "supabase"
            log.info("Auth: using Supabase schema '%s'", settings.supabase_schema)
            return "supabase", client

    # -- SQLite plumbing ----------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        path = self.db_path
        with self._lock:
            if not self._sqlite_ready:
                path.parent.mkdir(parents=True, exist_ok=True)
                with sqlite3.connect(path) as setup:
                    setup.executescript(_SCHEMA)
                self._sqlite_ready = True
        conn = sqlite3.connect(path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _sqlite_select(self, table: str, where: str = "", params: tuple = (),
                       order: str = "", limit: int | None = None) -> list[dict]:
        columns = ", ".join(_FIELDS[table])
        sql = f"SELECT {columns} FROM {table}"
        if where:
            sql += f" WHERE {where}"
        if order:
            sql += f" ORDER BY {order}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_normalize(table, dict(row)) for row in rows]

    def _sqlite_write(self, sql: str, params: tuple) -> int:
        with self._lock, self._connect() as conn:
            return conn.execute(sql, params).rowcount

    def _sqlite_insert(self, table: str, row: dict) -> None:
        columns = list(row)
        self._sqlite_write(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            tuple(row[c] for c in columns),
        )

    def _fail(self, what: str, exc: BaseException) -> AuthStoreError:
        return AuthStoreError(f"{what}: {exc}")

    # -- users --------------------------------------------------------------
    def get_user(self, user_id: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = client.table(USERS_TABLE).select("*").eq("id", user_id).limit(1).execute().data or []
            except Exception as exc:
                raise self._fail("Failed to load the user", exc) from exc
            return _normalize(USERS_TABLE, rows[0]) if rows else None
        rows = self._sqlite_select(USERS_TABLE, where="id = ?", params=(user_id,), limit=1)
        return rows[0] if rows else None

    def create_user(self, record: dict) -> dict:
        row = {key: record.get(key) for key in USER_FIELDS}
        for key, default in _USER_DEFAULTS.items():
            if row.get(key) is None:
                row[key] = default
        row["id"] = row.get("id") or new_id()
        row["display_name"] = row.get("display_name") or "Trader"
        row["created_at"] = row.get("created_at") or now_iso()
        row["updated_at"] = row.get("updated_at") or row["created_at"]
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(USERS_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to create the user", exc) from exc
        else:
            self._sqlite_insert(USERS_TABLE, row)
        return _normalize(USERS_TABLE, row)

    def update_user(self, user_id: str, patch: dict) -> dict | None:
        """Apply a partial update and return the stored user."""
        payload = {key: value for key, value in patch.items() if key in USER_FIELDS and key != "id"}
        if not payload:
            return self.get_user(user_id)
        payload["updated_at"] = now_iso()
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(USERS_TABLE).update(payload).eq("id", user_id).execute()
            except Exception as exc:
                raise self._fail("Failed to update the user", exc) from exc
        else:
            assignments = ", ".join(f"{c} = ?" for c in payload)
            self._sqlite_write(f"UPDATE {USERS_TABLE} SET {assignments} WHERE id = ?",
                               (*payload.values(), user_id))
        return self.get_user(user_id)

    # -- identities ---------------------------------------------------------
    def list_identities(self, user_id: str) -> list[dict]:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (client.table(IDENTITIES_TABLE).select("*").eq("user_id", user_id)
                        .order("created_at", desc=False).execute().data or [])
            except Exception as exc:
                raise self._fail("Failed to list identities", exc) from exc
            return [_normalize(IDENTITIES_TABLE, row) for row in rows]
        return self._sqlite_select(IDENTITIES_TABLE, where="user_id = ?", params=(user_id,),
                                   order="created_at ASC")

    def find_identity(self, provider: str, provider_subject: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (client.table(IDENTITIES_TABLE).select("*")
                        .eq("provider", provider).eq("provider_subject", provider_subject)
                        .limit(1).execute().data or [])
            except Exception as exc:
                raise self._fail("Failed to look up the identity", exc) from exc
            return _normalize(IDENTITIES_TABLE, rows[0]) if rows else None
        rows = self._sqlite_select(IDENTITIES_TABLE, where="provider = ? AND provider_subject = ?",
                                   params=(provider, provider_subject), limit=1)
        return rows[0] if rows else None

    def get_identity(self, identity_id: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (client.table(IDENTITIES_TABLE).select("*")
                        .eq("id", identity_id).limit(1).execute().data or [])
            except Exception as exc:
                raise self._fail("Failed to load the identity", exc) from exc
            return _normalize(IDENTITIES_TABLE, rows[0]) if rows else None
        rows = self._sqlite_select(IDENTITIES_TABLE, where="id = ?", params=(identity_id,), limit=1)
        return rows[0] if rows else None

    def create_identity(self, record: dict) -> dict:
        """Link a sign-in method. Raises :class:`IdentityConflictError` if it is already claimed."""
        row = {key: record.get(key) for key in IDENTITY_FIELDS}
        row["id"] = row.get("id") or new_id()
        row["created_at"] = row.get("created_at") or now_iso()
        backend, client = self._resolve()
        # Checked up front on both backends (PostgREST does not always surface the constraint
        # name), and enforced for real by the UNIQUE index underneath.
        if self.find_identity(row["provider"], row["provider_subject"]) is not None:
            raise IdentityConflictError("That sign-in method is already linked to an account")
        if backend == "supabase":
            try:
                client.table(IDENTITIES_TABLE).insert(row).execute()
            except Exception as exc:
                if _is_duplicate(exc):
                    raise IdentityConflictError(
                        "That sign-in method is already linked to an account") from exc
                raise self._fail("Failed to link the sign-in method", exc) from exc
        else:
            try:
                self._sqlite_insert(IDENTITIES_TABLE, row)
            except sqlite3.IntegrityError as exc:
                raise IdentityConflictError(
                    "That sign-in method is already linked to an account") from exc
        return _normalize(IDENTITIES_TABLE, row)

    def update_identity(self, identity_id: str, patch: dict) -> dict | None:
        payload = {key: value for key, value in patch.items()
                   if key in IDENTITY_FIELDS and key not in ("id", "user_id")}
        if not payload:
            return self.get_identity(identity_id)
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(IDENTITIES_TABLE).update(payload).eq("id", identity_id).execute()
            except Exception as exc:
                raise self._fail("Failed to update the identity", exc) from exc
        else:
            assignments = ", ".join(f"{c} = ?" for c in payload)
            self._sqlite_write(f"UPDATE {IDENTITIES_TABLE} SET {assignments} WHERE id = ?",
                               (*payload.values(), identity_id))
        return self.get_identity(identity_id)

    def delete_identity(self, identity_id: str) -> None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(IDENTITIES_TABLE).delete().eq("id", identity_id).execute()
            except Exception as exc:
                raise self._fail("Failed to unlink the sign-in method", exc) from exc
            return
        self._sqlite_write(f"DELETE FROM {IDENTITIES_TABLE} WHERE id = ?", (identity_id,))

    # -- SIWE challenges ----------------------------------------------------
    def create_nonce(self, nonce: str, address_lower: str, message: str, expires_at: str) -> dict:
        row = {
            "nonce": nonce, "address": address_lower, "message": message,
            "expires_at": expires_at, "used_at": None, "created_at": now_iso(),
        }
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(NONCES_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to issue the sign-in challenge", exc) from exc
        else:
            self._sqlite_insert(NONCES_TABLE, row)
        return _normalize(NONCES_TABLE, row)

    def consume_nonce(self, nonce: str, address_lower: str, now_iso_str: str) -> dict | None:
        """Atomically burn a challenge, returning its row only if this call is the one that burned it.

        The whole check — right address, not already used, not expired — *is* the write: a single
        conditional UPDATE on both backends. Two concurrent verifications of the same signature can
        therefore never both succeed, so a captured signature is worthless once it has been used.
        """
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                result = (
                    client.table(NONCES_TABLE)
                    .update({"used_at": now_iso_str})
                    .eq("nonce", nonce)
                    .eq("address", address_lower)
                    .is_("used_at", "null")
                    .gt("expires_at", now_iso_str)
                    .execute()
                )
            except Exception as exc:
                raise self._fail("Failed to verify the sign-in challenge", exc) from exc
            rows = result.data or []
            return _normalize(NONCES_TABLE, rows[0]) if rows else None
        with self._lock:
            claimed = self._sqlite_write(
                f"UPDATE {NONCES_TABLE} SET used_at = ? "
                f"WHERE nonce = ? AND address = ? AND used_at IS NULL AND expires_at > ?",
                (now_iso_str, nonce, address_lower, now_iso_str),
            )
            if claimed != 1:
                return None
            rows = self._sqlite_select(NONCES_TABLE, where="nonce = ?", params=(nonce,), limit=1)
        return rows[0] if rows else None

    # -- sessions -----------------------------------------------------------
    def create_session(self, record: dict) -> dict:
        row = {key: record.get(key) for key in SESSION_FIELDS}
        row["id"] = row.get("id") or new_id()
        row["created_at"] = row.get("created_at") or now_iso()
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(SESSIONS_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to start the session", exc) from exc
        else:
            self._sqlite_insert(SESSIONS_TABLE, row)
        return _normalize(SESSIONS_TABLE, row)

    def get_session(self, session_id: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (client.table(SESSIONS_TABLE).select("*")
                        .eq("id", session_id).limit(1).execute().data or [])
            except Exception as exc:
                raise self._fail("Failed to load the session", exc) from exc
            return _normalize(SESSIONS_TABLE, rows[0]) if rows else None
        rows = self._sqlite_select(SESSIONS_TABLE, where="id = ?", params=(session_id,), limit=1)
        return rows[0] if rows else None

    def revoke_session(self, session_id: str, now_iso_str: str) -> None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                (client.table(SESSIONS_TABLE).update({"revoked_at": now_iso_str})
                 .eq("id", session_id).is_("revoked_at", "null").execute())
            except Exception as exc:
                raise self._fail("Failed to sign out", exc) from exc
            return
        self._sqlite_write(
            f"UPDATE {SESSIONS_TABLE} SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now_iso_str, session_id),
        )

    def revoke_all_user_sessions(self, user_id: str, now_iso_str: str) -> None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                (client.table(SESSIONS_TABLE).update({"revoked_at": now_iso_str})
                 .eq("user_id", user_id).is_("revoked_at", "null").execute())
            except Exception as exc:
                raise self._fail("Failed to sign out of all sessions", exc) from exc
            return
        self._sqlite_write(
            f"UPDATE {SESSIONS_TABLE} SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (now_iso_str, user_id),
        )


_store: AuthStore | None = None
_store_lock = threading.Lock()


def get_store() -> AuthStore:
    """Process-wide store singleton."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = AuthStore()
    return _store


def reset_store() -> None:
    """Drop the singleton so the next call re-reads the configuration (used by tests)."""
    global _store
    with _store_lock:
        _store = None
