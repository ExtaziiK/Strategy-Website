"""Parameter optimization (grid search) and walk-forward validation.

Both features answer the same question from different angles: *is this parameter set real, or did I
curve-fit it?* They share the machinery below:

Speed
    A 10x10 grid is 100 backtests over the *same* candles. Downloading the history once, fetching
    the sub-candles and the funding schedule once, and computing each indicator column at most once
    on one shared working frame turns a multi-minute sweep into a few seconds. Indicator columns
    accumulate on ``_Market.df`` across every evaluation, and higher-timeframe candles are cached
    so a 1d filter is downloaded once rather than a hundred times.

Zero lookahead
    Every indicator in :mod:`app.services.indicators` is strictly backward-looking: a value at
    candle ``i`` reads candles ``<= i`` and nothing else (the multi-timeframe series are aligned by
    :func:`~app.services.indicators.align_htf_series`, which only ever uses a higher-timeframe
    candle that had already *closed*). That is what makes walk-forward sound here: indicators are
    computed on the full chronological series and *then* sliced into folds, which gives each fold
    the same warm-up a live bot would have had, while an in-sample slice still cannot see a single
    price from its out-of-sample future.
"""
from __future__ import annotations

import copy
import logging
import math
import re
import time
from dataclasses import dataclass, field
from itertools import product
from typing import Optional

import numpy as np
import pandas as pd
from pydantic import ValidationError

from app.coins import normalize_coin
from app.models import PERIOD_INDICATORS, StrategyConfig, StrategyConfigInput
from app.models_research import (
    RULE_LISTS,
    ObjectiveMetric,
    OptimizeCell,
    OptimizeParamSpec,
    OptimizeRequest,
    OptimizeResponse,
    WalkForwardFold,
    WalkForwardRequest,
    WalkForwardResponse,
)
from app.services.backtester import (
    BacktestOutput,
    PreparedIntrabar,
    prepare_intrabar,
    run_backtest,
)
# The canonical annualisation of the equity curve, shared with the backtester so a walk-forward
# Sharpe is computed exactly the way a single-run Sharpe is.
from app.services.backtester import _sharpe as sharpe_of, _sortino as sortino_of
from app.services.data_fetcher import (
    MarketDataError,
    get_btc_data,
    get_intrabar_data,
    get_market_data,
    timeframe_ms,
)
from app.services.funding_fetcher import get_funding_rates
from app.services.indicators import compute_mtf_indicators

log = logging.getLogger(__name__)

# Sweeping any of these changes *where inside a candle* execution happens, so the finer sub-candles
# have to be downloaded even when the base config would not have needed them.
INTRABAR_CONFIG_PARAMS = frozenset({
    "stop_loss_pct", "take_profit_pct", "stop_loss_atr", "take_profit_atr",
    "trailing_stop_pct", "trailing_stop_atr",
    "max_drawdown_pct", "breakeven_trigger_pct", "leverage",
    "partial_tp_pct",
})

# Config fields that are whole numbers (of candles, or of trades) rather than a continuous amount.
INTEGER_CONFIG_PARAMS = frozenset({
    "cooldown_candles", "trailing_stop_atr_period", "time_stop_candles",
    "loss_pause_candles", "max_consecutive_losses_pause", "vol_lookback_bars",
})

CONFIG_LABELS = {
    "stop_loss_pct": "Stop loss (%)",
    "take_profit_pct": "Take profit (%)",
    "stop_loss_atr": "ATR stop loss (x ATR)",
    "take_profit_atr": "ATR take profit (x ATR)",
    "time_stop_candles": "Time stop (candles)",
    "trailing_stop_atr": "Trailing stop (x ATR)",
    "trailing_stop_atr_period": "Trailing stop ATR period",
    "trailing_stop_pct": "Trailing stop (%)",
    "breakeven_trigger_pct": "Profit-lock trigger (%)",
    "breakeven_offset_pct": "Profit-lock offset (%)",
    "cooldown_candles": "Cooldown (candles)",
    "leverage": "Leverage (x)",
    "max_drawdown_pct": "Max drawdown (%)",
    "position_size_pct": "Position size (%)",
    "partial_tp_pct": "Partial take profit (%)",
    "partial_tp_size_pct": "Partial take profit size (%)",
    "target_vol_pct": "Volatility target (% / yr)",
    "vol_lookback_bars": "Volatility lookback (candles)",
    "risk_per_trade_pct": "Risk per trade (%)",
    "max_consecutive_losses_pause": "Losses before pause",
    "loss_pause_candles": "Loss pause (candles)",
}

RULE_LIST_LABELS = {
    "buy_rules": "Buy",
    "sell_rules": "Sell",
    "filters": "Filter",
    "short_rules": "Short",
    "cover_rules": "Cover",
    "short_filters": "Short filter",
}

