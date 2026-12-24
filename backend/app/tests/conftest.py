import copy
import threading
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest


# ── In-memory stand-in for the supabase-py query builder ─────────────────────

class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.op = db, table, "select"
        self.columns, self.payload, self.filters, self.orders, self.limit_n = "*", None, [], [], None

    def select(self, columns="*"):
        self.op, self.columns = "select", columns
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col, vals):
        vals = set(vals)
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, val):
        # PostgREST spells SQL NULL as the string "null".
        if isinstance(val, str) and val.lower() == "null":
            self.filters.append(lambda r: r.get(col) is None)
        else:
            self.filters.append(lambda r: r.get(col) == val)
        return self

    def gt(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) > val)
        return self

    def or_(self, expr):
        """``"user_id.eq.X,user_id.is.null"`` — any of the comma-separated conditions."""
        tests = []
        for term in expr.split(","):
            col, _, rest = term.partition(".")
            op, _, value = rest.partition(".")
            if op == "eq":
                tests.append(lambda r, c=col, v=value: str(r.get(c)) == v)
            elif op == "is" and value.lower() == "null":
                tests.append(lambda r, c=col: r.get(c) is None)
            elif op == "is" and value.lower() in ("true", "false"):
                tests.append(lambda r, c=col, v=value.lower() == "true": r.get(c) is v)
            else:
                raise AssertionError(f"unsupported or_ term: {term}")
        self.filters.append(lambda r: any(t(r) for t in tests))
        return self

    def order(self, col, desc=False):
        self.orders.append((col, desc))
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def execute(self):
        with self.db.lock:
            rows = self.db.tables.setdefault(self.table, [])
            match = [r for r in rows if all(f(r) for f in self.filters)]
            if self.op == "select":
                for col, desc in reversed(self.orders):
                    match.sort(key=lambda r: r.get(col) or "", reverse=desc)
                match = match[: self.limit_n or 1000]
                if self.columns != "*":
                    keys = [c.strip() for c in self.columns.split(",")]
                    match = [{k: r.get(k) for k in keys} for r in match]
                return _Result(copy.deepcopy(match))
            if self.op == "insert":
                items = self.payload if isinstance(self.payload, list) else [self.payload]
                out = []
                for item in items:
                    item = copy.deepcopy(item)
                    self.db.clock += 1  # strictly increasing timestamps
                    item.setdefault("created_at", datetime.fromtimestamp(1_700_000_000 + self.db.clock, timezone.utc).isoformat())
                    rows.append(item)
                    out.append(item)
                return _Result(copy.deepcopy(out))
            if self.op == "update":
                for r in match:
                    r.update(copy.deepcopy(self.payload))
                return _Result(copy.deepcopy(match))
            if self.op == "delete":
                rows[:] = [r for r in rows if r not in match]
                return _Result(copy.deepcopy(match))
        raise AssertionError(self.op)


class FakeSupabase:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {}
        self.lock = threading.RLock()
        self.clock = 0

    def table(self, name):
        return _Query(self, name)


