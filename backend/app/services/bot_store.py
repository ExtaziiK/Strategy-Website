"""Persistent state for trading bots: Supabase first, local SQLite as an automatic fallback.

Bots, their orders, their event audit trail and their encrypted wallet credentials all live here.
The store probes ``trading_bots`` once: when the Supabase migration
(``deploy/supabase/002_trading_bots.sql``) has been applied it uses Supabase, and until then it
transparently falls back to a thread-safe SQLite file (``backend/data/bots.db`` by default, kept
out of git) so a one-click bot works on a fresh deployment without any manual SQL step. The active
backend is reported as ``storage_backend`` by ``GET /bots/status``.

Both backends return identical row dicts — JSON columns are parsed and booleans normalised — so
nothing above this module needs to know which one is live.

Engine v7 runtime state (partial take profit, loss streak, loss pause) lives in one JSON column,
``trading_bots.engine_state``, so it is written in the very same row update as the position it
describes. Adding it never needs downtime:

- **SQLite** gains the column automatically (an additive ``ALTER TABLE`` on first connect), so an
  existing ``bots.db`` keeps working untouched.
- **Supabase** gains it with the optional ``deploy/supabase/004_engine_v7_bot_state.sql``. Until
  that runs, the store notices the missing column on the first write, keeps every other column on
  the row as usual and checkpoints the state into ``bot_events`` (kind ``engine_state``) instead;
  :meth:`BotStore.get_bot` reads it back from there. Once the migration is applied the column takes
  over, and a row whose column is still ``NULL`` keeps reading the last checkpoint, so no state is
  lost across the upgrade either.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import settings
from app.database import DatabaseNotConfigured, get_supabase

log = logging.getLogger(__name__)

BOTS_TABLE = "trading_bots"
ORDERS_TABLE = "bot_orders"
EVENTS_TABLE = "bot_events"
WALLETS_TABLE = "bot_wallets"

HISTORY_LIMIT = 200  # orders / events returned per bot, newest first

# PostgREST / Postgres signatures for "the migration has not been run yet".
_MISSING_TABLE_MARKERS = ("pgrst205", "pgrst202", "42p01", "could not find the table",
                          "does not exist", "undefined_table")
# ...and for "this column has not been added yet" (PostgREST's schema cache / Postgres itself).
_MISSING_COLUMN_MARKERS = ("pgrst204", "42703", "could not find", "does not exist",
                           "schema cache", "undefined_column")

# Engine v7 runtime state of a bot (see the module docstring). Without its migration on Supabase
# the state is checkpointed as a ``bot_events`` row of this kind instead.
ENGINE_STATE_FIELD = "engine_state"
ENGINE_STATE_EVENT = "engine_state"

BOT_FIELDS = (
    "id", "name", "strategy_id", "mode", "status", "config",
    "capital_usd", "leverage", "max_position_usd", "max_daily_loss_pct", "slippage_pct",
    "sync_native_sl_tp",
    "position_side", "position_size_btc", "entry_price", "watermark",
    "position_margin_usd", "position_entry_fee_usd", "liquidation_price",
    "last_candle_ms", "realized_pnl_usd", "daily_pnl_usd", "daily_pnl_date",
    "paper_equity_usd", "consecutive_errors", "last_error", "last_signal_summary",
    "last_heartbeat_at", "created_at", "updated_at", ENGINE_STATE_FIELD,
)
ORDER_FIELDS = (
    "id", "bot_id", "created_at", "mode", "action", "side", "size_btc", "price",
    "notional_usd", "fee_usd", "realized_pnl_usd", "reason", "order_ref", "status", "detail",
)
EVENT_FIELDS = ("id", "bot_id", "created_at", "level", "kind", "message", "data")
WALLET_FIELDS = ("network", "account_address", "agent_address", "encrypted_key",
                 "created_at", "updated_at")

# Values filled in when a bot is created without them, matching the NOT NULL columns below.
_BOT_DEFAULTS = {
    "mode": "paper",
    "status": "stopped",
    "config": {},
    "capital_usd": 1000.0,
    "leverage": 1.0,
    "max_position_usd": 1000.0,
    "slippage_pct": 0.5,
    "sync_native_sl_tp": True,
    "position_size_btc": 0.0,
    "position_margin_usd": 0.0,
    "position_entry_fee_usd": 0.0,
    "realized_pnl_usd": 0.0,
    "daily_pnl_usd": 0.0,
    "paper_equity_usd": 0.0,
    "consecutive_errors": 0,
}

_ORDER_DEFAULTS = {
    "mode": "paper",
    "side": "long",
    "size_btc": 0.0,
    "price": 0.0,
    "notional_usd": 0.0,
    "fee_usd": 0.0,
    "realized_pnl_usd": 0.0,
    "status": "filled",
}

_JSON_FIELDS = {BOTS_TABLE: ("config", ENGINE_STATE_FIELD), EVENTS_TABLE: ("data",)}
_BOOL_FIELDS = {BOTS_TABLE: ("sync_native_sl_tp",)}
_FIELDS = {
    BOTS_TABLE: BOT_FIELDS,
    ORDERS_TABLE: ORDER_FIELDS,
    EVENTS_TABLE: EVENT_FIELDS,
    WALLETS_TABLE: WALLET_FIELDS,
}

# ``seq`` gives SQLite a stable tiebreaker for rows written in the same microsecond; it is an
# internal column and never leaves the store.
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {BOTS_TABLE} (
    id                    TEXT PRIMARY KEY,
    name                  TEXT NOT NULL,
    strategy_id           TEXT,
    mode                  TEXT NOT NULL DEFAULT 'paper',
    status                TEXT NOT NULL DEFAULT 'stopped',
    config                TEXT NOT NULL,
    capital_usd           REAL NOT NULL DEFAULT 1000,
    leverage              REAL NOT NULL DEFAULT 1,
    max_position_usd      REAL NOT NULL DEFAULT 1000,
    max_daily_loss_pct    REAL,
    slippage_pct          REAL NOT NULL DEFAULT 0.5,
    sync_native_sl_tp     INTEGER NOT NULL DEFAULT 1,
    position_side         TEXT,
    position_size_btc     REAL NOT NULL DEFAULT 0,
    entry_price           REAL,
    watermark             REAL,
    position_margin_usd   REAL NOT NULL DEFAULT 0,
    position_entry_fee_usd REAL NOT NULL DEFAULT 0,
    liquidation_price     REAL,
    last_candle_ms        INTEGER,
    realized_pnl_usd      REAL NOT NULL DEFAULT 0,
    daily_pnl_usd         REAL NOT NULL DEFAULT 0,
    daily_pnl_date        TEXT,
    paper_equity_usd      REAL NOT NULL DEFAULT 0,
    consecutive_errors    INTEGER NOT NULL DEFAULT 0,
    last_error            TEXT,
    last_signal_summary   TEXT,
    last_heartbeat_at     TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    engine_state          TEXT
);
CREATE TABLE IF NOT EXISTS {ORDERS_TABLE} (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    id               TEXT NOT NULL UNIQUE,
    bot_id           TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    mode             TEXT NOT NULL,
    action           TEXT NOT NULL,
    side             TEXT NOT NULL,
    size_btc         REAL NOT NULL DEFAULT 0,
    price            REAL NOT NULL DEFAULT 0,
    notional_usd     REAL NOT NULL DEFAULT 0,
    fee_usd          REAL NOT NULL DEFAULT 0,
    realized_pnl_usd REAL NOT NULL DEFAULT 0,
    reason           TEXT,
    order_ref        TEXT,
    status           TEXT NOT NULL DEFAULT 'filled',
    detail           TEXT
);
CREATE INDEX IF NOT EXISTS idx_bot_orders_bot ON {ORDERS_TABLE}(bot_id, created_at DESC);
CREATE TABLE IF NOT EXISTS {EVENTS_TABLE} (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    id         TEXT NOT NULL UNIQUE,
    bot_id     TEXT,
    created_at TEXT NOT NULL,
    level      TEXT NOT NULL DEFAULT 'info',
    kind       TEXT NOT NULL,
    message    TEXT NOT NULL,
    data       TEXT
);
CREATE INDEX IF NOT EXISTS idx_bot_events_bot ON {EVENTS_TABLE}(bot_id, created_at DESC);
CREATE TABLE IF NOT EXISTS {WALLETS_TABLE} (
    network        TEXT PRIMARY KEY,
    account_address TEXT NOT NULL,
    agent_address  TEXT NOT NULL,
    encrypted_key  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
"""

