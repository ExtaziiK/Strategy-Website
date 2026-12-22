"""BTC/USDT candles from Binance, with an in-process cache.

- Talks to Binance's public ``/api/v3/klines`` endpoint over a pooled HTTP client. (ccxt used to
  re-download the full Binance market list on every request before fetching anything.)
- Pages of 1000 candles are fetched concurrently, since their time windows are known upfront.
- Candles are cached per Binance interval. Later requests only fetch what is missing: older
  history, or the newest candles (at most once every ``TAIL_TTL_MS``).
- Timeframes Binance does not offer (e.g. 3d, 5h, 2w) are built from 1h/1d/1w candles in fixed,
  epoch-aligned buckets, so candle boundaries never move with the backtest start date.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import httpx
import numpy as np
import pandas as pd

from app.config import settings

log = logging.getLogger(__name__)

SYMBOL = "BTCUSDT"
LISTING_MS = 1_502_942_400_000  # first BTCUSDT candle on Binance: 2017-08-17 04:00 UTC
PAGE_LIMIT = 1000
UNIT_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
NATIVE_INTERVALS = {"5m", "15m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"}  # all epoch/Monday aligned
INTRABAR_INTERVALS = ("5m", "15m", "1h", "4h")  # finest-first candidates for intrabar stop/TP evaluation
MAX_INTRABAR_BARS = 24_000                       # keeps cold sub-candle fetches fast (~1s) and cached runs instant
WEEK_ORIGIN_MS = 4 * 86_400_000  # 1970-01-05, a Monday: Binance weeks open on Mondays
TAIL_TTL_MS = 30_000
MAX_CONCURRENCY = 8
FALLBACK_BASE_URL = "https://data-api.binance.vision"

_TIMEFRAME_RE = re.compile(r"^(\d+)([hdw])$")
_EMPTY_TIMES = np.empty(0, dtype=np.int64)
_EMPTY_DATA = np.empty((0, 5), dtype=np.float64)


class MarketDataError(RuntimeError):
    """Binance could not be reached or returned an unexpected response."""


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


def base_interval(tf: str) -> str:
    """Binance interval to download for a timeframe: itself if native, else its 1-unit base."""
    amount, unit = parse_timeframe(tf)
    key = f"{amount}{unit}"
    return key if key in NATIVE_INTERVALS else f"1{unit}"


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


def _request_klines(interval: str, start_ms: int, end_ms: int) -> list:
    params = {"symbol": SYMBOL, "interval": interval, "startTime": start_ms, "endTime": end_ms, "limit": PAGE_LIMIT}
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
            return resp.json()
        problem = f"HTTP {resp.status_code} from {base}"
        if resp.status_code in (403, 451):  # region-blocked: try the other endpoint
            log.warning("%s; switching Binance endpoint", problem)
            _switch_from(base)
            continue
        if resp.status_code in (418, 429):  # rate limited
            time.sleep(min(float(resp.headers.get("Retry-After", 1)), 10.0))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 4.0))
            continue
        raise MarketDataError(f"Binance rejected the request ({problem}): {resp.text[:200]}")
    raise MarketDataError(f"Could not fetch market data from Binance ({problem})")


def _first_open_ms(interval: str) -> int:
    """Open time of the first Binance candle for an interval (the one containing the listing)."""
    step = UNIT_MS[interval[-1]] * int(interval[:-1])
    origin = _bucket_origin(interval[-1])
    return origin + (LISTING_MS - origin) // step * step


def _fetch_range(interval: str, start_ms: int, end_ms: int) -> tuple[np.ndarray, np.ndarray]:
    """All candles with open time in [start_ms, end_ms], as (open_times_ms, [o, h, l, c, v])."""
    start_ms = max(start_ms, _first_open_ms(interval))  # no empty requests for pre-listing time
    if end_ms < start_ms:
        return _EMPTY_TIMES, _EMPTY_DATA
    span = PAGE_LIMIT * UNIT_MS[interval[-1]] * int(interval[:-1])
    windows = [(s, min(s + span - 1, end_ms)) for s in range(start_ms, end_ms + 1, span)]
    if len(windows) == 1:
        pages = [_request_klines(interval, *windows[0])]
    else:
        pages = list(_pool().map(lambda w: _request_klines(interval, *w), windows))
    rows = [row[:6] for page in pages for row in page]
    if not rows:
        return _EMPTY_TIMES, _EMPTY_DATA
    arr = np.array(rows, dtype=np.float64)  # Binance sends prices as strings; numpy parses them
    times = arr[:, 0].astype(np.int64)
    times, first = np.unique(times, return_index=True)  # sorted, de-duplicated
    return times, arr[first, 1:6]


# ── Cache ────────────────────────────────────────────────────────────────────

class _IntervalCache:
    """Contiguous candle history for one Binance interval.

    Invariant: every candle with an open time in [covered_from, covered_to] is in ``times``.
    """

    def __init__(self, interval: str):
        self.interval = interval
        self.lock = threading.Lock()
        self.times = _EMPTY_TIMES
        self.data = _EMPTY_DATA
        self.covered_from: int | None = None
        self.covered_to: int | None = None

    def get(self, start_ms: int, end_ms: int, now_ms: int) -> tuple[np.ndarray, np.ndarray]:
        with self.lock:
            if self.covered_from is None:
                self.times, self.data = _fetch_range(self.interval, start_ms, end_ms)
                self.covered_from, self.covered_to = start_ms, end_ms
            else:
                if start_ms < self.covered_from:
                    head_t, head_d = _fetch_range(self.interval, start_ms, self.covered_from - 1)
                    self.times = np.concatenate([head_t, self.times])
                    self.data = np.concatenate([head_d, self.data])
                    self.covered_from = start_ms
                wants_latest = end_ms >= now_ms - 1000
                # A 30 s TTL is fine *inside* a candle, but never across its boundary: a poll at
                # 07:59:47 caches an unclosed bar, and a poll at 08:00:02 would otherwise serve it
                # as the closed 00:00 8h candle. Crossing a boundary therefore always re-fetches,
                # and so does the first few seconds of a new candle, while Binance is still
                # finalising the previous bar's close.
                step_ms = UNIT_MS[self.interval[-1]] * int(self.interval[:-1])
                origin_ms = _bucket_origin(self.interval[-1])
                crossed_boundary = ((now_ms - origin_ms) // step_ms) != \
                    ((self.covered_to - origin_ms) // step_ms)
                just_opened = ((now_ms - origin_ms) % step_ms) < 3_000
                fresh_enough = (wants_latest and not crossed_boundary and not just_opened
                                and now_ms - self.covered_to <= TAIL_TTL_MS)
                if end_ms > self.covered_to and not fresh_enough:
                    # Re-fetch from the *second to last* cached candle: the last one may still have
                    # been forming, and the one before it only carries Binance's official close
                    # once the bar is finalised. Still a single HTTP request.
                    tail_from = int(self.times[-2]) if len(self.times) >= 2 else (
                        int(self.times[-1]) if len(self.times) else self.covered_to + 1)
                    tail_t, tail_d = _fetch_range(self.interval, tail_from, end_ms)
                    if len(tail_t) or not len(self.times):
                        keep = self.times < tail_from
                        self.times = np.concatenate([self.times[keep], tail_t])
                        self.data = np.concatenate([self.data[keep], tail_d])
                        self.covered_to = end_ms
            lo = np.searchsorted(self.times, start_ms, side="left")
            hi = np.searchsorted(self.times, end_ms, side="right")
            return self.times[lo:hi].copy(), self.data[lo:hi].copy()


_caches: dict[str, _IntervalCache] = {}
_caches_lock = threading.Lock()


def _cache_for(interval: str) -> _IntervalCache:
    with _caches_lock:
        if interval not in _caches:
            _caches[interval] = _IntervalCache(interval)
        return _caches[interval]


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


def get_intrabar_data(timeframe: str, start_ms: int, end_ms: int) -> pd.DataFrame | None:
    """Finer-resolution OHLC candles covering ``[start_ms, end_ms]`` for intrabar order execution."""
    interval = choose_intrabar_interval(timeframe, start_ms, end_ms)
    if interval is None or end_ms < start_ms:
        return None
    now_ms = int(time.time() * 1000)
    clamped_end = min(end_ms, now_ms)
    if clamped_end < start_ms:
        return None
    times, data = _cache_for(interval).get(start_ms, clamped_end, now_ms)
    if len(times) == 0:
        return None
    return pd.DataFrame({
        "timestamp": pd.to_datetime(times, unit="ms", utc=True),
        "open": data[:, 0],
        "high": data[:, 1],
        "low": data[:, 2],
        "close": data[:, 3],
    })


def get_btc_data(timeframe: str = "1h", lookback_days: int = 365,
                 start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
    """OHLCV candles (timestamp in UTC) for the requested timeframe and window."""
    amount, unit = parse_timeframe(timeframe)
    interval = base_interval(timeframe)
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

    times, data = _cache_for(interval).get(start_ms, end_ms, now_ms)
    if resample:
        times, data = _resample(times, data, amount * UNIT_MS[unit], _bucket_origin(unit))
    if len(times) == 0:
        raise ValueError("No BTC/USDT data for this period (Binance history starts on 2017-08-17)")

    return pd.DataFrame({
        "timestamp": pd.to_datetime(times, unit="ms", utc=True),
        "open": data[:, 0],
        "high": data[:, 1],
        "low": data[:, 2],
        "close": data[:, 3],
        "volume": data[:, 4],
    })
