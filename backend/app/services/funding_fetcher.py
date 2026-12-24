"""Historical perpetual funding rates, with an in-process cache.

A perpetual swap charges (or pays) funding every 8 hours to keep its price anchored to spot. Over a
multi-year leveraged backtest that is not a rounding error: at +0.01% / 8h a long pays ~11% a year
in funding alone, and a short earns it. :func:`get_funding_rates` returns the real historical
schedule so engine v5 can book it per position instead of guessing.

Two sources, picked per coin exactly like :mod:`app.services.data_fetcher` picks candles:

- **Hyperliquid** ``POST /info`` ``fundingHistory`` — the venue this app actually trades on, but its
  history only starts when the perpetual listed there.
- **Binance Futures** ``GET /fapi/v1/fundingRate`` — deeper history for the coins that predate
  Hyperliquid, and the fallback whenever the primary venue is unreachable.

Everything here fails *soft*. A coin whose perpetual did not exist yet, a region-blocked endpoint or
a network blip returns empty arrays and the backtest simply runs without funding, with a warning in
the log. Losing funding accrual is a worse backtest; raising would be no backtest at all.
"""
from __future__ import annotations

import logging
import threading
import time

import httpx
import numpy as np

from app.coins import get_coin_spec, normalize_coin

log = logging.getLogger(__name__)

BINANCE_FUTURES_BASE_URL = "https://fapi.binance.com"
HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"

EIGHT_H_MS = 28_800_000
BINANCE_PAGE_LIMIT = 1000
# Both venues page by timestamp, so a wide window would otherwise walk forever. 25 pages covers
# ~22 years of Binance funding and ~1.5 years of Hyperliquid's smaller pages — far beyond any
# window the UI can request — while keeping a cold fetch inside a couple of seconds.
MAX_PAGES = 25
MAX_ATTEMPTS = 4

_EMPTY_TIMES = np.empty(0, dtype=np.int64)
_EMPTY_RATES = np.empty(0, dtype=np.float64)


def _empty() -> tuple[np.ndarray, np.ndarray]:
    return _EMPTY_TIMES.copy(), _EMPTY_RATES.copy()


class FundingDataError(RuntimeError):
    """A funding rate source could not be reached or returned an unexpected response."""


# ── HTTP ─────────────────────────────────────────────────────────────────────

_client: httpx.Client | None = None
_http_lock = threading.Lock()


def _http() -> httpx.Client:
    """Shared, pooled HTTP client (created on first use, re-created after ``close()``)."""
    global _client
    if _client is None:
        with _http_lock:
            if _client is None:
                _client = httpx.Client(
                    timeout=httpx.Timeout(20.0, connect=10.0),
                    headers={"User-Agent": "btc-backtester/2.0"},
                )
    return _client


def close() -> None:
    """Release the HTTP client (it is re-created if needed again)."""
    global _client
    with _http_lock:
        if _client is not None:
            _client.close()
            _client = None


def _request_hyperliquid_page(hl_coin: str, start_ms: int, end_ms: int) -> list:
    payload = {
        "type": "fundingHistory",
        "coin": hl_coin,
        "startTime": int(start_ms),
        "endTime": int(end_ms),
    }
    problem = "no response"
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = _http().post(HYPERLIQUID_INFO_URL, json=payload)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        if resp.status_code == 200:
            raw = resp.json()
            return raw if isinstance(raw, list) else []
        problem = f"HTTP {resp.status_code} from {HYPERLIQUID_INFO_URL}"
        if resp.status_code == 429:
            time.sleep(min(float(resp.headers.get("Retry-After", 1)), 10.0))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise FundingDataError(
            f"Hyperliquid rejected the funding request ({problem}): {resp.text[:200]}"
        )
    raise FundingDataError(f"Could not fetch funding rates from Hyperliquid ({problem})")


def _request_binance_page(symbol: str, start_ms: int, end_ms: int) -> list:
    params = {
        "symbol": symbol,
        "startTime": int(start_ms),
        "endTime": int(end_ms),
        "limit": BINANCE_PAGE_LIMIT,
    }
    problem = "no response"
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = _http().get(f"{BINANCE_FUTURES_BASE_URL}/fapi/v1/fundingRate", params=params)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        if resp.status_code == 200:
            raw = resp.json()
            return raw if isinstance(raw, list) else []
        problem = f"HTTP {resp.status_code} from {BINANCE_FUTURES_BASE_URL}"
        if resp.status_code in (418, 429):
            time.sleep(min(float(resp.headers.get("Retry-After", 1)), 10.0))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise FundingDataError(
            f"Binance Futures rejected the funding request ({problem}): {resp.text[:200]}"
        )
    raise FundingDataError(f"Could not fetch funding rates from Binance Futures ({problem})")


