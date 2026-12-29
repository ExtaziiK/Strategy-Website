"""Cross-coin batch backtesting: one strategy, every coin, one combined equity curve.

A single-coin backtest answers "did this edge work on BTC?". This module answers the harder
question: *is it an edge at all, or a property of one asset's last two years?* The same config is
run unchanged on every selected coin, the per-coin equity curves are combined into one portfolio
curve, and the result reports what diversification actually bought.

Three details carry most of the weight here:

Partial histories
    HYPE did not exist before December 2024 and SOL did not before August 2020. A coin that
    launched mid-window is not an error and must not shorten everyone else's window: its slice of
    the account simply sits in cash (multiplier ``1.0``) until its first candle, and joins from
    there. The row is flagged ``listing_clamped`` so the reader knows why.

Unavailable coins
    A venue being down, or a coin having no candles at all in the requested period, takes that
    coin out of the portfolio — not the whole request. Its weight is redistributed across the
    coins that did run, and the failure is reported per coin.

Honest cost accounting
    Fees and funding are reported *weighted*. A coin holding 10% of the account contributes 10% of
    the fees it would have paid running alone, because that is the capital it actually traded.
"""
from __future__ import annotations

import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional, Union

import numpy as np

from app.coins import normalize_coin
from app.models import StrategyConfigInput
from app.models_research import (
    LISTING_CLAMP_CANDLES,
    MIN_CORRELATION_SAMPLES,
    PORTFOLIO_CURVE_POINTS,
    CoinBacktestRow,
    PortfolioRequest,
    PortfolioResponse,
)
from app.services.backtester import run_backtest
# The same annualisation and calendar bucketing a single run uses, so a portfolio Sharpe is
# comparable with the Sharpe on any one coin's card.
from app.services.backtester import (
    _cagr as cagr_of,
    _monthly_returns as monthly_returns_of,
    _sharpe as sharpe_of,
    _sortino as sortino_of,
)
from app.services.data_fetcher import (
    MarketDataError,
    get_btc_data,
    get_intrabar_data,
    get_market_data,
    resolve_window,
    timeframe_ms,
)
from app.services.funding_fetcher import get_funding_rates
from app.services.indicators import compute_mtf_indicators
# Which rules this config's direction actually evaluates, and whether execution needs sub-candles.
# Shared with the optimizer so all three research features load a market the same way.
from app.services.optimizer import _active_rules as active_rules, _needs_intrabar as needs_intrabar

log = logging.getLogger(__name__)

# Six coins downloading in parallel; the fetchers are thread-safe and the wait is almost all I/O.
MAX_WORKERS = 6


@dataclass
class _CoinRun:
    """One coin's finished backtest, at full resolution (the response curves are thinned later)."""

    row: CoinBacktestRow
    times_ms: np.ndarray
    equity: np.ndarray
    closes: np.ndarray


def _iso(ms: int) -> str:
    return np.datetime_as_string(np.datetime64(int(ms), "ms"), unit="s") + "Z"


def _keep(n: int) -> np.ndarray:
    """Indices of at most :data:`PORTFOLIO_CURVE_POINTS` evenly spaced points, ends included."""
    if n <= PORTFOLIO_CURVE_POINTS:
        return np.arange(n)
    return np.unique(np.linspace(0, n - 1, PORTFOLIO_CURVE_POINTS).round().astype(int))


