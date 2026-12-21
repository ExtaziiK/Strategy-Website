"""Crypto Fear & Greed Index from Alternative.me, with an in-process cache.

- One request pulls the whole daily history (``limit=0``); it is cached for ``CACHE_TTL_S``.
- Readings are aligned to candles **backwards only**: the value published for a UTC day applies
  from that day onwards, so a backtest never reads a sentiment value before it was published.
- Candles before the first reading (the index starts on 2018-02-01), or more than
  ``MAX_STALE_S`` after the reading that precedes them, get NaN rather than a stale number.
"""
from __future__ import annotations

import logging
import threading
import time

import httpx
import numpy as np
import pandas as pd

from app.services.data_fetcher import MarketDataError

log = logging.getLogger(__name__)

FNG_URL = "https://api.alternative.me/fng/"
DAY_S = 86_400
CACHE_TTL_S = 3600          # the index publishes once a day; an hour-old copy is plenty
MAX_STALE_S = 4 * DAY_S     # a longer publishing gap leaves candles without sentiment
MAX_ATTEMPTS = 3

_EMPTY_TIMES = np.empty(0, dtype=np.int64)
_EMPTY_VALUES = np.empty(0, dtype=np.float64)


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


def _request_history() -> list:
    """The raw ``data`` entries of the full Fear & Greed history."""
    params = {"limit": 0, "format": "json"}
    problem = "no response"
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = _http().get(FNG_URL, params=params)
        except httpx.TransportError as exc:
            problem = f"{type(exc).__name__}: {exc}"
            time.sleep(min(0.25 * 2 ** attempt, 2.0))
            continue
        if resp.status_code == 200:
            try:
                entries = resp.json()["data"]
            except Exception as exc:  # malformed JSON, or no "data" key at all
                raise MarketDataError(f"Unexpected Fear & Greed response: {exc}") from exc
            if not isinstance(entries, list):
                raise MarketDataError("Unexpected Fear & Greed response: 'data' is not a list")
            return entries
        problem = f"HTTP {resp.status_code}"
        if resp.status_code == 429:  # rate limited
            time.sleep(min(float(resp.headers.get("Retry-After", 1)), 10.0))
            continue
        if resp.status_code >= 500:
            time.sleep(min(0.25 * 2 ** attempt, 2.0))
            continue
        raise MarketDataError(f"Alternative.me rejected the request ({problem}): {resp.text[:200]}")
    raise MarketDataError(f"Could not fetch the Fear & Greed index ({problem})")


def _parse(entries: list) -> tuple[np.ndarray, np.ndarray]:
    """``data`` entries -> (UTC day starts in seconds, values), sorted and de-duplicated."""
    times: list[int] = []
    values: list[float] = []
    for entry in entries:
        try:
            timestamp = int(entry["timestamp"])
            value = float(entry["value"])
        except (KeyError, TypeError, ValueError):
            continue  # skip unreadable entries rather than losing the whole history
        times.append(timestamp // DAY_S * DAY_S)
        values.append(value)
    if not times:
        raise MarketDataError("The Fear & Greed index returned no readings")
    t = np.array(times, dtype=np.int64)
    v = np.array(values, dtype=np.float64)
    order = np.argsort(t, kind="stable")
    t, v = t[order], v[order]
    last_of_day = np.r_[t[1:] != t[:-1], True]
    return t[last_of_day], v[last_of_day]


# ── Cache ────────────────────────────────────────────────────────────────────

_cache: tuple[np.ndarray, np.ndarray] | None = None
_cached_at = 0.0
_cache_lock = threading.Lock()


def clear_cache() -> None:
    global _cache, _cached_at
    with _cache_lock:
        _cache, _cached_at = None, 0.0


def get_history() -> tuple[np.ndarray, np.ndarray]:
    """Daily readings as (UTC day starts in seconds, values), ascending."""
    global _cache, _cached_at
    with _cache_lock:
        if _cache is None or time.time() - _cached_at >= CACHE_TTL_S:
            # Fetch and parse before publishing: a failed refresh raises and leaves whatever
            # was cached before untouched, instead of poisoning it with a partial history.
            history = _parse(_request_history())
            _cache, _cached_at = history, time.time()
        return _cache


# ── Public API ───────────────────────────────────────────────────────────────

def get_fear_greed_series(timestamps: pd.Series) -> np.ndarray:
    """The index value in force at each candle's open time (NaN where there is none)."""
    n = len(timestamps)
    if n == 0:
        return _EMPTY_VALUES.copy()
    fng_times, fng_values = get_history()
    candle_s = (timestamps.astype("int64") // 1_000_000_000).to_numpy(dtype=np.int64)

    # side="right" minus one: the most recent reading published at or before the candle.
    idx = np.searchsorted(fng_times, candle_s, side="right") - 1
    out = np.full(n, np.nan)
    known = np.flatnonzero(idx >= 0)  # anything earlier than the first reading stays NaN
    if len(known):
        matched = idx[known]
        fresh = candle_s[known] - fng_times[matched] <= MAX_STALE_S
        out[known[fresh]] = fng_values[matched[fresh]]
    return out
