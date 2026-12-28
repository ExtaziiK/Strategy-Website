import logging
import uuid

import numpy as np
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import ORJSONResponse
from pydantic import ValidationError

from app.coins import get_coin_spec, normalize_coin
from app.database import DatabaseNotConfigured, get_supabase
from app.models import BacktestRequest, BacktestResultResponse, StrategyConfigInput
from app.models_research import (
    MonteCarloRequest,
    MonteCarloSummary,
    OptimizeRequest,
    OptimizeResponse,
    PortfolioRequest,
    PortfolioResponse,
    WalkForwardRequest,
    WalkForwardResponse,
)
from app.services.backtester import BacktestOutput, run_backtest
from app.services.monte_carlo import run_monte_carlo
from app.services.optimizer import run_optimization, run_walk_forward
from app.services.portfolio import run_portfolio_backtest
from app.services.data_fetcher import (
    MarketDataError,
    get_btc_data,
    get_intrabar_data,
    get_market_data,
    timeframe_ms,
)
from app.services.auth_service import OptionalUserDep
from app.services.funding_fetcher import get_funding_rates
from app.services.indicators import compute_mtf_indicators

log = logging.getLogger(__name__)
router = APIRouter()

# Reported with every run so a client can tell which execution model produced a result.
# v7: HMA / EMA slope / Keltner width / OBV indicators, dynamic position sizing, partial take
# profit and the consecutive-loss pause.
ENGINE_VERSION = 7

PRICE_SERIES_PREFIXES = (
    "ema_", "sma_", "atr_",
    "bb_upper_", "bb_middle_", "bb_lower_",
    "donchian_high_", "donchian_low_",
    "vwap_", "supertrend_",
    "keltner_upper_", "keltner_lower_",
    "ichimoku_tenkan_", "ichimoku_kijun_",
    "hma_",
)
# Prefixes that share a stem with PRICE_SERIES_PREFIXES ("atr_", "supertrend_", "ema_") but are
# NOT priced in dollars: atr_pct_* is a percentage, supertrend_dir_* is +1 / -1 and ema_slope_* is
# a % change per bar.
NON_PRICE_PREFIXES = ("atr_pct_", "supertrend_dir_", "ema_slope_")
PRICE_SCALED_COLUMNS = ("macd", "macd_signal", "macd_hist")
HIGH_PRECISION_COLUMNS = ("funding_rate",)
# A one-bar EMA slope is a few hundredths of a percent; two decimals would flatten it to 0.
HIGH_PRECISION_PREFIXES = ("ema_slope_",)

CHART_COLUMN_PREFIXES = (
    "ema_", "sma_", "rsi_", "atr_", "atr_pct_",
    "bb_upper_", "bb_middle_", "bb_lower_", "bb_width_", "bb_pct_b_",
    "donchian_high_", "donchian_low_",
    "vwap_", "supertrend_", "supertrend_dir_",
    "keltner_upper_", "keltner_lower_",
    "ichimoku_tenkan_", "ichimoku_kijun_",
    "stoch_k_", "stoch_d_",
    "adx_", "roc_", "volume_ratio_", "drawdown_",
    "cci_", "williams_r_", "mfi_", "cmf_", "zscore_",
    "hma_", "ema_slope_", "keltner_width_", "obv_ema_",
)
CHART_COLUMNS = (
    "macd", "macd_signal", "macd_hist", "fear_greed",
    "funding_rate",
    "news_sentiment", "news_volume", "news_shock",
    "halving_days", "days_since_halving", "days_to_halving",
    "month_of_year", "day_of_week", "day_of_month",
    "obv",
)
STORED_EQUITY_POINTS = 1500  # stored curves are downsampled; the live response has every candle