# Columns added after a table first shipped. ``CREATE TABLE IF NOT EXISTS`` never touches a file
# that already exists, so each one is added in place on first connect (additive, nullable only).
_SQLITE_ADDED_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    BOTS_TABLE: ((ENGINE_STATE_FIELD, "TEXT"),),
}


class BotStoreError(RuntimeError):
    """The bot state could not be read or written."""


_clock_lock = threading.Lock()
_last_now: datetime | None = None


def now_iso() -> str:
    """UTC timestamp with microseconds, so it sorts lexicographically.

    Strictly increasing within the process: some clocks (Windows) only tick every few
    milliseconds, and rows written in one tick must keep their order on Supabase, which sorts
    events by ``created_at`` alone (SQLite also has its ``seq`` tiebreaker). Always printed with
    all six fractional digits, so the text sort agrees with the time sort.
    """
    global _last_now
    with _clock_lock:
        now = datetime.now(timezone.utc)
        if _last_now is not None and now <= _last_now:
            now = _last_now + timedelta(microseconds=1)
        _last_now = now
    return now.isoformat(timespec="microseconds")


def new_id() -> str:
    return str(uuid.uuid4())


def _is_missing_table(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _MISSING_TABLE_MARKERS)


def _is_missing_engine_state_column(exc: BaseException) -> bool:
    """True when a write failed only because ``trading_bots.engine_state`` does not exist yet."""
    text = str(exc).lower()
    return ENGINE_STATE_FIELD in text and any(marker in text for marker in _MISSING_COLUMN_MARKERS)


