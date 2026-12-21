import logging
import uuid

from fastapi import APIRouter, HTTPException

from app.database import DatabaseNotConfigured, get_supabase
from app.models import StrategyCreate, StrategyResponse

log = logging.getLogger(__name__)
router = APIRouter()

STRATEGY_COLUMNS = "id,name,config,created_at"
SUMMARY_COLUMNS = "strategy_id,final_balance,roi_pct,win_rate,total_trades,max_drawdown,total_fees,created_at"


def _db():
    try:
        return get_supabase()
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _valid_id(strategy_id: str) -> str:
    try:
        return str(uuid.UUID(strategy_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Strategy not found") from None


@router.get("/", response_model=list[StrategyResponse])
def list_strategies():
    db = _db()
    try:
        strategies = db.table("strategies").select(STRATEGY_COLUMNS).order("created_at", desc=True).execute().data or []
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to list strategies: {exc}") from exc

    if strategies:
        try:
            rows = (
                db.table("backtest_results")
                .select(SUMMARY_COLUMNS)
                .in_("strategy_id", [s["id"] for s in strategies])
                .order("created_at", desc=True)  # newest first, so the first row per strategy is its latest
                .execute()
                .data
                or []
            )
            latest: dict[str, dict] = {}
            for row in rows:
                latest.setdefault(row["strategy_id"], row)
            for s in strategies:
                s["last_result"] = latest.get(s["id"])
        except Exception as exc:  # the list is still useful without results
            log.warning("Fetching last results failed (non-fatal): %s", exc)
    return strategies


@router.get("/{strategy_id}", response_model=StrategyResponse)
def get_strategy(strategy_id: str):
    strategy_id = _valid_id(strategy_id)
    try:
        rows = _db().table("strategies").select(STRATEGY_COLUMNS).eq("id", strategy_id).limit(1).execute().data
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to get strategy: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return rows[0]


@router.post("/", response_model=StrategyResponse)
def create_strategy(strategy: StrategyCreate):
    record = {"id": str(uuid.uuid4()), "name": strategy.name, "config": strategy.config.model_dump()}
    try:
        rows = _db().table("strategies").insert(record).execute().data
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to save strategy: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=500, detail="Insert returned no data; check the Supabase table schema")
    return rows[0]


@router.put("/{strategy_id}", response_model=StrategyResponse)
def update_strategy(strategy_id: str, strategy: StrategyCreate):
    strategy_id = _valid_id(strategy_id)
    try:
        rows = (
            _db().table("strategies")
            .update({"name": strategy.name, "config": strategy.config.model_dump()})
            .eq("id", strategy_id)
            .execute()
            .data
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to update strategy: {exc}") from exc
    if not rows:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return rows[0]


@router.delete("/{strategy_id}")
def delete_strategy(strategy_id: str):
    strategy_id = _valid_id(strategy_id)
    db = _db()
    try:
        # Results first: works whether or not the foreign key cascades.
        db.table("backtest_results").delete().eq("strategy_id", strategy_id).execute()
        db.table("strategies").delete().eq("id", strategy_id).execute()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to delete strategy: {exc}") from exc
    return {"detail": "Strategy deleted"}
