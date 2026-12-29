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
from dataclasses import dataclass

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
# Both venues settle funding on the hour and publish it right away; this margin absorbs their lag,
# so an event is never treated as "known not to exist" before it could have been served.
PUBLISH_LAG_MS = 5 * 60_000
# A window reaching into the still-unsettled present re-checks its newest edge at most this often.
TAIL_TTL_MS = 60_000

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


def _retry_after_s(resp: httpx.Response) -> float:
    """``Retry-After`` in seconds (capped at 10 s); an HTTP-date or garbage value means 1 s."""
    try:
        return min(max(float(resp.headers.get("Retry-After", 1)), 0.0), 10.0)
    except (TypeError, ValueError):
        return 1.0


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
            try:
                raw = resp.json()
            except ValueError:  # an error page or truncated body served with 200: retry
                problem = f"unreadable response from {HYPERLIQUID_INFO_URL}"
                time.sleep(min(0.25 * 2 ** attempt, 4.0))
                continue
            return raw if isinstance(raw, list) else []
        problem = f"HTTP {resp.status_code} from {HYPERLIQUID_INFO_URL}"
        if resp.status_code == 429:
            time.sleep(_retry_after_s(resp))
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
            try:
                raw = resp.json()
            except ValueError:  # an error page or truncated body served with 200: retry
                problem = f"unreadable response from {BINANCE_FUTURES_BASE_URL}"
                time.sleep(min(0.25 * 2 ** attempt, 4.0))
                continue
            return raw if isinstance(raw, list) else []
        problem = f"HTTP {resp.status_code} from {BINANCE_FUTURES_BASE_URL}"
        if resp.status_code in (418, 429):
            time.sleep(_retry_after_s(resp))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise FundingDataError(
            f"Binance Futures rejected the funding request ({problem}): {resp.text[:200]}"
        )
    raise FundingDataError(f"Could not fetch funding rates from Binance Futures ({problem})")


def _paginate(fetch_page, parse_row, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray, int]:
    """Walk a timestamp-paginated funding endpoint until it runs dry or reaches ``end_ms``.

    Returns ``(times, rates, complete_to)``: every event in ``[start_ms, complete_to]`` is present.
    ``complete_to`` is ``end_ms`` unless the walk hit :data:`MAX_PAGES` first, in which case the
    rest of the window is simply unknown (and must not be cached as "no funding").
    """
    times: list[int] = []
    rates: list[float] = []
    cursor = int(start_ms)
    complete_to = int(end_ms)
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
    else:
        if cursor <= end_ms:
            complete_to = cursor - 1
            log.warning("Funding history truncated after %d pages at %d (window ends %d)",
                        MAX_PAGES, complete_to, end_ms)
    if not times:
        t, r = _empty()
        return t, r, complete_to
    t = np.array(times, dtype=np.int64)
    r = np.array(rates, dtype=np.float64)
    order = np.argsort(t, kind="stable")
    t, r = t[order], r[order]
    # A re-fetched page boundary can repeat an event; the first copy of each timestamp wins.
    t, first = np.unique(t, return_index=True)
    return t, r[first], complete_to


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


def _fetch_hyperliquid(coin: str, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray, int]:
    hl_coin = get_coin_spec(coin).hl_coin
    return _paginate(
        lambda lo, hi: _request_hyperliquid_page(hl_coin, lo, hi),
        _hl_row, start_ms, end_ms,
    )


def _fetch_binance_futures(coin: str, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray, int]:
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


@dataclass(frozen=True)
class _Fetched:
    """One fetch of ``[start_ms, end_ms]``: its events and how much of the window they cover."""

    times: np.ndarray
    rates: np.ndarray
    complete_to: int            # every event in [start_ms, complete_to] is present
    primary_first: int | None   # first event the *primary* venue returned, if any
    via_fallback: bool          # the primary failed and the fallback venue served everything