def _normalize(table: str, row: dict) -> dict:
    """One row, in the shape the rest of the app expects, whichever backend produced it."""
    out = {key: row.get(key) for key in _FIELDS[table]}
    for key in _JSON_FIELDS.get(table, ()):
        value = out.get(key)
        if isinstance(value, str):
            try:
                out[key] = json.loads(value)
            except json.JSONDecodeError:
                out[key] = None
    for key in _BOOL_FIELDS.get(table, ()):
        if out.get(key) is not None:
            out[key] = bool(out[key])
    return out


def _add_missing_sqlite_columns(conn: sqlite3.Connection) -> None:
    """Additive in-place migration of a SQLite file created by an older version of this module."""
    for table, columns in _SQLITE_ADDED_COLUMNS.items():
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns:
            if name not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
                log.info("Trading bots: added column %s.%s to the SQLite store", table, name)


def _encode(table: str, payload: dict) -> dict:
    """Row values as SQLite can store them (JSON dumped, booleans as integers)."""
    out = dict(payload)
    for key in _JSON_FIELDS.get(table, ()):
        if key in out and not isinstance(out[key], (str, type(None))):
            out[key] = json.dumps(out[key])
    for key in _BOOL_FIELDS.get(table, ()):
        if key in out and out[key] is not None:
            out[key] = int(bool(out[key]))
    return out


