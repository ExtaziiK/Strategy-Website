"""Execution brokers: simulated (paper) and real Hyperliquid BTC perpetual trading.

Both brokers speak the same :class:`ExecutionBroker` interface, so :mod:`app.services.bot_runner`
contains no ``if mode == "paper"`` branches around order placement.

- :class:`PaperBroker` fills at the live Hyperliquid mark price with Hyperliquid's 0.035% taker fee
  and the exact isolated-margin accounting of :mod:`app.services.backtester`, so a paper run is
  comparable with the backtest it came from.
- :class:`HyperliquidBroker` signs real orders with an **API agent wallet** (trade-only; it can
  never withdraw). Isolated margin only, a hard notional cap, Hyperliquid's BTC lot precision and
  its $10 minimum notional are all enforced *before* an order is submitted.

The private key is never logged, never formatted into an exception and never returned: every error
message leaving this module goes through :meth:`HyperliquidBroker._safe` first.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Literal

import httpx
from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants

from app.coins import format_price_usd, get_coin_spec, normalize_coin
from app.config import settings
from app.models import MAX_LEVERAGE
from app.services.backtester import EXCHANGE_FEES, _liquidation_price

log = logging.getLogger(__name__)

BTC = "BTC"
# Single-sourced from the backtester and the API models, so a live bot can never price, cap or
# liquidate a position differently from the backtest it was created from.
TAKER_FEE_RATE = EXCHANGE_FEES["hyperliquid"]   # 0.035% taker
MAX_BOT_LEVERAGE = MAX_LEVERAGE                 # 20x hard cap
MIN_NOTIONAL_USD = 10.0          # Hyperliquid rejects smaller orders outright
DEFAULT_SZ_DECIMALS = 5          # BTC lot precision when info.meta() is unavailable
BINANCE_FUTURES_BASE_URL = "https://fapi.binance.com"

NETWORK_URLS = {
    "testnet": constants.TESTNET_API_URL,
    "mainnet": constants.MAINNET_API_URL,
}

# Transient upstream failures (e.g. Hyperliquid testnet 502/503 nginx restarts) are retried
# automatically ONLY on idempotent reads and SDK client init — never on order placement.
HL_TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})
HL_RETRY_DELAYS: tuple[float, ...] = (0.3, 0.8)
# ``userAbstraction`` answers (lower-cased) whose free collateral lives in spot USDC.
UNIFIED_ACCOUNT_MODES = frozenset({"unifiedaccount", "portfoliomargin"})
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_STATUS_LABELS = {
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


def _extract_http_status(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int) and 400 <= code <= 599:
        return code
    if exc.args and isinstance(exc.args[0], int) and 400 <= exc.args[0] <= 599:
        return exc.args[0]
    resp = getattr(exc, "response", None)
    r_code = getattr(resp, "status_code", None)
    if isinstance(r_code, int) and 400 <= r_code <= 599:
        return r_code
    return None


def _is_transient_hl_error(exc: BaseException) -> bool:
    status = _extract_http_status(exc)
    if status in HL_TRANSIENT_STATUSES:
        return True
    name = type(exc).__name__.lower()
    return any(tok in name for tok in ("timeout", "connection", "transport", "servererror"))


def _format_exc(exc: BaseException) -> str:
    """Concise, HTML-free error description for UI banners and bot logs."""
    status = _extract_http_status(exc)
    raw = str(exc)
    if status in HL_TRANSIENT_STATUSES:
        m = _HTML_TITLE_RE.search(raw)
        reason = _WS_RE.sub(" ", m.group(1)).strip() if m else _STATUS_LABELS.get(status, f"HTTP {status}")
        if not reason.startswith(str(status)):
            reason = f"{status} {reason}"
        return f"HTTP {reason} (Hyperliquid upstream temporarily unavailable — retry shortly)"
    if "<html" in raw.lower() or "</body>" in raw.lower():
        m = _HTML_TITLE_RE.search(raw)
        cleaned = m.group(1) if m else _HTML_TAG_RE.sub(" ", raw)
        cleaned = _WS_RE.sub(" ", cleaned).strip()
        return f"{type(exc).__name__}: {cleaned[:200]}"
    return f"{type(exc).__name__}: {raw}"

Side = Literal["long", "short"]


class BrokerError(RuntimeError):
    """The venue could not be reached or answered with something unusable."""


class BrokerOrderError(BrokerError):
    """An order was rejected, or could not be placed safely."""


# ── Snapshots & results ──────────────────────────────────────────────────────

@dataclass
class PositionSnapshot:
    """One open BTC perpetual position."""

    side: Side
    size_btc: float
    entry_price: float
    unrealized_pnl_usd: float = 0.0
    leverage: float = 1.0
    liquidation_price: float | None = None
    margin_usd: float = 0.0        # isolated collateral (paper bots track it exactly)
    entry_fee_usd: float = 0.0     # already paid out of the margin


@dataclass
class AccountSnapshot:
    """Account state as the venue reports it."""

    network: str
    account_value_usd: float
    withdrawable_usd: float
    btc_mid_price: float
    position: PositionSnapshot | None = None
    coin: str = BTC


@dataclass
class OrderExecutionResult:
    """One executed order, as recorded in ``bot_orders``."""

    action: Literal["open", "close"]
    side: Side
    size_btc: float
    avg_price: float
    notional_usd: float
    fee_usd: float
    realized_pnl_usd: float = 0.0
    order_ref: str | None = None
    status: str = "filled"
    # Free cash balance after a paper fill; None for live brokers (the venue owns the ledger).
    cash_usd: float | None = None
    # Non-fatal problems (a rejected native SL/TP, an uncancellable trigger): the entry still
    # filled, so it must still be recorded.
    warnings: list[str] = field(default_factory=list)


# ── Public market price ──────────────────────────────────────────────────────

_http_client: httpx.Client | None = None
_http_lock = threading.Lock()


def _http() -> httpx.Client:
    global _http_client
    if _http_client is None:
        with _http_lock:
            if _http_client is None:
                _http_client = httpx.Client(
                    timeout=httpx.Timeout(10.0, connect=5.0),
                    headers={"User-Agent": "btc-backtester-bot/1.0"},
                )
    return _http_client


def close() -> None:
    """Release the shared HTTP client (re-created on next use)."""
    global _http_client
    with _http_lock:
        if _http_client is not None:
            _http_client.close()
            _http_client = None


def get_coin_mid_price(coin: str = BTC, network: str = "mainnet") -> float:
    """Live mark price for ``coin`` from Hyperliquid's public ``/info``, falling back to Binance.

    Paper bots price off the real (mainnet) market even when the operator is testing, because a
    simulation is only useful against prices that actually printed.
    """
    spec = get_coin_spec(coin)
    url = NETWORK_URLS.get(network, constants.MAINNET_API_URL)
    try:
        resp = _http().post(f"{url}/info", json={"type": "allMids"})
        resp.raise_for_status()
        price = float(resp.json()[spec.hl_coin])
        if price > 0:
            return price
        raise ValueError(f"allMids returned a non-positive {spec.symbol} price")
    except Exception as exc:  # noqa: BLE001 - any failure falls through to Binance
        log.warning("Hyperliquid allMids unavailable for %s (%s); falling back to Binance",
                    spec.symbol, exc)
    try:
        if spec.binance_spot_symbol:
            resp = _http().get(
                f"{settings.binance_base_url.rstrip('/')}/api/v3/ticker/price",
                params={"symbol": spec.binance_spot_symbol},
            )
        elif spec.binance_futures_symbol:
            resp = _http().get(
                f"{BINANCE_FUTURES_BASE_URL}/fapi/v1/ticker/price",
                params={"symbol": spec.binance_futures_symbol},
            )
        else:
            raise ValueError(f"No Binance fallback ticker for {spec.symbol}")
        resp.raise_for_status()
        price = float(resp.json()["price"])
        if price > 0:
            return price
        raise ValueError(f"Binance returned a non-positive {spec.symbol} price")
    except Exception as exc:  # noqa: BLE001
        raise BrokerError(f"Could not fetch a live {spec.symbol} price: {exc}") from exc


def get_btc_mid_price(network: str = "mainnet") -> float:
    """Live BTC mark price. Kept as a backward-compatible wrapper around :func:`get_coin_mid_price`."""
    return get_coin_mid_price(BTC, network)


# ── Shared sizing rules ──────────────────────────────────────────────────────

def capped_leverage(leverage: float) -> float:
    """Isolated leverage actually used: at least 1x, never above the bot's hard cap."""
    try:
        value = float(leverage)
    except (TypeError, ValueError):
        return 1.0
    return min(max(value, 1.0), MAX_BOT_LEVERAGE)


