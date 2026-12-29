"""Unit tests for Engine v6 News Engine, zero-lookahead alignment, News Reactor & /news/ API."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import StrategyConfig, StrategyConfigInput, StrategyRule
from app.services import backtester, indicators as ind, news_fetcher
from app.services.backtester import run_backtest
from app.services.live_signals import evaluate_live_signal
from app.services.news_analyzer import CANONICAL_CRYPTO_EVENTS, NewsItem, analyze_headline


# ── Analyzer tests ───────────────────────────────────────────────────────────

def test_analyzer_scores_bullish_and_bearish_catalysts_accurately():
    bull = analyze_headline(
        "SEC approves 11 Spot Bitcoin ETFs amid record institutional inflows",
        source="The Block",
        published_ms=1_704_920_400_000,
    )
    assert bull.sentiment >= 60.0
    assert bull.impact == "critical"
    assert bull.category == "etf_institutional"
    assert "BTC" in bull.coins

    bear = analyze_headline(
        "Major crypto exchange halts withdrawals and files for Chapter 11 bankruptcy",
        source="CoinTelegraph",
        published_ms=1_668_176_100_000,
    )
    assert bear.sentiment <= -60.0
    assert bear.impact == "critical"
    assert bear.category == "exchange_insolvency"
    assert "MACRO" in bear.coins


def test_analyzer_handles_negation_window():
    denied = analyze_headline("SEC denies Bitcoin ETF approval", published_ms=1_700_000_000_000)
    approved = analyze_headline("SEC grants Bitcoin ETF approval", published_ms=1_700_000_000_000)
    assert approved.sentiment > 30.0
    assert denied.sentiment < 0.0

    # "denies hack" should flip away from bearish panic rather than scoring -70.
    denies_hack = analyze_headline("Exchange denies hack rumors", published_ms=1_700_000_000_000)
    actual_hack = analyze_headline("Exchange suffers major hack", published_ms=1_700_000_000_000)
    assert actual_hack.sentiment <= -50.0
    assert denies_hack.sentiment > actual_hack.sentiment


def test_analyzer_coin_detection_and_canonical_events():
    hype = analyze_headline("Hyperliquid launches HYPE mainnet upgrade", published_ms=1_732_865_400_000)
    assert "HYPE" in hype.coins
    sol = analyze_headline("Solana chain halt resolves after validator restart", published_ms=1_700_000_000_000)
    assert "SOL" in sol.coins and sol.sentiment < 0.0
    fed = analyze_headline("Federal Reserve delivers 50 bps rate cut", published_ms=1_726_682_400_000)
    assert "MACRO" in fed.coins and fed.sentiment > 20.0

    assert len(CANONICAL_CRYPTO_EVENTS) >= 25
    assert all(-100.0 <= ev.sentiment <= 100.0 for ev in CANONICAL_CRYPTO_EVENTS)


# ── RSS parsing & zero-lookahead alignment ───────────────────────────────────

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Crypto News</title>
  <item>
    <title>SEC approves Spot Bitcoin ETF - CoinDesk</title>
    <link>https://example.com/etf</link>
    <pubDate>Wed, 10 Jan 2024 21:00:00 GMT</pubDate>
  </item>
  <item>
    <title>Solana bridge exploit drains $120M in funds</title>
    <link>https://example.com/sol-hack</link>
    <pubDate>Thu, 11 Jan 2024 02:30:00 GMT</pubDate>
  </item>
</channel></rss>
"""


def test_parse_rss_xml_extracts_google_news_source_and_scores():
    items = news_fetcher.parse_rss_xml(SAMPLE_RSS, default_source="Google News")
    assert len(items) == 2
    assert items[0].title == "SEC approves Spot Bitcoin ETF"
    assert items[0].source == "CoinDesk"
    assert items[0].sentiment > 50.0
    assert items[1].sentiment < -50.0
    assert "SOL" in items[1].coins