class BotStore:
    """Bot state, backed by Supabase when its tables exist and SQLite otherwise."""

    def __init__(self, db_path: str | Path | None = None):
        self._lock = threading.RLock()
        self._db_path = Path(db_path) if db_path else None
        self._backend: str | None = None
        self._sqlite_ready = False
        # Whether Supabase's ``trading_bots`` has the ``engine_state`` column: None until a write
        # finds out, False once one was rejected for lacking it (then the event trail is used).
        self._engine_state_column: bool | None = None

    # -- backend selection ------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self._db_path or settings.bot_database_path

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
                log.info("Trading bots: Supabase is not configured, using SQLite at %s", self.db_path)
                return "sqlite", None
            try:
                client = get_supabase()
                client.table(BOTS_TABLE).select("id").limit(1).execute()
            except DatabaseNotConfigured:
                self._backend = "sqlite"
                return "sqlite", None
            except Exception as exc:  # noqa: BLE001
                if _is_missing_table(exc):
                    self._backend = "sqlite"
                    log.info(
                        "Trading bots: the Supabase tables are missing (run "
                        "deploy/supabase/002_trading_bots.sql); using SQLite at %s", self.db_path,
                    )
                else:
                    # Possibly transient: serve this call from SQLite but probe again next time.
                    log.warning("Trading bots: probing Supabase failed (%s); using SQLite for now", exc)
                return "sqlite", None
            self._backend = "supabase"
            log.info("Trading bots: using Supabase schema '%s'", settings.supabase_schema)
            return "supabase", client

    # -- SQLite plumbing ----------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        path = self.db_path
        with self._lock:
            if not self._sqlite_ready:
                path.parent.mkdir(parents=True, exist_ok=True)
                with sqlite3.connect(path) as setup:
                    setup.executescript(_SCHEMA)
                    _add_missing_sqlite_columns(setup)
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
            cursor = conn.execute(sql, params)
            return cursor.rowcount

    def _sqlite_upsert(self, table: str, payload: dict, conflict: str) -> None:
        row = _encode(table, payload)
        columns = list(row)
        updates = ", ".join(f"{c}=excluded.{c}" for c in columns if c != conflict)
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))}) "
            f"ON CONFLICT({conflict}) DO UPDATE SET {updates}"
        )
        self._sqlite_write(sql, tuple(row[c] for c in columns))

    def _fail(self, what: str, exc: BaseException) -> BotStoreError:
        return BotStoreError(f"{what}: {exc}")

    # -- engine state (Supabase without migration 004) ----------------------
    def _note_missing_engine_state_column(self) -> None:
        if self._engine_state_column is not False:
            log.warning(
                "Trading bots: trading_bots.engine_state is missing on Supabase; Engine v7 state is "
                "checkpointed in bot_events until deploy/supabase/004_engine_v7_bot_state.sql runs",
            )
        self._engine_state_column = False

    def _checkpoint_engine_state(self, bot_id: str, state: dict | None) -> None:
        """Record the state in the event trail, for a Supabase project without the column."""
        self.add_event(bot_id, ENGINE_STATE_EVENT, "Engine v7 runtime state checkpoint",
                       data={ENGINE_STATE_FIELD: dict(state or {})})

    def _checkpointed_engine_state(self, bot_id: str) -> dict | None:
        """The newest checkpointed state of one bot, or None when it never wrote one."""
        rows = self.list_events(bot_id, limit=1, kinds=(ENGINE_STATE_EVENT,))
        state = ((rows[0].get("data") or {}) if rows else {}).get(ENGINE_STATE_FIELD)
        return dict(state) if isinstance(state, dict) else None

    # -- bots ---------------------------------------------------------------
    def list_bots(self) -> list[dict]:
        """Every bot, newest first.

        ``engine_state`` is reported as stored on the row only; on a Supabase project still waiting
        for migration 004 it is None here. Only :meth:`get_bot` resolves the authoritative state,
        which is what everything that trades on it (the runner, the monitor) reads.
        """
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = client.table(BOTS_TABLE).select("*").order("created_at", desc=True).execute().data or []
            except Exception as exc:
                raise self._fail("Failed to list bots", exc) from exc
            return [_normalize(BOTS_TABLE, row) for row in rows]
        return self._sqlite_select(BOTS_TABLE, order="created_at DESC")

    def get_bot(self, bot_id: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = client.table(BOTS_TABLE).select("*").eq("id", bot_id).limit(1).execute().data or []
            except Exception as exc:
                raise self._fail("Failed to load the bot", exc) from exc
            if not rows:
                return None
            bot = _normalize(BOTS_TABLE, rows[0])
            if bot.get(ENGINE_STATE_FIELD) is None:
                # No column yet (or one added after this bot last checkpointed): the event trail
                # holds the state. A read failure propagates, so a tick never trades on a state
                # it could not load.
                bot[ENGINE_STATE_FIELD] = self._checkpointed_engine_state(bot_id)
            return bot
        rows = self._sqlite_select(BOTS_TABLE, where="id = ?", params=(bot_id,), limit=1)
        return rows[0] if rows else None

    def create_bot(self, record: dict) -> dict:
        row = {key: record.get(key) for key in BOT_FIELDS}
        for key, default in _BOT_DEFAULTS.items():
            if row.get(key) is None:
                row[key] = default
        row[ENGINE_STATE_FIELD] = dict(record.get(ENGINE_STATE_FIELD) or {})
        row["id"] = row.get("id") or new_id()
        row["created_at"] = row.get("created_at") or now_iso()
        row["updated_at"] = row["created_at"]
        backend, client = self._resolve()
        if backend == "supabase":
            payload = dict(row)
            if self._engine_state_column is False:
                payload.pop(ENGINE_STATE_FIELD)
            try:
                client.table(BOTS_TABLE).insert(payload).execute()
            except Exception as exc:
                if ENGINE_STATE_FIELD not in payload or not _is_missing_engine_state_column(exc):
                    raise self._fail("Failed to create the bot", exc) from exc
                # Nothing was inserted: the row was rejected as a whole for naming the column.
                self._note_missing_engine_state_column()
                payload.pop(ENGINE_STATE_FIELD)
                try:
                    client.table(BOTS_TABLE).insert(payload).execute()
                except Exception as retry_exc:
                    raise self._fail("Failed to create the bot", retry_exc) from retry_exc
            if ENGINE_STATE_FIELD not in payload and row[ENGINE_STATE_FIELD]:
                # A bot created with state of its own (a copy, an import) keeps it in the trail.
                self._checkpoint_engine_state(row["id"], row[ENGINE_STATE_FIELD])
        else:
            encoded = _encode(BOTS_TABLE, row)
            columns = list(encoded)
            self._sqlite_write(
                f"INSERT INTO {BOTS_TABLE} ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})",
                tuple(encoded[c] for c in columns),
            )
        return _normalize(BOTS_TABLE, row)

    def update_bot(self, bot_id: str, patch: dict) -> dict | None:
        """Apply a partial update and return the stored bot.

        An ``engine_state`` in the patch lands in the same row update as everything else. On a
        Supabase project without that column the rest of the row is still updated, and the state
        is checkpointed in the event trail right after it.
        """
        payload = {key: value for key, value in patch.items() if key in BOT_FIELDS and key != "id"}
        payload["updated_at"] = now_iso()
        backend, client = self._resolve()
        if backend == "supabase":
            has_state = ENGINE_STATE_FIELD in payload
            state = payload.pop(ENGINE_STATE_FIELD) if has_state else None
            if has_state and self._engine_state_column is not False:
                payload[ENGINE_STATE_FIELD] = dict(state or {})
            try:
                client.table(BOTS_TABLE).update(payload).eq("id", bot_id).execute()
            except Exception as exc:
                if ENGINE_STATE_FIELD not in payload or not _is_missing_engine_state_column(exc):
                    raise self._fail("Failed to update the bot", exc) from exc
                # The statement is rejected as a whole, so nothing was written: retry without it.
                self._note_missing_engine_state_column()
                payload.pop(ENGINE_STATE_FIELD)
                try:
                    client.table(BOTS_TABLE).update(payload).eq("id", bot_id).execute()
                except Exception as retry_exc:
                    raise self._fail("Failed to update the bot", retry_exc) from retry_exc
            else:
                if ENGINE_STATE_FIELD in payload:
                    self._engine_state_column = True
            if has_state and ENGINE_STATE_FIELD not in payload:
                self._checkpoint_engine_state(bot_id, state)
        else:
            encoded = _encode(BOTS_TABLE, payload)
            assignments = ", ".join(f"{c} = ?" for c in encoded)
            self._sqlite_write(
                f"UPDATE {BOTS_TABLE} SET {assignments} WHERE id = ?",
                (*encoded.values(), bot_id),
            )
        return self.get_bot(bot_id)

    def delete_bot(self, bot_id: str) -> None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                for table in (ORDERS_TABLE, EVENTS_TABLE):
                    client.table(table).delete().eq("bot_id", bot_id).execute()
                client.table(BOTS_TABLE).delete().eq("id", bot_id).execute()
            except Exception as exc:
                raise self._fail("Failed to delete the bot", exc) from exc
            return
        for table in (ORDERS_TABLE, EVENTS_TABLE):
            self._sqlite_write(f"DELETE FROM {table} WHERE bot_id = ?", (bot_id,))
        self._sqlite_write(f"DELETE FROM {BOTS_TABLE} WHERE id = ?", (bot_id,))

    # -- orders -------------------------------------------------------------
    def add_order(self, bot_id: str, **fields) -> dict:
        row = {key: fields.get(key) for key in ORDER_FIELDS}
        for key, default in _ORDER_DEFAULTS.items():
            if row.get(key) is None:
                row[key] = default
        row.update(id=new_id(), bot_id=bot_id, created_at=now_iso())
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(ORDERS_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to record the order", exc) from exc
        else:
            encoded = _encode(ORDERS_TABLE, row)
            columns = list(encoded)
            self._sqlite_write(
                f"INSERT INTO {ORDERS_TABLE} ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})",
                tuple(encoded[c] for c in columns),
            )
        return _normalize(ORDERS_TABLE, row)

    def list_orders(self, bot_id: str, limit: int = HISTORY_LIMIT) -> list[dict]:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (
                    client.table(ORDERS_TABLE).select("*").eq("bot_id", bot_id)
                    .order("created_at", desc=True).limit(limit).execute().data or []
                )
            except Exception as exc:
                raise self._fail("Failed to list orders", exc) from exc
            return [_normalize(ORDERS_TABLE, row) for row in rows]
        return self._sqlite_select(ORDERS_TABLE, where="bot_id = ?", params=(bot_id,),
                                   order="created_at DESC, seq DESC", limit=limit)

    # -- events -------------------------------------------------------------
    def add_event(self, bot_id: str | None, kind: str, message: str,
                  level: str = "info", data: dict | None = None) -> dict:
        row = {
            "id": new_id(), "bot_id": bot_id, "created_at": now_iso(),
            "level": level, "kind": kind, "message": message, "data": data,
        }
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(EVENTS_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to record the event", exc) from exc
        else:
            encoded = _encode(EVENTS_TABLE, row)
            columns = list(encoded)
            self._sqlite_write(
                f"INSERT INTO {EVENTS_TABLE} ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})",
                tuple(encoded[c] for c in columns),
            )
        return _normalize(EVENTS_TABLE, row)

    def list_events(self, bot_id: str, limit: int = HISTORY_LIMIT,
                    kinds: tuple[str, ...] | list[str] | None = None) -> list[dict]:
        """Newest-first events of one bot, optionally only those of the given ``kinds``.

        ``kinds`` lets state that is written rarely (a position close, a network switch) be read
        back reliably: an unfiltered window of the latest N events is mostly per-candle ``tick``
        rows, which would push it out after a long enough flat stretch.
        """
        kind_list = list(dict.fromkeys(kinds)) if kinds else []
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                query = client.table(EVENTS_TABLE).select("*").eq("bot_id", bot_id)
                if kind_list:
                    query = query.in_("kind", kind_list)
                rows = query.order("created_at", desc=True).limit(limit).execute().data or []
            except Exception as exc:
                raise self._fail("Failed to list events", exc) from exc
            return [_normalize(EVENTS_TABLE, row) for row in rows]
        where, params = "bot_id = ?", (bot_id,)
        if kind_list:
            where += f" AND kind IN ({', '.join('?' * len(kind_list))})"
            params = (bot_id, *kind_list)
        return self._sqlite_select(EVENTS_TABLE, where=where, params=params,
                                   order="created_at DESC, seq DESC", limit=limit)

    # -- wallets ------------------------------------------------------------
    def get_wallet(self, network: str) -> dict | None:
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                rows = (client.table(WALLETS_TABLE).select("*")
                        .eq("network", network).limit(1).execute().data or [])
            except Exception as exc:
                raise self._fail("Failed to load the wallet", exc) from exc
            return _normalize(WALLETS_TABLE, rows[0]) if rows else None
        rows = self._sqlite_select(WALLETS_TABLE, where="network = ?", params=(network,), limit=1)
        return rows[0] if rows else None

    def save_wallet(self, network: str, account_address: str, agent_address: str,
                    encrypted_key: str) -> dict:
        existing = self.get_wallet(network)
        row = {
            "network": network,
            "account_address": account_address,
            "agent_address": agent_address,
            "encrypted_key": encrypted_key,
            "created_at": (existing or {}).get("created_at") or now_iso(),
            "updated_at": now_iso(),
        }
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(WALLETS_TABLE).delete().eq("network", network).execute()
                client.table(WALLETS_TABLE).insert(row).execute()
            except Exception as exc:
                raise self._fail("Failed to save the wallet", exc) from exc
        else:
            self._sqlite_upsert(WALLETS_TABLE, row, conflict="network")
        return _normalize(WALLETS_TABLE, row)

    def delete_wallet(self, network: str) -> bool:
        existed = self.get_wallet(network) is not None
        backend, client = self._resolve()
        if backend == "supabase":
            try:
                client.table(WALLETS_TABLE).delete().eq("network", network).execute()
            except Exception as exc:
                raise self._fail("Failed to delete the wallet", exc) from exc
        else:
            self._sqlite_write(f"DELETE FROM {WALLETS_TABLE} WHERE network = ?", (network,))
        return existed


_store: BotStore | None = None
_store_lock = threading.Lock()


def get_store() -> BotStore:
    """Process-wide store singleton."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = BotStore()
    return _store


def reset_store() -> None:
    """Drop the singleton so the next call re-reads the configuration (used by tests)."""
    global _store
    with _store_lock:
        _store = None
