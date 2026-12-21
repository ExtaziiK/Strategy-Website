from types import SimpleNamespace

import httpx
import numpy as np
import pandas as pd
import pytest

from app.services import sentiment_fetcher as sentiment
from app.services.data_fetcher import MarketDataError
from app.services.sentiment_fetcher import DAY_S, get_fear_greed_series, get_history

FIRST_DAY = int(pd.Timestamp("2018-02-01", tz="UTC").timestamp())  # the index starts here


def entry(day_index: int, value: float, offset_s: int = 0, first_day: int = FIRST_DAY) -> dict:
    """One ``data`` entry, with the string fields the real API uses."""
    return {
        "value": str(value),
        "value_classification": "Fear",
        "timestamp": str(first_day + day_index * DAY_S + offset_s),
    }


def candles(*stamps: str) -> pd.Series:
    return pd.Series(pd.to_datetime(list(stamps), utc=True))


class FakeFng:
    """Serves Alternative.me's /fng/ endpoint: newest-first daily readings."""

    def __init__(self):
        # 2018-02-01 .. 2018-02-10, values 20 .. 29.
        self.entries = [entry(i, 20 + i) for i in range(10)][::-1]
        self.requests = 0
        self.status: int | None = None
        self.transport_error = False
        self.body: object = None  # replaces the whole JSON body when set

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.transport_error:
            raise httpx.ConnectError("no route to host")
        if self.status:
            return httpx.Response(self.status, json={"metadata": {"error": "nope"}})
        if self.body is not None:
            return httpx.Response(200, json=self.body)
        return httpx.Response(200, json={"name": "Fear and Greed Index", "data": self.entries})


@pytest.fixture
def fng(monkeypatch):
    fake = FakeFng()
    fake.clock = SimpleNamespace(now=1_700_000_000.0)
    client = httpx.Client(transport=httpx.MockTransport(fake.handler))
    monkeypatch.setattr(sentiment, "_http", lambda: client)
    monkeypatch.setattr(sentiment, "time",
                        SimpleNamespace(time=lambda: fake.clock.now, sleep=lambda s: None))
    yield fake
    client.close()


# ── Parsing ──────────────────────────────────────────────────────────────────

def test_history_is_parsed_sorted_and_typed(fng):
    times, values = get_history()
    assert times.dtype == np.int64 and values.dtype == np.float64
    assert len(times) == 10 and fng.requests == 1
    assert (np.diff(times) == DAY_S).all()           # newest-first input, ascending output
    assert times[0] == FIRST_DAY
    np.testing.assert_array_equal(values, np.arange(20.0, 30.0))


def test_timestamps_are_normalised_to_utc_day_starts(fng):
    # Readings published part-way through a day still belong to that day.
    fng.entries = [entry(0, 50, offset_s=13 * 3600), entry(1, 60, offset_s=86_399)]
    times, values = get_history()
    np.testing.assert_array_equal(times, [FIRST_DAY, FIRST_DAY + DAY_S])
    np.testing.assert_array_equal(values, [50.0, 60.0])


def test_duplicate_days_are_collapsed(fng):
    fng.entries = [entry(0, 10), entry(0, 11, offset_s=3600), entry(1, 20)]
    times, values = get_history()
    assert len(times) == 2
    np.testing.assert_array_equal(times, [FIRST_DAY, FIRST_DAY + DAY_S])
    assert values[1] == 20.0


def test_unreadable_entries_are_skipped(fng):
    fng.entries = [entry(0, 10), {"value": "n/a", "timestamp": "x"}, {"value": "30"}, entry(2, 30)]
    times, values = get_history()
    np.testing.assert_array_equal(times, [FIRST_DAY, FIRST_DAY + 2 * DAY_S])
    np.testing.assert_array_equal(values, [10.0, 30.0])


# ── Alignment (no lookahead) ─────────────────────────────────────────────────

def test_alignment_uses_the_reading_already_published(fng):
    series = get_fear_greed_series(candles(
        "2018-02-03 00:00", "2018-02-03 05:00", "2018-02-03 23:00", "2018-02-04 00:00"))
    # The 03rd reads 22 all day long; only at midnight does the 04th's 23 become visible.
    np.testing.assert_array_equal(series, [22.0, 22.0, 22.0, 23.0])


