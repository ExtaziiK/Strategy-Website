"""Live & historical crypto news aggregator with strict zero-lookahead time-series alignment.

Live sources (key-free, fast, verified):
- CoinTelegraph, Decrypt, The Block, U.Today, BeInCrypto RSS feeds
- Coin-specific Google News RSS (also covers newer assets like Hyperliquid/HYPE)
- Optional CryptoPanic Developer API when ``CRYPTOPANIC_API_KEY`` is configured

Historical sources (for multi-year backtests):
- Date-sliced Google News RSS queries (``after:YYYY-MM-DD before:YYYY-MM-DD``), cached per slice
- Merged with :data:`~app.services.news_analyzer.CANONICAL_CRYPTO_EVENTS`

Zero lookahead:
    :func:`build_news_series` guarantees candle ``i`` only ever sees headlines whose
    ``published_ms <= close_ms[i]`` (and ``<= now_ms`` when evaluating a live bot).
    Every network call fails *soft*: if an upstream feed is unreachable, the engine degrades to
    whatever sources succeeded (plus canonical landmarks) instead of failing a backtest or bot tick.
"""
from __future__ import annotations

import email.utils
import logging
import math
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Iterable

import httpx
import numpy as np

from app.coins import normalize_coin
from app.config import settings
from app.services.news_analyzer import CANONICAL_CRYPTO_EVENTS, NewsItem, analyze_headline

log = logging.getLogger(__name__)

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
NEWS_WINDOW_MS = 24 * HOUR_MS          # 24h rolling sentiment & shock window
NEWS_HALF_LIFE_MS = 8 * HOUR_MS        # exponential decay half-life for sentiment
VOLUME_BASELINE_MS = 7 * DAY_MS        # 7d rolling baseline for news_volume spike ratio

LIVE_CACHE_TTL_SEC = 180.0             # 3 minutes for live breaking headlines
HIST_CACHE_TTL_SEC = 3600.0            # 1 hour for historical Google News RSS slices
MAX_HIST_SLICES = 8                    # cap parallel historical RSS queries per backtest
MAX_LIVE_CACHE_ENTRIES = 32            # one per coin (+ "ALL"); bounded anyway, capped for safety
MAX_HIST_CACHE_ENTRIES = 256           # (coin, start, end) slices: ~30 distinct backtests' worth
MAX_BACKTEST_EVENTS = 60               # max events attached to backtest JSON payload

LIVE_RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("CoinTelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("The Block", "https://www.theblock.co/rss.xml"),
    ("U.Today", "https://u.today/rss"),
    ("BeInCrypto", "https://beincrypto.com/feed/"),
)

COIN_NEWS_QUERIES: dict[str, str] = {
    "BTC": "bitcoin OR BTC crypto",
    "ETH": "ethereum OR ETH crypto",
    "SOL": "solana OR SOL crypto",
    "DOGE": "dogecoin OR DOGE crypto",
    "HYPE": "hyperliquid OR HYPE crypto",
    "XMR": "monero OR XMR crypto",
}

IMPACT_WEIGHTS: dict[str, float] = {
    "low": 0.5,
    "medium": 1.0,
    "high": 2.0,
    "critical": 3.5,
}

# ── HTTP client (isolated in tests via monkeypatching `_http`) ───────────────

_client: httpx.Client | None = None
_http_lock = threading.Lock()


def _http() -> httpx.Client:
    """Shared, pooled HTTP client (created on first use, re-created after ``close()``)."""
    global _client
    if _client is None:
        with _http_lock:
            if _client is None:
                _client = httpx.Client(
                    timeout=httpx.Timeout(8.0, connect=4.0),
                    follow_redirects=True,
                    headers={"User-Agent": "HyperBacktest/6.0 (+https://github.com)"},
                )
    return _client


def close() -> None:
    """Release the HTTP client (re-created on next use)."""
    global _client
    with _http_lock:
        if _client is not None:
            _client.close()
            _client = None


# ── In-process TTL caches ────────────────────────────────────────────────────

