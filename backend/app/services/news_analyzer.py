"""Deterministic crypto & macro news sentiment, impact, coin-tagging, and canonical landmark events.

Every headline is scored identically offline and online with zero external LLM dependencies:
- Multi-word financial/crypto phrases take precedence over single-word tokens.
- A negation window flips positive/negative phrases preceded by cues like ``denies``, ``rejects``,
  ``not``, ``fails``, ``halts`` (so ``SEC rejects Bitcoin ETF`` scores strongly negative).
- Coin detection tags coin-specific news (``BTC``, ``ETH``, ``SOL``, ``DOGE``, ``HYPE``, ``XMR``)
  and market-wide catalysts (``MACRO``).
- :data:`CANONICAL_CRYPTO_EVENTS` supplies verified landmark crypto/macro shocks (2018–2026) so
  multi-year historical backtests always have high-signal event coverage even where public RSS
  archives thin out.
"""
from __future__ import annotations

import hashlib
import html
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

NewsImpact = Literal["low", "medium", "high", "critical"]


@dataclass(frozen=True, slots=True)
class NewsItem:
    """One scored news item, aligned to UTC epoch milliseconds."""

    id: str
    title: str
    source: str
    url: str
    published_ms: int
    coins: tuple[str, ...]
    sentiment: float          # -100.0 .. +100.0
    impact: NewsImpact
    category: str


# ── Cleaning & tokenisation ──────────────────────────────────────────────────

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def clean_text(raw: str) -> str:
    """Strip HTML tags/entities and collapse whitespace."""
    if not raw:
        return ""
    text = html.unescape(_HTML_TAG_RE.sub(" ", str(raw)))
    return _WS_RE.sub(" ", text).strip()


def make_news_id(title: str, published_ms: int) -> str:
    day = int(published_ms) // 86_400_000
    norm = re.sub(r"[^a-z0-9]+", "", title.lower())[:64]
    return hashlib.sha1(f"{day}:{norm}".encode("utf-8")).hexdigest()[:12]


# ── Weighted crypto & macro sentiment lexicon ────────────────────────────────