def _fetch(
    coin: str, start_ms: int, end_ms: int, exchange: str,
    *, allow_fallback: bool = True, allow_backfill: bool = True,
) -> _Fetched:
    """Funding events in ``[start_ms, end_ms]`` from whichever source can serve them.

    ``allow_fallback`` / ``allow_backfill`` let the cache extend a span it already holds with the
    *same* venue it was built from, instead of splicing a second venue's events onto its edge.
    """
    primary, fallback, backfill = _plan(coin, exchange)
    try:
        times, rates, complete_to = _FETCHERS[primary](coin, start_ms, end_ms)
    except FundingDataError as primary_exc:
        if not fallback or not allow_fallback:
            raise
        log.warning("Funding source %s failed for %s (%s); falling back to %s",
                    primary, coin, primary_exc, fallback)
        try:
            times, rates, complete_to = _FETCHERS[fallback](coin, start_ms, end_ms)
        except FundingDataError:
            raise primary_exc from None
        return _Fetched(times, rates, complete_to, None, True)

    primary_first = int(times[0]) if len(times) else None
    if allow_backfill and backfill and fallback and (len(times) == 0 or int(times[0]) > start_ms):
        # Hyperliquid has nothing (or nothing early enough) for the front of the window.
        head_end = (int(times[0]) - 1) if len(times) else int(end_ms)
        if head_end >= start_ms:
            try:
                head_t, head_r, head_to = _FETCHERS[fallback](coin, start_ms, head_end)
            except FundingDataError as exc:
                log.warning("Could not backfill %s funding from %s: %s", coin, fallback, exc)
            else:
                if head_to < head_end:
                    # The backfill itself ran out of pages: only its own prefix is known.
                    return _Fetched(head_t, head_r, head_to, None, False)
                times, rates = _merge((head_t, head_r), (times, rates))
    return _Fetched(times, rates, complete_to, primary_first, False)


# ── Cache ────────────────────────────────────────────────────────────────────

