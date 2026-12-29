import numpy as np
import pytest

from app.services import funding_fetcher as ff
from app.services.funding_fetcher import FundingDataError, get_funding_rates

H8 = ff.EIGHT_H_MS
START = 1_700_000_000_000 // H8 * H8  # an 8h boundary, so the fixtures read cleanly


def hl_rows(times, rate=0.0001):
    return [{"coin": "BTC", "fundingRate": str(rate), "premium": "0", "time": t} for t in times]


def binance_rows(times, rate=0.0002):
    return [{"symbol": "BTCUSDT", "fundingTime": t, "fundingRate": str(rate), "markPrice": "1"}
            for t in times]


@pytest.fixture
def sources(monkeypatch):
    """Replace both venue page-fetchers with in-memory ones, and record every call."""
    calls = {"hyperliquid": [], "binance": []}

    def install(hl=None, binance=None):
        def fake_hl(hl_coin, start_ms, end_ms):
            calls["hyperliquid"].append((hl_coin, start_ms, end_ms))
            if hl is None:
                return []
            if callable(hl):
                return hl(start_ms, end_ms)
            return [r for r in hl if start_ms <= r["time"] <= end_ms]

        def fake_binance(symbol, start_ms, end_ms):
            calls["binance"].append((symbol, start_ms, end_ms))
            if binance is None:
                return []
            if callable(binance):
                return binance(start_ms, end_ms)
            return [r for r in binance if start_ms <= r["fundingTime"] <= end_ms]

        monkeypatch.setattr(ff, "_request_hyperliquid_page", fake_hl)
        monkeypatch.setattr(ff, "_request_binance_page", fake_binance)
        return calls

    return install


# ── Source selection ─────────────────────────────────────────────────────────

def test_a_binance_coin_reads_binance_futures(sources):
    calls = sources(binance=binance_rows([START, START + H8]))
    times, rates = get_funding_rates("BTC", START, START + H8)

    assert list(times) == [START, START + H8]
    assert rates.tolist() == [0.0002, 0.0002]
    assert calls["binance"] and not calls["hyperliquid"]


def test_a_hyperliquid_native_coin_reads_hyperliquid(sources):
    """HYPE never traded anywhere else first, so Hyperliquid *is* its funding history."""
    calls = sources(hl=hl_rows([START]))
    times, rates = get_funding_rates("HYPE", START, START + H8)

    assert list(times) == [START] and rates.tolist() == [0.0001]
    assert calls["hyperliquid"] and not calls["binance"]


def test_trading_on_hyperliquid_backfills_earlier_history_from_binance(sources):
    """A 5-year backtest of a bot that trades on Hyperliquid must not lose its first four years."""
    calls = sources(
        hl=hl_rows([START + 2 * H8, START + 3 * H8]),
        binance=binance_rows([START, START + H8, START + 2 * H8]),
    )
    times, rates = get_funding_rates("BTC", START, START + 3 * H8, exchange="hyperliquid")

    assert list(times) == [START, START + H8, START + 2 * H8, START + 3 * H8]
    # Binance covers only what Hyperliquid has no history for; the overlap is Hyperliquid's.
    assert rates.tolist() == [0.0002, 0.0002, 0.0001, 0.0001]
    assert calls["hyperliquid"] and calls["binance"]


def test_no_backfill_when_hyperliquid_already_covers_the_window(sources):
    calls = sources(
        hl=hl_rows([START, START + H8]),
        binance=binance_rows([START, START + H8]),
    )
    times, _rates = get_funding_rates("BTC", START, START + H8, exchange="hyperliquid")

    assert list(times) == [START, START + H8]
    assert not calls["binance"]


# ── Resilience ───────────────────────────────────────────────────────────────

def test_the_secondary_venue_covers_for_an_unreachable_primary(monkeypatch, sources):
    sources(binance=binance_rows([START]))

    def unreachable(*_args, **_kwargs):
        raise FundingDataError("HTTP 451 from Binance Futures")

    monkeypatch.setattr(ff, "_request_binance_page", unreachable)
    monkeypatch.setattr(ff, "_request_hyperliquid_page", lambda *_a, **_k: hl_rows([START]))

    times, rates = get_funding_rates("BTC", START, START + H8)
    assert list(times) == [START] and rates.tolist() == [0.0001]