def _thin(times_ms: np.ndarray, equity: np.ndarray) -> tuple[list[int], list[float]]:
    keep = _keep(len(times_ms))
    return (
        [int(times_ms[i]) // 1000 for i in keep],
        [round(float(equity[i]), 2) for i in keep],
    )


# ── One coin ─────────────────────────────────────────────────────────────────

def _run_coin(config: StrategyConfigInput, symbol: str, req_start_ms: int) -> _CoinRun:
    """Run ``config`` on ``symbol`` alone. Raises ValueError/MarketDataError like a single run."""
    coin_config = config.model_copy(update={"coin": symbol})
    if symbol == "BTC":
        df = get_btc_data(
            coin_config.timeframe, coin_config.lookback_days,
            coin_config.start_date, coin_config.end_date,
        )
    else:
        df = get_market_data(
            symbol, coin_config.timeframe, coin_config.lookback_days,
            coin_config.start_date, coin_config.end_date,
        )
    if len(df) == 0:
        raise ValueError(f"No {symbol} candles for this period")

    rules = active_rules(coin_config)
    needs_atr = bool(
        coin_config.trailing_stop_atr
        or getattr(coin_config, "stop_loss_atr", None)
        or getattr(coin_config, "take_profit_atr", None)
    )
    needs_news = (
        getattr(coin_config, "news_block_long_below", None) is not None
        or getattr(coin_config, "news_block_short_above", None) is not None
        or bool(getattr(coin_config, "news_emergency_exit_score", None))
    )
    extra = [f"atr_{coin_config.trailing_stop_atr_period}"] if needs_atr else []
    if needs_news:
        extra.append("news_sentiment")
    df = compute_mtf_indicators(
        df, rules, symbol, coin_config.timeframe, extra, exchange=coin_config.exchange,
    )

    times_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy()
    tf_ms = timeframe_ms(coin_config.timeframe)

    intrabar = None
    if needs_intrabar(coin_config, rules):
        try:
            intrabar = get_intrabar_data(
                coin_config.timeframe, int(times_ms[0]), int(times_ms[-1]) + tf_ms - 1, coin=symbol,
            )
        except MarketDataError as exc:  # a missing sub-candle feed degrades, it does not fail
            log.warning("Intrabar sub-candles unavailable for %s: %s", symbol, exc)

    funding_rates = None
    if coin_config.funding_mode == "historical":
        funding_rates = get_funding_rates(
            symbol, int(times_ms[0]), int(times_ms[-1]) + tf_ms, exchange=coin_config.exchange,
        )

    # Lightweight: a coin's row is its summary metrics and its curve, never its trade list.
    output = run_backtest(df, coin_config, intrabar=intrabar, funding_rates=funding_rates,
                          lightweight=True)
    result = output.result
    row = CoinBacktestRow(
        coin=symbol,
        status="ok",
        # A first candle several bars past the requested start means this coin launched (or was
        # listed) inside the window rather than before it.
        listing_clamped=int(times_ms[0]) > req_start_ms + LISTING_CLAMP_CANDLES * tf_ms,
        actual_start_date=_iso(int(times_ms[0])),
        actual_end_date=_iso(int(times_ms[-1])),
        final_balance=result.final_balance,
        roi_pct=result.roi_pct,
        buy_hold_roi_pct=result.buy_hold_roi_pct,
        alpha_pct=round(result.roi_pct - result.buy_hold_roi_pct, 2),
        max_drawdown=result.max_drawdown,
        sharpe_ratio=result.sharpe_ratio,
        sortino_ratio=result.sortino_ratio,
        calmar_ratio=result.calmar_ratio,
        win_rate=result.win_rate,
        profit_factor=result.profit_factor,
        expectancy_pct=result.expectancy_pct,
        total_trades=result.total_trades,
        total_fees=result.total_fees,
        total_funding=result.total_funding,
    )
    return _CoinRun(
        row=row,
        times_ms=times_ms.astype(np.int64),
        equity=np.asarray(output.equity, dtype=np.float64),
        closes=df["close"].to_numpy(dtype=np.float64),
    )


# ── Allocation ───────────────────────────────────────────────────────────────

def _weights(req: PortfolioRequest, available: list[_CoinRun]) -> list[float]:
    """Each available coin's share of the account, summing to 1.

    Custom weights are renormalised over the coins that actually ran, so losing one coin to a dead
    venue never silently leaves part of the portfolio uninvested. A custom allocation that gives
    every *available* coin zero falls back to equal weight rather than dividing by zero.
    """
    count = len(available)
    if req.allocation == "custom" and req.weights:
        raw = [max(0.0, float(req.weights.get(run.row.coin, 0.0))) for run in available]
        total = sum(raw)
        if total > 0:
            return [value / total for value in raw]
    return [1.0 / count] * count


def _map_onto(union_ms: np.ndarray, times_ms: np.ndarray, series: np.ndarray) -> np.ndarray:
    """``series`` sampled onto the shared grid, holding ``1.0`` before this coin's first candle.

    ``1.0`` is the identity for a growth multiplier: the slice of the account allocated to a coin
    that has not launched yet sits in cash, neither earning nor losing.
    """
    idx = np.searchsorted(times_ms, union_ms, side="right") - 1
    mapped = np.ones(len(union_ms), dtype=np.float64)
    live = idx >= 0
    mapped[live] = series[idx[live]]
    return mapped


# ── Correlation ──────────────────────────────────────────────────────────────

def _pair_correlation(a: _CoinRun, b: _CoinRun) -> Optional[float]:
    """Correlation of two coins' per-candle equity returns over the candles they share."""
    _, ia, ib = np.intersect1d(a.times_ms, b.times_ms, return_indices=True)
    if len(ia) < MIN_CORRELATION_SAMPLES + 1:
        return None
    eq_a, eq_b = a.equity[ia], b.equity[ib]
    # A liquidated account has no return to measure from.
    priced = (eq_a[:-1] > 0) & (eq_b[:-1] > 0)
    if int(priced.sum()) < MIN_CORRELATION_SAMPLES:
        return None
    ra = eq_a[1:][priced] / eq_a[:-1][priced] - 1.0
    rb = eq_b[1:][priced] / eq_b[:-1][priced] - 1.0
    if not (ra.std() > 1e-12 and rb.std() > 1e-12):  # a flat curve correlates with nothing
        return None
    corr = float(np.corrcoef(ra, rb)[0, 1])
    return round(corr, 2) if math.isfinite(corr) else None


def _correlation_matrix(available: list[_CoinRun]) -> list[list[Optional[float]]]:
    size = len(available)
    matrix: list[list[Optional[float]]] = [[None] * size for _ in range(size)]
    for i in range(size):
        matrix[i][i] = 1.0
        for j in range(i + 1, size):
            value = _pair_correlation(available[i], available[j])
            matrix[i][j] = matrix[j][i] = value
    return matrix


# ── The run ──────────────────────────────────────────────────────────────────

def run_portfolio_backtest(req: PortfolioRequest) -> PortfolioResponse:
    """Run one strategy across several coins and combine the results into one portfolio."""
    started = time.perf_counter()
    now_ms = int(time.time() * 1000)
    # The window the caller asked for, against which each coin's real first candle is compared.
    req_start_ms, _ = resolve_window(
        req.config.lookback_days, req.config.start_date, req.config.end_date, now_ms,
    )
    symbols = [normalize_coin(coin) for coin in req.coins]
    initial = float(req.config.initial_balance)

    def work(symbol: str) -> Union[_CoinRun, CoinBacktestRow]:
        try:
            return _run_coin(req.config, symbol, req_start_ms)
        except (ValueError, MarketDataError) as exc:
            # One coin without history (HYPE before Dec 2024) must never abort the portfolio.
            log.info("Portfolio: %s unavailable for this period: %s", symbol, exc)
            return CoinBacktestRow(coin=symbol, status="unavailable", error=str(exc))

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(symbols))) as pool:
        outcomes = list(pool.map(work, symbols))  # map preserves the requested order

    available = [outcome for outcome in outcomes if isinstance(outcome, _CoinRun)]
    if not available:
        raise ValueError("No selected coins had market data for this period")

    weights = _weights(req, available)
    for run, weight in zip(available, weights):
        run.row.weight_pct = round(weight * 100.0, 2)

    union_ms = np.unique(np.concatenate([run.times_ms for run in available]))
    equity_mult = np.zeros(len(union_ms), dtype=np.float64)
    bench_mult = np.zeros(len(union_ms), dtype=np.float64)
    for run, weight in zip(available, weights):
        equity_mult += weight * _map_onto(union_ms, run.times_ms, run.equity / initial)
        bench_mult += weight * _map_onto(union_ms, run.times_ms, run.closes / run.closes[0])
    port_equity = initial * equity_mult
    port_bench = initial * bench_mult

    # Drawdown is measured from the high-water mark, floored at the starting balance: a portfolio
    # that never rose above its deposit is still down from that deposit.
    peaks = np.maximum.accumulate(np.maximum(port_equity, initial))
    max_drawdown = round(float(((peaks - port_equity) / peaks).max()) * 100.0, 2)
    avg_single_dd = round(
        sum(float(run.row.max_drawdown or 0.0) for run in available) / len(available), 2
    )
    final_balance = round(float(port_equity[-1]), 2)
    cagr = cagr_of(initial, float(port_equity[-1]), union_ms)
    sharpe = sharpe_of(port_equity, union_ms)
    sortino = sortino_of(port_equity, union_ms)

    rows: list[CoinBacktestRow] = []
    for outcome in outcomes:
        if isinstance(outcome, _CoinRun):
            outcome.row.times, outcome.row.equity = _thin(outcome.times_ms, outcome.equity)
            rows.append(outcome.row)
        else:
            rows.append(outcome)

    keep = _keep(len(union_ms))
    return PortfolioResponse(
        allocation=req.allocation,
        initial_balance=initial,
        final_balance=final_balance,
        roi_pct=round((float(port_equity[-1]) / initial - 1.0) * 100.0, 2),
        buy_hold_roi_pct=round((float(port_bench[-1]) / initial - 1.0) * 100.0, 2),
        max_drawdown=max_drawdown,
        avg_single_coin_max_drawdown=avg_single_dd,
        diversification_dd_reduction=round(avg_single_dd - max_drawdown, 2),
        sharpe_ratio=round(sharpe, 2) if sharpe is not None else None,
        sortino_ratio=round(sortino, 2) if sortino is not None else None,
        calmar_ratio=round(cagr / max_drawdown, 2) if cagr is not None and max_drawdown > 0 else None,
        cagr_pct=round(cagr, 2) if cagr is not None else None,
        total_trades=sum(run.row.total_trades for run in available),
        # Weighted: a coin carrying 10% of the account pays 10% of the fees it would have alone.
        total_fees=round(sum(w * run.row.total_fees for run, w in zip(available, weights)), 2),
        total_funding=round(sum(w * run.row.total_funding for run, w in zip(available, weights)), 2),
        profitable_coins=sum(1 for run in available if (run.row.roi_pct or 0.0) > 0),
        beat_bh_coins=sum(
            1 for run in available
            if (run.row.roi_pct or 0.0) > (run.row.buy_hold_roi_pct or 0.0)
        ),
        available_coins=len(available),
        times=[int(union_ms[i]) // 1000 for i in keep],
        equity=[round(float(port_equity[i]), 2) for i in keep],
        benchmark=[round(float(port_bench[i]), 2) for i in keep],
        monthly_returns=monthly_returns_of(port_equity, union_ms, initial),
        coins=rows,
        correlation_coins=[run.row.coin for run in available],
        correlation_matrix=_correlation_matrix(available),
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