class _FundingCache:
    """Funding history for one ``(source_key, coin)`` pair over a contiguous window.

    Invariant: every event with a timestamp in ``[covered_from, covered_to]`` is in ``times``.
    ``covered_to`` never runs past what is actually known: not past the publish horizon
    (``now - PUBLISH_LAG_MS``, so an event settled after the fetch is picked up later instead of
    being cached as "no funding"), and not past a fetch that hit :data:`MAX_PAGES`.

    Only the missing *edges* of a request are fetched, so a live bot extending its window by one
    candle costs one small request, not a re-download of everything cached.
    """

    def __init__(self, source_key: str, coin: str):
        self.source_key = source_key
        self.coin = coin
        self.lock = threading.Lock()
        self.times = _EMPTY_TIMES
        self.rates = _EMPTY_RATES
        self.covered_from: int | None = None
        self.covered_to: int | None = None
        self.open_ended = False     # covered_to was cut by the publish horizon at ``checked_at``
        self.checked_at = 0
        self.primary_seen = False   # holds primary-venue events: no backfill on the newest edge
        self.degraded = False       # built from the fallback venue: refreshed wholesale

    # ── coverage bookkeeping ──

    def _settle(self, start_ms: int, hi: int, complete_to: int, now_ms: int) -> None:
        horizon = now_ms - PUBLISH_LAG_MS
        known_to = min(hi, complete_to)
        self.open_ended = horizon < known_to
        # An empty span is represented as covered_to == covered_from - 1.
        self.covered_to = max(min(known_to, horizon), start_ms - 1)
        self.checked_at = now_ms

    def _replace(self, lo: int, hi: int, exchange: str, now_ms: int) -> None:
        got = _fetch(self.coin, lo, hi, exchange)
        self.times, self.rates = got.times, got.rates
        self.covered_from = lo
        self._settle(lo, hi, got.complete_to, now_ms)
        self.primary_seen = got.primary_first is not None
        self.degraded = got.via_fallback

    def _extend_head(self, lo: int, exchange: str, now_ms: int) -> bool:
        """Prepend ``[lo, covered_from)``; False (nothing changed) if the head was truncated."""
        hi = self.covered_from - 1
        got = _fetch(self.coin, lo, hi, exchange, allow_fallback=False)
        if got.complete_to < hi:
            return False  # it cannot join the cached span contiguously
        self.times, self.rates = _merge((got.times, got.rates), (self.times, self.rates))
        self.covered_from = lo
        self.primary_seen = self.primary_seen or got.primary_first is not None
        horizon = now_ms - PUBLISH_LAG_MS
        if self.covered_to > horizon:
            # The cached span was empty and lay past the horizon: the head reached into the
            # unsettled present, which is not known yet either.
            self.covered_to = max(horizon, lo - 1)
            self.open_ended = True
            self.checked_at = now_ms
        return True

    def _extend_tail(self, hi: int, exchange: str, now_ms: int) -> None:
        lo = self.covered_to + 1
        # Once the span holds primary-venue events, the fallback venue never fills a newer edge:
        # that is exactly what a single fetch of the whole span would have returned.
        got = _fetch(self.coin, lo, hi, exchange, allow_fallback=False,
                     allow_backfill=not self.primary_seen)
        self.times, self.rates = _merge((self.times, self.rates), (got.times, got.rates))
        self._settle(lo, hi, got.complete_to, now_ms)
        self.primary_seen = self.primary_seen or got.primary_first is not None

    # ── public ──

    def _needs_fetch(self, start_ms: int, end_ms: int, now_ms: int) -> bool:
        if self.covered_from is None or start_ms < self.covered_from:
            return True
        if end_ms <= self.covered_to:
            return False  # settled history never changes
        # Only the unsettled present is missing, and it was checked a moment ago.
        return not (self.open_ended and now_ms - self.checked_at < TAIL_TTL_MS)

    def get(self, start_ms: int, end_ms: int, exchange: str, now_ms: int) -> tuple[np.ndarray, np.ndarray]:
        with self.lock:
            if self._needs_fetch(start_ms, end_ms, now_ms):
                self._refresh(start_ms, end_ms, exchange, now_ms)
            left = int(np.searchsorted(self.times, start_ms, side="left"))
            right = int(np.searchsorted(self.times, end_ms, side="right"))
            return self.times[left:right].copy(), self.rates[left:right].copy()

    def _refresh(self, start_ms: int, end_ms: int, exchange: str, now_ms: int) -> None:
        cf, ct = self.covered_from, self.covered_to
        if cf is None:
            self._replace(start_ms, end_ms, exchange, now_ms)
            return
        # Bridging a gap is only worth it while it costs no more than the request itself;
        # otherwise the request replaces the span (bounded work, and no truncated union).
        gap = max(start_ms - ct - 1, cf - end_ms - 1, 0)
        if gap > end_ms - start_ms:
            self._replace(start_ms, end_ms, exchange, now_ms)
            return
        if self.degraded:
            self._replace(min(start_ms, cf), max(end_ms, ct), exchange, now_ms)
            return
        bridging = start_ms > ct + 1
        try:
            if start_ms < cf and not self._extend_head(start_ms, exchange, now_ms):
                # More history than one fetch can walk: serve the request as a cold fetch would.
                self._replace(start_ms, end_ms, exchange, now_ms)
                return
            if end_ms > self.covered_to:
                self._extend_tail(end_ms, exchange, now_ms)
                if bridging and self.covered_to < min(end_ms, now_ms - PUBLISH_LAG_MS):
                    # The page budget ran out inside the gap: serve the request the way a cold
                    # fetch of just this window would.
                    self._replace(start_ms, end_ms, exchange, now_ms)
        except FundingDataError:
            # The primary venue failed mid-extension: rebuild the whole span the way a cold
            # fetch would (which is where the fallback venue gets its chance).
            self._replace(min(start_ms, self.covered_from), max(end_ms, self.covered_to),
                          exchange, now_ms)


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


def _now_ms() -> int:
    return int(time.time() * 1000)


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
        return _cache_for(source_key, coin).get(start_ms, end_ms, exchange, _now_ms())
    except FundingDataError as exc:
        log.warning("No funding history for %s from %s: %s",
                    coin, _SOURCE_LABELS.get(primary, primary), exc)
        return _empty()
    except Exception as exc:  # noqa: BLE001 - malformed payloads must not kill a backtest
        log.warning("Unexpected error fetching %s funding history: %s", coin, exc)
        return _empty()
