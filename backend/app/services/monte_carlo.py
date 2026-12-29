"""Monte Carlo stress test: would this backtest have survived its trades arriving differently?

The strategy is backtested exactly once, through the same candle / sub-candle / funding /
multi-timeframe pipeline the research suite shares (:func:`app.services.optimizer.load_market`).
Its realised trades are then turned into *account-level* return factors and re-sequenced thousands
of times in one vectorised NumPy pass.

Why account-level factors
    A trade's ``pnl`` is dollars, and the dollars it can make scale with the account at the time:
    the engine sizes every position as a fraction of the current balance (fixed %, volatility
    target or risk per trade alike). The scale-free quantity is therefore the closed-trade equity
    ratio ``E_k / E_{k-1}``, where ``E_k = initial + pnl_1 + ... + pnl_k``. ``pnl`` is already net
    of fees, slippage and funding, and a partial take profit is a record of its own, so this holds
    whatever the position size, leverage or scale-out. By construction
    ``initial * prod(E_k / E_{k-1}) == E_N == final_balance``.

shuffle vs bootstrap
    A permutation of the same factors multiplies to the same product, so under ``"shuffle"`` every
    path ends at the real final balance and only the *path* (drawdown) varies. ``"bootstrap"``
    draws with replacement, so the final balance varies too: a confidence interval on what this
    edge might have earned over the same number of trades.
"""
from __future__ import annotations

import logging
import time
from typing import Sequence

import numpy as np

from app.models_research import (
    MC_HISTOGRAM_BINS,
    MC_MAX_BAND_POINTS,
    MC_SAMPLE_PATHS,
    HistogramBin,
    MonteCarloMethod,
    MonteCarloPercentileBand,
    MonteCarloRequest,
    MonteCarloSummary,
)
from app.services.backtester import run_backtest
from app.services.optimizer import ensure_missing_indicators, load_market

log = logging.getLogger(__name__)

PERCENTILES = (5.0, 25.0, 50.0, 75.0, 95.0)
# Trade P&L is reported to the cent, so honest drift between ``initial + sum(pnl)`` and the final
# balance is at most half a cent per trade, plus half a cent on the final balance itself.
CENT_ROUNDING = 0.005
# Below half a cent the account is gone: it is under the resolution trades are reported at.
EQUITY_FLOOR = 0.005
# Float headroom: a bootstrap that compounds an extreme edge must never overflow to inf (and then
# to NaN on a later ruin), which JSON cannot carry.
MAX_EQUITY = 1e300
# Relative tolerance for "ended above the initial balance": a shuffled path re-multiplies the same
# factors in another order, which moves the product by a few ulps, not by a cent.
PROFIT_RTOL = 1e-9
# Absolute tolerance (in drawdown percentage points) for reaching the ruin threshold.
RUIN_ATOL = 1e-9


# ── Trade returns ────────────────────────────────────────────────────────────

def trade_equity_path(pnls: Sequence[float], initial_balance: float,
                      final_balance: float) -> tuple[np.ndarray, np.ndarray]:
    """The closed-trade equity curve ``E_0..E_N`` and each trade's factor ``E_k / E_{k-1}``.

    Every ``pnl`` is rounded to the cent, so ``initial + sum(pnl)`` misses the engine's final
    balance by a few cents. That drift is spread evenly across the trades (each moves by less than
    the half cent it was rounded by), which anchors ``E_N`` to ``final_balance`` exactly. Factors are
    floored at 0 (a trade can lose the whole account, never more); once the account is wiped out
    it stays at 0, and any factor measured from a zero balance is neutral (1.0) rather than 0/0.
    """
    pnl = np.asarray(pnls, dtype=np.float64)
    n = int(pnl.size)
    initial = float(initial_balance)
    if n == 0:
        return np.array([initial]), np.empty(0, dtype=np.float64)

    drift = float(final_balance) - initial - float(pnl.sum())
    if abs(drift) > CENT_ROUNDING * (n + 1) + 1e-9:
        # More than cent rounding can explain: the balance moved outside the trade records.
        log.warning("Monte Carlo: %d trades sum to %.4f away from the final balance; "
                    "anchoring the closed-trade curve to the final balance anyway", n, drift)
    equity = np.empty(n + 1, dtype=np.float64)
    equity[0] = initial
    np.cumsum(pnl + drift / n, out=equity[1:])
    equity[1:] += initial
    equity[-1] = float(final_balance)

    equity[equity < EQUITY_FLOOR] = 0.0
    wiped = np.flatnonzero(equity <= 0.0)
    if wiped.size:
        equity[wiped[0]:] = 0.0

    prev = equity[:-1]
    factors = np.divide(equity[1:], prev, out=np.ones(n, dtype=np.float64), where=prev > 0.0)
    return equity, factors