def test_news_series_is_strictly_zero_lookahead_and_decays():
    """A headline published after candle k closes must NEVER appear on candle <= k."""
    ts = pd.date_range("2024-06-01", periods=40, freq="1h", tz="UTC")
    open_ms = (ts.astype("int64") // 1_000_000).to_numpy(dtype=np.int64)
    hour_ms = 3_600_000
    close_ms = open_ms + hour_ms

    # Shock prints 1 ms AFTER candle 4 closes (i.e. inside candle 5).
    shock_ms = int(close_ms[4]) + 1
    shock_item = NewsItem(
        id="shock-1",
        title="Exchange halts withdrawals after $500M exploit",
        source="TestWire",
        url="",
        published_ms=shock_ms,
        coins=("BTC", "MACRO"),
        sentiment=-90.0,
        impact="critical",
        category="hack_exploit",
    )

    sent, vol, shock, notable = news_fetcher.build_news_series(open_ms, close_ms, [shock_item], "BTC")

    # Candles 0..4 closed BEFORE shock_ms -> strictly 0 (ZERO LOOKAHEAD).
    assert np.all(sent[:5] == 0.0)
    assert np.all(vol[:5] == 0.0)
    assert np.all(shock[:5] == 0.0)

    # Candle 5 closes ~1h after shock_ms -> sees full shock!
    assert sent[5] == pytest.approx(-90.0)
    assert shock[5] == pytest.approx(-90.0)
    assert vol[5] > 0.0

    # After 24 hours (candle 30+), the 24h window expires back to 0.
    assert sent[31] == 0.0 and shock[31] == 0.0
    assert len(notable) == 1 and notable[0].id == "shock-1"

    # Capping with now_ms < shock_ms hides the future headline completely.
    sent_capped, _, shock_capped, _ = news_fetcher.build_news_series(
        open_ms, close_ms, [shock_item], "BTC", now_ms=int(close_ms[4]),
    )
    assert np.all(sent_capped == 0.0) and np.all(shock_capped == 0.0)


# ── Backtester News Reactor ──────────────────────────────────────────────────

def _flat_df(closes, news_sentiment, news_shock=None, news_volume=None, items=None):
    n = len(closes)
    df = pd.DataFrame({
        "timestamp": pd.date_range("2024-06-01", periods=n, freq="1h", tz="UTC"),
        "open": closes,
        "high": [c + 1.0 for c in closes],
        "low": [c - 1.0 for c in closes],
        "close": closes,
        "volume": [1000.0] * n,
        "news_sentiment": news_sentiment,
        "news_shock": news_shock if news_shock is not None else [0.0] * n,
        "news_volume": news_volume if news_volume is not None else [1.0] * n,
    })
    if items is not None:
        df.attrs["news_items"] = items
    return df


def test_news_guardrail_blocks_long_entries_when_sentiment_is_bearish():
    # Price > 90 is true on every bar, but news_sentiment < -30 blocks bars 0, 1, 2.
    df = _flat_df(
        [100.0] * 6,
        news_sentiment=[-60.0, -50.0, -40.0, 20.0, 20.0, 20.0],
    )
    cfg = StrategyConfig(
        buy_rules=[StrategyRule(indicator="price", comparator=">", value=90.0)],
        sell_rules=[],
        news_block_long_below=-30.0,
        exchange="binance",
    )
    (trade,) = run_backtest(df, cfg).result.trades
    # Entry delayed until bar 3 when sentiment turns >= -30.
    assert trade.entry_date == "2024-06-01T03:00:00Z"


def test_news_guardrail_blocks_short_entries_when_sentiment_is_bullish():
    df = _flat_df(
        [100.0] * 5,
        news_sentiment=[70.0, 60.0, -10.0, -10.0, -10.0],
    )
    cfg = StrategyConfig(
        direction="short",
        short_rules=[StrategyRule(indicator="price", comparator=">", value=90.0)],
        cover_rules=[],
        news_block_short_above=30.0,
        exchange="binance",
    )
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.side == "short"
    assert trade.entry_date == "2024-06-01T02:00:00Z"


def test_news_emergency_exit_closes_position_and_records_headline():
    ts = pd.date_range("2024-06-01", periods=5, freq="1h", tz="UTC")
    bar2_mid_ms = int(ts[2].value // 1_000_000) + 1_800_000
    hack = NewsItem(
        id="bybit-sim",
        title="Major exchange suffers $1.4B cold wallet exploit",
        source="The Block",
        url="",
        published_ms=bar2_mid_ms,
        coins=("BTC", "MACRO"),
        sentiment=-90.0,
        impact="critical",
        category="hack_exploit",
    )
    df = _flat_df(
        [100.0, 102.0, 96.0, 80.0, 75.0],
        news_sentiment=[10.0, 10.0, -40.0, -40.0, 0.0],
        news_shock=[0.0, 0.0, -90.0, -80.0, 0.0],
        items=[hack],
    )
    cfg = StrategyConfig(
        buy_rules=[StrategyRule(indicator="price", comparator=">", value=99.0)],
        sell_rules=[],
        news_emergency_exit_score=65.0,
        exchange="binance",
    )
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.entry_date == "2024-06-01T00:00:00Z"
    assert trade.exit_date == "2024-06-01T02:00:00Z"
    assert trade.exit_price == pytest.approx(96.0)
    assert trade.exit_reason == "news_shock"
    assert "cold wallet exploit" in (trade.exit_detail or "")
    assert "The Block" in (trade.exit_detail or "")


def test_news_emergency_exit_closes_short_on_bullish_shock():
    df = _flat_df(
        [100.0, 98.0, 105.0, 120.0],
        news_sentiment=[-10.0, -10.0, 20.0, 20.0],
        news_shock=[0.0, 0.0, 88.0, 70.0],
    )
    cfg = StrategyConfig(
        direction="short",
        short_rules=[StrategyRule(indicator="price", comparator="<", value=101.0)],
        cover_rules=[],
        news_emergency_exit_score=65.0,
        exchange="binance",
    )
    (trade,) = run_backtest(df, cfg).result.trades
    assert trade.side == "short"
    assert trade.exit_reason == "news_shock"
    assert trade.exit_date == "2024-06-01T02:00:00Z"


# ── Live bot parity ──────────────────────────────────────────────────────────

def test_live_signal_reacts_to_breaking_news_shock_even_on_idempotent_tick(monkeypatch):
    ts = pd.date_range("2024-06-01", periods=20, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * 20, "high": [101.0] * 20, "low": [99.0] * 20,
        "close": [100.0] * 20, "volume": [1000.0] * 20,
    })
    last_bar_ms = int(ts[-1].value // 1_000_000)
    # 30 minutes into the *next* forming candle — last closed candle is already_evaluated!
    now_ms = last_bar_ms + 3_600_000 + 1_800_000
    breaking = NewsItem(
        id="live-hack",
        title="Exchange halts withdrawals after critical exploit",
        source="CoinTelegraph",
        url="",
        published_ms=now_ms - 60_000,  # 1 minute ago (during the forming candle!)
        coins=("BTC", "MACRO"),
        sentiment=-92.0,
        impact="critical",
        category="hack_exploit",
    )
    monkeypatch.setattr(news_fetcher, "fetch_news_for_window", lambda *a, **kw: [breaking])

    cfg = StrategyConfig(
        buy_rules=[StrategyRule(indicator="price", comparator=">", value=50.0)],
        sell_rules=[],
        news_emergency_exit_score=60.0,
        timeframe="1h",
    )
    # Even though last_candle_ms == last_bar_ms (already evaluated), breaking shock closes NOW!
    dec = evaluate_live_signal(
        df, cfg, current_side="long", current_entry_price=100.0, current_watermark=100.0,
        last_candle_ms=last_bar_ms, live_price=99.5, now_ms=now_ms,
    )
    assert dec.action == "close_long"
    assert dec.reason == "news_shock"


def test_live_signal_blocks_entry_on_bearish_news_guard(monkeypatch):
    ts = pd.date_range("2024-06-01", periods=20, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "timestamp": ts,
        "open": [100.0] * 20, "high": [101.0] * 20, "low": [99.0] * 20,
        "close": [100.0] * 20, "volume": [1000.0] * 20,
    })
    last_bar_ms = int(ts[-1].value // 1_000_000)
    now_ms = last_bar_ms + 3_600_000
    bear_item = NewsItem(
        id="bear-1",
        title="SEC sues major exchange over securities violations",
        source="The Block",
        url="",
        published_ms=last_bar_ms + 1_000,
        coins=("BTC", "MACRO"),
        sentiment=-75.0,
        impact="critical",
        category="regulation_sec",
    )
    monkeypatch.setattr(news_fetcher, "fetch_news_for_window", lambda *a, **kw: [bear_item])

    cfg = StrategyConfig(
        buy_rules=[StrategyRule(indicator="price", comparator=">", value=50.0)],
        sell_rules=[],
        news_block_long_below=-25.0,
        timeframe="1h",
    )
    dec = evaluate_live_signal(
        df, cfg, current_side=None, current_entry_price=None, current_watermark=None,
        last_candle_ms=None, live_price=100.0, now_ms=now_ms,
    )
    assert dec.action == "hold"
    assert dec.reason == "news_guard_long"


# ── API integration (/news/ and /backtest/ with news) ────────────────────────

def test_news_endpoint_returns_live_summary_and_rejects_bad_coin(monkeypatch):
    now_ms = int(pd.Timestamp("2024-01-11T04:00:00Z").value // 1_000_000)
    items = news_fetcher.parse_rss_xml(SAMPLE_RSS, default_source="Google News")
    monkeypatch.setattr(news_fetcher, "fetch_live_headlines", lambda coin=None: items)
    monkeypatch.setattr(news_fetcher.time, "time", lambda: now_ms / 1000.0)

    client = TestClient(app)
    resp = client.get("/news/?coin=BTC&limit=10")
    assert resp.status_code == 200
    body = resp.json()
    assert body["coin"] == "BTC"
    assert body["sentiment_24h"] > 40.0
    assert body["regime"] in ("bullish", "euphoria")
    assert len(body["headlines"]) >= 1
    assert body["headlines"][0]["title"] == "SEC approves Spot Bitcoin ETF"

    bad = client.get("/news/?coin=DOESNOTEXIST")
    assert bad.status_code == 400


def test_backtest_endpoint_includes_news_series_and_events(fake_market, monkeypatch):
    # Fake market generates 400 hourly candles from 2024-01-01 (covers Jan 10 2024 Spot BTC ETF approval!).
    # Network is disabled by conftest, so canonical landmark events power the offline test cleanly.
    client = TestClient(app)
    cfg = StrategyConfigInput(
        buy_rules=[{"indicator": "price", "comparator": ">", "value": "ema_20"}],
        sell_rules=[{"indicator": "price", "comparator": "<", "value": "ema_20"}],
        news_block_long_below=-40.0,
        news_emergency_exit_score=70.0,
    ).model_dump()
    resp = client.post("/backtest/", json={"config": cfg})
    assert resp.status_code == 200
    body = resp.json()
    assert body["engine_version"] == 7
    assert "news_sentiment" in body["indicators"]
    assert "news_volume" in body["indicators"]
    assert "news_shock" in body["indicators"]
    assert len(body.get("news_events") or []) >= 1
    assert any("Spot Bitcoin ETF" in ev["title"] for ev in body["news_events"])


# ── Bounded caches (Milestone 4A) ────────────────────────────────────────────

def test_historical_slice_cache_is_bounded_and_purges_expired(monkeypatch):
    """Regression: slices are keyed by date window, so a long-running server kept every window it
    ever saw (expired entries were never removed) and the cache grew without bound."""
    clock = {"now": 1000.0}
    fetched: list[str] = []
    monkeypatch.setattr(news_fetcher.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(news_fetcher, "_fetch_rss_url",
                        lambda url, src, hint_coins=(): fetched.append(url) or [])
    cap = news_fetcher.MAX_HIST_CACHE_ENTRIES
    for day in range(cap + 50):
        news_fetcher._fetch_historical_slice("BTC", f"d{day:05d}", f"d{day + 1:05d}")
    assert len(news_fetcher._hist_cache) == cap                     # LRU cap holds

    clock["now"] += news_fetcher.HIST_CACHE_TTL_SEC + 1            # everything is now stale
    news_fetcher._fetch_historical_slice("BTC", "fresh", "fresh2")
    assert len(news_fetcher._hist_cache) == 1                       # expired entries purged


def test_historical_slice_cache_still_serves_fresh_hits(monkeypatch):
    clock = {"now": 50.0}
    calls: list[str] = []
    monkeypatch.setattr(news_fetcher.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(news_fetcher, "_fetch_rss_url",
                        lambda url, src, hint_coins=(): calls.append(url) or [])
    news_fetcher._fetch_historical_slice("ETH", "2024-01-01", "2024-02-01")
    clock["now"] += news_fetcher.HIST_CACHE_TTL_SEC - 1
    news_fetcher._fetch_historical_slice("ETH", "2024-01-01", "2024-02-01")
    assert len(calls) == 1                                          # an empty result is cached too
    clock["now"] += 2
    news_fetcher._fetch_historical_slice("ETH", "2024-01-01", "2024-02-01")
    assert len(calls) == 2                                          # ...until it expires
