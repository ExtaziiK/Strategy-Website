from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import numpy as np
import pandas as pd
import pytest

from app.services import data_fetcher as fetcher
from app.services.data_fetcher import (
    LISTING_MS,
    UNIT_MS,
    WEEK_ORIGIN_MS,
    MarketDataError,
    base_interval,
    choose_intrabar_interval,
    get_btc_data,
    get_intrabar_data,
    parse_timeframe,
    resolve_window,
)

HOUR = UNIT_MS["h"]
DAY = UNIT_MS["d"]
NOW_MS = int(datetime(2024, 6, 1, 12, 34, 56, tzinfo=timezone.utc).timestamp() * 1000)


def ms(text: str) -> int:
    return int(pd.Timestamp(text, tz="UTC").timestamp() * 1000)


class FakeBinance:
    """Serves /api/v3/klines like Binance: aligned open times in [startTime, endTime], <= limit."""

    def __init__(self, now_ms: int):
        self.now_ms = now_ms
        self.requests: list[dict] = []
        self.blocked_hosts: set[str] = set()
        self.status: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        p = request.url.params
        req = {"host": request.url.host, "interval": p["interval"],
               "start": int(p["startTime"]), "end": int(p["endTime"])}
        self.requests.append(req)
        if req["host"] in self.blocked_hosts:
            return httpx.Response(451, text="Service unavailable from a restricted location")
        if self.status:
            return httpx.Response(self.status, json={"code": -1, "msg": "nope"})
        interval = req["interval"]
        step = UNIT_MS[interval[-1]] * int(interval[:-1])
        origin = WEEK_ORIGIN_MS if interval.endswith("w") else 0
        first_open = origin + (LISTING_MS - origin) // step * step
        start = max(req["start"], first_open)
        first = origin + -(-(start - origin) // step) * step
        last = min(req["end"], self.now_ms)
        rows = []
        for t in range(first, last + 1, step):
            if len(rows) >= int(p["limit"]):
                break
            base = 100.0 + (t // step) % 50
            forming = t + step > self.now_ms
            close = base + (0.5 if forming else 1.0)
            rows.append([t, f"{base}", f"{base + 2}", f"{base - 2}", f"{close}", "1.5",
                         t + step - 1, "0", 0, "0", "0", "0"])
        return httpx.Response(200, json=rows)

    def new_requests(self, since: int) -> list[dict]:
        return self.requests[since:]


@pytest.fixture
def binance(monkeypatch):
    fake = FakeBinance(NOW_MS)
    client = httpx.Client(transport=httpx.MockTransport(fake.handler))
    monkeypatch.setattr(fetcher, "_http", lambda: client)
    monkeypatch.setattr(fetcher, "time", SimpleNamespace(time=lambda: fake.now_ms / 1000, sleep=lambda s: None))
    monkeypatch.setattr(fetcher, "_base_index", 0)
    yield fake
    client.close()


# ── Pure helpers ─────────────────────────────────────────────────────────────

def test_timeframes():
    assert parse_timeframe(" 4H ") == (4, "h")
    assert [base_interval(tf) for tf in ("1h", "4h", "5h", "12h", "1d", "3d", "1w", "2w")] == \
        ["1h", "4h", "1h", "12h", "1d", "1d", "1w", "1w"]
    for bad in ("", "15m", "0h", "h", "1y", "-1d"):
        with pytest.raises(ValueError):
            parse_timeframe(bad)


def test_resolve_window():
    assert resolve_window(10, None, None, NOW_MS) == (NOW_MS - 10 * DAY, NOW_MS)
    # End dates are inclusive: the whole last day is part of the backtest.
    assert resolve_window(365, "2024-01-01", "2024-01-31", NOW_MS) == (ms("2024-01-01"), ms("2024-02-01") - 1)
    # Start date overrides the lookback; a future end date is clamped to now.
    assert resolve_window(1, "2024-05-01", "2030-01-01", NOW_MS) == (ms("2024-05-01"), NOW_MS)
    assert resolve_window(1, "2024-05-01T06:00:00Z", None, NOW_MS) == (ms("2024-05-01 06:00"), NOW_MS)
    with pytest.raises(ValueError, match="future"):
        resolve_window(1, "2024-07-01", None, NOW_MS)
    with pytest.raises(ValueError, match="after the start"):
        resolve_window(1, "2024-03-02", "2024-03-01", NOW_MS)


# ── Fetching ─────────────────────────────────────────────────────────────────

def test_hourly_candles(binance):
    df = get_btc_data("1h", lookback_days=10)
    assert len(df) == 240 and len(binance.requests) == 1
    assert str(df["timestamp"].dt.tz) == "UTC"
    assert df["timestamp"].iloc[0] == pd.Timestamp("2024-05-22 13:00", tz="UTC")
    assert df["timestamp"].iloc[-1] == pd.Timestamp("2024-06-01 12:00", tz="UTC")  # still forming
    assert list(df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]
    assert df["close"].iloc[-1] == df["open"].iloc[-1] + 0.5


def test_pages_are_split_and_merged(binance):
    df = get_btc_data("1h", lookback_days=100)
    assert len(binance.requests) == 3  # 2400 candles in pages of 1000
    times = df["timestamp"].astype("int64") // 1_000_000
    assert (np.diff(times) == HOUR).all()
    assert len(df) == 2400


def test_history_is_clamped_to_the_listing(binance):
    df = get_btc_data("1d", lookback_days=3650)
    # No requests for the years before BTCUSDT existed, and the first (partial) day is kept.
    assert min(r["start"] for r in binance.requests) == ms("2017-08-17")
    assert df["timestamp"].iloc[0] == pd.Timestamp("2017-08-17", tz="UTC")
    assert len(binance.requests) == 3


def test_no_data_before_listing(binance):
    with pytest.raises(ValueError, match="No BTC/USDT data"):
        get_btc_data("1d", start_date="2016-01-01", end_date="2016-12-31")
    assert binance.requests == []


# ── Cache ────────────────────────────────────────────────────────────────────

def test_repeat_request_is_served_from_cache(binance):
    first = get_btc_data("1h", lookback_days=10)
    second = get_btc_data("1h", lookback_days=10)
    assert len(binance.requests) == 1
    pd.testing.assert_frame_equal(first, second)


def test_tail_is_refreshed_after_ttl(binance):
    get_btc_data("1h", lookback_days=10)
    binance.now_ms = NOW_MS + 2 * HOUR + 60_000
    seen = len(binance.requests)
    df = get_btc_data("1h", lookback_days=10)
    (tail,) = binance.new_requests(seen)
    # Re-fetched from the candle *before* the one that was forming, so the bar that closed in the
    # meantime is refreshed with Binance's finalised OHLCV too.
    assert tail["start"] == ms("2024-06-01 11:00")
    assert df["timestamp"].iloc[-1] == pd.Timestamp("2024-06-01 14:00", tz="UTC")
    finished = df.set_index("timestamp").loc[pd.Timestamp("2024-06-01 12:00", tz="UTC")]
    assert finished["close"] == finished["open"] + 1.0
    assert df["timestamp"].is_unique and len(df) == 240


def test_tail_within_ttl_is_not_refetched(binance):
    get_btc_data("1h", lookback_days=10)
    binance.now_ms = NOW_MS + 20_000
    get_btc_data("1h", lookback_days=10)
    assert len(binance.requests) == 1


def test_crossing_a_candle_boundary_invalidates_the_tail_cache(binance):
    """A 15 s bot poll must never serve the unclosed bar as the candle that just closed."""
    binance.now_ms = ms("2024-06-01 07:59:47")
    get_btc_data("8h", lookback_days=5)
    seen = len(binance.requests)

    # 15 s later: well inside the 30 s TTL, but a new 8h candle has opened in the meantime.
    binance.now_ms = ms("2024-06-01 08:00:02")
    df = get_btc_data("8h", lookback_days=5)
    (tail,) = binance.new_requests(seen)
    assert tail["start"] == ms("2024-05-31 16:00")  # times[-2]: the 00:00 bar is refreshed too
    assert df["timestamp"].iloc[-1] == pd.Timestamp("2024-06-01 08:00", tz="UTC")
    # ...and 00:00 now carries Binance's finalised close, not the value it had while forming.
    closed = df.set_index("timestamp").loc[pd.Timestamp("2024-06-01 00:00", tz="UTC")]
    assert closed["close"] == closed["open"] + 1.0
    assert df["timestamp"].is_unique

    # Inside the same candle the 30 s TTL still applies: no extra request.
    seen = len(binance.requests)
    binance.now_ms = ms("2024-06-01 08:00:17")
    get_btc_data("8h", lookback_days=5)
    assert binance.new_requests(seen) == []


def test_the_first_seconds_of_a_new_candle_are_never_cached(binance):
    """Binance needs a moment to finalise a bar, so the TTL does not apply right after the open."""
    binance.now_ms = ms("2024-06-01 08:00:00")
    get_btc_data("8h", lookback_days=5)
    seen = len(binance.requests)

    binance.now_ms = ms("2024-06-01 08:00:02")  # same candle, 2 s in — re-fetched anyway
    get_btc_data("8h", lookback_days=5)
    assert len(binance.new_requests(seen)) == 1


def test_older_history_is_fetched_once(binance):
    get_btc_data("1h", lookback_days=10)
    seen = len(binance.requests)
    df = get_btc_data("1h", lookback_days=20)
    (head,) = binance.new_requests(seen)
    assert (head["start"], head["end"]) == (NOW_MS - 20 * DAY, NOW_MS - 10 * DAY - 1)
    assert len(df) == 480 and df["timestamp"].is_unique
    # A window fully inside the cached range needs no request at all.
    seen = len(binance.requests)
    get_btc_data("1h", start_date="2024-05-15", end_date="2024-05-20")
    assert binance.new_requests(seen) == []


def test_explicit_past_window(binance):
    df = get_btc_data("4h", start_date="2024-03-01", end_date="2024-03-02")
    assert binance.requests[0]["interval"] == "4h"
    assert df["timestamp"].iloc[0] == pd.Timestamp("2024-03-01", tz="UTC")
    assert df["timestamp"].iloc[-1] == pd.Timestamp("2024-03-02 20:00", tz="UTC")  # end date inclusive
    assert len(df) == 12


# ── Resampling ───────────────────────────────────────────────────────────────

def test_three_day_candles_are_epoch_aligned(binance):
    df3 = get_btc_data("3d", lookback_days=60)
    daily = get_btc_data("1d", lookback_days=60)
    assert {r["interval"] for r in binance.requests} == {"1d"}
    t3 = (df3["timestamp"].astype("int64") // 1_000_000).to_numpy()
    assert (t3 % (3 * DAY) == 0).all()
    assert t3[0] >= NOW_MS - 60 * DAY  # the first bucket is complete

    daily_ms = (daily["timestamp"].astype("int64") // 1_000_000).to_numpy()
    daily = daily.assign(bucket=daily_ms // (3 * DAY) * (3 * DAY))
    expected = daily[daily["bucket"] >= t3[0]].groupby("bucket").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"))
    np.testing.assert_array_equal(expected.index.to_numpy(), t3)
    for col in ("open", "high", "low", "close", "volume"):
        np.testing.assert_allclose(df3[col].to_numpy(), expected[col].to_numpy())


def test_multi_week_candles_open_on_mondays(binance):
    df = get_btc_data("2w", lookback_days=200)
    assert {r["interval"] for r in binance.requests} == {"1w"}
    assert (df["timestamp"].dt.dayofweek == 0).all()
    t = (df["timestamp"].astype("int64") // 1_000_000).to_numpy()
    assert ((t - WEEK_ORIGIN_MS) % (14 * DAY) == 0).all()


def test_window_shorter_than_one_candle(binance):
    with pytest.raises(ValueError, match="shorter than one"):
        get_btc_data("1000d", lookback_days=5)
    assert binance.requests == []


# ── Failure handling ─────────────────────────────────────────────────────────

def test_region_block_falls_back_to_data_api(binance):
    binance.blocked_hosts = {"api.binance.com"}
    df = get_btc_data("1h", lookback_days=100)
    assert len(df) == 2400
    hosts = [r["host"] for r in binance.requests]
    assert hosts[0] == "api.binance.com"
    assert hosts.count("api.binance.com") <= 3  # concurrent pages may each hit it once
    assert hosts[-1] == "data-api.binance.vision"


def test_rejected_request_raises(binance):
    binance.status = 400
    with pytest.raises(MarketDataError, match="rejected"):
        get_btc_data("1h", lookback_days=10)


def test_server_errors_are_retried_then_raise(binance):
    binance.status = 503
    with pytest.raises(MarketDataError, match="HTTP 503"):
        get_btc_data("1h", lookback_days=10)
    assert len(binance.requests) == 6


def test_failed_fetch_does_not_poison_the_cache(binance):
    binance.status = 503
    with pytest.raises(MarketDataError):
        get_btc_data("1h", lookback_days=10)
    binance.status = None
    assert len(get_btc_data("1h", lookback_days=10)) == 240


def test_choose_intrabar_interval():
    assert choose_intrabar_interval("1h", NOW_MS - 30 * DAY, NOW_MS) == "5m"
    assert choose_intrabar_interval("1h", NOW_MS - 180 * DAY, NOW_MS) == "15m"
    assert choose_intrabar_interval("1d", NOW_MS - 365 * DAY, NOW_MS) == "1h"
    assert choose_intrabar_interval("1d", NOW_MS - 2190 * DAY, NOW_MS) == "4h"
    assert choose_intrabar_interval("1w", NOW_MS - 3650 * DAY, NOW_MS) == "4h"


def test_get_intrabar_data_fetches_finer_interval(binance):
    sub = get_intrabar_data("1d", NOW_MS - 5 * DAY, NOW_MS)
    assert sub is not None
    assert binance.requests[0]["interval"] == "5m"
    assert list(sub.columns) == ["timestamp", "open", "high", "low", "close"]
    assert len(sub) > 1000


# ── Memory bounds & concurrency (Milestone 4A) ───────────────────────────────

def test_a_far_away_window_replaces_the_series_instead_of_bridging(binance, monkeypatch):
    """Regression: the cache kept one contiguous span per series, so a short window far from it
    fetched (and then held forever) every candle in between."""
    monkeypatch.setattr(fetcher, "MAX_SERIES_CANDLES", 2_000)
    get_btc_data("1h", lookback_days=10)
    seen = len(binance.requests)
    df = get_btc_data("1h", start_date="2023-01-01", end_date="2023-01-10")
    new = binance.new_requests(seen)
    assert len(new) == 1 and new[0]["start"] == ms("2023-01-01")   # not ~12k bridging candles
    assert len(df) == 240 and df["timestamp"].iloc[0] == pd.Timestamp("2023-01-01", tz="UTC")
    cache = fetcher._caches[("BTC", "1h")]
    assert cache.size == 240 and cache.covered_from == ms("2023-01-01")


def test_a_series_never_outgrows_its_cap(binance, monkeypatch):
    """Regression: adjacent windows (e.g. walking a backtest through the years) grew one series
    without bound; it now stays under MAX_SERIES_CANDLES and every answer stays exact."""
    monkeypatch.setattr(fetcher, "MAX_SERIES_CANDLES", 500)
    for month in range(1, 7):
        df = get_btc_data("1h", start_date=f"2023-{month:02d}-01", end_date=f"2023-{month:02d}-10")
        assert len(df) == 240 and df["timestamp"].iloc[0] == pd.Timestamp(f"2023-{month:02d}-01", tz="UTC")
        assert fetcher._caches[("BTC", "1h")].size <= 500


def test_a_window_inside_an_oversized_span_is_still_served_from_cache(binance, monkeypatch):
    get_btc_data("1h", lookback_days=30)
    monkeypatch.setattr(fetcher, "MAX_SERIES_CANDLES", 100)
    seen = len(binance.requests)
    get_btc_data("1h", start_date="2024-05-10", end_date="2024-05-12")
    assert binance.new_requests(seen) == []


def test_least_recently_used_series_are_evicted_past_the_budget(binance, monkeypatch):
    monkeypatch.setattr(fetcher, "MAX_CACHED_CANDLES", 600)
    get_btc_data("1h", lookback_days=10)      # 240 candles
    get_btc_data("4h", lookback_days=40)      # 240
    get_btc_data("1h", lookback_days=10)      # touch 1h: 4h is now the oldest
    get_btc_data("2h", lookback_days=20)      # 240 -> 720 > 600: evict the least recently used
    assert set(fetcher._caches) == {("BTC", "1h"), ("BTC", "2h")}
    assert sum(c.size for c in fetcher._caches.values()) <= 600
    seen = len(binance.requests)
    get_btc_data("1h", lookback_days=10)      # survivors are still cached
    assert binance.new_requests(seen) == []


def test_concurrent_requests_for_one_series_fetch_it_once(binance, monkeypatch):
    """Per-series locks make concurrent misses single-flight: the first fetches, the rest wait."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    gate = threading.Event()
    inner = binance.handler

    def slow(request):
        gate.wait(5)
        return inner(request)

    client = httpx.Client(transport=httpx.MockTransport(slow))
    monkeypatch.setattr(fetcher, "_http", lambda: client)
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(get_btc_data, "1h", 10) for _ in range(6)]
            gate.set()
            frames = [f.result(timeout=10) for f in futures]
    finally:
        client.close()
    assert len(binance.requests) == 1
    assert all(len(f) == 240 for f in frames)


# ── Unexpected response shapes (Milestone 4A) ────────────────────────────────

def _serve(monkeypatch, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(fetcher, "_http", lambda: client)
    return client


@pytest.mark.parametrize("body", [
    "<html><body>502 Bad Gateway</body></html>",        # an error page served with 200
    '[[1717200000000, "1", "2"',                        # a truncated body
    '{"code": -1003, "msg": "Too many requests"}',      # an error object instead of candles
    '[[1717200000000, "1"]]',                           # rows too short to be candles
])
def test_an_unreadable_venue_response_is_a_market_data_error(binance, monkeypatch, body):
    """Regression: these surfaced as ``ValueError`` (JSONDecodeError / numpy parsing), which the
    API answered with a 400 as if the request were wrong, and which skipped the fallback venue."""
    _serve(monkeypatch, lambda request: httpx.Response(200, text=body))
    with pytest.raises(MarketDataError):
        get_btc_data("1h", lookback_days=10)


def test_a_retry_after_date_does_not_abort_the_retry(binance, monkeypatch):
    """``Retry-After`` may be an HTTP date; parsing it with float() raised mid-retry."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"})
        return binance.handler(request)

    _serve(monkeypatch, handler)
    assert len(get_btc_data("1h", lookback_days=10)) == 240
    assert calls["n"] == 2


def test_a_transient_unreadable_page_is_retried(binance, monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, text="<html>") if calls["n"] == 1 else binance.handler(request)

    _serve(monkeypatch, handler)
    assert len(get_btc_data("1h", lookback_days=10)) == 240