def test_both_venues_failing_degrades_to_no_funding(monkeypatch):
    """Losing funding accrual is a worse backtest; raising would be no backtest at all."""
    def unreachable(*_args, **_kwargs):
        raise FundingDataError("network down")

    monkeypatch.setattr(ff, "_request_binance_page", unreachable)
    monkeypatch.setattr(ff, "_request_hyperliquid_page", unreachable)

    times, rates = get_funding_rates("BTC", START, START + H8)
    assert len(times) == 0 and len(rates) == 0
    assert times.dtype == np.int64 and rates.dtype == np.float64


def test_a_malformed_payload_degrades_to_no_funding(monkeypatch):
    monkeypatch.setattr(ff, "_request_binance_page", lambda *_a, **_k: (_ for _ in ()).throw(
        TypeError("not JSON")))
    times, rates = get_funding_rates("BTC", START, START + H8)
    assert len(times) == 0 and len(rates) == 0


def test_a_window_before_the_perpetual_existed_is_empty(sources):
    sources(binance=[])
    times, rates = get_funding_rates("BTC", START, START + H8)
    assert len(times) == 0 and len(rates) == 0


def test_unreadable_entries_are_skipped_not_fatal(sources):
    sources(binance=lambda _lo, _hi: [
        {"fundingTime": START, "fundingRate": "0.0002"},
        {"fundingTime": START + H8, "fundingRate": "not-a-number"},
        "garbage",
        {"fundingRate": "0.0003"},
    ])
    times, rates = get_funding_rates("BTC", START, START + H8)
    assert list(times) == [START] and rates.tolist() == [0.0002]


def test_an_unsupported_coin_is_empty_rather_than_an_error():
    times, rates = get_funding_rates("NOTACOIN", START, START + H8)
    assert len(times) == 0 and len(rates) == 0


def test_an_inverted_window_is_empty():
    times, rates = get_funding_rates("BTC", START + H8, START)
    assert len(times) == 0 and len(rates) == 0


# ── Pagination & cache ───────────────────────────────────────────────────────

def test_pagination_walks_forward_and_terminates(sources):
    """Each page resumes at ``last_ts + 1``; an empty page ends the walk."""
    all_times = [START + i * H8 for i in range(6)]

    def two_per_page(lo, hi):
        return binance_rows([t for t in all_times if lo <= t <= hi][:2])

    calls = sources(binance=two_per_page)
    times, _rates = get_funding_rates("BTC", START, START + 10 * H8)

    assert list(times) == [START + i * H8 for i in range(6)]
    # 3 populated pages plus the empty one that stopped it.
    assert len(calls["binance"]) == 4


def test_a_never_ending_source_is_capped(sources):
    calls = sources(binance=lambda lo, _hi: binance_rows([lo]))
    get_funding_rates("BTC", START, START + 10_000 * H8)
    assert len(calls["binance"]) == ff.MAX_PAGES


def test_results_are_sliced_to_the_requested_window(sources):
    sources(binance=binance_rows([START + i * H8 for i in range(5)]))
    times, _rates = get_funding_rates("BTC", START + H8, START + 3 * H8)
    assert list(times) == [START + H8, START + 2 * H8, START + 3 * H8]


def test_a_covered_window_is_served_from_cache(sources):
    calls = sources(binance=binance_rows([START + i * H8 for i in range(5)]))
    get_funding_rates("BTC", START, START + 4 * H8)
    before = len(calls["binance"])

    # Funding is settled history, so a narrower window never needs the network again.
    times, _rates = get_funding_rates("BTC", START + H8, START + 2 * H8)
    assert list(times) == [START + H8, START + 2 * H8]
    assert len(calls["binance"]) == before


def test_a_wider_window_refetches(sources):
    calls = sources(binance=binance_rows([START + i * H8 for i in range(5)]))
    get_funding_rates("BTC", START + 2 * H8, START + 3 * H8)
    before = len(calls["binance"])

    get_funding_rates("BTC", START, START + 4 * H8)
    assert len(calls["binance"]) > before


def test_each_source_and_coin_caches_separately(sources):
    calls = sources(hl=hl_rows([START]), binance=binance_rows([START]))
    get_funding_rates("BTC", START, START + H8)
    get_funding_rates("BTC", START, START + H8, exchange="hyperliquid")
    get_funding_rates("ETH", START, START + H8)

    # Binance for BTC, Hyperliquid (+ no backfill needed) for BTC, Binance for ETH.
    assert len(calls["hyperliquid"]) >= 1
    assert {symbol for symbol, _lo, _hi in calls["binance"]} == {"BTCUSDT", "ETHUSDT"}