def target_notional(margin_usd: float, leverage: float, max_position_usd: float) -> float:
    """Notional for a new position, capped by ``max_position_usd``."""
    notional = max(0.0, float(margin_usd)) * capped_leverage(leverage)
    if max_position_usd and max_position_usd > 0:
        notional = min(notional, float(max_position_usd))
    return notional


def order_size_btc(notional_usd: float, price: float, sz_decimals: int) -> float:
    """Lot-rounded BTC size, validated against Hyperliquid's $10 minimum notional."""
    if not price > 0:
        raise BrokerOrderError("No live BTC price available to size the order")
    size = round(notional_usd / price, sz_decimals)
    if size <= 0 or size * price < MIN_NOTIONAL_USD:
        raise BrokerOrderError(
            f"Order notional ${size * price:,.2f} is below Hyperliquid's "
            f"${MIN_NOTIONAL_USD:,.0f} minimum — raise the bot's capital or its position cap"
        )
    return size


@dataclass
class PartialClosePlan:
    """How a partial take profit can actually be executed on a venue with a lot size and minimum.

    ``size_btc`` is the lot-rounded slice to close (the whole position when ``full_close``);
    ``note`` explains any departure from the configured fraction, for the order row and the event.
    """

    size_btc: float
    full_close: bool
    note: str | None = None


