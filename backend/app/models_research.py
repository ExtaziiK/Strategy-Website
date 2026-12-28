"""API models for the research suite: optimization, walk-forward validation and multi-coin runs.

The first two features sweep a strategy's parameters, so they share one description of *what* may
be swept (:class:`OptimizeParamSpec`) and one objective metric vocabulary. The third
(:class:`PortfolioRequest`) sweeps the *market* instead: the same strategy, unchanged, across
several coins at once. The fourth (:class:`MonteCarloRequest`) runs the strategy once and
re-sequences its trades to stress-test the result. Everything here is strict: a sweep that would
run thousands of backtests, point at a rule that does not exist, or allocate a portfolio with no
capital in it, is rejected with a 422 before a single candle is downloaded.
"""
from __future__ import annotations

import math
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.coins import SUPPORTED_COINS
from app.models import MonthlyReturn, StrategyConfig, StrategyConfigInput

# What a sweep can be scored on. Every one of these is a field of ``BacktestResultResponse``, and
# for all of them "higher is better".
ObjectiveMetric = Literal[
    "sharpe_ratio",
    "roi_pct",
    "calmar_ratio",
    "sortino_ratio",
    "profit_factor",
    "expectancy_pct",
    "win_rate",
]

# What a sweep can vary:
#   config         - a top-level risk setting (stop loss, leverage, ...)
#   rule_period    - the period of a rule's own indicator ("RSI(14)" -> "RSI(21)")
#   rule_rhs_period- the period of the series a rule compares against ("ema_50" -> "ema_80")
#   rule_value     - a rule's numeric threshold ("RSI < 30" -> "RSI < 35")
#   rule_delta_pct - the % buffer applied to a series comparison
ParamKind = Literal["config", "rule_period", "rule_rhs_period", "rule_value", "rule_delta_pct"]

RuleListName = Literal["buy_rules", "sell_rules", "filters", "short_rules", "cover_rules", "short_filters"]

# Risk settings a sweep may touch. Deliberately narrow: nothing here changes the *data* a run sees
# (coin, timeframe, window), so every cell of a grid is comparable with every other one.
ALLOWED_CONFIG_PARAMS = (
    "stop_loss_pct",
    "take_profit_pct",
    "stop_loss_atr",
    "take_profit_atr",
    "trailing_stop_atr",
    "trailing_stop_atr_period",
    "trailing_stop_pct",
    "breakeven_trigger_pct",
    "breakeven_offset_pct",
    "cooldown_candles",
    "time_stop_candles",
    "leverage",
    "max_drawdown_pct",
    "position_size_pct",
    # Engine v7. A sizing knob only moves the result while its ``sizing_mode`` is selected.
    "partial_tp_pct",
    "partial_tp_size_pct",
    "target_vol_pct",
    "vol_lookback_bars",
    "risk_per_trade_pct",
    "max_consecutive_losses_pause",
    "loss_pause_candles",
)

# A 10x10 grid is already 100 backtests on the same candles; beyond that a request stops being
# interactive and starts being a batch job.
MAX_OPTIMIZE_COMBINATIONS = 100
# Walk-forward re-optimizes on every fold, so the cost is folds x grid.
MAX_WF_EVALUATIONS = 250
MAX_WF_GRID = 50

RULE_LISTS: tuple[str, ...] = (
    "buy_rules", "sell_rules", "filters", "short_rules", "cover_rules", "short_filters",
)


class OptimizeParamSpec(BaseModel):
    """One axis of a sweep: which knob to turn, and the values to try."""

    kind: ParamKind
    # kind == "config": which risk setting.
    field: Optional[str] = None
    # kind != "config": which rule, in which list.
    rule_list: Optional[RuleListName] = None
    rule_index: Optional[int] = Field(None, ge=0, le=19)
    # Keep mirrored rules in step: a 9/9 strategy usually repeats the same EMA on the buy, sell,
    # short and cover sides, and sweeping only one of them silently breaks the symmetry.
    sync_matching: bool = True
    label: Optional[str] = Field(None, max_length=80)
    values: list[float] = Field(min_length=2, max_length=50)

    @field_validator("values")
    @classmethod
    def _clean_values(cls, v: list[float]) -> list[float]:
        for value in v:
            if not math.isfinite(value):
                raise ValueError("Every swept value must be a finite number")
        seen: list[float] = []
        for value in v:  # de-duplicate, keeping the order the caller asked for
            if value not in seen:
                seen.append(value)
        if len(seen) < 2:
            raise ValueError("A swept parameter needs at least 2 distinct values")
        return seen

    @model_validator(mode="after")
    def _check_target(self) -> "OptimizeParamSpec":
        if self.kind == "config":
            if not self.field:
                raise ValueError("A config parameter needs a field")
            if self.field not in ALLOWED_CONFIG_PARAMS:
                raise ValueError(
                    f"'{self.field}' cannot be optimized. Choose one of: {', '.join(ALLOWED_CONFIG_PARAMS)}"
                )
        else:
            if not self.rule_list:
                raise ValueError("A rule parameter needs a rule_list")
            if self.rule_index is None:
                raise ValueError("A rule parameter needs a rule_index")
        return self


