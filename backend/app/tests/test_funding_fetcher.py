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