INDICATOR_LABELS = {
    "price": "Price",
    "ema": "EMA",
    "sma": "SMA",
    "rsi": "RSI",
    "atr": "ATR",
    "bb_upper": "BB Upper",
    "bb_middle": "BB Mid",
    "bb_lower": "BB Lower",
    "bb_width": "BB Width",
    "bb_pct_b": "BB %B",
    "donchian_high": "Donchian High",
    "donchian_low": "Donchian Low",
    "vwap": "VWAP",
    "supertrend": "Supertrend",
    "supertrend_dir": "Supertrend Dir",
    "keltner_upper": "Keltner Upper",
    "keltner_lower": "Keltner Lower",
    "ichimoku_tenkan": "Tenkan-sen",
    "ichimoku_kijun": "Kijun-sen",
    "stoch_k": "Stoch %K",
    "stoch_d": "Stoch %D",
    "cci": "CCI",
    "williams_r": "Williams %R",
    "mfi": "MFI",
    "cmf": "CMF",
    "atr_pct": "ATR %",
    "zscore": "Z-Score",
    "funding_rate": "Funding Rate",
    "news_sentiment": "News Sentiment",
    "news_volume": "News Volume",
    "news_shock": "News Shock",
    "macd": "MACD",
    "macd_signal": "MACD Signal",
    "macd_hist": "MACD Hist",
    "adx": "ADX",
    "roc": "ROC",
    "volume_ratio": "Volume Ratio",
    "drawdown": "Drawdown",
    "fear_greed": "Fear & Greed",
    "halving_days": "Days from Halving",
    "days_since_halving": "Days since Halving",
    "days_to_halving": "Days to Halving",
    "month_of_year": "Month",
    "day_of_week": "Day of Week",
    "day_of_month": "Day of Month",
    "hma": "HMA",
    "ema_slope": "EMA Slope",
    "keltner_width": "Keltner Width",
    "obv": "OBV",
    "obv_ema": "OBV EMA",
}

# "ema_50" -> ("ema", 50); longest indicator name first so nothing settles for a shorter prefix.
_RHS_RE = re.compile(
    r"^(" + "|".join(sorted(PERIOD_INDICATORS, key=lambda k: (-len(k), k))) + r")_(\d+)$"
)

# A profit factor with no losing trades at all is infinite. It still has to *sort* above every
# finite one, so ranking substitutes this while the reported value stays None ("∞" in the UI).
INFINITE_PROFIT_FACTOR_RANK = 9999.0

MIN_WF_CANDLES = 60
MIN_WF_IS_CANDLES = 20
MIN_WF_OOS_CANDLES = 10
WF_CURVE_POINTS = 1500


# ── Parameter patching ───────────────────────────────────────────────────────

def _label(indicator: str) -> str:
    return INDICATOR_LABELS.get(str(indicator).lower(), str(indicator).upper())


def _rule_period(rule) -> int:
    """A rule's own indicator period, falling back to that indicator's default."""
    params = getattr(rule, "params", None) or {}
    raw = params.get("period", PERIOD_INDICATORS.get(str(rule.indicator).lower()))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _parse_rhs(value) -> tuple[str, int] | None:
    """``"ema_50"`` -> ``("ema", 50)``; None when the rule compares against a plain number."""
    if not isinstance(value, str):
        return None
    match = _RHS_RE.match(value.strip().lower())
    return (match.group(1), int(match.group(2))) if match else None


def _same_timeframe(rule: dict, timeframe: Optional[str]) -> bool:
    """Only rules on the same timeframe mirror each other: a 1d EMA 200 is a different series."""
    return (rule.get("timeframe") or None) == (timeframe or None)


def _sync_series_period(data: dict, indicator: str, old_period: int, new_period: int,
                        timeframe: Optional[str]) -> None:
    """Repoint every other reference to ``indicator(old_period)`` at ``new_period``.

    Both sides of a comparison are updated: a rule whose *own* indicator is that series, and a rule
    that *compares against* it as ``"<indicator>_<period>"``. Without this, sweeping "EMA 20" on the
    buy side would leave the sell/short/cover sides still crossing the old EMA 20 — the strategy
    stops being the strategy that was being tuned.
    """
    if old_period == new_period:
        return
    old_ref = f"{indicator}_{old_period}"
    new_ref = f"{indicator}_{new_period}"
    for list_name in RULE_LISTS:
        for rule in data.get(list_name) or []:
            if not _same_timeframe(rule, timeframe):
                continue
            if str(rule.get("indicator", "")).lower() == indicator:
                params = dict(rule.get("params") or {})
                if params.get("period") == old_period:
                    params["period"] = new_period
                    rule["params"] = params
            value = rule.get("value")
            if isinstance(value, str) and value.strip().lower() == old_ref:
                rule["value"] = new_ref