class _TTLCache:
    """Thread-safe map whose entries expire after ``ttl_s`` and that never holds more than
    ``max_entries`` (least recently used dropped first).

    Historical slices are keyed by their date window, so a long-running server sees an endless
    stream of new keys (every day shifts a live bot's window): without the purge and the cap the
    cache would grow for as long as the process lives.
    """

    def __init__(self, ttl_s: float, max_entries: int):
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._data: OrderedDict = OrderedDict()

    def get(self, key, now: float):
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            if now - hit[0] >= self.ttl_s:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return hit[1]

    def put(self, key, value, now: float) -> None:
        with self._lock:
            self._data[key] = (now, value)
            self._data.move_to_end(key)
            for stale in [k for k, (at, _v) in self._data.items() if now - at >= self.ttl_s]:
                del self._data[stale]
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


_live_cache = _TTLCache(LIVE_CACHE_TTL_SEC, MAX_LIVE_CACHE_ENTRIES)
_hist_cache = _TTLCache(HIST_CACHE_TTL_SEC, MAX_HIST_CACHE_ENTRIES)


def clear_cache() -> None:
    _live_cache.clear()
    _hist_cache.clear()


# ── RSS / Atom XML parsing ───────────────────────────────────────────────────

def _parse_pub_ms(raw: str | None) -> int | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _child_text(elem: ET.Element, *names: str) -> str:
    for child in elem:
        tag = child.tag.rsplit("}", 1)[-1].lower()
        if tag in names:
            if child.text and child.text.strip():
                return child.text.strip()
            href = child.attrib.get("href")
            if href and tag == "link":
                return href.strip()
    return ""