def test_clear_cache_forces_a_refetch(sources):
    calls = sources(binance=binance_rows([START]))
    get_funding_rates("BTC", START, START + H8)
    before = len(calls["binance"])
    ff.clear_cache()
    get_funding_rates("BTC", START, START + H8)
    assert len(calls["binance"]) > before


def test_close_is_idempotent():
    ff.close()
    ff.close()


# ── Cache coverage (Milestone 4A) ────────────────────────────────────────────

H1 = 3_600_000


@pytest.fixture
def clock(monkeypatch):
    """A controllable wall clock for the funding cache."""
    state = {"now": START + 10 * H8}
    monkeypatch.setattr(ff, "_now_ms", lambda: state["now"])
    return state


def test_an_event_settled_after_the_first_fetch_is_picked_up(sources, clock):
    """Regression: a window reaching into the future used to be cached as covered up to its end,
    so funding published later inside it was never fetched (a live bot saw stale funding)."""
    published = [START + i * H8 for i in range(3)]
    sources(binance=lambda lo, hi: binance_rows([t for t in published if lo <= t <= hi]))
    clock["now"] = START + 2 * H8 + 60_000            # the third event is not out yet
    published = published[:3]
    times, _ = get_funding_rates("BTC", START, START + 4 * H8)
    assert list(times) == [START, START + H8, START + 2 * H8]

    published = [START + i * H8 for i in range(4)]    # ...and later it is
    clock["now"] = START + 3 * H8 + ff.PUBLISH_LAG_MS + ff.TAIL_TTL_MS
    times, _ = get_funding_rates("BTC", START, START + 4 * H8)
    assert list(times) == [START + i * H8 for i in range(4)]


def test_the_live_edge_is_rechecked_at_most_once_per_ttl(sources, clock):
    calls = sources(binance=binance_rows([START + i * H8 for i in range(3)]))
    clock["now"] = START + 2 * H8 + 60_000
    get_funding_rates("BTC", START, START + 4 * H8)
    before = len(calls["binance"])
    clock["now"] += ff.TAIL_TTL_MS - 1
    get_funding_rates("BTC", START, START + 4 * H8)
    assert len(calls["binance"]) == before            # still fresh: no request
    clock["now"] += 2
    get_funding_rates("BTC", START, START + 4 * H8)
    assert len(calls["binance"]) > before


def test_extending_the_window_fetches_only_the_new_edge(sources, clock):
    """Regression: every extension used to re-download the whole cached span."""
    calls = sources(binance=binance_rows([START + i * H8 for i in range(40)]))
    clock["now"] = START + 40 * H8                    # both windows are settled history
    get_funding_rates("BTC", START, START + 20 * H8)
    seen = len(calls["binance"])
    times, _ = get_funding_rates("BTC", START, START + 30 * H8)
    new = calls["binance"][seen:]
    assert new and all(lo > START + 20 * H8 for _sym, lo, _hi in new)
    assert list(times) == [START + i * H8 for i in range(31)]


def test_a_truncated_fetch_is_not_cached_as_covered(sources, clock, monkeypatch):
    """Regression: a window longer than MAX_PAGES was cached as fully covered, so a later window
    past the truncation point (e.g. a live bot's recent funding) came back empty."""
    monkeypatch.setattr(ff, "MAX_PAGES", 3)
    events = [START + i * H1 for i in range(200)]
    sources(hl=lambda lo, hi: hl_rows([t for t in events if lo <= t <= hi][:10]))
    clock["now"] = START + 400 * H1
    first, _ = get_funding_rates("HYPE", START, START + 199 * H1)
    assert len(first) == 30                           # 3 pages of 10: truncated, as before
    recent, _ = get_funding_rates("HYPE", START + 190 * H1, START + 199 * H1)
    assert list(recent) == events[190:200]


def test_a_failing_primary_while_extending_falls_back_like_a_cold_fetch(sources, clock, monkeypatch):
    sources(binance=binance_rows([START + i * H8 for i in range(6)]),
            hl=hl_rows([START + i * H8 for i in range(6)]))
    get_funding_rates("BTC", START, START + 2 * H8)

    def unreachable(*_a, **_k):
        raise FundingDataError("down")

    monkeypatch.setattr(ff, "_request_binance_page", unreachable)
    times, rates = get_funding_rates("BTC", START, START + 5 * H8)
    assert list(times) == [START + i * H8 for i in range(6)]
    assert rates.tolist() == [0.0001] * 6             # the fallback venue served the whole span