def patch_config(
    base_config: StrategyConfigInput,
    specs: list[OptimizeParamSpec],
    values: tuple[float, ...],
) -> tuple[Optional[StrategyConfigInput], Optional[str]]:
    """``base_config`` with each spec set to its value, re-validated.

    Returns ``(config, None)``, or ``(None, reason)`` when the combination is not a valid strategy
    at all — a profit-lock offset at or above its trigger, say. An invalid *cell* is reported as
    skipped rather than failing the whole sweep, because a rectangular grid will always contain a
    few corners the config rules forbid.
    """
    data = copy.deepcopy(base_config.model_dump())

    for spec, value in zip(specs, values):
        if spec.kind == "config":
            field_name = str(spec.field)
            data[field_name] = (
                int(round(value)) if field_name in INTEGER_CONFIG_PARAMS else float(value)
            )
            continue

        list_name = str(spec.rule_list)
        index = int(spec.rule_index or 0)
        rules = data.get(list_name) or []
        originals = getattr(base_config, list_name, None) or []
        if index >= len(rules) or index >= len(originals):
            return None, f"{list_name} has no rule #{index + 1}"
        target = rules[index]
        # Read the original from the *unpatched* config: with two axes on the same rule, the second
        # one must still see the values the user is sweeping away from.
        original = originals[index]
        orig_tf = getattr(original, "timeframe", None)

        if spec.kind == "rule_period":
            orig_ind = str(original.indicator).lower()
            orig_period = _rule_period(original)
            new_period = int(round(value))
            target["params"] = {**(target.get("params") or {}), "period": new_period}
            if spec.sync_matching:
                _sync_series_period(data, orig_ind, orig_period, new_period, orig_tf)

        elif spec.kind == "rule_rhs_period":
            parsed = _parse_rhs(original.value)
            if parsed is None:
                return None, f"{list_name} #{index + 1} does not compare against a series"
            rhs_ind, rhs_period = parsed
            new_period = int(round(value))
            target["value"] = f"{rhs_ind}_{new_period}"
            if spec.sync_matching:
                _sync_series_period(data, rhs_ind, rhs_period, new_period, orig_tf)

        elif spec.kind == "rule_value":
            target["value"] = float(value)

        elif spec.kind == "rule_delta_pct":
            orig_delta = float(getattr(original, "delta_pct", 0.0) or 0.0)
            new_delta = float(value)
            target["delta_pct"] = new_delta
            # Only a buffer that was actually set can be mirrored: every rule sits at 0% by
            # default, and syncing on 0 would sweep buffers the user never configured.
            if spec.sync_matching and orig_delta > 0:
                for list_key in RULE_LISTS:
                    for rule in data.get(list_key) or []:
                        if _same_timeframe(rule, orig_tf) and \
                                float(rule.get("delta_pct") or 0.0) == orig_delta:
                            rule["delta_pct"] = new_delta

    try:
        return StrategyConfigInput.model_validate(data), None
    except ValidationError as exc:
        err = exc.errors()[0]
        message = str(err.get("msg", "invalid combination")).replace("Value error, ", "")
        where = ".".join(str(p) for p in err.get("loc", ()))
        return None, f"{where}: {message}" if where else message


