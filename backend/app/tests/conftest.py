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
    import app.routers.strategies as strategies_router

    for module in (database, backtest_router, strategies_router):
        monkeypatch.setattr(module, "get_supabase", factory)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Tests never reach the real Supabase project, Binance or Alternative.me."""
    from app.database import DatabaseNotConfigured
    from app.services import data_fetcher, sentiment_fetcher

    def no_db():
        raise DatabaseNotConfigured("Database is not configured (tests)")

    def no_network():
        raise AssertionError("network access is disabled in tests")

    _patch_db(monkeypatch, no_db)
    monkeypatch.setattr(data_fetcher, "_http", no_network)
    monkeypatch.setattr(sentiment_fetcher, "_http", no_network)
    data_fetcher.clear_cache()
    sentiment_fetcher.clear_cache()
    yield
    data_fetcher.clear_cache()
    sentiment_fetcher.clear_cache()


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