def _patch_db(monkeypatch, factory):
    import app.database as database
    import app.routers.backtest as backtest_router
    import app.routers.bots as bots_router
    import app.routers.strategies as strategies_router
    import app.services.auth_service as auth_service

    # auth_service reads `strategies` for the profile's counts and POST /auth/claim-legacy, so it
    # shares the strategies database rather than the (separately pinned) auth store.
    for module in (database, backtest_router, bots_router, strategies_router, auth_service):
        monkeypatch.setattr(module, "get_supabase", factory)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """Tests never reach the real Supabase project, Binance, Alternative.me or Hyperliquid."""
    from app.config import settings
    from app.database import DatabaseNotConfigured
    from app.services import (
        auth_service,
        auth_store,
        bot_runner,
        bot_store,
        data_fetcher,
        funding_fetcher,
        hyperliquid_client,
        news_fetcher,
        sentiment_fetcher,
    )

    def no_db():
        raise DatabaseNotConfigured("Database is not configured (tests)")

    def no_network():
        raise AssertionError("network access is disabled in tests")

    _patch_db(monkeypatch, no_db)
    monkeypatch.setattr(data_fetcher, "_http", no_network)
    monkeypatch.setattr(funding_fetcher, "_http", no_network)
    monkeypatch.setattr(news_fetcher, "_http", no_network)
    monkeypatch.setattr(sentiment_fetcher, "_http", no_network)
    monkeypatch.setattr(hyperliquid_client, "_http", no_network)
    # Google's JWKS is never fetched for real: test_auth.py installs its own fake keypair.
    monkeypatch.setattr(auth_service, "_http", no_network)

    # Trading bots: fail-closed by default, no background runner, and a throwaway SQLite store.
    # ``bot_store`` keeps its own ``get_supabase`` reference, so pinning it to ``no_db`` here makes
    # the fallback deterministic even for tests that install a fake Supabase elsewhere.
    monkeypatch.setattr(bot_store, "get_supabase", no_db)
    monkeypatch.setattr(settings, "bot_runner_enabled", False)
    monkeypatch.setattr(settings, "bot_api_secret", "")
    monkeypatch.setattr(settings, "bot_encryption_key", "")
    monkeypatch.setattr(settings, "bot_allow_local_insecure", False)
    monkeypatch.setattr(settings, "bot_db_path", str(tmp_path / "bots.db"))
    for field in ("hyperliquid_account_address", "hyperliquid_api_private_key",
                  "hyperliquid_testnet_account_address", "hyperliquid_testnet_api_private_key"):
        monkeypatch.setattr(settings, field, "")
    bot_store.reset_store()
    bot_runner.reset_runner()

    # Sign-in: no Google client id, no admin allowlist, an ephemeral signing key and a throwaway
    # SQLite store. ``auth_store`` keeps its own ``get_supabase`` reference, so pinning it to
    # ``no_db`` makes the fallback deterministic even for tests that install a fake Supabase.
    monkeypatch.setattr(auth_store, "get_supabase", no_db)
    monkeypatch.setattr(settings, "auth_secret", "")
    monkeypatch.setattr(settings, "google_client_id", "")
    monkeypatch.setattr(settings, "auth_admin_emails", "")
    monkeypatch.setattr(settings, "auth_admin_wallets", "")
    monkeypatch.setattr(settings, "auth_db_path", str(tmp_path / "auth.db"))
    auth_store.reset_store()
    auth_service.reset_jwks_cache()

    data_fetcher.clear_cache()
    funding_fetcher.clear_cache()
    news_fetcher.clear_cache()
    sentiment_fetcher.clear_cache()
    yield
    data_fetcher.clear_cache()
    funding_fetcher.clear_cache()
    news_fetcher.clear_cache()
    sentiment_fetcher.clear_cache()
    bot_store.reset_store()
    bot_runner.reset_runner()
    auth_store.reset_store()
    auth_service.reset_jwks_cache()


@pytest.fixture
def fake_db(monkeypatch):
    db = FakeSupabase()
    _patch_db(monkeypatch, lambda: db)
    return db


# ── Market data helpers ──────────────────────────────────────────────────────

def make_candles(n: int = 300, seed: int = 7, freq: str = "1h", start: str = "2024-01-01") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 40000 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
    return pd.DataFrame({
        "timestamp": pd.date_range(start, periods=n, freq=freq, tz="UTC"),
        "open": open_, "high": high, "low": low, "close": close,
        "volume": rng.random(n) * 1000,
    })


@pytest.fixture
def fake_market(monkeypatch):
    """Serve synthetic candles to the backtest router instead of calling Binance."""
    import app.routers.backtest as backtest_router

    calls = []

    def fake_get_btc_data(timeframe="1h", lookback_days=365, start_date=None, end_date=None):
        calls.append((timeframe, lookback_days, start_date, end_date))
        return make_candles(400)

    monkeypatch.setattr(backtest_router, "get_btc_data", fake_get_btc_data)
    monkeypatch.setattr(backtest_router, "get_intrabar_data", lambda *args, **kwargs: None)
    return calls
