"""Market candles for every supported coin, with an in-process cache.

Three backends, picked per coin by :data:`app.coins.COIN_SPECS` (BTC/ETH/SOL/DOGE come from Binance
spot, XMR from Binance futures because it was delisted from spot, HYPE from Hyperliquid because it
never traded on Binance at all):

- Binance spot ``/api/v3/klines`` and futures ``/fapi/v1/klines``, 1000 candles per page.
- Hyperliquid ``POST /info`` ``candleSnapshot``, 5000 candles per request.

Everything above those backends is shared:

- Pages are fetched concurrently, since their time windows are known upfront.
- Candles are cached per ``(coin, interval)``. Later requests only fetch what is missing: older
  history, or the newest candles (at most once every ``TAIL_TTL_MS``).
- Timeframes a backend does not offer (3d, 5h, 2w everywhere; 6h on Hyperliquid) are built from
  1h/1d/1w candles in fixed, epoch-aligned buckets, so candle boundaries never move with the
  backtest start date.
- If a coin's primary source fails, its secondary source is tried before the request gives up.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import httpx
import numpy as np
import pandas as pd

from app.coins import FALLBACK_SOURCE, get_coin_spec, normalize_coin
from app.config import settings

log = logging.getLogger(__name__)

# Kept module-level (and BTC-specific) because they are part of this module's public surface.
SYMBOL = "BTCUSDT"
LISTING_MS = 1_502_942_400_000  # first BTCUSDT candle on Binance: 2017-08-17 04:00 UTC
PAGE_LIMIT = 1000
HL_PAGE_LIMIT = 5000
UNIT_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
NATIVE_INTERVALS = {"5m", "15m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"}  # all epoch/Monday aligned
# Hyperliquid's candleSnapshot offers no 6h bar, so a 6h HYPE chart is resampled from 1h.
HL_NATIVE_INTERVALS = {"5m", "15m", "1h", "2h", "4h", "8h", "12h", "1d", "1w"}
INTRABAR_INTERVALS = ("5m", "15m", "1h", "4h")  # finest-first candidates for intrabar stop/TP evaluation
MAX_INTRABAR_BARS = 24_000                       # keeps cold sub-candle fetches fast (~1s) and cached runs instant
WEEK_ORIGIN_MS = 4 * 86_400_000  # 1970-01-05, a Monday: Binance weeks open on Mondays
TAIL_TTL_MS = 30_000
MAX_CONCURRENCY = 8
# Memory bounds for the candle cache (a cached candle costs 48 bytes). A single series never grows
# past MAX_SERIES_CANDLES (~7 MB: the whole 1h history since 2017 still fits, while 5m/15m sub-candle
# windows stop accumulating), and all series together stay under MAX_CACHED_CANDLES (~72 MB), the
# least recently used series being dropped first.
MAX_SERIES_CANDLES = 150_000
MAX_CACHED_CANDLES = 1_500_000
FALLBACK_BASE_URL = "https://data-api.binance.vision"
BINANCE_FUTURES_BASE_URL = "https://fapi.binance.com"
HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"

_TIMEFRAME_RE = re.compile(r"^(\d+)([hdw])$")
_EMPTY_TIMES = np.empty(0, dtype=np.int64)
_EMPTY_DATA = np.empty((0, 5), dtype=np.float64)


class MarketDataError(RuntimeError):
    """A market data source could not be reached or returned an unexpected response."""


# ── Timeframes ───────────────────────────────────────────────────────────────

def parse_timeframe(tf: str) -> tuple[int, str]:
    """'3d' -> (3, 'd')."""
    match = _TIMEFRAME_RE.match(tf.strip().lower())
    if not match or int(match.group(1)) < 1:
        raise ValueError(f"Invalid timeframe '{tf}': use a number followed by h, d or w (e.g. 4h, 1d, 2w)")
    return int(match.group(1)), match.group(2)


def timeframe_ms(tf: str) -> int:
    amount, unit = parse_timeframe(tf)
    return amount * UNIT_MS[unit]


def base_interval(tf: str, coin: str = "BTC") -> str:
    """Interval to download for a timeframe: itself if the coin's source offers it, else its base.

    Hyperliquid-sourced coins have no native 6h candle, so ``base_interval("6h", "HYPE")`` is
    ``"1h"`` and :func:`get_market_data` resamples.
    """
    amount, unit = parse_timeframe(tf)
    key = f"{amount}{unit}"
    native = (HL_NATIVE_INTERVALS if get_coin_spec(coin).primary_source == "hyperliquid"
              else NATIVE_INTERVALS)
    return key if key in native else f"1{unit}"


# ── HTTP ─────────────────────────────────────────────────────────────────────

_client: httpx.Client | None = None
_executor: ThreadPoolExecutor | None = None
_http_lock = threading.Lock()
_bases = list(dict.fromkeys([settings.binance_base_url.rstrip("/"), FALLBACK_BASE_URL]))
_base_index = 0


def _http() -> httpx.Client:
    """Shared, pooled HTTP client (created on first use, re-created after ``close()``)."""
    global _client
    if _client is None:
        with _http_lock:
            if _client is None:
                _client = httpx.Client(
                    timeout=httpx.Timeout(20.0, connect=10.0),
                    limits=httpx.Limits(max_connections=MAX_CONCURRENCY * 2,
                                        max_keepalive_connections=MAX_CONCURRENCY * 2),
                    headers={"User-Agent": "btc-backtester/2.0"},
                )
    return _client


def _pool() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        with _http_lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY, thread_name_prefix="klines")
    return _executor


def _switch_from(base: str) -> None:
    """Move to the next endpoint, unless a concurrent request already moved away from ``base``."""
    global _base_index
    with _http_lock:
        if _bases[_base_index] == base:
            _base_index = (_base_index + 1) % len(_bases)


def _retry_after_s(resp: httpx.Response, default: float = 1.0) -> float:
    """``Retry-After`` in seconds (capped at 10 s). The header may also be an HTTP date, which is
    not worth parsing: an unreadable value just means "back off a little"."""
    try:
        return min(max(float(resp.headers.get("Retry-After", default)), 0.0), 10.0)
    except (TypeError, ValueError):
        return default


def _json_list(resp: httpx.Response) -> list | None:
    """The response's JSON array, or None when the body is not one (an HTML error page served
    with 200, a truncated body, an error object): a venue fault, never the caller's."""
    try:
        raw = resp.json()
    except ValueError:
        return None
    return raw if isinstance(raw, list) else None