def _check_rule_indices(config: StrategyConfigInput, params: list[OptimizeParamSpec]) -> None:
    """Every rule parameter must point at a rule this config actually has."""
    for spec in params:
        if spec.kind == "config":
            continue
        rules = getattr(config, spec.rule_list or "", None) or []
        if spec.rule_index is None or spec.rule_index >= len(rules):
            raise ValueError(
                f"{spec.rule_list} has no rule #{(spec.rule_index or 0) + 1} to optimize"
            )


def _grid_size(params: list[OptimizeParamSpec]) -> int:
    size = 1
    for spec in params:
        size *= len(spec.values)
    return size


class OptimizeRequest(BaseModel):
    config: StrategyConfigInput
    params: list[OptimizeParamSpec] = Field(min_length=1, max_length=2)
    metric: ObjectiveMetric = "sharpe_ratio"
    # A parameter set that only trades twice can post a spectacular Sharpe by luck; this is the
    # floor below which a cell is shown but never *chosen*.
    min_trades: int = Field(5, ge=0, le=500)

    @model_validator(mode="after")
    def _check_grid(self) -> "OptimizeRequest":
        size = _grid_size(self.params)
        if size > MAX_OPTIMIZE_COMBINATIONS:
            raise ValueError(
                f"That grid is {size} backtests; the limit is {MAX_OPTIMIZE_COMBINATIONS}. "
                "Widen the step or narrow the range."
            )
        _check_rule_indices(self.config, self.params)
        return self


class OptimizeCell(BaseModel):
    """One parameter combination and how it performed."""

    x: float
    y: Optional[float] = None
    # False when the combination is not a valid strategy at all (e.g. a profit-lock offset at or
    # above its trigger). Those cells are reported, greyed out, rather than failing the sweep.
    valid: bool = True
    skipped_reason: Optional[str] = None
    meets_min_trades: bool = True
    # The objective metric, repeated here so the heatmap colours one field.
    score: Optional[float] = None
    roi_pct: Optional[float] = None
    buy_hold_roi_pct: Optional[float] = None
    max_drawdown: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    calmar_ratio: Optional[float] = None
    win_rate: Optional[float] = None
    profit_factor: Optional[float] = None
    expectancy_pct: Optional[float] = None
    total_trades: int = 0
    total_fees: float = 0.0
    total_funding: float = 0.0


class OptimizeResponse(BaseModel):
    metric: ObjectiveMetric
    x_label: str
    y_label: Optional[str] = None
    x_values: list[float]
    y_values: list[float] = []
    baseline: OptimizeCell
    best: Optional[OptimizeCell] = None
    best_config: Optional[StrategyConfig] = None
    cells: list[OptimizeCell]
    total_combinations: int
    valid_combinations: int
    elapsed_ms: int


class WalkForwardRequest(BaseModel):
    config: StrategyConfigInput
    n_folds: int = Field(5, ge=2, le=8)
    in_sample_pct: int = Field(70, ge=50, le=85)
    # Rolling (a fixed-length in-sample window that slides) vs anchored (in-sample always starts at
    # the first candle and grows).
    anchored: bool = False
    # Empty = "fixed stability": run the strategy as configured on every fold. Non-empty =
    # re-optimize these parameters on each fold's in-sample slice and test the winner out of sample.
    params: list[OptimizeParamSpec] = Field(default=[], max_length=2)
    metric: ObjectiveMetric = "sharpe_ratio"
    min_trades: int = Field(3, ge=0, le=500)

    @model_validator(mode="after")
    def _check_grid(self) -> "WalkForwardRequest":
        if not self.params:
            return self
        size = _grid_size(self.params)
        if size > MAX_WF_GRID:
            raise ValueError(
                f"That grid is {size} combinations per fold; the limit is {MAX_WF_GRID}."
            )
        total = self.n_folds * size
        if total > MAX_WF_EVALUATIONS:
            raise ValueError(
                f"{self.n_folds} folds x {size} combinations is {total} backtests; the limit is "
                f"{MAX_WF_EVALUATIONS}. Use fewer folds or a coarser grid."
            )
        _check_rule_indices(self.config, self.params)
        return self