# Multi-word phrases checked first (sorted longest-first at import time).
# Format: (phrase, sentiment_weight, impact_boost)
_PHRASES: tuple[tuple[str, float, str], ...] = (
    # Critical / High bearish shocks
    ("files for bankruptcy", -65.0, "critical"),
    ("chapter 11 bankruptcy", -65.0, "critical"),
    ("chapter 11", -60.0, "critical"),
    ("halts withdrawals", -62.0, "critical"),
    ("suspends withdrawals", -60.0, "critical"),
    ("pauses withdrawals", -55.0, "critical"),
    ("withdrawal freeze", -58.0, "critical"),
    ("freezes withdrawals", -58.0, "critical"),
    ("bank run", -58.0, "critical"),
    ("exchange collapse", -62.0, "critical"),
    ("loses peg", -58.0, "critical"),
    ("lost its peg", -58.0, "critical"),
    ("stablecoin depeg", -60.0, "critical"),
    ("depegs", -55.0, "critical"),
    ("sec sues", -48.0, "critical"),
    ("sec charges", -45.0, "high"),
    ("sec rejects", -50.0, "critical"),
    ("etf rejected", -52.0, "critical"),
    ("etf denied", -50.0, "critical"),
    ("etf delayed", -26.0, "high"),
    ("criminal charges", -44.0, "high"),
    ("money laundering", -38.0, "high"),
    ("ponzi scheme", -48.0, "high"),
    ("rug pull", -52.0, "high"),
    ("flash crash", -45.0, "high"),
    ("liquidation cascade", -42.0, "high"),
    ("mass liquidations", -40.0, "high"),
    ("billion liquidated", -42.0, "high"),
    ("million liquidated", -30.0, "high"),
    ("record outflow", -38.0, "high"),
    ("massive outflow", -36.0, "high"),
    ("heavy outflows", -32.0, "high"),
    ("etf outflows", -28.0, "high"),
    ("rate hike", -32.0, "high"),
    ("hotter than expected", -30.0, "high"),
    ("higher than expected inflation", -36.0, "high"),
    ("inflation surges", -34.0, "high"),
    ("trade war", -36.0, "high"),
    ("sweeping tariffs", -40.0, "critical"),
    ("tariff shock", -42.0, "critical"),
    ("new tariffs", -32.0, "high"),
    ("crypto ban", -52.0, "critical"),
    ("mining ban", -48.0, "critical"),
    ("network outage", -40.0, "high"),
    ("chain halt", -45.0, "critical"),
    ("block production halted", -45.0, "critical"),
    ("smart contract exploit", -50.0, "critical"),
    ("bridge hack", -52.0, "critical"),
    ("exchange hack", -55.0, "critical"),
    ("security breach", -44.0, "high"),
    ("private key compromise", -52.0, "critical"),
    ("funds drained", -54.0, "critical"),
    ("death spiral", -55.0, "critical"),
    ("sell-off", -28.0, "medium"),
    ("sell off", -28.0, "medium"),
    ("bear market", -24.0, "medium"),
    ("whale dump", -32.0, "high"),
    ("mt gox", -26.0, "high"),
    ("mt. gox", -26.0, "high"),
    ("yen carry", -34.0, "high"),
    ("recession fears", -30.0, "high"),
    ("delists", -30.0, "high"),
    # Critical / High bullish catalysts
    ("sec approves", 58.0, "critical"),
    ("etf approved", 60.0, "critical"),
    ("spot etf approved", 65.0, "critical"),
    ("spot bitcoin etf", 34.0, "high"),
    ("spot ethereum etf", 34.0, "high"),
    ("spot solana etf", 32.0, "high"),
    ("strategic bitcoin reserve", 62.0, "critical"),
    ("strategic reserve", 52.0, "critical"),
    ("rate cut", 36.0, "high"),
    ("fed cuts rates", 44.0, "critical"),
    ("dovish pivot", 36.0, "high"),
    ("inflation cools", 34.0, "high"),
    ("cooler than expected", 30.0, "high"),
    ("record inflow", 42.0, "high"),
    ("massive inflow", 38.0, "high"),
    ("etf inflows", 30.0, "high"),
    ("institutional adoption", 34.0, "high"),
    ("treasury allocation", 34.0, "high"),
    ("all-time high", 36.0, "high"),
    ("all time high", 36.0, "high"),
    ("new high", 26.0, "medium"),
    ("breaks above", 24.0, "medium"),
    ("short squeeze", 32.0, "high"),
    ("whale accumulation", 30.0, "high"),
    ("mainnet launch", 30.0, "high"),
    ("network upgrade", 24.0, "medium"),
    ("pro-crypto", 30.0, "high"),
    ("drops lawsuit", 42.0, "critical"),
    ("dismisses lawsuit", 42.0, "critical"),
    ("wins appeal", 44.0, "critical"),
    ("court victory", 42.0, "critical"),
    ("legal tender", 45.0, "critical"),
    ("stablecoin bill", 32.0, "high"),
    ("regulatory clarity", 30.0, "high"),
    ("bull run", 26.0, "medium"),
    ("bull market", 24.0, "medium"),
    ("token burn", 24.0, "medium"),
    ("buyback", 24.0, "medium"),
    ("partnership", 20.0, "medium"),
    ("integration", 18.0, "medium"),
)