# ── Simulation ───────────────────────────────────────────────────────────────

def simulate_equity_paths(factors: np.ndarray, initial_balance: float, simulations: int,
                          method: MonteCarloMethod, rng: np.random.Generator) -> np.ndarray:
    """A ``(simulations, n + 1)`` matrix of equity paths; column 0 is the initial balance.

    With fewer than two trades every re-sequencing *is* the real sequence (a permutation of one
    trade is that trade, and so is every draw from it), so no random numbers are consumed.
    """
    factors = np.asarray(factors, dtype=np.float64)
    n = int(factors.size)
    paths = np.empty((simulations, n + 1), dtype=np.float64)
    paths[:, 0] = initial_balance
    if n == 0:
        return paths
    if n == 1:
        draws = np.broadcast_to(factors, (simulations, n))
    elif method == "shuffle":
        draws = np.tile(factors, (simulations, 1))
        rng.permuted(draws, axis=1, out=draws)
    else:
        draws = factors[rng.integers(0, n, size=(simulations, n))]
    with np.errstate(over="ignore", invalid="ignore"):  # handled explicitly just below
        np.cumprod(draws, axis=1, out=paths[:, 1:])
        paths[:, 1:] *= initial_balance
    if not np.isfinite(paths).all():
        # Only reachable by compounding an absurd edge past float range: inf -> the cap, and the
        # inf * 0 of a later wipe-out (NaN) -> a wiped-out account.
        np.nan_to_num(paths, copy=False, nan=0.0, posinf=MAX_EQUITY, neginf=0.0)
        np.minimum(paths, MAX_EQUITY, out=paths)
    return paths


def max_drawdown_pct(paths: np.ndarray) -> np.ndarray:
    """Worst peak-to-trough drawdown of each path (last axis), in percent.

    The first point of every path is a positive balance, so every running peak is positive.
    """
    peaks = np.maximum.accumulate(paths, axis=-1)
    np.divide(paths, peaks, out=peaks)  # reuse the buffer: equity as a fraction of its peak
    return (1.0 - peaks.min(axis=-1)) * 100.0


def band_indices(n_trades: int) -> np.ndarray:
    """Trade indices on the bands' x-axis: all of them, or an even thinning that keeps 0 and N."""
    if n_trades + 1 <= MC_MAX_BAND_POINTS:
        return np.arange(n_trades + 1)
    return np.unique(np.linspace(0, n_trades, MC_MAX_BAND_POINTS).round().astype(np.int64))


# ── Summary ──────────────────────────────────────────────────────────────────

def _roi_pct(balance, initial: float):
    return (balance / initial - 1.0) * 100.0


def _roi_histogram(roi: np.ndarray) -> list[HistogramBin]:
    lo, hi = float(roi.min()), float(roi.max())
    if hi - lo <= 1e-9 * max(1.0, abs(lo), abs(hi)):
        # Every path ended in the same place (always the case under "shuffle"): one centred spike
        # rather than 20 slivers of float noise.
        center = float(np.median(roi))
        counts, edges = np.histogram(np.full_like(roi, center), bins=MC_HISTOGRAM_BINS,
                                     range=(center - 0.5, center + 0.5))
    else:
        counts, edges = np.histogram(roi, bins=MC_HISTOGRAM_BINS, range=(lo, hi))
    return [
        HistogramBin(bin_min=round(float(edges[i]), 4), bin_max=round(float(edges[i + 1]), 4),
                     count=int(counts[i]))
        for i in range(len(counts))
    ]


def _sample_rows(finals: np.ndarray, drawdowns: np.ndarray, method: MonteCarloMethod) -> np.ndarray:
    """Paths spread evenly from the best to the worst outcome.

    Ranked on what the method actually varies: the final balance for "bootstrap", the drawdown for
    "shuffle" (whose paths all end in the same place).
    """
    key = drawdowns if method == "shuffle" else finals
    order = np.argsort(key, kind="stable")
    k = min(MC_SAMPLE_PATHS, len(order))
    return order[np.unique(np.linspace(0, len(order) - 1, k).round().astype(np.int64))]