class WalkForwardFold(BaseModel):
    fold: int
    is_start: str
    is_end: str
    oos_start: str
    oos_end: str
    # label -> chosen value; empty in fixed mode.
    chosen_params: dict[str, float] = {}
    is_roi_pct: float
    is_sharpe: Optional[float] = None
    is_max_drawdown: float
    is_trades: int
    oos_roi_pct: float
    oos_buy_hold_roi_pct: float
    oos_sharpe: Optional[float] = None
    oos_sortino: Optional[float] = None
    oos_max_drawdown: float
    oos_win_rate: float
    oos_trades: int
    oos_profit_factor: Optional[float] = None


class WalkForwardResponse(BaseModel):
    mode: Literal["fixed", "optimized"]
    anchored: bool
    metric: ObjectiveMetric
    n_folds: int
    folds: list[WalkForwardFold]
    # Everything below is measured on the *stitched* out-of-sample curve: the only part of the run
    # the strategy never saw while it was being fitted.
    oos_roi_pct: float
    oos_buy_hold_roi_pct: float
    oos_max_drawdown: float
    oos_sharpe: Optional[float] = None
    oos_sortino: Optional[float] = None
    oos_total_trades: int
    profitable_folds: int
    beat_bh_folds: int
    avg_is_roi_pct: float
    avg_oos_roi_pct: float
    # Walk-Forward Efficiency: out-of-sample return as a % of in-sample return, both normalised per
    # day. 100% means the strategy held up exactly; None when in-sample barely made anything, where
    # the ratio says nothing.
    wfe_pct: Optional[float] = None
    verdict: Literal["robust", "moderate", "weak", "overfit"]
    oos_times: list[int]
    oos_equity: list[float]
    oos_benchmark: list[float]
    elapsed_ms: int


# ── Cross-coin portfolio ─────────────────────────────────────────────────────
# "equal" splits the account evenly across every coin that actually had data; "custom" uses the
# caller's weights, renormalised over the coins that were available.
AllocationMode = Literal["equal", "custom"]

PortfolioCoin = Literal["BTC", "ETH", "SOL", "DOGE", "HYPE", "XMR"]

# Curves are returned for the portfolio *and* for every coin, so each one is thinned to the same
# budget the rest of the research suite uses.
PORTFOLIO_CURVE_POINTS = 1500
# A coin whose first candle lands this far past the requested start launched mid-window; its
# allocation sat in cash until then, which is worth telling the reader about.
LISTING_CLAMP_CANDLES = 3
# Below this many overlapping candles a correlation coefficient is noise, not a relationship.
MIN_CORRELATION_SAMPLES = 5


class PortfolioRequest(BaseModel):
    """One strategy, several coins, one combined equity curve."""

    config: StrategyConfigInput
    coins: list[PortfolioCoin] = Field(
        default_factory=lambda: list(SUPPORTED_COINS), min_length=2, max_length=6,
    )
    allocation: AllocationMode = "equal"
    # Only read when ``allocation == "custom"``. Relative, not percentages: {"BTC": 3, "ETH": 1}
    # is the same portfolio as {"BTC": 75, "ETH": 25}.
    weights: Optional[dict[str, float]] = None

    @field_validator("coins", mode="before")
    @classmethod
    def _clean_coins(cls, v):
        if not isinstance(v, list):
            return v
        seen: list = []
        for item in v:
            coin = item.strip().upper() if isinstance(item, str) else item
            if coin not in seen:  # de-duplicate, keeping the order the caller asked for
                seen.append(coin)
        if len(seen) < 2:
            raise ValueError("A portfolio needs at least 2 different coins")
        return seen

    @model_validator(mode="after")
    def _check_weights(self) -> "PortfolioRequest":
        if self.allocation != "custom":
            return self
        supplied: dict[str, float] = {}
        for key, number in (self.weights or {}).items():
            # The field type has already turned every value into a float; NaN and infinity are
            # the two that survive that and still cannot be allocated.
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"The weight for {key} must be a finite number, 0 or more")
            supplied[str(key).strip().upper()] = float(number)
        # Every selected coin gets an entry: a coin the caller left out is simply weighted 0.
        weights = {coin: supplied.get(coin, 0.0) for coin in self.coins}
        if sum(weights.values()) <= 0:
            raise ValueError("Custom weights must add up to more than 0")
        self.weights = weights
        return self