def _paginate(fetch_page, parse_row, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray]:
    """Walk a timestamp-paginated funding endpoint until it runs dry or reaches ``end_ms``."""
    times: list[int] = []
    rates: list[float] = []
    cursor = int(start_ms)
    for _page in range(MAX_PAGES):
        if cursor > end_ms:
            break
        page = fetch_page(cursor, int(end_ms))
        if not page:
            break
        last_ts: int | None = None
        for row in page:
            parsed = parse_row(row)
            if parsed is None:
                continue  # skip an unreadable entry rather than losing the whole history
            ts, rate = parsed
            last_ts = ts if last_ts is None else max(last_ts, ts)
            times.append(ts)
            rates.append(rate)
        if last_ts is None:
            break
        cursor = last_ts + 1
    if not times:
        return _empty()
    t = np.array(times, dtype=np.int64)
    r = np.array(rates, dtype=np.float64)
    order = np.argsort(t, kind="stable")
    t, r = t[order], r[order]
    # A re-fetched page boundary can repeat an event; the first copy of each timestamp wins.
    t, first = np.unique(t, return_index=True)
    return t, r[first]


def _hl_row(row) -> tuple[int, float] | None:
    if not isinstance(row, dict):
        return None
    try:
        return int(row["time"]), float(row["fundingRate"])
    except (KeyError, TypeError, ValueError):
        return None


def _binance_row(row) -> tuple[int, float] | None:
    if not isinstance(row, dict):
        return None
    try:
        return int(row["fundingTime"]), float(row["fundingRate"])
    except (KeyError, TypeError, ValueError):
        return None


def _fetch_hyperliquid(coin: str, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray]:
    hl_coin = get_coin_spec(coin).hl_coin
    return _paginate(
        lambda lo, hi: _request_hyperliquid_page(hl_coin, lo, hi),
        _hl_row, start_ms, end_ms,
    )


def _fetch_binance_futures(coin: str, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray]:
    symbol = get_coin_spec(coin).binance_futures_symbol
    if not symbol:
        raise FundingDataError(f"{coin} has no Binance Futures perpetual")
    return _paginate(
        lambda lo, hi: _request_binance_page(symbol, lo, hi),
        _binance_row, start_ms, end_ms,
    )


_FETCHERS = {
    "hyperliquid": _fetch_hyperliquid,
    "binance_futures": _fetch_binance_futures,
}
_SOURCE_LABELS = {"hyperliquid": "Hyperliquid", "binance_futures": "Binance Futures"}


# ── Source selection ─────────────────────────────────────────────────────────

def _plan(coin: str, exchange: str) -> tuple[str, str | None, bool]:
    """``(primary, fallback, backfill)`` sources for one coin / trading venue.

    ``backfill`` asks for Binance Futures history *in front of* Hyperliquid's own: a bot trades its
    strategy on Hyperliquid, but Hyperliquid's perpetual is younger than most of these coins, so a
    5-year backtest would otherwise silently accrue no funding for its first four years.
    """
    spec = get_coin_spec(coin)
    has_binance = bool(spec.binance_futures_symbol)
    if spec.primary_source == "hyperliquid":
        # HYPE never traded anywhere else first; Hyperliquid *is* the history.
        return "hyperliquid", ("binance_futures" if has_binance else None), False
    if (exchange or "").strip().lower() == "hyperliquid":
        return "hyperliquid", "binance_futures", has_binance
    return "binance_futures", "hyperliquid", False


def _merge(
    early: tuple[np.ndarray, np.ndarray], late: tuple[np.ndarray, np.ndarray],
) -> tuple[np.ndarray, np.ndarray]:
    """``early`` events strictly before ``late``'s first one, then all of ``late``."""
    early_t, early_r = early
    late_t, late_r = late
    if len(late_t) == 0:
        return early_t, early_r
    if len(early_t) == 0:
        return late_t, late_r
    keep = early_t < late_t[0]
    return (np.concatenate([early_t[keep], late_t]),
            np.concatenate([early_r[keep], late_r]))