def plan_partial_close(position_size: float, fraction: float, price: float,
                       sz_decimals: int) -> PartialClosePlan:
    """Lot-rounded slice for scaling ``fraction`` of a position out at ``price``.

    Both legs have to clear Hyperliquid's ``MIN_NOTIONAL_USD``. A slice that rounds below the
    minimum is raised to the smallest legal slice (closing more than configured only ever
    *reduces* risk). When the runner that would remain cannot clear the minimum, the position is
    closed in full instead of leaving an unmanageable sliver.
    """
    size = float(position_size)
    step = 10.0 ** -int(sz_decimals)
    if not (size > 0 and price > 0):
        return PartialClosePlan(size_btc=size, full_close=True,
                                note="no live price to size the partial take profit")
    slice_size = round(size * min(max(float(fraction), 0.0), 1.0), sz_decimals)
    note = None
    if slice_size * price < MIN_NOTIONAL_USD:
        # The smallest lot-rounded size worth at least the venue minimum.
        min_slice = round(math.ceil(MIN_NOTIONAL_USD / price / step - 1e-9) * step, sz_decimals)
        if min_slice > slice_size:
            note = (f"the {fraction * 100:g}% slice (${slice_size * price:,.2f}) is below "
                    f"Hyperliquid's ${MIN_NOTIONAL_USD:,.0f} minimum; closing the minimum "
                    f"legal size instead")
            slice_size = min_slice
    remaining = round(size - slice_size, sz_decimals)
    if remaining <= 0 or remaining * price < MIN_NOTIONAL_USD:
        reason = (f"the runner left after the partial (${max(remaining, 0.0) * price:,.2f}) would "
                  f"be below Hyperliquid's ${MIN_NOTIONAL_USD:,.0f} minimum; closing 100% instead")
        return PartialClosePlan(size_btc=size, full_close=True, note=reason)
    return PartialClosePlan(size_btc=slice_size, full_close=False, note=note)


def liquidation_price(side: str, entry_price: float, leverage: float) -> float | None:
    """Isolated liquidation level, or None at 1x. Delegates to the backtester's formula."""
    if not entry_price > 0:
        return None
    return _liquidation_price(side, entry_price, leverage)


def signed_pnl(side: str, entry_price: float, exit_price: float, size_btc: float) -> float:
    """Unrealised/realised P&L of ``size_btc`` units; a short earns what a long loses."""
    if side == "long":
        return size_btc * (exit_price - entry_price)
    return size_btc * (entry_price - exit_price)


# ── Broker interface ─────────────────────────────────────────────────────────