class CoinBacktestRow(BaseModel):
    """How the strategy did on one coin, and what share of the portfolio that coin carried."""

    coin: str
    status: Literal["ok", "unavailable"]
    error: Optional[str] = None
    # Normalised share of the portfolio this coin actually carried, in percent. 0 when unavailable.
    weight_pct: float = 0.0
    # True when this coin's history starts meaningfully after the requested window: its allocation
    # sat in cash until the coin existed.
    listing_clamped: bool = False
    actual_start_date: Optional[str] = None
    actual_end_date: Optional[str] = None
    final_balance: Optional[float] = None
    roi_pct: Optional[float] = None
    buy_hold_roi_pct: Optional[float] = None
    alpha_pct: Optional[float] = None  # roi_pct - buy_hold_roi_pct
    max_drawdown: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    calmar_ratio: Optional[float] = None
    win_rate: Optional[float] = None
    profit_factor: Optional[float] = None
    expectancy_pct: Optional[float] = None
    total_trades: int = 0
    total_fees: float = 0.0
    total_funding: float = 0.0
    times: list[int] = []    # downsampled unix seconds
    equity: list[float] = []  # downsampled, starting from config.initial_balance


class PortfolioResponse(BaseModel):
    allocation: AllocationMode
    initial_balance: float
    final_balance: float
    roi_pct: float
    buy_hold_roi_pct: float
    max_drawdown: float
    avg_single_coin_max_drawdown: float
    # How many points of drawdown diversification bought: positive means the combined curve fell
    # less than the average coin did on its own.
    diversification_dd_reduction: float
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    calmar_ratio: Optional[float] = None
    cagr_pct: Optional[float] = None
    total_trades: int
    total_fees: float
    total_funding: float
    profitable_coins: int
    beat_bh_coins: int
    available_coins: int
    times: list[int]
    equity: list[float]
    benchmark: list[float]
    monthly_returns: list[MonthlyReturn] = []
    coins: list[CoinBacktestRow]
    # Only the coins that ran, in the order they were requested.
    correlation_coins: list[str]
    # Pairwise correlation of per-candle equity returns; None where the pair barely overlaps.
    correlation_matrix: list[list[Optional[float]]]
    elapsed_ms: int


# ── Monte Carlo stress test ──────────────────────────────────────────────────
# The backtest runs once; its realised trades are then re-sequenced thousands of times:
#   shuffle   - a random permutation of the same trades. Compounded on the whole account the final
#               balance cannot change, so this isolates *path* risk: how deep the drawdown could
#               have been had the same trades arrived in a different order.
#   bootstrap - sampling with replacement. Tests drawdown *and* return variance: the confidence
#               interval on what this edge might have earned over the same number of trades.
MonteCarloMethod = Literal["shuffle", "bootstrap"]

# Band / sample-path x-axis budget: every trade index up to 250 trades, thinned beyond that.
MC_MAX_BAND_POINTS = 251
MC_SAMPLE_PATHS = 15
MC_HISTOGRAM_BINS = 20


class MonteCarloRequest(BaseModel):
    config: StrategyConfigInput
    simulations: int = Field(500, ge=50, le=2000)
    method: MonteCarloMethod = "bootstrap"
    # A path counts towards the risk of ruin once its peak-to-trough drawdown reaches this.
    ruin_drawdown_pct: float = Field(50.0, ge=5.0, le=99.0)
    # Fixed by default so the same request always draws the same paths; a "re-roll" sends a new one.
    seed: int = Field(42, ge=0, le=2_147_483_647)


class MonteCarloPercentileBand(BaseModel):
    """The distribution of account equity after ``trade_index`` trades (0 = the initial balance)."""

    trade_index: int
    p5: float
    p25: float
    p50: float
    p75: float
    p95: float
    actual: float  # the real, chronological backtest's equity at this trade index


class HistogramBin(BaseModel):
    bin_min: float
    bin_max: float
    count: int


class MonteCarloSummary(BaseModel):
    simulations: int
    trade_count: int
    method: MonteCarloMethod
    initial_balance: float
    actual_final_balance: float
    actual_roi_pct: float
    # Measured on the same closed-trade equity path the simulations produce, so it compares like
    # for like with the simulated drawdowns. It is therefore <= the backtest's own candle-level
    # ``max_drawdown``, which also counts the open-trade dips between exits.
    actual_max_drawdown_pct: float
    median_final_balance: float
    p5_final_balance: float
    p95_final_balance: float
    median_roi_pct: float
    p5_roi_pct: float
    p95_roi_pct: float
    median_max_drawdown_pct: float
    p95_max_drawdown_pct: float
    worst_max_drawdown_pct: float
    prob_profit_pct: float   # % of paths that end above initial_balance
    prob_ruin_pct: float     # % of paths whose max drawdown reaches ruin_drawdown_pct
    ruin_drawdown_pct: float
    bands: list[MonteCarloPercentileBand]
    # Up to MC_SAMPLE_PATHS simulated equity paths, on the same x-axis as ``bands``.
    sample_paths: list[list[float]]
    final_roi_histogram: list[HistogramBin]
    elapsed_ms: int