def _fetch(coin: str, start_ms: int, end_ms: int, exchange: str) -> tuple[np.ndarray, np.ndarray]:
    """Funding events in ``[start_ms, end_ms]`` from whichever source can serve them."""
    primary, fallback, backfill = _plan(coin, exchange)
    try:
        times, rates = _FETCHERS[primary](coin, start_ms, end_ms)
    except FundingDataError as primary_exc:
        if not fallback:
            raise
        log.warning("Funding source %s failed for %s (%s); falling back to %s",
                    primary, coin, primary_exc, fallback)
        try:
            return _FETCHERS[fallback](coin, start_ms, end_ms)
        except FundingDataError:
            raise primary_exc from None

    if backfill and fallback and (len(times) == 0 or int(times[0]) > start_ms):
        # Hyperliquid has nothing (or nothing early enough) for the front of the window.
        head_end = (int(times[0]) - 1) if len(times) else int(end_ms)
        if head_end >= start_ms:
            try:
                head = _FETCHERS[fallback](coin, start_ms, head_end)
            except FundingDataError as exc:
                log.warning("Could not backfill %s funding from %s: %s", coin, fallback, exc)
            else:
                times, rates = _merge(head, (times, rates))
    return times, rates


# ── Cache ────────────────────────────────────────────────────────────────────

class _FundingCache:
    """Funding history for one ``(source_key, coin)`` pair over a contiguous window."""

    def __init__(self, source_key: str, coin: str):
        self.source_key = source_key
        self.coin = coin
        self.lock = threading.Lock()
        self.times = _EMPTY_TIMES
        self.rates = _EMPTY_RATES
        self.covered_from: int | None = None
        self.covered_to: int | None = None

    def get(self, start_ms: int, end_ms: int, exchange: str) -> tuple[np.ndarray, np.ndarray]:
        with self.lock:
            # Funding is settled history: only the window's *edges* can ever be missing, so a
            # request that is already inside the covered span never touches the network again.
            if self.covered_from is None or start_ms < self.covered_from or end_ms > self.covered_to:
                lo = start_ms if self.covered_from is None else min(start_ms, self.covered_from)
                hi = end_ms if self.covered_to is None else max(end_ms, self.covered_to)
                self.times, self.rates = _fetch(self.coin, lo, hi, exchange)
                self.covered_from, self.covered_to = lo, hi
            left = int(np.searchsorted(self.times, start_ms, side="left"))
            right = int(np.searchsorted(self.times, end_ms, side="right"))
            return self.times[left:right].copy(), self.rates[left:right].copy()


_caches: dict[tuple[str, str], _FundingCache] = {}
_caches_lock = threading.Lock()


def _cache_for(source_key: str, coin: str) -> _FundingCache:
    key = (source_key, coin)
    with _caches_lock:
        if key not in _caches:
            _caches[key] = _FundingCache(*key)
        return _caches[key]


def clear_cache() -> None:
    with _caches_lock:
        _caches.clear()


# ── Public API ───────────────────────────────────────────────────────────────

def get_funding_rates(
    coin: str, start_ms: int, end_ms: int, exchange: str = "binance",
) -> tuple[np.ndarray, np.ndarray]:
    """Funding events in ``[start_ms, end_ms]`` as ``(times_ms, rates)``.

    ``rates`` are decimal rates *per event*, the way both venues publish them: ``0.0001`` is
    +0.01%, charged to longs and paid to shorts. Returns empty arrays — never raises — when the
    window predates the perpetual's launch or the sources cannot be reached, so a backtest degrades
    to "no funding" instead of failing outright.
    """
    try:
        coin = normalize_coin(coin)
    except ValueError:
        return _empty()
    start_ms, end_ms = int(start_ms), int(end_ms)
    if end_ms < start_ms:
        return _empty()

    primary, _fallback, backfill = _plan(coin, exchange)
    source_key = f"{primary}+backfill" if backfill else primary
    try:
        return _cache_for(source_key, coin).get(start_ms, end_ms, exchange)
    except FundingDataError as exc:
        log.warning("No funding history for %s from %s: %s",
                    coin, _SOURCE_LABELS.get(primary, primary), exc)
        return _empty()
    except Exception as exc:  # noqa: BLE001 - malformed payloads must not kill a backtest
        log.warning("Unexpected error fetching %s funding history: %s", coin, exc)
        return _empty()