# Single-word fallback weights: word -> (weight, impact_hint)
_WORDS: dict[str, tuple[float, str]] = {
    # Strongly bearish
    "bankruptcy": (-55.0, "critical"),
    "bankrupt": (-55.0, "critical"),
    "insolvent": (-55.0, "critical"),
    "insolvency": (-55.0, "critical"),
    "hack": (-48.0, "critical"),
    "hacked": (-50.0, "critical"),
    "exploit": (-46.0, "critical"),
    "exploited": (-48.0, "critical"),
    "drained": (-46.0, "critical"),
    "stolen": (-42.0, "high"),
    "depeg": (-52.0, "critical"),
    "collapse": (-46.0, "critical"),
    "collapsed": (-46.0, "critical"),
    "crash": (-38.0, "high"),
    "crashes": (-38.0, "high"),
    "crashed": (-38.0, "high"),
    "plunge": (-32.0, "high"),
    "plunges": (-32.0, "high"),
    "plunged": (-32.0, "high"),
    "tumbles": (-28.0, "medium"),
    "slumps": (-26.0, "medium"),
    "drops": (-20.0, "medium"),
    "falls": (-18.0, "low"),
    "dips": (-14.0, "low"),
    "sinks": (-26.0, "medium"),
    "dumps": (-28.0, "medium"),
    "dumping": (-28.0, "medium"),
    "liquidation": (-30.0, "high"),
    "liquidations": (-32.0, "high"),
    "liquidated": (-30.0, "high"),
    "lawsuit": (-34.0, "high"),
    "sued": (-34.0, "high"),
    "indicted": (-38.0, "high"),
    "arrested": (-36.0, "high"),
    "fraud": (-42.0, "high"),
    "scam": (-38.0, "high"),
    "crackdown": (-36.0, "high"),
    "ban": (-38.0, "high"),
    "banned": (-40.0, "high"),
    "sanctions": (-36.0, "high"),
    "tariff": (-28.0, "high"),
    "tariffs": (-32.0, "high"),
    "outflow": (-22.0, "medium"),
    "outflows": (-24.0, "medium"),
    "outage": (-32.0, "high"),
    "halted": (-32.0, "high"),
    "bearish": (-24.0, "medium"),
    "panic": (-34.0, "high"),
    "fear": (-20.0, "medium"),
    "warning": (-18.0, "low"),
    "risk": (-12.0, "low"),
    "hawkish": (-24.0, "medium"),
    "recession": (-30.0, "high"),
    "downgrade": (-24.0, "medium"),
    "delisting": (-28.0, "high"),
    "vulnerability": (-30.0, "high"),
    # Strongly bullish
    "approved": (38.0, "high"),
    "approves": (38.0, "high"),
    "approval": (34.0, "high"),
    "surge": (28.0, "medium"),
    "surges": (28.0, "medium"),
    "surged": (28.0, "medium"),
    "soars": (30.0, "medium"),
    "soared": (30.0, "medium"),
    "rallies": (26.0, "medium"),
    "rally": (26.0, "medium"),
    "breakout": (24.0, "medium"),
    "jumps": (22.0, "medium"),
    "climbs": (18.0, "low"),
    "gains": (18.0, "low"),
    "rebounds": (22.0, "medium"),
    "recovers": (20.0, "medium"),
    "bullish": (26.0, "medium"),
    "inflow": (24.0, "medium"),
    "inflows": (26.0, "medium"),
    "adoption": (24.0, "medium"),
    "milestone": (20.0, "medium"),
    "launch": (18.0, "medium"),
    "launches": (18.0, "medium"),
    "launched": (18.0, "medium"),
    "upgrade": (20.0, "medium"),
    "record": (16.0, "medium"),
    "dovish": (26.0, "medium"),
    "stimulus": (28.0, "high"),
    "listing": (22.0, "medium"),
    "listed": (22.0, "medium"),
    "accumulating": (24.0, "medium"),
    "accumulation": (24.0, "medium"),
    "victory": (30.0, "high"),
    "growth": (16.0, "low"),
    "booms": (24.0, "medium"),
    "optimism": (18.0, "low"),
}

# Negation cues in the 3 tokens preceding a match flip its polarity.
_NEGATIONS: frozenset[str] = frozenset({
    "not", "no", "never", "denies", "denied", "deny", "rejects", "rejected",
    "fails", "failed", "without", "avoids", "avoided", "cancels", "cancelled",
    "unlikely", "false", "fake", "debunks", "debunked", "dismisses", "halts",
})

_IMPACT_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_SORTED_PHRASES = sorted(_PHRASES, key=lambda item: -len(item[0]))