class ExecutionBroker:
    """What the bot runner needs from a venue. Subclasses must be safe to construct per tick."""

    mode: str = "paper"
    coin: str = BTC
    # Position this broker knows about locally after an order. Paper brokers own their ledger and
    # fill this in; live brokers leave it None, because only the venue can answer authoritatively.
    position: PositionSnapshot | None = None

    def get_account_snapshot(self) -> AccountSnapshot:
        raise NotImplementedError

    def get_sz_decimals(self) -> int:
        return get_coin_spec(self.coin).default_sz_decimals

    def get_btc_sz_decimals(self) -> int:
        return self.get_sz_decimals()

    def open_position(
        self,
        side: Side,
        margin_usd: float,
        leverage: float,
        max_position_usd: float,
        slippage_pct: float,
        sl_price: float | None = None,
        tp_price: float | None = None,
        sl_pct: float | None = None,
        tp_pct: float | None = None,
    ) -> OrderExecutionResult:
        """Open ``side``.

        ``sl_price``/``tp_price`` are pre-computed levels (priced off the mid at decision time).
        ``sl_pct``/``tp_pct`` are the strategy's percentages: a broker that learns its real average
        fill price re-anchors the protective levels to it, so a slipped entry still risks exactly
        the configured percentage. They are optional, and the explicit prices remain the fallback.
        """
        raise NotImplementedError

    def close_position(
        self, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        raise NotImplementedError

    def reduce_position(
        self, size_btc: float, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        """Reduce-only market close of ``size_btc`` of the open position (a partial take profit).

        ``size_btc`` must already be lot-rounded and leave a runner (see
        :func:`plan_partial_close`). The result is an ``action="close"`` of that slice; the
        position keeps its entry price, leverage and liquidation level.
        """
        raise NotImplementedError

    def sync_stop_loss(
        self, side: Side, size_btc: float, trigger_px: float | None,
        tp_price: float | None = None,
    ) -> list[str]:
        """Move the venue-side stop loss of an open position to ``trigger_px``.

        A simulated broker has no resting orders to move (the runner re-checks every level on each
        tick anyway), so the default is a no-op. Returns non-fatal warnings.
        """
        return []


# ── Paper broker ─────────────────────────────────────────────────────────────

class PaperBroker(ExecutionBroker):
    """Simulated live trading against real prices.

    State is owned by the bot store, not by this object: it is constructed per tick from the bot's
    persisted cash balance and position, and the caller writes :attr:`cash_usd` and the new
    position back. Accounting mirrors ``backtester._Position``: ``cash`` is the free balance,
    ``margin`` is the isolated collateral committed to the position, and the position's
    mark-to-market value can never fall below zero.
    """

    mode = "paper"

    def __init__(
        self,
        cash_usd: float,
        position: PositionSnapshot | None = None,
        price_fn=None,
        fee_rate: float = TAKER_FEE_RATE,
        coin: str = BTC,
    ):
        self.coin = normalize_coin(coin)
        self.cash_usd = float(cash_usd)
        self.position = position
        self.fee_rate = fee_rate
        if price_fn is not None:
            self._price_fn = price_fn
        elif self.coin == BTC:
            self._price_fn = lambda: get_btc_mid_price("mainnet")
        else:
            self._price_fn = lambda: get_coin_mid_price(self.coin, "mainnet")

    # -- helpers ----------------------------------------------------------
    def mid_price(self) -> float:
        return float(self._price_fn())

    def btc_mid_price(self) -> float:
        return self.mid_price()

    def position_value(self, price: float) -> float:
        """Collateral plus P&L of the open position, floored at zero (isolated margin)."""
        if self.position is None:
            return 0.0
        basis = self.position.margin_usd - self.position.entry_fee_usd
        return max(0.0, basis + signed_pnl(
            self.position.side, self.position.entry_price, price, self.position.size_btc,
        ))

    def get_account_snapshot(self) -> AccountSnapshot:
        price = self.btc_mid_price()
        position = self.position
        if position is not None:
            position = PositionSnapshot(
                side=position.side,
                size_btc=position.size_btc,
                entry_price=position.entry_price,
                unrealized_pnl_usd=round(signed_pnl(
                    position.side, position.entry_price, price, position.size_btc), 2),
                leverage=position.leverage,
                liquidation_price=position.liquidation_price,
                margin_usd=position.margin_usd,
                entry_fee_usd=position.entry_fee_usd,
            )
        return AccountSnapshot(
            network="paper",
            account_value_usd=round(self.cash_usd + self.position_value(price), 2),
            withdrawable_usd=round(self.cash_usd, 2),
            btc_mid_price=price,
            position=position,
            coin=self.coin,
        )

    # -- orders -----------------------------------------------------------
    def open_position(
        self,
        side: Side,
        margin_usd: float,
        leverage: float,
        max_position_usd: float,
        slippage_pct: float,
        sl_price: float | None = None,
        tp_price: float | None = None,
        sl_pct: float | None = None,
        tp_pct: float | None = None,
    ) -> OrderExecutionResult:
        # A paper fill is the mid price itself, so there is nothing to re-anchor: ``sl_pct`` and
        # ``tp_pct`` are accepted only to keep the interface uniform.
        if self.position is not None:
            raise BrokerOrderError("A paper position is already open")
        price = self.btc_mid_price()
        margin = min(max(0.0, float(margin_usd)), self.cash_usd)
        if not margin > 0:
            raise BrokerOrderError("No paper balance left to open a position")
        lev = capped_leverage(leverage)
        notional = target_notional(margin, lev, max_position_usd)
        size = order_size_btc(notional, price, self.get_btc_sz_decimals())
        # The cap may have shrunk the notional, so only the collateral it actually needs is held.
        filled_notional = size * price
        margin = min(margin, filled_notional / lev)
        entry_fee = filled_notional * self.fee_rate
        self.cash_usd -= margin
        self.position = PositionSnapshot(
            side=side,
            size_btc=size,
            entry_price=price,
            leverage=lev,
            liquidation_price=liquidation_price(side, price, lev),
            margin_usd=margin,
            entry_fee_usd=entry_fee,
        )
        return OrderExecutionResult(
            action="open",
            side=side,
            size_btc=size,
            avg_price=price,
            notional_usd=round(filled_notional, 2),
            fee_usd=round(entry_fee, 4),
            order_ref=None,
            cash_usd=round(self.cash_usd, 2),
        )

    def close_position(
        self, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        pos = self.position or position
        if pos is None:
            return OrderExecutionResult(
                action="close", side="long", size_btc=0.0, avg_price=0.0,
                notional_usd=0.0, fee_usd=0.0, status="no_position",
                cash_usd=round(self.cash_usd, 2),
            )
        price = self.btc_mid_price()
        exit_fee = pos.size_btc * price * self.fee_rate
        basis = pos.margin_usd - pos.entry_fee_usd
        proceeds = max(0.0, basis + signed_pnl(pos.side, pos.entry_price, price, pos.size_btc) - exit_fee)
        self.cash_usd += proceeds
        self.position = None
        return OrderExecutionResult(
            action="close",
            side=pos.side,
            size_btc=pos.size_btc,
            avg_price=price,
            notional_usd=round(pos.size_btc * price, 2),
            fee_usd=round(exit_fee, 4),
            realized_pnl_usd=round(proceeds - pos.margin_usd, 2),
            cash_usd=round(self.cash_usd, 2),
        )

    def reduce_position(
        self, size_btc: float, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        """Close ``size_btc`` of the position at the mid, mirroring ``backtester.partial_close``.

        The slice takes its pro-rata share of the margin and of the entry fee already paid and pays
        its own exit fee; the runner keeps the rest of both, plus the entry price, the leverage and
        the liquidation level. The realised P&L is therefore fee-inclusive, like a full close.
        """
        pos = self.position or position
        if pos is None:
            return OrderExecutionResult(
                action="close", side="long", size_btc=0.0, avg_price=0.0,
                notional_usd=0.0, fee_usd=0.0, status="no_position",
                cash_usd=round(self.cash_usd, 2),
            )
        size = min(max(float(size_btc), 0.0), pos.size_btc)
        if not 0 < size < pos.size_btc:
            raise BrokerOrderError("A partial close must leave part of the paper position open")
        price = self.btc_mid_price()
        frac = size / pos.size_btc
        margin = pos.margin_usd * frac
        entry_fee = pos.entry_fee_usd * frac
        exit_fee = size * price * self.fee_rate
        proceeds = max(0.0, margin - entry_fee + signed_pnl(pos.side, pos.entry_price, price, size)
                       - exit_fee)
        self.cash_usd += proceeds
        self.position = PositionSnapshot(
            side=pos.side,
            size_btc=pos.size_btc - size,
            entry_price=pos.entry_price,
            leverage=pos.leverage,
            liquidation_price=pos.liquidation_price,
            margin_usd=pos.margin_usd - margin,
            entry_fee_usd=pos.entry_fee_usd - entry_fee,
        )
        return OrderExecutionResult(
            action="close",
            side=pos.side,
            size_btc=size,
            avg_price=price,
            notional_usd=round(size * price, 2),
            fee_usd=round(exit_fee, 4),
            realized_pnl_usd=round(proceeds - margin, 2),
            cash_usd=round(self.cash_usd, 2),
        )


# ── Hyperliquid broker ───────────────────────────────────────────────────────

class HyperliquidBroker(ExecutionBroker):
    """Real orders on a Hyperliquid perpetual (BTC, ETH, SOL, DOGE, HYPE, XMR), signed by an API agent wallet."""

    def __init__(
        self,
        network: Literal["testnet", "mainnet"],
        account_address: str,
        api_private_key: str,
        sync_native_sl_tp: bool = True,
        coin: str = BTC,
    ):
        if network not in NETWORK_URLS:
            raise BrokerError(f"Unknown Hyperliquid network '{network}'")
        self.mode = network
        self.network = network
        self.coin = normalize_coin(coin)
        self.base_url = NETWORK_URLS[network]
        self.account_address = account_address
        self.sync_native_sl_tp = sync_native_sl_tp
        self._private_key = api_private_key
        self._info: Info | None = None
        self._exchange: Exchange | None = None
        self._sz_decimals: int | None = None
        self._max_leverage: float | None = None
        self._is_unified: bool | None = None

    # -- plumbing ---------------------------------------------------------
    def _safe(self, exc: BaseException) -> str:
        """Clean error text with HTML stripped and any trace of the private key removed."""
        text = _format_exc(exc)
        for secret in (self._private_key, self._private_key.removeprefix("0x")):
            if secret:
                text = text.replace(secret, "<redacted>")
        return text

    def _retry_read(self, fn, *args, **kwargs):
        """Run an idempotent read/init call with brief backoff on transient 5xx/429/network errors."""
        last_exc: BaseException | None = None
        for attempt in range(len(HL_RETRY_DELAYS) + 1):
            try:
                return fn(*args, **kwargs)
            except BrokerError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < len(HL_RETRY_DELAYS) and _is_transient_hl_error(exc):
                    delay = HL_RETRY_DELAYS[attempt]
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def info(self) -> Info:
        """Read-only API client (``skip_ws=True``: a bot polls, it does not subscribe)."""
        if self._info is None:
            try:
                self._info = self._retry_read(Info, self.base_url, skip_ws=True)
            except Exception as exc:
                raise BrokerError(
                    f"Could not reach Hyperliquid {self.network}: {self._safe(exc)}"
                ) from None
        return self._info

    def exchange(self) -> Exchange:
        """Signing client. Built lazily so read-only calls never touch the key."""
        if self._exchange is None:
            try:
                wallet = Account.from_key(self._private_key)
                self._exchange = self._retry_read(
                    Exchange, wallet, self.base_url, account_address=self.account_address,
                )
            except Exception as exc:
                raise BrokerError(
                    f"Could not initialise the Hyperliquid {self.network} agent wallet: "
                    f"{self._safe(exc)}"
                ) from None
        return self._exchange

    def _call(self, what: str, fn, *args, **kwargs):
        """Run one non-idempotent SDK call (never retried automatically to avoid duplicate fills)."""
        try:
            return fn(*args, **kwargs)
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerOrderError(f"{what} failed on Hyperliquid {self.network}: "
                                   f"{self._safe(exc)}") from None

    def _call_read(self, what: str, fn, *args, **kwargs):
        """Run one read-only SDK call with automatic transient-error retries."""
        try:
            return self._retry_read(fn, *args, **kwargs)
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerError(f"{what} failed on Hyperliquid {self.network}: "
                              f"{self._safe(exc)}") from None

    # -- reads ------------------------------------------------------------
    def _load_asset_meta(self) -> None:
        spec = get_coin_spec(self.coin)
        try:
            universe = (self.info().meta() or {}).get("universe", [])
            asset = next((a for a in universe if a.get("name") == spec.hl_coin), None)
            if asset is not None:
                self._sz_decimals = int(asset.get("szDecimals", spec.default_sz_decimals))
                max_lev = asset.get("maxLeverage")
                self._max_leverage = float(max_lev) if max_lev else float(spec.hl_max_leverage)
                return
        except Exception as exc:  # noqa: BLE001 - precision default is safe, a crash is not
            log.warning("Could not read %s meta (%s); using defaults",
                        self.coin, self._safe(exc))
        self._sz_decimals = spec.default_sz_decimals
        self._max_leverage = float(spec.hl_max_leverage)

    def get_sz_decimals(self) -> int:
        """Asset lot precision from ``info.meta()``, cached."""
        if self._sz_decimals is None:
            self._load_asset_meta()
        return self._sz_decimals if self._sz_decimals is not None else get_coin_spec(self.coin).default_sz_decimals

    def get_max_leverage(self) -> float:
        """Venue max leverage for this coin from ``info.meta()``, cached."""
        if self._max_leverage is None:
            self._load_asset_meta()
        return self._max_leverage if self._max_leverage is not None else float(get_coin_spec(self.coin).hl_max_leverage)

    def mid_price(self) -> float:
        mids = self._call_read("Fetching mid prices", self.info().all_mids)
        try:
            price = float(mids[self.coin])
        except (KeyError, TypeError, ValueError) as exc:
            raise BrokerError(f"Hyperliquid {self.network} returned no {self.coin} mid price") from exc
        if not price > 0:
            raise BrokerError(f"Hyperliquid {self.network} returned a non-positive {self.coin} price")
        return price

    def btc_mid_price(self) -> float:
        return self.mid_price()

    def _is_unified_account(self) -> bool:
        """Whether the account runs Hyperliquid's Unified Account (or Portfolio Margin) mode.

        In that mode the free USDC collateral stays in ``spotClearinghouseState`` and the perp
        ``clearinghouseState`` reports ``accountValue``/``withdrawable`` of 0 while flat. Any
        failure (an SDK without ``post``, an unknown request type, a network error) reads as a
        standard account, so the perp-only numbers are kept. Only a real answer is cached.
        """
        if self._is_unified is not None:
            return self._is_unified
        try:
            post = getattr(self.info(), "post", None)
            if not callable(post):
                return False
            mode = self._retry_read(
                post, "/info", {"type": "userAbstraction", "user": self.account_address},
            )
        except Exception as exc:  # noqa: BLE001 - a missing mode check must not break snapshots
            log.warning("Could not read the Hyperliquid %s account mode (%s); treating it as a "
                        "standard account", self.network, self._safe(exc))
            return False
        if not isinstance(mode, str):
            return False
        self._is_unified = mode.strip().lower() in UNIFIED_ACCOUNT_MODES
        return self._is_unified

    def _spot_usdc_available(self) -> float:
        """Free spot USDC (``total - hold``, floored at 0) from ``spotClearinghouseState``."""
        state = self._call_read("Fetching the spot account state",
                                self.info().spot_user_state, self.account_address)
        for entry in (state or {}).get("balances") or []:
            if entry.get("coin") != "USDC":
                continue
            total = float(entry.get("total") or 0.0)
            hold = float(entry.get("hold") or 0.0)
            return max(0.0, total - hold)
        return 0.0

    def get_account_snapshot(self) -> AccountSnapshot:
        state = self._call_read("Fetching the account state", self.info().user_state, self.account_address)
        price = self.mid_price()
        summary = (state or {}).get("marginSummary") or {}
        position = None
        for entry in (state or {}).get("assetPositions") or []:
            item = entry.get("position") or {}
            if item.get("coin") != self.coin:
                continue
            size = float(item.get("szi") or 0.0)
            if size == 0.0:
                continue
            leverage = item.get("leverage") or {}
            liq = item.get("liquidationPx")
            position = PositionSnapshot(
                side="long" if size > 0 else "short",
                size_btc=abs(size),
                entry_price=float(item.get("entryPx") or 0.0),
                unrealized_pnl_usd=float(item.get("unrealizedPnl") or 0.0),
                leverage=float(leverage.get("value") or 1.0),
                liquidation_price=float(liq) if liq not in (None, "") else None,
                margin_usd=float(item.get("marginUsed") or 0.0),
            )
            break
        account_value = float(summary.get("accountValue") or 0.0)
        withdrawable = float((state or {}).get("withdrawable") or 0.0)
        if self._is_unified_account():
            # Unified collateral lives in spot USDC. Only its free part is added: the held part
            # already backs open positions and is counted in the perp accountValue.
            spot_avail = self._spot_usdc_available()
            account_value += spot_avail
            withdrawable += spot_avail
        # A standard (split) account keeps the perp numbers: spot USDC that was never
        # transferred to perps cannot margin a perp order.
        return AccountSnapshot(
            network=self.network,
            account_value_usd=account_value,
            withdrawable_usd=withdrawable,
            btc_mid_price=price,
            position=position,
            coin=self.coin,
        )

    # -- order parsing ----------------------------------------------------
    def _parse_fill(self, what: str, response) -> tuple[float, float, int | None]:
        """``(filled_size, avg_price, oid)`` from an exchange response, or a clean error."""
        if not isinstance(response, dict):
            raise BrokerOrderError(f"{what}: Hyperliquid returned no response")
        if response.get("status") != "ok":
            raise BrokerOrderError(f"{what} was rejected: {_summarise(response)}")
        statuses = (((response.get("response") or {}).get("data") or {}).get("statuses")) or []
        if not statuses:
            raise BrokerOrderError(f"{what}: Hyperliquid returned no order status")
        for status in statuses:
            if not isinstance(status, dict):
                continue
            if "error" in status:
                raise BrokerOrderError(f"{what} was rejected: {status['error']}")
            filled = status.get("filled")
            if filled:
                return (
                    float(filled.get("totalSz") or 0.0),
                    float(filled.get("avgPx") or 0.0),
                    int(filled["oid"]) if filled.get("oid") is not None else None,
                )
        raise BrokerOrderError(
            f"{what} did not fill (market orders are immediate-or-cancel): {_summarise(response)}"
        )

    # -- native SL / TP ---------------------------------------------------
    def _format_trigger_price(self, trigger_px: float) -> float:
        """Format a perp trigger price to Hyperliquid's rules: <=5 sig figs and <= (6 - szDecimals) decimals."""
        value = float(trigger_px)
        if not value > 0:
            return 0.0
        max_decimals = max(0, 6 - self.get_btc_sz_decimals())
        # Five significant figures first, then clamp to Hyperliquid's decimal cap.
        sig5 = float(f"{value:.5g}")
        return round(sig5, max_decimals)

    def _place_trigger(self, side: Side, size_btc: float, trigger_px: float, kind: str) -> str | None:
        """Reduce-only trigger order that closes ``side`` at ``trigger_px``. Returns a warning."""
        price = self._format_trigger_price(trigger_px)
        if not price > 0:
            return f"Skipped the native {kind.upper()}: invalid trigger price"
        try:
            response = self.exchange().order(
                self.coin,
                is_buy=(side == "short"),  # closing a long sells, closing a short buys
                sz=size_btc,
                limit_px=price,
                order_type={"trigger": {"triggerPx": price, "isMarket": True, "tpsl": kind}},
                reduce_only=True,
            )
        except Exception as exc:  # noqa: BLE001 - the entry already filled; never lose that
            return f"Native {kind.upper()} order failed: {self._safe(exc)}"
        if not isinstance(response, dict) or response.get("status") != "ok":
            return f"Native {kind.upper()} order was rejected: {_summarise(response)}"
        statuses = (((response.get("response") or {}).get("data") or {}).get("statuses")) or []
        for status in statuses:
            if isinstance(status, dict) and "error" in status:
                return f"Native {kind.upper()} order was rejected: {status['error']}"
        return None

    def cancel_triggers(self) -> list[str]:
        """Cancel resting orders for ``self.coin`` so a closed position leaves nothing armed behind."""
        warnings: list[str] = []
        try:
            orders = self.info().open_orders(self.account_address) or []
        except Exception as exc:  # noqa: BLE001
            return [f"Could not list open orders to cancel: {self._safe(exc)}"]
        for order in orders:
            if order.get("coin") != self.coin or order.get("oid") is None:
                continue
            try:
                self.exchange().cancel(self.coin, int(order["oid"]))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Could not cancel order {order['oid']}: {self._safe(exc)}")
        return warnings

    def cancel_btc_triggers(self) -> list[str]:
        """Alias for :meth:`cancel_triggers` kept for backward compatibility."""
        return self.cancel_triggers()

    def sync_stop_loss(
        self, side: Side, size_btc: float, trigger_px: float | None,
        tp_price: float | None = None,
    ) -> list[str]:
        """Ratchet the native reduce-only stop loss of an open position to ``trigger_px``.

        Hyperliquid has no "amend trigger" call, so the resting triggers for this coin are
        cancelled and re-placed. ``tp_price`` is re-placed alongside it, because cancelling clears
        the take profit too and a tightened stop must never cost the position its native TP.
        Both are sized ``size_btc``, which is also how a partial take profit re-sizes them to the
        runner. A ``None`` level is simply not re-placed.
        """
        warnings = self.cancel_triggers()
        for level, kind in ((trigger_px, "sl"), (tp_price, "tp")):
            if not level:
                continue
            warning = self._place_trigger(side, size_btc, level, kind)
            if warning:
                log.warning("Bot SL sync warning (%s/%s): %s", self.network, self.coin, warning)
                warnings.append(warning)
        return warnings

    # -- orders -----------------------------------------------------------
    def open_position(
        self,
        side: Side,
        margin_usd: float,
        leverage: float,
        max_position_usd: float,
        slippage_pct: float,
        sl_price: float | None = None,
        tp_price: float | None = None,
        sl_pct: float | None = None,
        tp_pct: float | None = None,
    ) -> OrderExecutionResult:
        requested_lev = capped_leverage(leverage)
        venue_max_lev = self.get_max_leverage()
        lev = min(requested_lev, venue_max_lev)
        warnings: list[str] = []
        if lev < requested_lev:
            warnings.append(
                f"Clamped {self.coin} leverage from {requested_lev:g}x to venue max {lev:g}x"
            )
        notional = target_notional(margin_usd, lev, max_position_usd)
        price = self.mid_price()
        size = order_size_btc(notional, price, self.get_sz_decimals())

        # Isolated margin only: a bot must never be able to put the whole account at risk.
        self._call("Setting isolated leverage", self.exchange().update_leverage,
                   int(round(lev)), self.coin, is_cross=False)
        response = self._call(
            "Opening the position", self.exchange().market_open,
            self.coin, is_buy=(side == "long"), sz=size, px=None, slippage=slippage_pct / 100.0,
        )
        filled_size, avg_price, oid = self._parse_fill("Opening the position", response)
        filled_size = filled_size or size
        avg_price = avg_price or price

        # Re-anchor the protective levels to the price the order actually filled at. A market
        # order can fill cents or hundreds of dollars away from the mid the decision was priced
        # off, and a stop placed off that stale mid risks the wrong percentage of the margin.
        effective_sl = (
            avg_price * (1.0 - sl_pct / 100.0) if side == "long" else avg_price * (1.0 + sl_pct / 100.0)
        ) if (sl_pct and sl_pct > 0) else sl_price
        effective_tp = (
            avg_price * (1.0 + tp_pct / 100.0) if side == "long" else avg_price * (1.0 - tp_pct / 100.0)
        ) if (tp_pct and tp_pct > 0) else tp_price

        if self.sync_native_sl_tp:
            # Clear anything a previous position left resting first: an orphaned reduce-only
            # trigger would otherwise sit under the brand new position and could close it.
            warnings.extend(self.cancel_triggers())
            # Exchange-side protection, so a stop still fires if this process dies. Failures are
            # warnings: the entry is filled and must be recorded either way.
            for level, kind in ((effective_sl, "sl"), (effective_tp, "tp")):
                if level:
                    warning = self._place_trigger(side, filled_size, level, kind)
                    if warning:
                        log.warning("Bot order warning (%s/%s): %s", self.network, self.coin, warning)
                        warnings.append(warning)

        return OrderExecutionResult(
            action="open",
            side=side,
            size_btc=filled_size,
            avg_price=avg_price,
            notional_usd=round(filled_size * avg_price, 2),
            fee_usd=round(filled_size * avg_price * TAKER_FEE_RATE, 4),
            order_ref=str(oid) if oid is not None else None,
            warnings=warnings,
        )

    def close_position(
        self, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        warnings = self.cancel_triggers()
        response = self._call("Closing the position", self.exchange().market_close,
                              self.coin, sz=None, px=None, slippage=slippage_pct / 100.0)
        if response is None:
            # market_close returns None when the venue reports no BTC position at all.
            return OrderExecutionResult(
                action="close", side=(position.side if position else "long"), size_btc=0.0,
                avg_price=0.0, notional_usd=0.0, fee_usd=0.0, status="no_position",
                warnings=warnings,
            )
        filled_size, avg_price, oid = self._parse_fill("Closing the position", response)
        fee = filled_size * avg_price * TAKER_FEE_RATE
        realized = 0.0
        if position is not None and position.entry_price > 0:
            realized = signed_pnl(position.side, position.entry_price, avg_price, filled_size) - fee
        return OrderExecutionResult(
            action="close",
            side=(position.side if position else "long"),
            size_btc=filled_size,
            avg_price=avg_price,
            notional_usd=round(filled_size * avg_price, 2),
            fee_usd=round(fee, 4),
            realized_pnl_usd=round(realized, 2),
            order_ref=str(oid) if oid is not None else None,
            warnings=warnings,
        )

    def reduce_position(
        self, size_btc: float, slippage_pct: float, position: PositionSnapshot | None = None,
    ) -> OrderExecutionResult:
        """Reduce-only IOC market close of ``size_btc`` (a partial take profit).

        The resting native SL/TP triggers are left alone: they are still sized for the whole
        position, and the runner re-sizes them to what remains right after this fills (cancelling
        first would leave the position unprotected if the slice were then rejected). Never
        retried automatically, like every other order.
        """
        size = round(float(size_btc), self.get_sz_decimals())
        if not size > 0:
            raise BrokerOrderError("Nothing to close: the partial size rounds to zero")
        response = self._call("Scaling out of the position", self.exchange().market_close,
                              self.coin, sz=size, px=None, slippage=slippage_pct / 100.0)
        if response is None:
            # market_close returns None when the venue reports no position for this coin at all.
            return OrderExecutionResult(
                action="close", side=(position.side if position else "long"), size_btc=0.0,
                avg_price=0.0, notional_usd=0.0, fee_usd=0.0, status="no_position",
            )
        filled_size, avg_price, oid = self._parse_fill("Scaling out of the position", response)
        filled_size = filled_size or size
        fee = filled_size * avg_price * TAKER_FEE_RATE
        realized = 0.0
        if position is not None and position.entry_price > 0:
            realized = signed_pnl(position.side, position.entry_price, avg_price, filled_size) - fee
        return OrderExecutionResult(
            action="close",
            side=(position.side if position else "long"),
            size_btc=filled_size,
            avg_price=avg_price,
            notional_usd=round(filled_size * avg_price, 2),
            fee_usd=round(fee, 4),
            realized_pnl_usd=round(realized, 2),
            order_ref=str(oid) if oid is not None else None,
        )


def _summarise(response) -> str:
    """Short, safe rendering of an exchange response for an error message."""
    text = str(response)
    return text if len(text) <= 300 else f"{text[:300]}…"