@pytest.mark.parametrize("seed", range(9))
@pytest.mark.parametrize("tiny_pages", [False, True])
def test_cached_answers_match_a_cold_fetch(sources, clock, monkeypatch, seed, tiny_pages):
    """Whatever sequence of windows hits the cache, each answer equals a fresh fetch of it.

    With pages so small that fetches truncate, the cache may know *more* than one cold fetch
    (it heals across requests) but never less, and never anything different.
    """
    rng = np.random.default_rng(seed)
    listing = START + int(rng.integers(0, 900)) * H1  # Hyperliquid lists mid-range (backfill)
    hl_times = [listing + i * H1 for i in range(1500)]
    bn_times = [START + i * H8 for i in range(300)]
    page = 5 if tiny_pages else 10_000
    if tiny_pages:
        monkeypatch.setattr(ff, "MAX_PAGES", 3)

    def published(times, lo, hi):                     # a venue only serves what has happened
        return [t for t in times if lo <= t <= min(hi, clock["now"])][:page]

    sources(hl=lambda lo, hi: hl_rows(published(hl_times, lo, hi)),
            binance=lambda lo, hi: binance_rows(published(bn_times, lo, hi)))
    clock["now"] = START + 1000 * H1
    coin, exchange = [("BTC", "binance"), ("BTC", "hyperliquid"), ("HYPE", "hyperliquid")][seed % 3]
    for _ in range(40):
        a = START + int(rng.integers(-50, 1300)) * H1
        b = a + int(rng.integers(0, 400)) * H1
        # Either no time passes, or at least a TTL: inside one TTL the live edge may lag by design.
        clock["now"] += int(rng.choice([0, 1, 30, 200])) * ff.TAIL_TTL_MS
        got_t, got_r = get_funding_rates(coin, a, b, exchange=exchange)
        saved = dict(ff._caches)
        ff.clear_cache()
        cold_t, cold_r = get_funding_rates(coin, a, b, exchange=exchange)
        ff._caches.clear()
        ff._caches.update(saved)
        if tiny_pages:
            got = dict(zip(got_t.tolist(), got_r.tolist()))
            assert all(got.get(t) == r for t, r in zip(cold_t.tolist(), cold_r.tolist()))
        else:
            assert got_t.tolist() == cold_t.tolist() and got_r.tolist() == cold_r.tolist()


def test_backfill_never_fills_an_edge_after_hyperliquid_history_began(sources, clock):
    """Extending a span edge-by-edge must give what one fetch of the whole span gives: Binance
    only fills history *in front of* Hyperliquid's own, never a later stretch without HL events."""
    clock["now"] = START + 100 * H8
    sources(hl=hl_rows([START + i * H1 for i in range(10)]),          # HL pauses after 9h
            binance=binance_rows([START + i * H8 for i in range(20)]))
    get_funding_rates("BTC", START, START + 9 * H1, exchange="hyperliquid")
    times, rates = get_funding_rates("BTC", START, START + 10 * H8, exchange="hyperliquid")
    ff.clear_cache()
    cold_t, cold_r = get_funding_rates("BTC", START, START + 10 * H8, exchange="hyperliquid")
    assert times.tolist() == cold_t.tolist() == [START + i * H1 for i in range(10)]
    assert rates.tolist() == cold_r.tolist()


def test_a_retry_after_date_or_an_unreadable_page_is_retried(monkeypatch):
    """Regression: ``float(Retry-After)`` on an HTTP date, or ``resp.json()`` on an error page
    served with 200, raised out of the retry loop and the backtest silently lost all funding."""
    import httpx

    replies = iter([
        httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
        httpx.Response(200, text="<html>gateway</html>"),
        httpx.Response(200, json=binance_rows([START, START + H8])),
        httpx.Response(200, json=[]),
    ])
    client = httpx.Client(transport=httpx.MockTransport(lambda request: next(replies)))
    monkeypatch.setattr(ff, "_http", lambda: client)
    monkeypatch.setattr(ff.time, "sleep", lambda _s: None)
    try:
        times, _rates = get_funding_rates("BTC", START, START + H8)
    finally:
        client.close()
    assert list(times) == [START, START + H8]