# ── Category & coin tagging ──────────────────────────────────────────────────

_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("exchange_insolvency", re.compile(r"\b(bankrupt\w*|insolven\w*|withdrawals?\s+(halt|freez|suspend|paus)\w*|chapter\s+11|bank\s+run|ftx|celsius|voyager|three\s+arrows|3ac|svb|depeg\w*)\b", re.I)),
    ("hack_exploit", re.compile(r"\b(hack\w*|exploit\w*|drained|stolen|breach|rug\s+pull|vulnerabilit\w*|compromis\w*|bybit|ronin|wormhole|euler)\b", re.I)),
    ("etf_institutional", re.compile(r"\b(etf\w*|blackrock|fidelity|grayscale|microstrategy|strategy\s+buys|institutional|inflow\w*|outflow\w*|treasury\s+allocation|strategic\s+.*reserve)\b", re.I)),
    ("regulation_sec", re.compile(r"\b(sec|cftc|lawsuit|regulat\w*|ban|banned|sanction\w*|congress|senate|bill|gensler|court|appeal|legal\s+tender|doj|crackdown|indict\w*)\b", re.I)),
    ("macro_fed", re.compile(r"\b(fed|fomc|powell|cpi|inflation|rate\s+(cut|hike)|tariff\w*|recession|treasury\s+yield|boj|yen\s+carry|gdp|payroll\w*|macro|trade\s+war)\b", re.I)),
    ("upgrade_launch", re.compile(r"\b(upgrade|mainnet|halving|merge|pectra|dencun|tge|airdrop|listing|listed|delist\w*|launch\w*|fork|outage|chain\s+halt)\b", re.I)),
    ("whale_flow", re.compile(r"\b(whale\w*|liquidat\w*|short\s+squeeze|mt\.?\s*gox|dormant|transfer\w*|accumulat\w*)\b", re.I)),
)

_COIN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("BTC", re.compile(r"\b(bitcoin|btc|satoshi|halving|microstrategy|mt\.?\s*gox)\b", re.I)),
    ("ETH", re.compile(r"\b(ethereum|eth|ether|vitalik|pectra|dencun|erc-?20|l2|rollup)\b", re.I)),
    ("SOL", re.compile(r"\b(solana|sol|jito|raydium|phantom\s+wallet|pump\.fun)\b", re.I)),
    ("DOGE", re.compile(r"\b(dogecoin|doge)\b", re.I)),
    ("HYPE", re.compile(r"\b(hyperliquid|hype|hyperevm)\b", re.I)),
    ("XMR", re.compile(r"\b(monero|xmr)\b", re.I)),
)

_MACRO_PATTERN = re.compile(
    r"\b(crypto|market|fed|fomc|powell|cpi|inflation|tariff\w*|recession|sec|cftc|"
    r"binance|coinbase|ftx|bybit|tether|usdt|usdc|stablecoin\w*|etf\w*|exchange\w*|"
    r"liquidat\w*|bank|svb|boj|yen|treasury|congress|senate|white\s+house|trump|macro|defi)\b",
    re.I,
)


def detect_category(text: str) -> str:
    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(text):
            return category
    return "general"