def monte_carlo_from_trades(
    pnls: Sequence[float],
    initial_balance: float,
    final_balance: float,
    *,
    simulations: int,
    method: MonteCarloMethod,
    ruin_drawdown_pct: float,
    seed: int,
) -> MonteCarloSummary:
    """Stress-test a sequence of realised trade P&Ls (no market data needed)."""
    started = time.perf_counter()
    initial = float(initial_balance)
    actual, factors = trade_equity_path(pnls, initial, final_balance)
    paths = simulate_equity_paths(factors, initial, simulations, method,
                                  np.random.default_rng(seed))

    idx = band_indices(int(factors.size))
    pct = np.percentile(paths[:, idx], PERCENTILES, axis=0)
    # Linear interpolation is monotone in q; this only guards against an ulp of rounding noise.
    pct = np.round(np.maximum.accumulate(pct, axis=0), 2)
    actual_at = np.round(actual[idx], 2)
    bands = [
        MonteCarloPercentileBand(
            trade_index=int(t), p5=p5, p25=p25, p50=p50, p75=p75, p95=p95, actual=a,
        )
        for t, p5, p25, p50, p75, p95, a in zip(
            idx.tolist(), *(row.tolist() for row in pct), actual_at.tolist(),
        )
    ]

    finals = paths[:, -1]
    roi = _roi_pct(finals, initial)
    drawdowns = max_drawdown_pct(paths)
    p5_final, med_final, p95_final = np.percentile(finals, (5.0, 50.0, 95.0))
    p5_roi, med_roi, p95_roi = np.percentile(roi, (5.0, 50.0, 95.0))
    med_dd, p95_dd = np.percentile(drawdowns, (50.0, 95.0))
    worst_dd = float(drawdowns.max())

    sample_paths = np.round(paths[_sample_rows(finals, drawdowns, method)][:, idx], 2).tolist()

    return MonteCarloSummary(
        simulations=simulations,
        trade_count=int(factors.size),
        method=method,
        initial_balance=round(initial, 2),
        actual_final_balance=round(float(actual[-1]), 2),
        actual_roi_pct=round(float(_roi_pct(actual[-1], initial)), 2),
        actual_max_drawdown_pct=round(float(max_drawdown_pct(actual)), 2),
        median_final_balance=round(float(med_final), 2),
        p5_final_balance=round(float(p5_final), 2),
        p95_final_balance=round(float(p95_final), 2),
        median_roi_pct=round(float(med_roi), 2),
        p5_roi_pct=round(float(p5_roi), 2),
        p95_roi_pct=round(float(p95_roi), 2),
        median_max_drawdown_pct=round(float(med_dd), 2),
        p95_max_drawdown_pct=round(float(p95_dd), 2),
        worst_max_drawdown_pct=round(worst_dd, 2),
        prob_profit_pct=round(float(np.mean(finals > initial * (1.0 + PROFIT_RTOL))) * 100.0, 2),
        prob_ruin_pct=round(float(np.mean(drawdowns >= ruin_drawdown_pct - RUIN_ATOL)) * 100.0, 2),
        ruin_drawdown_pct=float(ruin_drawdown_pct),
        bands=bands,
        sample_paths=sample_paths,
        final_roi_histogram=_roi_histogram(roi),
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )


def run_monte_carlo(req: MonteCarloRequest) -> MonteCarloSummary:
    """Backtest ``req.config`` once, then stress-test its trades.

    Raises ``ValueError`` for an impossible window and ``MarketDataError`` when a venue is down.
    """
    started = time.perf_counter()
    market = load_market(req.config, [])
    if len(market.df) == 0:
        raise ValueError("No candles for this period")
    ensure_missing_indicators(market, req.config)
    # Lightweight: only each trade's P&L feeds the simulation, never its description.
    result = run_backtest(
        market.df, req.config, intrabar=market.intrabar, funding_rates=market.funding_rates,
        lightweight=True,
    ).result

    summary = monte_carlo_from_trades(
        [t.pnl for t in result.trades],
        req.config.initial_balance,
        result.final_balance,
        simulations=req.simulations,
        method=req.method,
        ruin_drawdown_pct=req.ruin_drawdown_pct,
        seed=req.seed,
    )
    # Report the whole request, backtest included, like the rest of the research suite.
    summary.elapsed_ms = int((time.perf_counter() - started) * 1000)
    return summary