def parse_rss_xml(
    xml_text: str,
    default_source: str,
    hint_coins: tuple[str, ...] = (),
) -> list[NewsItem]:
    """Parse an RSS 2.0 or Atom XML string into scored :class:`NewsItem` instances."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    items: list[NewsItem] = []
    # Match both RSS <item> and Atom <entry> regardless of XML namespaces.
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag not in ("item", "entry"):
            continue
        title = _child_text(elem, "title")
        if not title:
            continue
        pub_raw = _child_text(elem, "pubdate", "published", "updated", "date")
        pub_ms = _parse_pub_ms(pub_raw)
        if pub_ms is None:
            continue
        url = _child_text(elem, "link")
        summary = _child_text(elem, "description", "summary")
        source_el = _child_text(elem, "source")
        # Google News titles end with " - Source Name"; strip trailing source into source field.
        source = source_el or default_source
        if default_source == "Google News" and " - " in title:
            head, tail = title.rsplit(" - ", 1)
            if head.strip() and len(tail.strip()) <= 45:
                title = head.strip()
                source = source_el or tail.strip()
        items.append(analyze_headline(
            title=title,
            summary="" if default_source == "Google News" else summary,
            source=source,
            url=url,
            published_ms=pub_ms,
            hint_coins=hint_coins,
        ))
    return items


def _deduplicate(items: Iterable[NewsItem]) -> list[NewsItem]:
    """Deduplicate headlines with the same normalized prefix on the same UTC day."""
    by_key: dict[tuple[int, str], NewsItem] = {}
    for item in items:
        day = item.published_ms // DAY_MS
        norm = re.sub(r"[^a-z0-9]+", "", item.title.lower())[:56]
        if not norm:
            continue
        key = (day, norm)
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
        elif abs(item.sentiment) > abs(existing.sentiment) or (
            item.url and not existing.url
        ):
            by_key[key] = item
    return sorted(by_key.values(), key=lambda x: x.published_ms)


# ── Network fetchers (all fail-soft) ─────────────────────────────────────────

def _fetch_rss_url(
    url: str,
    default_source: str,
    hint_coins: tuple[str, ...] = (),
) -> list[NewsItem]:
    try:
        resp = _http().get(url)
        if resp.status_code != 200:
            log.debug("News RSS %s returned HTTP %s", default_source, resp.status_code)
            return []
        return parse_rss_xml(resp.text, default_source=default_source, hint_coins=hint_coins)
    except Exception as exc:  # noqa: BLE001 - news feeds are strictly fail-soft
        log.debug("News RSS %s unavailable: %s", default_source, exc)
        return []


def _google_news_url(query: str) -> str:
    q = urllib.parse.quote_plus(query)
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def _fetch_cryptopanic(coin: str | None = None) -> list[NewsItem]:
    api_key = (settings.cryptopanic_api_key or "").strip()
    if not api_key:
        return []
    params = {"auth_token": api_key, "public": "true"}
    if coin:
        params["currencies"] = normalize_coin(coin)
    try:
        resp = _http().get("https://cryptopanic.com/api/v1/posts/", params=params)
        if resp.status_code != 200:
            return []
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else []
        out: list[NewsItem] = []
        for post in results or []:
            title = str(post.get("title") or "").strip()
            pub_ms = _parse_pub_ms(post.get("published_at"))
            if not title or pub_ms is None:
                continue
            src = str((post.get("source") or {}).get("title") or "CryptoPanic")
            url = str(post.get("url") or "")
            currencies = tuple(
                str(c.get("code") or "").upper()
                for c in (post.get("currencies") or [])
                if c.get("code")
            )
            out.append(analyze_headline(
                title=title, source=src, url=url, published_ms=pub_ms, hint_coins=currencies,
            ))
        return out
    except Exception as exc:  # noqa: BLE001
        log.debug("CryptoPanic unavailable: %s", exc)
        return []


def fetch_live_headlines(coin: str | None = None) -> list[NewsItem]:
    """Fetch and cache recent live headlines from verified RSS feeds (+ optional CryptoPanic)."""
    cache_key = normalize_coin(coin) if coin else "ALL"
    now = time.monotonic()
    cached = _live_cache.get(cache_key, now)
    if cached is not None:
        return cached

    tasks: list[tuple[str, str, tuple[str, ...]]] = [
        (url, source, ()) for source, url in LIVE_RSS_FEEDS
    ]
    if coin:
        sym = normalize_coin(coin)
        query = COIN_NEWS_QUERIES.get(sym, f"{sym} crypto")
        tasks.append((_google_news_url(query), "Google News", (sym,)))
    else:
        tasks.append((_google_news_url("bitcoin OR ethereum OR crypto market"), "Google News", ()))

    collected: list[NewsItem] = []
    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        futures = [pool.submit(_fetch_rss_url, url, src, hints) for url, src, hints in tasks]
        cp_fut = pool.submit(_fetch_cryptopanic, coin) if settings.cryptopanic_api_key else None
        for fut in futures:
            try:
                collected.extend(fut.result())
            except Exception:  # noqa: BLE001
                pass
        if cp_fut is not None:
            try:
                collected.extend(cp_fut.result())
            except Exception:  # noqa: BLE001
                pass

    items = _deduplicate(collected)
    _live_cache.put(cache_key, items, now)
    return items


def _iso_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


def _fetch_historical_slice(coin: str, start_date: str, end_date: str) -> list[NewsItem]:
    key = (coin, start_date, end_date)
    now = time.monotonic()
    cached = _hist_cache.get(key, now)
    if cached is not None:
        return cached

    base_q = COIN_NEWS_QUERIES.get(coin, f"{coin} crypto")
    query = f"({base_q}) after:{start_date} before:{end_date}"
    items = _fetch_rss_url(_google_news_url(query), "Google News", hint_coins=(coin,))
    _hist_cache.put(key, items, now)
    return items


def fetch_news_for_window(
    coin: str,
    start_ms: int,
    end_ms: int,
    now_ms: int | None = None,
) -> list[NewsItem]:
    """Collect historical + live + canonical news items covering ``[start_ms, end_ms]``.

    Never returns items published after ``min(end_ms, now_ms)``.
    """
    sym = normalize_coin(coin)
    wall_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    cap_ms = min(int(end_ms), wall_ms)
    fetch_start_ms = int(start_ms) - VOLUME_BASELINE_MS

    collected: list[NewsItem] = []

    # 1) Canonical landmark events covering the window (instant, offline-safe).
    for ev in CANONICAL_CRYPTO_EVENTS:
        if fetch_start_ms <= ev.published_ms <= cap_ms:
            if sym in ev.coins or "MACRO" in ev.coins:
                collected.append(ev)

    # 2) Live RSS feeds whenever the window approaches current time (within last 14 days).
    if cap_ms >= wall_ms - 14 * DAY_MS:
        for item in fetch_live_headlines(sym):
            if fetch_start_ms <= item.published_ms <= cap_ms:
                collected.append(item)

    # 3) Date-sliced Google News RSS across the window (bounded to MAX_HIST_SLICES parallel slices).
    span_ms = max(DAY_MS, cap_ms - fetch_start_ms)
    n_slices = min(MAX_HIST_SLICES, max(1, int(math.ceil(span_ms / (45 * DAY_MS)))))
    slice_ms = span_ms / n_slices
    slices: list[tuple[str, str]] = []
    for k in range(n_slices):
        s_ms = int(fetch_start_ms + k * slice_ms)
        e_ms = int(min(cap_ms + DAY_MS, fetch_start_ms + (k + 1) * slice_ms + DAY_MS))
        s_str, e_str = _iso_date(s_ms), _iso_date(e_ms)
        if s_str < e_str:
            slices.append((s_str, e_str))

    if slices:
        with ThreadPoolExecutor(max_workers=min(6, len(slices))) as pool:
            futures = [pool.submit(_fetch_historical_slice, sym, s, e) for s, e in slices]
            for fut in futures:
                try:
                    for item in fut.result():
                        if fetch_start_ms <= item.published_ms <= cap_ms:
                            collected.append(item)
                except Exception:  # noqa: BLE001
                    pass

    return _deduplicate(collected)


# ── Relevance & zero-lookahead time-series alignment ─────────────────────────

def _relevance_weight(item: NewsItem, coin: str) -> float:
    if coin == "ALL":
        return 1.0
    if coin in item.coins:
        return 1.0
    if "MACRO" in item.coins:
        return 0.7
    return 0.0


def filter_relevant_items(items: Iterable[NewsItem], coin: str) -> list[NewsItem]:
    sym = normalize_coin(coin)
    out = [item for item in items if _relevance_weight(item, sym) > 0.0]
    out.sort(key=lambda x: x.published_ms)
    return out


def compute_news_metrics_at(
    items: list[NewsItem],
    ts_ms: int,
    coin: str,
) -> tuple[float, float, float]:
    """Compute ``(news_sentiment, news_volume, news_shock)`` at ``ts_ms`` with strict zero lookahead."""
    sym = normalize_coin(coin)
    if not items:
        return 0.0, 0.0, 0.0
    decay_k = math.log(2.0) / float(NEWS_HALF_LIFE_MS)
    w_start_24h = ts_ms - NEWS_WINDOW_MS
    w_start_7d = ts_ms - VOLUME_BASELINE_MS

    num = 0.0
    den = 0.0
    count_24h = 0
    count_7d = 0
    shock = 0.0

    for item in items:
        pub = item.published_ms
        if pub > ts_ms:
            break
        if pub < w_start_7d:
            continue
        rel = _relevance_weight(item, sym)
        if rel <= 0.0:
            continue
        count_7d += 1
        if pub >= w_start_24h:
            count_24h += 1
            age = ts_ms - pub
            w = rel * IMPACT_WEIGHTS.get(item.impact, 1.0) * math.exp(-decay_k * age)
            num += w * item.sentiment
            den += w
            if item.impact in ("high", "critical"):
                # Full shock strength for 6h, then linear decay to 0 at 24h.
                if age <= 6 * HOUR_MS:
                    decay = 1.0
                else:
                    decay = max(0.0, 1.0 - (age - 6 * HOUR_MS) / float(18 * HOUR_MS))
                eff = item.sentiment * decay * (1.0 if rel >= 1.0 else 0.85)
                if abs(eff) > abs(shock):
                    shock = eff

    sentiment = round(max(-100.0, min(100.0, num / den)), 2) if den > 1e-12 else 0.0
    baseline_daily = count_7d / 7.0
    if count_24h == 0:
        volume = 0.0
    elif baseline_daily > 0.25:
        volume = round(min(10.0, count_24h / baseline_daily), 2)
    else:
        volume = round(min(10.0, float(count_24h)), 2)
    return sentiment, volume, round(max(-100.0, min(100.0, shock)), 2)


def triggering_headline_at(
    items: list[NewsItem],
    ts_ms: int,
    coin: str,
    side: str,
) -> NewsItem | None:
    """Return the most adverse headline in ``(ts_ms - 24h, ts_ms]`` that drove a news shock exit."""
    sym = normalize_coin(coin)
    w_start = ts_ms - NEWS_WINDOW_MS
    best: NewsItem | None = None
    best_mag = 0.0
    for item in items:
        if item.published_ms > ts_ms:
            break
        if item.published_ms < w_start:
            continue
        if _relevance_weight(item, sym) <= 0.0:
            continue
        # Longs exit on negative shocks; shorts exit on positive shocks.
        if side == "long" and item.sentiment < 0:
            mag = abs(item.sentiment) * IMPACT_WEIGHTS.get(item.impact, 1.0)
            if mag > best_mag:
                best, best_mag = item, mag
        elif side == "short" and item.sentiment > 0:
            mag = abs(item.sentiment) * IMPACT_WEIGHTS.get(item.impact, 1.0)
            if mag > best_mag:
                best, best_mag = item, mag
    return best


def build_news_series(
    open_ms: np.ndarray,
    close_ms: np.ndarray,
    items: list[NewsItem],
    coin: str,
    now_ms: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[NewsItem]]:
    """Build strictly zero-lookahead ``(news_sentiment, news_volume, news_shock, notable_events)``.

    Candle ``i`` only ever sees items with ``published_ms <= min(close_ms[i], now_ms)``.
    Uses two-pointer sliding windows so even 50,000 candles evaluate in milliseconds.
    """
    n = len(open_ms)
    sentiment = np.zeros(n, dtype=np.float64)
    volume = np.zeros(n, dtype=np.float64)
    shock = np.zeros(n, dtype=np.float64)
    if n == 0:
        return sentiment, volume, shock, []

    sym = normalize_coin(coin)
    relevant = filter_relevant_items(items, sym)
    if now_ms is not None:
        relevant = [it for it in relevant if it.published_ms <= now_ms]
    if not relevant:
        return sentiment, volume, shock, []

    m = len(relevant)
    pub_arr = np.array([it.published_ms for it in relevant], dtype=np.int64)
    sent_arr = np.array([it.sentiment for it in relevant], dtype=np.float64)
    rel_arr = np.array([_relevance_weight(it, sym) for it in relevant], dtype=np.float64)
    imp_w_arr = np.array([IMPACT_WEIGHTS.get(it.impact, 1.0) for it in relevant], dtype=np.float64)
    is_shock_arr = np.array([it.impact in ("high", "critical") for it in relevant], dtype=bool)

    decay_k = math.log(2.0) / float(NEWS_HALF_LIFE_MS)
    left_7d = 0
    left_24h = 0
    right = 0

    for i in range(n):
        t = int(close_ms[i])
        if now_ms is not None and t > now_ms:
            t = int(now_ms)
        while right < m and pub_arr[right] <= t:
            right += 1
        cut_7d = t - VOLUME_BASELINE_MS
        while left_7d < right and pub_arr[left_7d] < cut_7d:
            left_7d += 1
        cut_24h = t - NEWS_WINDOW_MS
        while left_24h < right and pub_arr[left_24h] < cut_24h:
            left_24h += 1

        count_24h = right - left_24h
        if count_24h <= 0:
            continue

        ages = (t - pub_arr[left_24h:right]).astype(np.float64)
        weights = rel_arr[left_24h:right] * imp_w_arr[left_24h:right] * np.exp(-decay_k * ages)
        w_sum = float(weights.sum())
        if w_sum > 1e-12:
            sentiment[i] = max(-100.0, min(100.0, float((weights * sent_arr[left_24h:right]).sum()) / w_sum))

        count_7d = right - left_7d
        baseline_daily = count_7d / 7.0
        if baseline_daily > 0.25:
            volume[i] = min(10.0, count_24h / baseline_daily)
        else:
            volume[i] = min(10.0, float(count_24h))

        shock_mask = is_shock_arr[left_24h:right]
        if shock_mask.any():
            s_ages = ages[shock_mask]
            s_sents = sent_arr[left_24h:right][shock_mask]
            s_rels = rel_arr[left_24h:right][shock_mask]
            decays = np.where(
                s_ages <= 6 * HOUR_MS,
                1.0,
                np.maximum(0.0, 1.0 - (s_ages - 6 * HOUR_MS) / float(18 * HOUR_MS)),
            )
            eff = s_sents * decays * np.where(s_rels >= 1.0, 1.0, 0.85)
            idx_max = int(np.argmax(np.abs(eff)))
            shock[i] = max(-100.0, min(100.0, float(eff[idx_max])))

    # Select notable events inside the backtest window for UI timeline display.
    win_start = int(open_ms[0])
    win_end = int(close_ms[-1])
    in_window = [it for it in relevant if win_start <= it.published_ms <= win_end]
    notable = [it for it in in_window if it.impact in ("high", "critical")]
    if len(notable) < 15:
        extras = [it for it in in_window if it.impact == "medium" and abs(it.sentiment) >= 25.0]
        notable = sorted(notable + extras, key=lambda x: (-abs(x.sentiment), -x.published_ms))[:MAX_BACKTEST_EVENTS]
    else:
        notable = sorted(notable, key=lambda x: (-_IMPACT_RANK_VAL(x.impact), -abs(x.sentiment), -x.published_ms))[:MAX_BACKTEST_EVENTS]
    notable.sort(key=lambda x: x.published_ms, reverse=True)
    return np.round(sentiment, 2), np.round(volume, 2), np.round(shock, 2), notable


def _IMPACT_RANK_VAL(impact: str) -> int:
    return {"low": 0, "medium": 1, "high": 2, "critical": 3}.get(impact, 0)


def get_news_series(
    open_ms: np.ndarray,
    close_ms: np.ndarray,
    coin: str = "BTC",
    now_ms: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[NewsItem], list[NewsItem]]:
    """Fetch news for the window and return ``(sentiment, volume, shock, notable_events, all_items)``."""
    if len(open_ms) == 0:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty.copy(), empty.copy(), [], []
    fetch_end = max(int(close_ms[-1]), int(now_ms)) if now_ms is not None else int(close_ms[-1])
    items = fetch_news_for_window(coin, int(open_ms[0]), fetch_end, now_ms=now_ms)
    relevant = filter_relevant_items(items, coin)
    sent, vol, shock, notable = build_news_series(open_ms, close_ms, relevant, coin, now_ms=now_ms)
    return sent, vol, shock, notable, relevant


def sentiment_regime(score: float) -> str:
    if score >= 50:
        return "euphoria"
    if score >= 15:
        return "bullish"
    if score <= -50:
        return "panic"
    if score <= -15:
        return "bearish"
    return "neutral"


def get_live_news(
    coin: str | None = None,
    limit: int = 25,
    now_ms: int | None = None,
) -> dict:
    """Live crypto news pulse + scored headlines for ``GET /news/``."""
    wall_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    sym = normalize_coin(coin) if coin else None
    raw_items = fetch_live_headlines(sym)
    items = filter_relevant_items(raw_items, sym) if sym else sorted(raw_items, key=lambda x: x.published_ms)
    items = [it for it in items if it.published_ms <= wall_ms]

    sent_24h, vol_24h, shock_24h = compute_news_metrics_at(items, wall_ms, sym or "ALL")
    cutoff_24h = wall_ms - NEWS_WINDOW_MS
    recent_24h = [it for it in items if it.published_ms >= cutoff_24h]
    bullish = sum(1 for it in recent_24h if it.sentiment >= 15.0)
    bearish = sum(1 for it in recent_24h if it.sentiment <= -15.0)
    neutral = len(recent_24h) - bullish - bearish

    newest = sorted(items, key=lambda x: x.published_ms, reverse=True)[: max(1, min(int(limit), 100))]
    return {
        "coin": sym or "ALL",
        "updated_at": datetime.fromtimestamp(wall_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sentiment_24h": sent_24h,
        "shock_24h": shock_24h,
        "volume_24h": vol_24h,
        "regime": sentiment_regime(sent_24h),
        "headline_count_24h": len(recent_24h),
        "bullish_count": bullish,
        "bearish_count": bearish,
        "neutral_count": neutral,
        "headlines": [
            {
                "id": it.id,
                "timestamp": datetime.fromtimestamp(it.published_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "title": it.title,
                "source": it.source,
                "url": it.url,
                "coins": list(it.coins),
                "sentiment": it.sentiment,
                "impact": it.impact,
                "category": it.category,
            }
            for it in newest
        ],
    }