def _request_klines(interval: str, start_ms: int, end_ms: int, symbol: str = SYMBOL) -> list:
    params = {"symbol": symbol, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": PAGE_LIMIT}
    problem = "no response"
    for attempt in range(6):
        base = _bases[_base_index]
        try:
            resp = _http().get(f"{base}/api/v3/klines", params=params)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            _switch_from(base)
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        if resp.status_code == 200:
            rows = _json_list(resp)
            if rows is not None:
                return rows
            problem = f"unreadable response from {base}: {resp.text[:120]!r}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        problem = f"HTTP {resp.status_code} from {base}"
        if resp.status_code in (403, 451):  # region-blocked: try the other endpoint
            log.warning("%s; switching Binance endpoint", problem)
            _switch_from(base)
            continue
        if resp.status_code in (418, 429):  # rate limited
            time.sleep(_retry_after_s(resp))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise MarketDataError(f"Binance rejected the request ({problem}): {resp.text[:200]}")
    raise MarketDataError(f"Could not fetch market data from Binance ({problem})")


def _request_futures_klines(interval: str, start_ms: int, end_ms: int, symbol: str) -> list:
    params = {"symbol": symbol, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": PAGE_LIMIT}
    problem = "no response"
    for attempt in range(5):
        try:
            resp = _http().get(f"{BINANCE_FUTURES_BASE_URL}/fapi/v1/klines", params=params)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        if resp.status_code == 200:
            rows = _json_list(resp)
            if rows is not None:
                return rows
            problem = f"unreadable response from {BINANCE_FUTURES_BASE_URL}: {resp.text[:120]!r}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        problem = f"HTTP {resp.status_code} from {BINANCE_FUTURES_BASE_URL}"
        if resp.status_code in (418, 429):
            time.sleep(_retry_after_s(resp))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise MarketDataError(f"Binance Futures rejected the request ({problem}): {resp.text[:200]}")
    raise MarketDataError(f"Could not fetch futures market data from Binance ({problem})")


def _request_hyperliquid_candles(hl_coin: str, interval: str, start_ms: int, end_ms: int) -> list:
    payload = {
        "type": "candleSnapshot",
        "req": {"coin": hl_coin, "interval": interval, "startTime": int(start_ms), "endTime": int(end_ms)},
    }
    problem = "no response"
    for attempt in range(5):
        try:
            resp = _http().post(HYPERLIQUID_INFO_URL, json=payload)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        if resp.status_code == 200:
            try:
                raw = resp.json()
            except ValueError:
                problem = f"unreadable response from {HYPERLIQUID_INFO_URL}: {resp.text[:120]!r}"
                time.sleep(min(0.25 * 2 ** attempt, 4.0))
                continue
            if not isinstance(raw, list):
                return []
            return [
                [row["t"], row["o"], row["h"], row["l"], row["c"], row["v"]]
                for row in raw
                if isinstance(row, dict) and "t" in row
            ]
        problem = f"HTTP {resp.status_code} from {HYPERLIQUID_INFO_URL}"
        if resp.status_code in (429,):
            time.sleep(_retry_after_s(resp))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise MarketDataError(f"Hyperliquid rejected the candle request ({problem}): {resp.text[:200]}")
    raise MarketDataError(f"Could not fetch market data from Hyperliquid ({problem})")


def _first_open_ms(interval: str, coin: str = "BTC") -> int:
    """Open time of the first candle for an interval (the one containing the coin's listing)."""
    spec = get_coin_spec(coin)
    listing_ms = LISTING_MS if spec.symbol == "BTC" else spec.listing_ms
    step = UNIT_MS[interval[-1]] * int(interval[:-1])
    origin = _bucket_origin(interval[-1])
    return origin + (listing_ms - origin) // step * step


def _fetch_from_source(source: str, coin: str, interval: str,
                       start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray]:
    spec = get_coin_spec(coin)
    step = UNIT_MS[interval[-1]] * int(interval[:-1])
    if source == "binance_spot":
        symbol = spec.binance_spot_symbol
        if not symbol:
            raise MarketDataError(f"{spec.symbol} is not listed on Binance Spot")
        page_limit = PAGE_LIMIT
        fetch_page = lambda w: _request_klines(interval, w[0], w[1], symbol=symbol) if symbol != SYMBOL else _request_klines(interval, w[0], w[1])
    elif source == "binance_futures":
        symbol = spec.binance_futures_symbol
        if not symbol:
            raise MarketDataError(f"{spec.symbol} is not listed on Binance Futures")
        page_limit = PAGE_LIMIT
        fetch_page = lambda w: _request_futures_klines(interval, w[0], w[1], symbol)
    elif source == "hyperliquid":
        if interval not in HL_NATIVE_INTERVALS:
            raise MarketDataError(f"Hyperliquid does not support native '{interval}' candles")
        page_limit = HL_PAGE_LIMIT
        fetch_page = lambda w: _request_hyperliquid_candles(spec.hl_coin, interval, w[0], w[1])
    else:
        raise MarketDataError(f"Unknown market data source '{source}'")

    span = page_limit * step
    windows = [(s, min(s + span - 1, end_ms)) for s in range(start_ms, end_ms + 1, span)]
    if len(windows) == 1:
        pages = [fetch_page(windows[0])]
    else:
        pages = list(_pool().map(fetch_page, windows))
    rows = [row[:6] for page in pages for row in page]
    if not rows:
        return _EMPTY_TIMES, _EMPTY_DATA
    try:
        arr = np.array(rows, dtype=np.float64)  # exchanges send prices as strings; numpy parses them
        if arr.ndim != 2 or arr.shape[1] != 6:
            raise ValueError(f"expected 6 fields per candle, got shape {arr.shape}")
    except (TypeError, ValueError) as exc:
        # A malformed page is the venue's fault: report it as such (502, and the coin's secondary
        # source gets its chance) rather than as a ValueError the API would answer with a 400.
        raise MarketDataError(f"Malformed candle data from {source}: {exc}") from None
    times = arr[:, 0].astype(np.int64)
    times, first = np.unique(times, return_index=True)  # sorted, de-duplicated
    return times, arr[first, 1:6]


def _fetch_range(interval: str, start_ms: int, end_ms: int,
                 coin: str = "BTC") -> tuple[np.ndarray, np.ndarray]:
    """All candles with open time in [start_ms, end_ms], as (open_times_ms, [o, h, l, c, v])."""
    spec = get_coin_spec(coin)
    start_ms = max(start_ms, _first_open_ms(interval, spec.symbol))  # no empty requests for pre-listing time
    if end_ms < start_ms:
        return _EMPTY_TIMES, _EMPTY_DATA
    primary = spec.primary_source
    try:
        return _fetch_from_source(primary, spec.symbol, interval, start_ms, end_ms)
    except MarketDataError as primary_exc:
        # Binance Spot already fails over between api.binance.com and data-api.binance.vision.
        # Futures/Hyperliquid primary sources (XMR, HYPE) fall back to their secondary venue if
        # their primary endpoint is unreachable or region-blocked.
        fallback = FALLBACK_SOURCE.get(primary)
        if primary == "binance_spot" or not fallback:
            raise
        log.warning("Primary source %s failed for %s (%s); falling back to %s",
                    primary, spec.symbol, primary_exc, fallback)
        try:
            return _fetch_from_source(fallback, spec.symbol, interval, start_ms, end_ms)
        except MarketDataError:
            raise primary_exc from None


# ── Cache ────────────────────────────────────────────────────────────────────

class _IntervalCache:
    """Contiguous candle history for one ``(coin, interval)`` pair.

    Invariant: every candle with an open time in [covered_from, covered_to] is in ``times``.
    """

    def __init__(self, coin: str, interval: str):
        self.coin = coin
        self.interval = interval
        self.lock = threading.Lock()
        self.times = _EMPTY_TIMES
        self.data = _EMPTY_DATA
        self.covered_from: int | None = None
        self.covered_to: int | None = None

    @property
    def size(self) -> int:
        """Candles held (read without the lock: a slightly stale count is fine for budgeting)."""
        return len(self.times)

    def _would_outgrow(self, start_ms: int, end_ms: int, step_ms: int) -> bool:
        """Would serving this request grow the contiguous span past :data:`MAX_SERIES_CANDLES`?"""
        if self.covered_from <= start_ms and end_ms <= self.covered_to:
            return False  # nothing to add (the tail refresh below keeps the span's size)
        lo = min(start_ms, self.covered_from)
        hi = max(end_ms, self.covered_to)
        return (hi - lo) // step_ms + 1 > MAX_SERIES_CANDLES

    def get(self, start_ms: int, end_ms: int, now_ms: int) -> tuple[np.ndarray, np.ndarray]:
        step_ms = UNIT_MS[self.interval[-1]] * int(self.interval[:-1])
        with self.lock:
            # Extending (or bridging a gap to) a far-away window would grow the span without bound,
            # so such a request replaces the span with just its own window instead. Only assigned
            # once the fetch succeeded, so a failure leaves the old span intact.
            if self.covered_from is None or self._would_outgrow(start_ms, end_ms, step_ms):
                self.times, self.data = _fetch_range(self.interval, start_ms, end_ms, coin=self.coin)
                self.covered_from, self.covered_to = start_ms, end_ms
            else:
                if start_ms < self.covered_from:
                    head_t, head_d = _fetch_range(self.interval, start_ms, self.covered_from - 1, coin=self.coin)
                    self.times = np.concatenate([head_t, self.times])
                    self.data = np.concatenate([head_d, self.data])
                    self.covered_from = start_ms
                wants_latest = end_ms >= now_ms - 1000
                # A 30 s TTL is fine *inside* a candle, but never across its boundary: a poll at
                # 07:59:47 caches an unclosed bar, and a poll at 08:00:02 would otherwise serve it
                # as the closed 00:00 8h candle. Crossing a boundary therefore always re-fetches,
                # and so does the first few seconds of a new candle, while the venue is still
                # finalising the previous bar's close.
                origin_ms = _bucket_origin(self.interval[-1])
                crossed_boundary = ((now_ms - origin_ms) // step_ms) != \
                    ((self.covered_to - origin_ms) // step_ms)
                just_opened = ((now_ms - origin_ms) % step_ms) < 3_000
                fresh_enough = (wants_latest and not crossed_boundary and not just_opened
                                and now_ms - self.covered_to <= TAIL_TTL_MS)
                if end_ms > self.covered_to and not fresh_enough:
                    # Re-fetch from the *second to last* cached candle: the last one may still have
                    # been forming, and the one before it only carries the official close once the
                    # bar is finalised. Still a single HTTP request.
                    tail_from = int(self.times[-2]) if len(self.times) >= 2 else (
                        int(self.times[-1]) if len(self.times) else self.covered_to + 1)
                    tail_t, tail_d = _fetch_range(self.interval, tail_from, end_ms, coin=self.coin)
                    if len(tail_t) or not len(self.times):
                        keep = self.times < tail_from
                        self.times = np.concatenate([self.times[keep], tail_t])
                        self.data = np.concatenate([self.data[keep], tail_d])
                        self.covered_to = end_ms
            lo = np.searchsorted(self.times, start_ms, side="left")
            hi = np.searchsorted(self.times, end_ms, side="right")
            return self.times[lo:hi].copy(), self.data[lo:hi].copy()


_caches: OrderedDict[tuple[str, str], _IntervalCache] = OrderedDict()  # least recently used first
_caches_lock = threading.Lock()


def _cache_for(interval: str, coin: str = "BTC") -> _IntervalCache:
    key = (normalize_coin(coin), interval)
    with _caches_lock:
        cache = _caches.get(key)
        if cache is None:
            cache = _caches[key] = _IntervalCache(*key)
        else:
            _caches.move_to_end(key)
        return cache


def _enforce_budget(keep: _IntervalCache) -> None:
    """Drop least recently used series until every cached candle fits :data:`MAX_CACHED_CANDLES`.

    Only ever takes ``_caches_lock`` (never a series lock), so it cannot deadlock with a fetch in
    progress; a series dropped mid-fetch simply finishes for its caller and is not kept.
    """
    with _caches_lock:
        total = sum(c.size for c in _caches.values())
        for key in list(_caches):
            if total <= MAX_CACHED_CANDLES:
                break
            cache = _caches[key]
            if cache is keep:
                continue
            total -= cache.size
            del _caches[key]


def _cached_candles(interval: str, coin: str, start_ms: int, end_ms: int,
                    now_ms: int) -> tuple[np.ndarray, np.ndarray]:
    cache = _cache_for(interval, coin)
    out = cache.get(start_ms, end_ms, now_ms)
    _enforce_budget(keep=cache)
    return out


def clear_cache() -> None:
    with _caches_lock:
        _caches.clear()


def close() -> None:
    """Release the HTTP client and worker threads (they are re-created if needed again)."""
    global _client, _executor
    with _http_lock:
        if _executor is not None:
            _executor.shutdown(wait=False, cancel_futures=True)
            _executor = None
        if _client is not None:
            _client.close()
            _client = None


# ── Resampling ───────────────────────────────────────────────────────────────

def _bucket_origin(unit: str) -> int:
    return WEEK_ORIGIN_MS if unit == "w" else 0


def _resample(times: np.ndarray, data: np.ndarray, bucket_ms: int, origin_ms: int) -> tuple[np.ndarray, np.ndarray]:
    """Aggregate candles into fixed buckets of ``bucket_ms`` aligned to ``origin_ms``."""
    if len(times) == 0:
        return times, data
    bucket = (times - origin_ms) // bucket_ms
    starts = np.flatnonzero(np.r_[True, bucket[1:] != bucket[:-1]])
    ends = np.r_[starts[1:], len(times)] - 1
    out = np.column_stack([
        data[starts, 0],                           # open: first
        np.maximum.reduceat(data[:, 1], starts),   # high: max
        np.minimum.reduceat(data[:, 2], starts),   # low: min
        data[ends, 3],                             # close: last
        np.add.reduceat(data[:, 4], starts),       # volume: sum
    ])
    return origin_ms + bucket[starts] * bucket_ms, out


# ── Public API ───────────────────────────────────────────────────────────────

def _parse_day_or_datetime(value: str) -> tuple[datetime, bool]:
    """Returns (UTC datetime, is_date_only)."""
    text = value.strip()
    try:
        return datetime.combine(date.fromisoformat(text), datetime.min.time(), tzinfo=timezone.utc), True
    except ValueError:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)), False


def resolve_window(lookback_days: int, start_date: str | None, end_date: str | None, now_ms: int) -> tuple[int, int]:
    """Backtest window in epoch ms. An end *date* is inclusive (the whole day)."""
    if start_date:
        start_ms = int(_parse_day_or_datetime(start_date)[0].timestamp() * 1000)
    else:
        start_ms = now_ms - lookback_days * 86_400_000
    end_ms = now_ms
    if end_date:
        end_dt, date_only = _parse_day_or_datetime(end_date)
        if date_only:
            end_dt += timedelta(days=1)
        end_ms = min(now_ms, int(end_dt.timestamp() * 1000) - (1 if date_only else 0))
    if start_ms >= now_ms:
        raise ValueError("The start date is in the future")
    if end_ms <= start_ms:
        raise ValueError("The end date must be after the start date")
    return start_ms, end_ms


def choose_intrabar_interval(timeframe: str, start_ms: int, end_ms: int) -> str | None:
    """Pick the finest native sub-interval strictly finer than ``timeframe`` within our bar budget."""
    tf_ms = timeframe_ms(timeframe)
    span_ms = max(0, end_ms - start_ms)
    for interval in INTRABAR_INTERVALS:
        step = UNIT_MS[interval[-1]] * int(interval[:-1])
        if step >= tf_ms:
            continue
        if span_ms // step <= MAX_INTRABAR_BARS:
            return interval
    return None


def get_intrabar_data(timeframe: str, start_ms: int, end_ms: int,
                      coin: str = "BTC") -> pd.DataFrame | None:
    """Finer-resolution OHLC candles covering ``[start_ms, end_ms]`` for intrabar order execution."""
    interval = choose_intrabar_interval(timeframe, start_ms, end_ms)
    if interval is None or end_ms < start_ms:
        return None
    now_ms = int(time.time() * 1000)
    clamped_end = min(end_ms, now_ms)
    if clamped_end < start_ms:
        return None
    times, data = _cached_candles(interval, coin, start_ms, clamped_end, now_ms)
    if len(times) == 0:
        return None
    return pd.DataFrame({
        "timestamp": pd.to_datetime(times, unit="ms", utc=True),
        "open": data[:, 0],
        "high": data[:, 1],
        "low": data[:, 2],
        "close": data[:, 3],
    })


def get_market_data(coin: str = "BTC", timeframe: str = "1h", lookback_days: int = 365,
                    start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
    """OHLCV candles (timestamp in UTC) for any supported coin, timeframe and window."""
    spec = get_coin_spec(coin)
    amount, unit = parse_timeframe(timeframe)
    interval = base_interval(timeframe, spec.symbol)
    now_ms = int(time.time() * 1000)
    start_ms, end_ms = resolve_window(lookback_days, start_date, end_date, now_ms)

    resample = interval != f"{amount}{unit}"
    if resample:
        # Start at the first bucket boundary so the first candle is complete.
        bucket_ms = amount * UNIT_MS[unit]
        origin = _bucket_origin(unit)
        start_ms = origin + -(-(start_ms - origin) // bucket_ms) * bucket_ms
        if start_ms > end_ms:
            raise ValueError(f"The selected period is shorter than one {amount}{unit} candle")

    times, data = _cached_candles(interval, spec.symbol, start_ms, end_ms, now_ms)
    if resample:
        times, data = _resample(times, data, amount * UNIT_MS[unit], _bucket_origin(unit))
    if len(times) == 0:
        source_label = {
            "binance_spot": "Binance",
            "binance_futures": "Binance Futures",
            "hyperliquid": "Hyperliquid",
        }.get(spec.primary_source, "Market")
        raise ValueError(
            f"No {spec.pair} data for this period ({source_label} history starts on {spec.listing_date})"
        )

    return pd.DataFrame({
        "timestamp": pd.to_datetime(times, unit="ms", utc=True),
        "open": data[:, 0],
        "high": data[:, 1],
        "low": data[:, 2],
        "close": data[:, 3],
        "volume": data[:, 4],
    })


def get_chart_candles(coin: str = "BTC", interval: str = "1h", bars: int = 180) -> pd.DataFrame:
    """Recent OHLCV candles (including the live forming bar) for interactive bot charts.

    Supports both native intraday intervals (``5m``, ``15m``) and any strategy timeframe
    (``1h``, ``4h``, ``8h``, ``1d``, ``3d``, ``1w``, ...).
    """
    spec = get_coin_spec(coin)
    bars = max(20, min(int(bars), 500))
    key = interval.strip().lower()
    now_ms = int(time.time() * 1000)

    if key in ("5m", "15m"):
        step_ms = UNIT_MS["m"] * int(key[:-1])
        start_ms = now_ms - (bars + 5) * step_ms
        times, data = _cached_candles(key, spec.symbol, start_ms, now_ms, now_ms)
        if len(times) == 0:
            raise ValueError(f"No {spec.pair} {key} candle data available")
        if len(times) > bars:
            times, data = times[-bars:], data[-bars:]
        return pd.DataFrame({
            "timestamp": pd.to_datetime(times, unit="ms", utc=True),
            "open": data[:, 0],
            "high": data[:, 1],
            "low": data[:, 2],
            "close": data[:, 3],
            "volume": data[:, 4],
        })

    tf_ms = timeframe_ms(key)
    lookback = max(2, min(3650, int((bars + 5) * tf_ms / 86_400_000) + 2))
    df = get_market_data(spec.symbol, key, lookback_days=lookback)
    return df.iloc[-bars:].reset_index(drop=True) if len(df) > bars else df


def get_btc_data(timeframe: str = "1h", lookback_days: int = 365,
                 start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
    """OHLCV candles (timestamp in UTC) for BTC/USDT. Kept as a wrapper for backward compatibility."""
    return get_market_data("BTC", timeframe, lookback_days, start_date, end_date)