def test_candles_before_the_first_reading_are_nan(fng):
    series = get_fear_greed_series(candles(
        "2017-12-01 00:00", "2018-01-31 23:00", "2018-02-01 00:00"))
    assert np.isnan(series[0]) and np.isnan(series[1])
    assert series[2] == 20.0  # exactly on the first reading


def test_stale_readings_expire(fng):
    fng.entries = [entry(0, 42)]
    series = get_fear_greed_series(candles(
        "2018-02-01 00:00", "2018-02-05 00:00", "2018-02-05 01:00", "2018-02-20 00:00"))
    # Up to four days after the reading it still counts; beyond that there is no sentiment.
    assert series[0] == 42.0 and series[1] == 42.0
    assert np.isnan(series[2]) and np.isnan(series[3])


def test_future_candles_never_see_a_later_reading(fng):
    stamps = pd.Series(pd.date_range("2018-01-30", periods=14, freq="1D", tz="UTC"))
    series = get_fear_greed_series(stamps)
    times, values = get_history()
    for stamp, value in zip(stamps, series):
        published = times[times <= int(stamp.timestamp())]
        if len(published) == 0:
            assert np.isnan(value)
        else:
            assert value == values[len(published) - 1]


def test_empty_candle_series_needs_no_request(fng):
    series = get_fear_greed_series(pd.Series([], dtype="datetime64[ns, UTC]"))
    assert len(series) == 0 and fng.requests == 0


# ── Cache ────────────────────────────────────────────────────────────────────

def test_history_is_cached(fng):
    first = get_history()
    second = get_history()
    assert fng.requests == 1
    np.testing.assert_array_equal(first[1], second[1])


def test_cache_refreshes_after_the_ttl(fng):
    get_history()
    fng.entries = [entry(0, 99)]
    fng.clock.now += sentiment.CACHE_TTL_S - 1
    assert len(get_history()[0]) == 10 and fng.requests == 1  # still fresh
    fng.clock.now += 1
    times, values = get_history()
    assert fng.requests == 2
    np.testing.assert_array_equal(values, [99.0])


# ── Failure handling ─────────────────────────────────────────────────────────

def test_server_errors_are_retried_then_raise(fng):
    fng.status = 503
    with pytest.raises(MarketDataError, match="HTTP 503"):
        get_history()
    assert fng.requests == sentiment.MAX_ATTEMPTS


def test_rate_limits_are_retried(fng):
    fng.status = 429
    with pytest.raises(MarketDataError, match="HTTP 429"):
        get_history()
    assert fng.requests == sentiment.MAX_ATTEMPTS


def test_transport_errors_are_retried(fng):
    fng.transport_error = True
    with pytest.raises(MarketDataError, match="ConnectError"):
        get_history()
    assert fng.requests == sentiment.MAX_ATTEMPTS


def test_rejected_request_raises_immediately(fng):
    fng.status = 400
    with pytest.raises(MarketDataError, match="rejected"):
        get_history()
    assert fng.requests == 1  # a 4xx that is not a rate limit will not get better


def test_malformed_responses_raise(fng):
    fng.body = {"metadata": {"error": None}}  # no "data" key
    with pytest.raises(MarketDataError, match="Unexpected"):
        get_history()
    fng.body = {"data": "nope"}
    with pytest.raises(MarketDataError, match="not a list"):
        get_history()
    fng.body = {"data": [{"value": "x", "timestamp": "y"}]}
    with pytest.raises(MarketDataError, match="no readings"):
        get_history()


def test_failed_fetch_does_not_poison_the_cache(fng):
    fng.status = 503
    with pytest.raises(MarketDataError):
        get_history()
    fng.status = None
    assert len(get_history()[0]) == 10


def test_a_failed_refresh_keeps_the_previous_history(fng):
    get_history()
    fng.clock.now += sentiment.CACHE_TTL_S
    fng.status = 503
    with pytest.raises(MarketDataError):
        get_history()
    fng.status = None
    np.testing.assert_array_equal(get_history()[1], np.arange(20.0, 30.0))