def detect_coins(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for symbol, pattern in _COIN_PATTERNS:
        if pattern.search(text):
            found.append(symbol)
    if _MACRO_PATTERN.search(text) or not found:
        found.append("MACRO")
    return tuple(found)


def _max_impact(a: NewsImpact, b: str) -> NewsImpact:
    b_norm: NewsImpact = b if b in _IMPACT_RANK else "low"  # type: ignore[assignment]
    return b_norm if _IMPACT_RANK[b_norm] > _IMPACT_RANK[a] else a


def analyze_headline(
    title: str,
    summary: str = "",
    source: str = "",
    url: str = "",
    published_ms: int = 0,
    hint_coins: tuple[str, ...] = (),
) -> NewsItem:
    """Score a headline (+ optional summary) into a deterministic :class:`NewsItem`."""
    clean_title = clean_text(title)
    clean_summary = clean_text(summary)[:400]
    # Title carries full weight; summary adds supporting context at 40% weight.
    score_title, impact_title = _score_text(clean_title)
    score_sum, impact_sum = _score_text(clean_summary) if clean_summary else (0.0, "low")

    raw_score = score_title + 0.4 * score_sum
    # Smoothly map unbounded raw score into [-100, +100].
    sentiment = round(100.0 * math.tanh(raw_score / 50.0), 1)

    impact: NewsImpact = _max_impact(impact_title, impact_sum)
    if abs(sentiment) >= 70.0:
        impact = _max_impact(impact, "high")
    elif abs(sentiment) >= 30.0:
        impact = _max_impact(impact, "medium")

    full_text = f"{clean_title} {clean_summary}".strip()
    category = detect_category(full_text)
    detected = list(detect_coins(full_text))
    for coin in hint_coins:
        c = coin.upper()
        if c not in detected:
            detected.append(c)
    coins = tuple(detected)

    return NewsItem(
        id=make_news_id(clean_title, published_ms),
        title=clean_title,
        source=clean_text(source) or "News",
        url=url.strip(),
        published_ms=int(published_ms),
        coins=coins,
        sentiment=sentiment,
        impact=impact,
        category=category,
    )


def _score_text(text: str) -> tuple[float, NewsImpact]:
    if not text:
        return 0.0, "low"
    lower = text.lower()
    total = 0.0
    impact: NewsImpact = "low"
    consumed_spans: list[tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(s < end and start < e for s, e in consumed_spans)

    # 1) Multi-word phrases first (longest match wins, prevents double-counting constituent words).
    for phrase, weight, imp in _SORTED_PHRASES:
        idx = lower.find(phrase)
        while idx != -1:
            end = idx + len(phrase)
            left_ok = idx == 0 or not lower[idx - 1].isalnum()
            right_ok = end == len(lower) or not lower[end].isalnum()
            if left_ok and right_ok and not overlaps(idx, end):
                prefix_tokens = _WORD_RE.findall(lower[max(0, idx - 32):idx])[-3:]
                # Phrases that ALREADY start with a negation/rejection verb ("sec rejects") are
                # not double-negated by themselves.
                phrase_first = phrase.split()[0]
                negated = phrase_first not in _NEGATIONS and any(tok in _NEGATIONS for tok in prefix_tokens)
                total += (-0.75 * weight) if negated else weight
                impact = _max_impact(impact, imp)
                consumed_spans.append((idx, end))
            idx = lower.find(phrase, idx + 1)

    # 2) Remaining individual words outside consumed phrase spans.
    matches = list(_WORD_RE.finditer(lower))
    tokens = [m.group(0) for m in matches]
    for pos, m in enumerate(matches):
        if overlaps(m.start(), m.end()):
            continue
        word = m.group(0)
        entry = _WORDS.get(word)
        if entry is None:
            continue
        weight, imp = entry
        prev_window = tokens[max(0, pos - 3):pos]
        negated = word not in _NEGATIONS and any(tok in _NEGATIONS for tok in prev_window)
        total += (-0.75 * weight) if negated else weight
        impact = _max_impact(impact, imp)

    return total, impact


# ── Curated landmark historical crypto & macro events (2018–2026) ────────────

def _ts(iso_utc: str) -> int:
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _landmark(
    iso_utc: str,
    title: str,
    source: str,
    coins: tuple[str, ...],
    sentiment: float,
    impact: NewsImpact,
    category: str,
) -> NewsItem:
    ms = _ts(iso_utc)
    return NewsItem(
        id=make_news_id(title, ms),
        title=title,
        source=source,
        url="",
        published_ms=ms,
        coins=coins,
        sentiment=float(sentiment),
        impact=impact,
        category=category,
    )


CANONICAL_CRYPTO_EVENTS: tuple[NewsItem, ...] = (
    _landmark("2020-03-12T10:30:00Z", "Global markets crash as WHO declares COVID-19 pandemic; crypto liquidations surge",
              "Historical Archive", ("BTC", "ETH", "MACRO"), -92.0, "critical", "macro_fed"),
    _landmark("2020-05-11T19:23:00Z", "Bitcoin completes 3rd halving as block reward drops to 6.25 BTC",
              "Historical Archive", ("BTC", "MACRO"), 58.0, "high", "upgrade_launch"),
    _landmark("2020-10-21T12:00:00Z", "PayPal launches crypto buying and payments for US users",
              "Historical Archive", ("BTC", "ETH", "MACRO"), 76.0, "critical", "etf_institutional"),
    _landmark("2021-02-08T12:45:00Z", "Tesla discloses $1.5 billion Bitcoin treasury purchase in SEC filing",
              "Historical Archive", ("BTC", "MACRO"), 86.0, "critical", "etf_institutional"),
    _landmark("2021-05-12T22:06:00Z", "Tesla suspends Bitcoin vehicle payments citing mining energy concerns",
              "Historical Archive", ("BTC", "MACRO"), -74.0, "critical", "etf_institutional"),
    _landmark("2021-05-19T06:00:00Z", "China reiterates crypto trading and mining crackdown; $8B liquidated across exchanges",
              "Historical Archive", ("BTC", "ETH", "SOL", "DOGE", "MACRO"), -90.0, "critical", "regulation_sec"),
    _landmark("2021-06-09T06:30:00Z", "El Salvador approves law making Bitcoin legal tender",
              "Historical Archive", ("BTC", "MACRO"), 74.0, "high", "regulation_sec"),
    _landmark("2021-10-19T13:30:00Z", "ProShares BITO debuts as first US Bitcoin futures ETF on NYSE",
              "Historical Archive", ("BTC", "MACRO"), 72.0, "high", "etf_institutional"),
    _landmark("2022-05-09T20:00:00Z", "TerraUSD (UST) loses dollar peg triggering LUNA death spiral across crypto",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), -94.0, "critical", "exchange_insolvency"),
    _landmark("2022-06-13T02:30:00Z", "Celsius Network halts all withdrawals and transfers citing extreme market conditions",
              "Historical Archive", ("BTC", "ETH", "MACRO"), -88.0, "critical", "exchange_insolvency"),
    _landmark("2022-07-02T00:00:00Z", "Three Arrows Capital files for Chapter 15 bankruptcy after massive credit contagion",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), -82.0, "critical", "exchange_insolvency"),
    _landmark("2022-09-15T06:42:00Z", "Ethereum successfully completes The Merge transition to Proof-of-Stake",
              "Historical Archive", ("ETH", "MACRO"), 68.0, "high", "upgrade_launch"),
    _landmark("2022-11-08T16:00:00Z", "FTX halts customer withdrawals amid liquidity crunch; Binance walks away from rescue",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), -96.0, "critical", "exchange_insolvency"),
    _landmark("2022-11-11T14:15:00Z", "FTX files for Chapter 11 bankruptcy protection as SBF resigns",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), -95.0, "critical", "exchange_insolvency"),
    _landmark("2023-03-10T16:45:00Z", "Silicon Valley Bank collapses; Circle discloses $3.3B exposure and USDC depegs",
              "Historical Archive", ("BTC", "ETH", "MACRO"), -86.0, "critical", "exchange_insolvency"),
    _landmark("2023-03-12T22:15:00Z", "US Treasury and Fed backstop SVB depositors; USDC restores dollar peg",
              "Historical Archive", ("BTC", "ETH", "MACRO"), 78.0, "critical", "macro_fed"),
    _landmark("2023-06-05T15:00:00Z", "SEC sues Binance and Coinbase over unregistered securities allegations",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), -78.0, "critical", "regulation_sec"),
    _landmark("2023-06-15T19:30:00Z", "BlackRock files application with SEC for Spot Bitcoin ETF",
              "Historical Archive", ("BTC", "MACRO"), 84.0, "critical", "etf_institutional"),
    _landmark("2023-08-29T14:15:00Z", "Grayscale wins landmark federal appeals court ruling against the SEC",
              "Historical Archive", ("BTC", "ETH", "MACRO"), 86.0, "critical", "regulation_sec"),
    _landmark("2024-01-10T21:00:00Z", "SEC formally approves 11 Spot Bitcoin ETFs for US exchange trading",
              "Historical Archive", ("BTC", "ETH", "MACRO"), 92.0, "critical", "etf_institutional"),
    _landmark("2024-04-20T00:09:00Z", "Bitcoin completes 4th halving cutting block subsidy to 3.125 BTC",
              "Historical Archive", ("BTC", "MACRO"), 56.0, "high", "upgrade_launch"),
    _landmark("2024-05-23T21:00:00Z", "SEC approves Spot Ethereum ETF 19b-4 filings across major issuers",
              "Historical Archive", ("ETH", "BTC", "MACRO"), 84.0, "critical", "etf_institutional"),
    _landmark("2024-07-05T04:00:00Z", "Mt. Gox trustee begins Bitcoin creditor repayments alongside German BTC sales",
              "Historical Archive", ("BTC", "MACRO"), -72.0, "high", "whale_flow"),
    _landmark("2024-08-05T05:00:00Z", "Bank of Japan yen carry trade unwind sparks global flash crash and crypto liquidations",
              "Historical Archive", ("BTC", "ETH", "SOL", "DOGE", "MACRO"), -88.0, "critical", "macro_fed"),
    _landmark("2024-09-18T18:00:00Z", "Federal Reserve delivers jumbo 50 bps rate cut kicking off easing cycle",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), 78.0, "critical", "macro_fed"),
    _landmark("2024-11-06T03:00:00Z", "Pro-crypto US election sweep sends Bitcoin and altcoins to new all-time highs",
              "Historical Archive", ("BTC", "ETH", "SOL", "DOGE", "MACRO"), 90.0, "critical", "regulation_sec"),
    _landmark("2024-11-29T07:30:00Z", "Hyperliquid launches HYPE token genesis airdrop with record DEX volume",
              "Historical Archive", ("HYPE", "MACRO"), 82.0, "critical", "upgrade_launch"),
    _landmark("2024-12-05T02:30:00Z", "Bitcoin breaks above $100,000 for the first time amid record ETF inflows",
              "Historical Archive", ("BTC", "MACRO"), 80.0, "high", "etf_institutional"),
    _landmark("2025-02-21T14:30:00Z", "Bybit suffers $1.4 billion Ethereum cold wallet hack in largest crypto exploit",
              "Historical Archive", ("ETH", "BTC", "MACRO"), -90.0, "critical", "hack_exploit"),
    _landmark("2025-03-06T23:45:00Z", "White House signs executive order establishing US Strategic Bitcoin Reserve",
              "Historical Archive", ("BTC", "MACRO"), 82.0, "critical", "etf_institutional"),
    _landmark("2025-04-02T20:00:00Z", "Sweeping US reciprocal tariffs shock global risk assets and crypto markets",
              "Historical Archive", ("BTC", "ETH", "SOL", "DOGE", "HYPE", "MACRO"), -84.0, "critical", "macro_fed"),
    _landmark("2025-05-19T22:00:00Z", "US Senate advances GENIUS Act stablecoin regulatory framework",
              "Historical Archive", ("BTC", "ETH", "SOL", "MACRO"), 70.0, "high", "regulation_sec"),
    _landmark("2025-07-14T10:00:00Z", "Bitcoin surpasses $120,000 on multi-billion institutional ETF inflows",
              "Historical Archive", ("BTC", "ETH", "MACRO"), 78.0, "high", "etf_institutional"),
    _landmark("2025-10-10T15:00:00Z", "Escalating US-China tariff threats trigger $19B crypto liquidation cascade",
              "Historical Archive", ("BTC", "ETH", "SOL", "DOGE", "HYPE", "MACRO"), -92.0, "critical", "macro_fed"),
)