def _valid_id(strategy_id: str) -> str:
    try:
        return str(uuid.UUID(strategy_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Strategy not found") from None


def _missing_user_id_column(exc: BaseException) -> bool:
    """Has migration 003 not been applied to this database yet?"""
    text = str(exc).lower()
    return "user_id" in text and ("does not exist" in text or "42703" in text
                                  or "could not find" in text)


def _owned_by_other(row: dict, user: dict | None) -> bool:
    owner = row.get("user_id")
    return bool(owner) and (user is None or owner != user["id"])


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    where = ".".join(str(p) for p in err.get("loc", ()))
    return f"{where}: {err.get('msg')}" if where else str(err.get("msg"))


def _load_saved_config(strategy_id: str, user: dict | None) -> StrategyConfigInput:
    """The saved config, if this caller is allowed to see that strategy at all.

    Someone else's private strategy answers ``404``, exactly like a nonexistent one: running a
    backtest on an id must not reveal that the id exists.
    """
    try:
        rows = (get_supabase().table("strategies").select("config,user_id")
                .eq("id", strategy_id).limit(1).execute().data)
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        if not _missing_user_id_column(exc):
            raise HTTPException(status_code=502, detail=f"Failed to load strategy: {exc}") from exc
        try:  # before migration 003 every strategy is unowned
            rows = (get_supabase().table("strategies").select("config")
                    .eq("id", strategy_id).limit(1).execute().data)
        except Exception as inner:
            raise HTTPException(status_code=502, detail=f"Failed to load strategy: {inner}") from inner
    if not rows or _owned_by_other(rows[0], user):
        raise HTTPException(status_code=404, detail="Strategy not found")
    try:
        return StrategyConfigInput.model_validate(rows[0]["config"])
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"This saved strategy has invalid settings ({_first_error(exc)}). Open it in the editor and save it again.",
        ) from exc


def _require_readable(strategy_id: str, user: dict | None) -> None:
    """Refuse to serve stored results for someone else's private strategy.

    Only an *existing* row owned by another user is refused; a result whose strategy has since been
    deleted still falls through to the usual "no results" answer.
    """
    try:
        rows = (get_supabase().table("strategies").select("id,user_id")
                .eq("id", strategy_id).limit(1).execute().data or [])
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - a pre-migration database has nothing to scope on
        if not _missing_user_id_column(exc):
            raise HTTPException(status_code=502, detail=f"Failed to load strategy: {exc}") from exc
        return
    if rows and _owned_by_other(rows[0], user):
        raise HTTPException(status_code=404, detail="Strategy not found")


def _iso(ms: int) -> str:
    return np.datetime_as_string(np.datetime64(int(ms), "ms"), unit="s") + "Z"


def _save_result(result: BacktestResultResponse, times_ms: np.ndarray, equity: np.ndarray) -> None:
    """Persist a summary of the run (runs after the response has been sent)."""
    try:
        n = len(equity)
        idx = range(n) if n <= STORED_EQUITY_POINTS else np.unique(
            np.linspace(0, n - 1, STORED_EQUITY_POINTS).round().astype(int))
        record = {
            "id": result.id,
            "strategy_id": result.strategy_id,
            "final_balance": result.final_balance,
            "roi_pct": result.roi_pct,
            "win_rate": result.win_rate,
            "total_trades": result.total_trades,
            "max_drawdown": result.max_drawdown,
            "total_fees": result.total_fees,
            "trades": [t.model_dump() for t in result.trades],
            "equity_curve": [{"timestamp": _iso(times_ms[i]), "equity": round(float(equity[i]), 2)} for i in idx],
        }
        get_supabase().table("backtest_results").insert(record).execute()
    except Exception as exc:  # never fail a backtest because the history could not be saved
        log.warning("Failed to save backtest result for %s: %s", result.strategy_id, exc)


def _payload(df, times_ms: np.ndarray, output: BacktestOutput, coin: str = "BTC") -> dict:
    """Columnar response: every series is an array aligned with ``candles.time`` (NaN -> null)."""
    spec = get_coin_spec(coin)
    px_dec = spec.price_decimals
    indicators = {}
    for col in df.columns:
        # Multi-timeframe series are "<column>@<tf>" (engine v5): the chart classifies them by the
        # indicator they are, and labels them by the timeframe they were computed on.
        base = col.split("@", 1)[0]
        if base.startswith(CHART_COLUMN_PREFIXES) or base in CHART_COLUMNS:
            is_price = (
                (base.startswith(PRICE_SERIES_PREFIXES) and not base.startswith(NON_PRICE_PREFIXES))
                or base in PRICE_SCALED_COLUMNS
            )
            if base in HIGH_PRECISION_COLUMNS or base.startswith(HIGH_PRECISION_PREFIXES):
                dec = 4
            elif is_price:
                dec = max(2, px_dec)
            else:
                dec = 2
            indicators[col] = np.round(df[col].to_numpy(dtype=np.float64), dec)
        elif base == "close" and col != "close":
            # "close@1d": an MTF price rule's own series, so the chart can draw the level the rule
            # actually compared against. The base "close" stays out; it is already the candles.
            indicators[col] = np.round(df[col].to_numpy(dtype=np.float64), px_dec)
    payload = {
        "engine_version": ENGINE_VERSION,
        "coin": spec.symbol,
        "result": output.result.model_dump(exclude={"equity_curve"}),
        "candles": {
            "time": times_ms // 1000,
            "open": np.round(df["open"].to_numpy(dtype=np.float64), px_dec),
            "high": np.round(df["high"].to_numpy(dtype=np.float64), px_dec),
            "low": np.round(df["low"].to_numpy(dtype=np.float64), px_dec),
            "close": np.round(df["close"].to_numpy(dtype=np.float64), px_dec),
            "volume": np.round(df["volume"].to_numpy(dtype=np.float64), 2),
        },
        "indicators": indicators,
        "equity": np.round(output.equity, 2),
    }
    for key, series in (("trailing_stop", output.stop_level),
                        ("stop_loss", output.stop_loss_level),
                        ("take_profit", output.take_profit_level),
                        ("breakeven_stop", output.breakeven_level),
                        ("partial_tp", output.partial_tp_level)):
        if series is not None and np.isfinite(series).any():
            payload[key] = np.round(series, px_dec)
    news_events = df.attrs.get("news_events")
    if news_events:
        payload["news_events"] = [
            {
                "id": ev.id,
                "timestamp": _iso(ev.published_ms),
                "title": ev.title,
                "source": ev.source,
                "url": ev.url,
                "coins": list(ev.coins),
                "sentiment": ev.sentiment,
                "impact": ev.impact,
                "category": ev.category,
            }
            for ev in news_events
        ]
    return payload


@router.post("/")
def run_backtest_endpoint(request: BacktestRequest, background_tasks: BackgroundTasks,
                          user: OptionalUserDep):
    """Run a backtest for a saved strategy (``strategy_id``) or an inline ``config``.

    Runs of saved strategies are recorded (in the background) so the dashboard can show the
    latest result; inline previews are not stored. Inline configs need no sign-in at all — that is
    the public preview the whole product is built around.
    """
    strategy_id = _valid_id(request.strategy_id) if request.strategy_id else None
    if strategy_id:
        config = _load_saved_config(strategy_id, user)
    elif request.config is not None:
        config = request.config
    else:
        raise HTTPException(status_code=400, detail="Provide strategy_id or config")

    coin = normalize_coin(getattr(config, "coin", "BTC"))
    try:
        if coin == "BTC":
            df = get_btc_data(config.timeframe, config.lookback_days, config.start_date, config.end_date)
        else:
            df = get_market_data(coin, config.timeframe, config.lookback_days, config.start_date, config.end_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    needs_atr = bool(config.trailing_stop_atr or config.stop_loss_atr or config.take_profit_atr)
    needs_news = (
        getattr(config, "news_block_long_below", None) is not None
        or getattr(config, "news_block_short_above", None) is not None
        or bool(getattr(config, "news_emergency_exit_score", None))
    )
    extra = [f"atr_{config.trailing_stop_atr_period}"] if needs_atr else []
    if needs_news:
        extra.append("news_sentiment")
    # Only the active direction's rules: switching "both" back to "long" should not keep
    # rendering the short side's indicators on the chart.
    rules = []
    if config.direction in ("long", "both"):
        rules += config.buy_rules + config.sell_rules + config.filters
    if config.direction in ("short", "both"):
        rules += config.short_rules + config.cover_rules + config.short_filters
    try:
        # Sentiment indicators, funding rates and higher-timeframe candles are fetched on demand,
        # so this can fail on the network too.
        df = compute_mtf_indicators(df, rules, coin, config.timeframe, extra, exchange=config.exchange)
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    times_ms = (df["timestamp"].astype("int64") // 1_000_000).to_numpy()
    # Sub-candles are needed wherever execution happens inside a candle: protective exits, the
    # isolated-margin liquidation, and price-crossing rules that fill at a level rather than a close.
    needs_intrabar = bool(
        config.stop_loss_pct
        or config.take_profit_pct
        or config.stop_loss_atr
        or config.take_profit_atr
        or config.trailing_stop_pct
        or config.trailing_stop_atr
        or config.max_drawdown_pct
        or config.breakeven_trigger_pct
        or config.partial_tp_pct
        or config.leverage > 1.0
        or any(r.indicator == "price" and r.comparator in ("crosses_above", "crosses_below")
               for r in rules)
    )
    intrabar = None
    if needs_intrabar and len(times_ms) > 0:
        try:
            if coin == "BTC":
                intrabar = get_intrabar_data(
                    config.timeframe,
                    int(times_ms[0]),
                    int(times_ms[-1]) + timeframe_ms(config.timeframe) - 1,
                )
            else:
                intrabar = get_intrabar_data(
                    config.timeframe,
                    int(times_ms[0]),
                    int(times_ms[-1]) + timeframe_ms(config.timeframe) - 1,
                    coin=coin,
                )
        except MarketDataError as exc:
            log.warning("Intrabar sub-candles unavailable, falling back to strategy OHLC: %s", exc)

    # Real published funding schedule, when the strategy asks for it. ``get_funding_rates`` never
    # raises: a coin whose perpetual did not exist yet simply accrues no funding.
    funding_rates = None
    if config.funding_mode == "historical" and len(times_ms) > 0:
        funding_rates = get_funding_rates(
            coin,
            int(times_ms[0]),
            int(times_ms[-1]) + timeframe_ms(config.timeframe),
            exchange=config.exchange,
        )

    output = run_backtest(df, config, intrabar=intrabar, funding_rates=funding_rates)

    if strategy_id:
        output.result.strategy_id = strategy_id
        output.result.id = str(uuid.uuid4())
        background_tasks.add_task(_save_result, output.result, times_ms, output.equity)

    # Returned directly: orjson serialises the numpy arrays without a per-element Python pass.
    return ORJSONResponse(_payload(df, times_ms, output, coin=coin))


# ── Research suite ───────────────────────────────────────────────────────────
# Every route here is declared before GET /{strategy_id} so a literal path segment is never read
# as a strategy id.

@router.post("/optimize", response_model=OptimizeResponse)
def optimize_endpoint(request: OptimizeRequest):
    """Grid-search 1 or 2 parameters over one strategy's candles and score every combination."""
    try:
        return run_optimization(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/walk-forward", response_model=WalkForwardResponse)
def walk_forward_endpoint(request: WalkForwardRequest):
    """Validate a strategy fold by fold on data it was never fitted to."""
    try:
        return run_walk_forward(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/portfolio", response_model=PortfolioResponse)
def portfolio_endpoint(request: PortfolioRequest):
    """Run one strategy across several coins at once and combine them into one portfolio curve."""
    try:
        return run_portfolio_backtest(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/monte-carlo", response_model=MonteCarloSummary)
def monte_carlo_endpoint(request: MonteCarloRequest):
    """Backtest once, then re-sequence the trades thousands of times: drawdown and ruin risk."""
    try:
        summary = run_monte_carlo(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    # The summary was validated when it was built; skip a second pass over every band and path.
    return ORJSONResponse(summary.model_dump())


@router.get("/{strategy_id}")
def get_backtest_result(strategy_id: str, user: OptionalUserDep):
    """Most recent stored backtest result for a strategy."""
    strategy_id = _valid_id(strategy_id)
    _require_readable(strategy_id, user)
    try:
        rows = (
            get_supabase().table("backtest_results")
            .select("*")
            .eq("strategy_id", strategy_id)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
            .data
        )
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to load results: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=404, detail="No backtest results found")
    return rows[0]