def current_value(base_config: StrategyConfigInput, spec: OptimizeParamSpec) -> float:
    """What this parameter is set to right now, so the baseline cell sits somewhere real.

    0 for anything that is currently switched off (``stop_loss_pct = None``) or not a number at all
    (a rule comparing against a series has no threshold).
    """
    if spec.kind == "config":
        try:
            return float(getattr(base_config, str(spec.field), 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0
    rules = getattr(base_config, str(spec.rule_list), None) or []
    index = int(spec.rule_index or 0)
    if index >= len(rules):
        return 0.0
    rule = rules[index]
    if spec.kind == "rule_period":
        return float(_rule_period(rule))
    if spec.kind == "rule_rhs_period":
        parsed = _parse_rhs(rule.value)
        return float(parsed[1]) if parsed else 0.0
    if spec.kind == "rule_value":
        return float(rule.value) if isinstance(rule.value, (int, float)) else 0.0
    return float(getattr(rule, "delta_pct", 0.0) or 0.0)


def describe_param_spec(base_config: StrategyConfigInput, spec: OptimizeParamSpec) -> str:
    """A short axis label: ``"Stop loss (%)"``, ``"Buy #1 EMA period"``, ``"Buy #1 RSI threshold"``."""
    if spec.label and spec.label.strip():
        return spec.label.strip()
    if spec.kind == "config":
        return CONFIG_LABELS.get(str(spec.field), str(spec.field))

    list_name = str(spec.rule_list)
    index = int(spec.rule_index or 0)
    prefix = f"{RULE_LIST_LABELS.get(list_name, list_name)} #{index + 1}"
    rules = getattr(base_config, list_name, None) or []
    if index >= len(rules):
        return f"{prefix} parameter"
    rule = rules[index]

    if spec.kind == "rule_period":
        return f"{prefix} {_label(rule.indicator)} period"
    if spec.kind == "rule_rhs_period":
        parsed = _parse_rhs(rule.value)
        return f"{prefix} vs {_label(parsed[0])} period" if parsed else f"{prefix} comparison period"
    if spec.kind == "rule_value":
        return f"{prefix} {_label(rule.indicator)} threshold"
    return f"{prefix} buffer (%)"


# ── Shared market data ───────────────────────────────────────────────────────

@dataclass
class _Market:
    """Everything a sweep needs, downloaded exactly once.

    ``df`` is a mutable working frame: indicator columns are added to it as candidate configs ask
    for them and are never recomputed.
    """

    coin: str
    timeframe: str
    df: pd.DataFrame
    intrabar: Optional[pd.DataFrame] = None
    funding_rates: Optional[tuple[np.ndarray, np.ndarray]] = None
    htf_cache: dict = field(default_factory=dict)
    # ``intrabar`` converted once for the whole sweep (see :func:`sub_bars`).
    _prepared: Optional[PreparedIntrabar] = field(default=None, repr=False)

    def sub_bars(self) -> Optional[PreparedIntrabar]:
        """The sub-candles in the form every backtest of the sweep reads, built on first use."""
        if self._prepared is None and self.intrabar is not None:
            self._prepared = prepare_intrabar(self.intrabar)
        return self._prepared


def _active_rules(config: StrategyConfig) -> list:
    """Only the rules the engine actually evaluates for this config's direction."""
    rules: list = []
    if config.direction in ("long", "both"):
        rules += list(config.buy_rules) + list(config.sell_rules) + list(config.filters)
    if config.direction in ("short", "both"):
        rules += list(config.short_rules) + list(config.cover_rules) + list(config.short_filters)
    return rules


def _needs_intrabar(config: StrategyConfig, rules: list) -> bool:
    return bool(
        config.stop_loss_pct
        or config.take_profit_pct
        or getattr(config, "stop_loss_atr", None)
        or getattr(config, "take_profit_atr", None)
        or config.trailing_stop_pct
        or config.trailing_stop_atr
        or config.max_drawdown_pct
        or config.breakeven_trigger_pct
        or getattr(config, "partial_tp_pct", None)
        or (config.leverage or 1.0) > 1.0
        or any(r.indicator == "price" and r.comparator in ("crosses_above", "crosses_below")
               for r in rules)
    )


def load_market(config: StrategyConfigInput, specs: list[OptimizeParamSpec]) -> _Market:
    """Download the candles, sub-candles and funding schedule the whole sweep will share.

    Raises ``ValueError`` for an impossible window and ``MarketDataError`` when a venue is down.
    """
    coin = normalize_coin(getattr(config, "coin", "BTC"))
    if coin == "BTC":
        df = get_btc_data(config.timeframe, config.lookback_days, config.start_date, config.end_date)
    else:
        df = get_market_data(coin, config.timeframe, config.lookback_days,
                             config.start_date, config.end_date)
    market = _Market(coin=coin, timeframe=config.timeframe, df=df)
    if len(df) == 0:
        return market

    times_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy()
    swept_fields = {str(s.field) for s in specs if s.kind == "config"}
    if _needs_intrabar(config, _active_rules(config)) or (swept_fields & INTRABAR_CONFIG_PARAMS):
        try:
            market.intrabar = get_intrabar_data(
                config.timeframe,
                int(times_ms[0]),
                int(times_ms[-1]) + timeframe_ms(config.timeframe) - 1,
                coin=coin,
            )
        except MarketDataError as exc:
            log.warning("Intrabar sub-candles unavailable for this sweep: %s", exc)

    if config.funding_mode == "historical":
        market.funding_rates = get_funding_rates(
            coin,
            int(times_ms[0]),
            int(times_ms[-1]) + timeframe_ms(config.timeframe),
            exchange=config.exchange,
        )
    return market


def ensure_missing_indicators(market: _Market, config: StrategyConfig) -> None:
    """Compute only the indicator columns ``config`` needs and ``market.df`` does not have yet.

    Mutates ``market.df`` in place so every later candidate reuses the work.
    """
    rules = _active_rules(config)
    needs_atr = bool(
        config.trailing_stop_atr
        or getattr(config, "stop_loss_atr", None)
        or getattr(config, "take_profit_atr", None)
    )
    needs_news = (
        getattr(config, "news_block_long_below", None) is not None
        or getattr(config, "news_block_short_above", None) is not None
        or bool(getattr(config, "news_emergency_exit_score", None))
    )
    extra = [f"atr_{config.trailing_stop_atr_period}"] if needs_atr else []
    if needs_news:
        extra.append("news_sentiment")
    compute_mtf_indicators(
        market.df, rules, market.coin, market.timeframe, extra,
        htf_cache=market.htf_cache, exchange=getattr(config, "exchange", "binance"),
    )


def _slice_intrabar(market: _Market, start_ms: int, end_ms: int) -> Optional[pd.DataFrame]:
    """The sub-candles covering ``[start_ms, end_ms)``, or None when there are none."""
    if market.intrabar is None or len(market.intrabar) == 0:
        return None
    sub_ms = (market.intrabar["timestamp"].astype("int64") // 1_000_000).to_numpy()
    lo = int(np.searchsorted(sub_ms, start_ms, side="left"))
    hi = int(np.searchsorted(sub_ms, end_ms, side="left"))
    if hi <= lo:
        return None
    return market.intrabar.iloc[lo:hi].reset_index(drop=True)


def _evaluate(market: _Market, config: StrategyConfigInput) -> BacktestOutput:
    """One scored backtest over the shared frame, computing only the indicators it still needs.

    Lightweight: a grid cell only ever reads the summary metrics, so the run skips formatting trade
    descriptions and recording per-candle stop levels nobody will draw.
    """
    ensure_missing_indicators(market, config)
    return run_backtest(
        market.df, config, intrabar=market.sub_bars(), funding_rates=market.funding_rates,
        lightweight=True,
    )


# ── Scoring ──────────────────────────────────────────────────────────────────

def _metric_value(result, metric: ObjectiveMetric) -> Optional[float]:
    value = getattr(result, metric, None)
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _rank_score(result, metric: ObjectiveMetric) -> Optional[float]:
    """The value ``best`` is chosen on; None when this run cannot be scored on this metric."""
    value = _metric_value(result, metric)
    if value is None and metric == "profit_factor" \
            and result.winning_trades > 0 and result.losing_trades == 0:
        return INFINITE_PROFIT_FACTOR_RANK
    return value


def _cell(x: float, y: Optional[float], result, metric: ObjectiveMetric,
          min_trades: int) -> OptimizeCell:
    return OptimizeCell(
        x=x,
        y=y,
        valid=True,
        meets_min_trades=result.total_trades >= min_trades,
        # ``score`` is what the heatmap colours, so it carries the infinite-profit-factor stand-in
        # while ``profit_factor`` itself stays None and renders as "∞".
        score=_rank_score(result, metric),
        roi_pct=result.roi_pct,
        buy_hold_roi_pct=result.buy_hold_roi_pct,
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


def _sort_key(cell: OptimizeCell) -> tuple[float, float, float]:
    """Best score, then the bigger return, then the shallower drawdown."""
    return (
        float(cell.score or 0.0),
        float(cell.roi_pct or 0.0),
        -float(cell.max_drawdown or 0.0),
    )


def _is_candidate(cell: OptimizeCell) -> bool:
    return cell.valid and cell.meets_min_trades and cell.score is not None


# ── Grid search ──────────────────────────────────────────────────────────────

def _grid(specs: list[OptimizeParamSpec]) -> list[tuple[float, ...]]:
    """Every combination, x varying slowest so ``cells`` reads row by row."""
    return [tuple(combo) for combo in product(*[spec.values for spec in specs])]


def run_optimization(req: OptimizeRequest) -> OptimizeResponse:
    """Sweep 1 or 2 parameters over the same candles and report every combination."""
    started = time.perf_counter()
    market = load_market(req.config, req.params)
    if len(market.df) == 0:
        raise ValueError("No candles for this period")

    baseline_output = _evaluate(market, req.config)
    baseline = _cell(
        current_value(req.config, req.params[0]),
        current_value(req.config, req.params[1]) if len(req.params) > 1 else None,
        baseline_output.result, req.metric, req.min_trades,
    )

    x_values = [float(v) for v in req.params[0].values]
    y_values = [float(v) for v in req.params[1].values] if len(req.params) > 1 else []

    cells: list[OptimizeCell] = []
    best: Optional[OptimizeCell] = None
    best_config: Optional[StrategyConfigInput] = None
    valid = 0
    for combo in _grid(req.params):
        x = float(combo[0])
        y = float(combo[1]) if len(combo) > 1 else None
        config, reason = patch_config(req.config, req.params, combo)
        if config is None:
            cells.append(OptimizeCell(x=x, y=y, valid=False, skipped_reason=reason,
                                      meets_min_trades=False))
            continue
        valid += 1
        cell = _cell(x, y, _evaluate(market, config).result, req.metric, req.min_trades)
        cells.append(cell)
        if _is_candidate(cell) and (best is None or _sort_key(cell) > _sort_key(best)):
            best, best_config = cell, config

    return OptimizeResponse(
        metric=req.metric,
        x_label=describe_param_spec(req.config, req.params[0]),
        y_label=describe_param_spec(req.config, req.params[1]) if len(req.params) > 1 else None,
        x_values=x_values,
        y_values=y_values,
        baseline=baseline,
        best=best,
        best_config=StrategyConfig.model_validate(best_config.model_dump()) if best_config else None,
        cells=cells,
        total_combinations=len(cells),
        valid_combinations=valid,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )


# ── Walk-forward validation ──────────────────────────────────────────────────

@dataclass(frozen=True)
class _Fold:
    is_start: int
    is_end: int
    oos_start: int
    oos_end: int


def fold_boundaries(n: int, n_folds: int, in_sample_pct: int, anchored: bool) -> list[_Fold]:
    """Chronological, strictly non-overlapping out-of-sample windows.

    The out-of-sample windows tile the tail of the series end to end; each one is preceded by its
    own in-sample window, which either slides with it (rolling) or always starts at the first
    candle (anchored). The last fold absorbs the remainder so no candle is thrown away.
    """
    if n < MIN_WF_CANDLES:
        raise ValueError(
            f"Walk-forward needs at least {MIN_WF_CANDLES} candles; this period has {n}"
        )
    ratio = in_sample_pct / 100.0
    is_ratio = ratio / (1.0 - ratio)
    l_oos = int(n // (n_folds + is_ratio))
    l_is = int(round(l_oos * is_ratio))
    if l_is + n_folds * l_oos > n:  # rounding the in-sample window up can overrun the series
        l_is -= 1
    if l_is < MIN_WF_IS_CANDLES or l_oos < MIN_WF_OOS_CANDLES:
        raise ValueError(
            "Not enough candles for the requested folds and split; try a longer period or fewer folds"
        )
    folds: list[_Fold] = []
    for k in range(n_folds):
        oos_start = l_is + k * l_oos
        oos_end = n if k == n_folds - 1 else oos_start + l_oos
        folds.append(_Fold(
            is_start=0 if anchored else oos_start - l_is,
            is_end=oos_start,
            oos_start=oos_start,
            oos_end=oos_end,
        ))
    return folds


def _iso(ms: int) -> str:
    return np.datetime_as_string(np.datetime64(int(ms), "ms"), unit="s") + "Z"


def _candidates(req: WalkForwardRequest, market: _Market) -> list[tuple[tuple[float, ...], StrategyConfigInput]]:
    """Every valid combination of the walk-forward grid, with its indicators already computed.

    Built once for the whole run: the grid is the same on every fold, and computing the indicators
    here (on the full chronological frame, before any slicing) is what lets each fold be a plain
    row slice.
    """
    out = []
    for combo in _grid(req.params):
        config, reason = patch_config(req.config, req.params, combo)
        if config is None:
            log.debug("Walk-forward skipped %s: %s", combo, reason)
            continue
        ensure_missing_indicators(market, config)
        out.append((combo, config))
    return out


def _annualized_pct(roi_pct: float, days: float) -> Optional[float]:
    """``roi_pct`` over ``days`` expressed as a yearly compounded return, in percent."""
    if days <= 0:
        return None
    growth = 1.0 + roi_pct / 100.0
    if growth <= 0:
        return -100.0  # the account was wiped out; no exponent makes that better
    try:
        value = (growth ** (365.0 / days) - 1.0) * 100.0
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def walk_forward_efficiency(avg_is_roi_pct: float, is_days: float,
                            oos_roi_pct: float, oos_days: float) -> Optional[float]:
    """Out-of-sample return as a percentage of in-sample return, normalised for window length.

    100% means the strategy performed out of sample exactly as well as it did on the data it was
    fitted to; 50% is the usual "still tradeable" threshold. Returns None when in-sample barely
    made anything, because dividing by ~0 turns noise into a verdict.
    """
    if is_days <= 0 or oos_days <= 0:
        return None
    if oos_days < 7 or is_days < 7:
        # Annualising a few days compounds noise into nonsense; compare plain daily returns instead.
        if avg_is_roi_pct <= 0.5:
            return None
        value = (oos_roi_pct / oos_days) / (avg_is_roi_pct / is_days) * 100.0
        return value if math.isfinite(value) else None
    is_annual = _annualized_pct(avg_is_roi_pct, is_days)
    if is_annual is None or is_annual <= 0.5:
        return None
    oos_annual = _annualized_pct(oos_roi_pct, oos_days)
    if oos_annual is None:
        return None
    value = oos_annual / is_annual * 100.0
    return value if math.isfinite(value) else None


def _verdict(mode: str, oos_roi_pct: float, avg_is_roi_pct: float, wfe_pct: Optional[float],
             profitable_folds: int, n_folds: int, oos_sharpe: Optional[float]) -> str:
    """How much of the in-sample result survived contact with unseen data."""
    if mode == "optimized":
        if oos_roi_pct <= 0 and avg_is_roi_pct > 0:
            return "overfit"
        if wfe_pct is not None and wfe_pct >= 50 and oos_roi_pct > 0 \
                and profitable_folds * 2 >= n_folds:
            return "robust"
        if wfe_pct is not None and wfe_pct >= 25 and oos_roi_pct > 0:
            return "moderate"
        return "weak"
    if oos_roi_pct > 0 and profitable_folds / n_folds >= 0.6 and (oos_sharpe or 0) >= 0.5:
        return "robust"
    if oos_roi_pct > 0 and profitable_folds * 2 >= n_folds:
        return "moderate"
    if oos_roi_pct <= 0 and avg_is_roi_pct > 0:
        return "overfit"
    return "weak"


def _downsample(n: int) -> np.ndarray:
    """Indices of at most :data:`WF_CURVE_POINTS` evenly spaced points."""
    if n <= WF_CURVE_POINTS:
        return np.arange(n)
    return np.unique(np.linspace(0, n - 1, WF_CURVE_POINTS).round().astype(int))


def run_walk_forward(req: WalkForwardRequest) -> WalkForwardResponse:
    """Test the strategy fold by fold on data it was never fitted to, and stitch the result.

    In ``fixed`` mode every fold runs the strategy exactly as configured, which measures how stable
    the *settings* are across regimes. In ``optimized`` mode each fold re-runs the grid on its own
    in-sample slice and trades the winner out of sample, which measures whether the *tuning
    procedure* generalises — the honest version of "I optimized it and it made 400%".
    """
    started = time.perf_counter()
    mode = "optimized" if req.params else "fixed"
    market = load_market(req.config, req.params)
    n = len(market.df)
    folds = fold_boundaries(n, req.n_folds, req.in_sample_pct, req.anchored)

    # Base indicators first, on the full chronological series: every indicator here is strictly
    # backward-looking, so a fold slice carries the exact warm-up it would have had live, with no
    # value in it informed by a single candle from its own future.
    ensure_missing_indicators(market, req.config)
    candidates = _candidates(req, market) if mode == "optimized" else []

    tf_ms = timeframe_ms(req.config.timeframe)
    all_times_ms = (market.df["timestamp"].astype("int64") // 1_000_000).to_numpy()
    initial = float(req.config.initial_balance)

    fold_rows: list[WalkForwardFold] = []
    times: list[int] = []
    equity: list[float] = []
    benchmark: list[float] = []
    stitched_balance = initial
    stitched_bench = initial
    is_spans_days: list[float] = []

    for index, fold in enumerate(folds):
        is_df = market.df.iloc[fold.is_start:fold.is_end].reset_index(drop=True)
        oos_df = market.df.iloc[fold.oos_start:fold.oos_end].reset_index(drop=True)
        # Converted once per fold: every candidate of the in-sample grid reuses the same slice.
        is_intrabar = prepare_intrabar(_slice_intrabar(
            market, int(all_times_ms[fold.is_start]), int(all_times_ms[fold.is_end - 1]) + tf_ms))
        oos_intrabar = prepare_intrabar(_slice_intrabar(
            market, int(all_times_ms[fold.oos_start]), int(all_times_ms[fold.oos_end - 1]) + tf_ms))

        chosen_params: dict[str, float] = {}
        chosen = req.config
        is_output: Optional[BacktestOutput] = None
        if mode == "optimized":
            # The grid is fitted on this fold's in-sample slice and nothing else. No candidate here
            # has ever seen a candle from `oos_df`.
            best_cell: Optional[OptimizeCell] = None
            best_combo: Optional[tuple[float, ...]] = None
            for combo, config in candidates:
                output = run_backtest(is_df, config, intrabar=is_intrabar,
                                      funding_rates=market.funding_rates, lightweight=True)
                cell = _cell(float(combo[0]), float(combo[1]) if len(combo) > 1 else None,
                             output.result, req.metric, req.min_trades)
                if _is_candidate(cell) and (best_cell is None or _sort_key(cell) > _sort_key(best_cell)):
                    best_cell, best_combo, chosen, is_output = cell, combo, config, output
            if best_combo is not None:
                chosen_params = {
                    describe_param_spec(req.config, spec): float(value)
                    for spec, value in zip(req.params, best_combo)
                }
            else:
                # Nothing cleared min_trades on this slice: fall back to the strategy as written
                # rather than trading the least-bad overfit.
                chosen, is_output = req.config, None

        # Both runs are scored, never displayed trade by trade: lightweight.
        if is_output is None:
            is_output = run_backtest(is_df, chosen, intrabar=is_intrabar,
                                     funding_rates=market.funding_rates, lightweight=True)
        oos_output = run_backtest(oos_df, chosen, intrabar=oos_intrabar,
                                  funding_rates=market.funding_rates, lightweight=True)

        oos_times_ms = (oos_df["timestamp"].astype("int64") // 1_000_000).to_numpy()
        closes = oos_df["close"].to_numpy(dtype=np.float64)
        # Compound each fold onto the previous one: the curve is what an account that kept trading
        # straight through every out-of-sample window would have done.
        fold_eq = oos_output.equity * (stitched_balance / initial)
        fold_bh = closes / closes[0] * stitched_bench
        times.extend((oos_times_ms // 1000).astype(np.int64).tolist())
        equity.extend(fold_eq.astype(float).tolist())
        benchmark.extend(fold_bh.astype(float).tolist())
        stitched_balance = float(fold_eq[-1])
        stitched_bench = float(fold_bh[-1])

        is_spans_days.append(
            (int(all_times_ms[fold.is_end - 1]) + tf_ms - int(all_times_ms[fold.is_start]))
            / 86_400_000.0
        )
        fold_rows.append(WalkForwardFold(
            fold=index + 1,
            is_start=_iso(int(all_times_ms[fold.is_start])),
            is_end=_iso(int(all_times_ms[fold.is_end - 1])),
            oos_start=_iso(int(all_times_ms[fold.oos_start])),
            oos_end=_iso(int(all_times_ms[fold.oos_end - 1])),
            chosen_params=chosen_params,
            is_roi_pct=is_output.result.roi_pct,
            is_sharpe=is_output.result.sharpe_ratio,
            is_max_drawdown=is_output.result.max_drawdown,
            is_trades=is_output.result.total_trades,
            oos_roi_pct=oos_output.result.roi_pct,
            oos_buy_hold_roi_pct=oos_output.result.buy_hold_roi_pct,
            oos_sharpe=oos_output.result.sharpe_ratio,
            oos_sortino=oos_output.result.sortino_ratio,
            oos_max_drawdown=oos_output.result.max_drawdown,
            oos_win_rate=oos_output.result.win_rate,
            oos_trades=oos_output.result.total_trades,
            oos_profit_factor=oos_output.result.profit_factor,
        ))

    curve = np.asarray(equity, dtype=np.float64)
    bench_curve = np.asarray(benchmark, dtype=np.float64)
    curve_ms = np.asarray(times, dtype=np.int64) * 1000
    peaks = np.maximum.accumulate(np.maximum(curve, initial))
    oos_max_drawdown = round(float(((peaks - curve) / peaks).max()) * 100, 2)
    oos_roi_pct = round((float(curve[-1]) / initial - 1.0) * 100.0, 2)
    oos_bh_roi_pct = round((float(bench_curve[-1]) / initial - 1.0) * 100.0, 2)
    sharpe = sharpe_of(curve, curve_ms)
    sortino = sortino_of(curve, curve_ms)

    avg_is_roi = round(sum(f.is_roi_pct for f in fold_rows) / len(fold_rows), 2)
    avg_oos_roi = round(sum(f.oos_roi_pct for f in fold_rows) / len(fold_rows), 2)
    oos_days = (int(curve_ms[-1]) + tf_ms - int(curve_ms[0])) / 86_400_000.0
    is_days = sum(is_spans_days) / len(is_spans_days)
    wfe = walk_forward_efficiency(avg_is_roi, is_days, oos_roi_pct, oos_days)
    profitable = sum(1 for f in fold_rows if f.oos_roi_pct > 0)
    beat_bh = sum(1 for f in fold_rows if f.oos_roi_pct > f.oos_buy_hold_roi_pct)

    keep = _downsample(len(curve))
    return WalkForwardResponse(
        mode=mode,
        anchored=req.anchored,
        metric=req.metric,
        n_folds=req.n_folds,
        folds=fold_rows,
        oos_roi_pct=oos_roi_pct,
        oos_buy_hold_roi_pct=oos_bh_roi_pct,
        oos_max_drawdown=oos_max_drawdown,
        oos_sharpe=round(sharpe, 2) if sharpe is not None else None,
        oos_sortino=round(sortino, 2) if sortino is not None else None,
        oos_total_trades=sum(f.oos_trades for f in fold_rows),
        profitable_folds=profitable,
        beat_bh_folds=beat_bh,
        avg_is_roi_pct=avg_is_roi,
        avg_oos_roi_pct=avg_oos_roi,
        wfe_pct=round(wfe, 1) if wfe is not None else None,
        verdict=_verdict(mode, oos_roi_pct, avg_is_roi, wfe, profitable, req.n_folds,
                         sharpe),
        oos_times=[int(times[i]) for i in keep],
        oos_equity=[round(float(curve[i]), 2) for i in keep],
        oos_benchmark=[round(float(bench_curve[i]), 2) for i in keep],
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
