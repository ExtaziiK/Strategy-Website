"""Saved strategies, scoped to their owner.

Sign-in is optional, so every strategy is in one of two states:

- **owned** (``user_id`` set) — private: only that user can see, run, edit or delete it;
- **unowned** (``user_id IS NULL``) — legacy/public: visible to everyone, exactly as it was before
  sign-in existed, and claimable with ``POST /auth/claim-legacy``.

The ``user_id`` column is additive (``deploy/supabase/003_auth_profiles.sql``). Until that migration
has been applied the column does not exist, so every read falls back to the pre-auth column list and
every strategy behaves as unowned — an un-migrated deployment keeps working unchanged.
"""
import logging
import uuid

from fastapi import APIRouter, HTTPException

from app.database import DatabaseNotConfigured, get_supabase
from app.models import StrategyCreate, StrategyResponse
from app.services.auth_service import OptionalUserDep

log = logging.getLogger(__name__)
router = APIRouter()

STRATEGY_COLUMNS = "id,name,config,user_id,created_at"
LEGACY_STRATEGY_COLUMNS = "id,name,config,created_at"  # before migration 003 added user_id
SUMMARY_COLUMNS = "strategy_id,final_balance,roi_pct,win_rate,total_trades,max_drawdown,total_fees,created_at"

NOT_FOUND_DETAIL = "Strategy not found"
SIGN_IN_DETAIL = "Sign in required to modify this strategy"
FORBIDDEN_DETAIL = "You do not have permission to modify this strategy"


def _db():
    try:
        return get_supabase()
    except DatabaseNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _valid_id(strategy_id: str) -> str:
    try:
        return str(uuid.UUID(strategy_id))
    except ValueError:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from None


def _missing_user_id_column(exc: BaseException) -> bool:
    """Has migration 003 not been applied to this database yet?"""
    text = str(exc).lower()
    return "user_id" in text and ("does not exist" in text or "42703" in text
                                  or "could not find" in text)


def _visible(rows: list[dict], user: dict | None) -> list[dict]:
    """Second line of defence behind the query filter, for backends that ignore ``or_``/``is_``."""
    user_id = user["id"] if user else None
    return [row for row in rows if not row.get("user_id") or row["user_id"] == user_id]


def _owned_by_other(row: dict, user: dict | None) -> bool:
    owner = row.get("user_id")
    return bool(owner) and (user is None or owner != user["id"])


@router.get("/", response_model=list[StrategyResponse])
def list_strategies(user: OptionalUserDep):
    """A signed-in user's own strategies plus the legacy ones; anonymous sees only the legacy ones."""
    db = _db()

    def query(scoped: bool):
        q = db.table("strategies").select(STRATEGY_COLUMNS if scoped else LEGACY_STRATEGY_COLUMNS)
        if scoped:
            # Never another user's private strategies, signed in or not.
            q = q.or_(f"user_id.eq.{user['id']},user_id.is.null") if user else q.is_("user_id", "null")
        return q.order("created_at", desc=True).execute().data or []

    try:
        strategies = _visible(query(scoped=True), user)
    except Exception as exc:
        if not _missing_user_id_column(exc):
            raise HTTPException(status_code=502, detail=f"Failed to list strategies: {exc}") from exc
        try:
            strategies = query(scoped=False)
        except Exception as inner:
            raise HTTPException(status_code=502, detail=f"Failed to list strategies: {inner}") from inner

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


def _load(strategy_id: str, columns: str = STRATEGY_COLUMNS) -> dict | None:
    """One strategy row, or ``None``. Falls back to the pre-migration column list."""
    db = _db()
    try:
        rows = db.table("strategies").select(columns).eq("id", strategy_id).limit(1).execute().data
    except HTTPException:
        raise
    except Exception as exc:
        if not _missing_user_id_column(exc):
            raise HTTPException(status_code=502, detail=f"Failed to get strategy: {exc}") from exc
        try:
            rows = (db.table("strategies").select(LEGACY_STRATEGY_COLUMNS)
                    .eq("id", strategy_id).limit(1).execute().data)
        except Exception as inner:
            raise HTTPException(status_code=502, detail=f"Failed to get strategy: {inner}") from inner
    return rows[0] if rows else None


@router.get("/{strategy_id}", response_model=StrategyResponse)
def get_strategy(strategy_id: str, user: OptionalUserDep):
    strategy_id = _valid_id(strategy_id)
    row = _load(strategy_id)
    # Someone else's private strategy is indistinguishable from one that does not exist.
    if row is None or _owned_by_other(row, user):
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return row


@router.post("/", response_model=StrategyResponse)
def create_strategy(strategy: StrategyCreate, user: OptionalUserDep):
    record = {"id": str(uuid.uuid4()), "name": strategy.name, "config": strategy.config.model_dump()}
    if user:
        record["user_id"] = user["id"]  # anonymous saves stay unowned/legacy
    db = _db()
    try:
        rows = db.table("strategies").insert(record).execute().data
    except HTTPException:
        raise
    except Exception as exc:
        if not (user and _missing_user_id_column(exc)):
            raise HTTPException(status_code=502, detail=f"Failed to save strategy: {exc}") from exc
        # Migration 003 has not been applied, so there is nowhere to record the owner. Saving the
        # strategy as a legacy/unowned row beats refusing it; `POST /auth/claim-legacy` takes
        # ownership of it once the column exists.
        log.warning("Saving strategy without user_id (migration 003 not applied yet): %s", exc)
        legacy_record = {key: value for key, value in record.items() if key != "user_id"}
        try:
            rows = db.table("strategies").insert(legacy_record).execute().data
        except Exception as inner:
            raise HTTPException(status_code=502, detail=f"Failed to save strategy: {inner}") from inner
    if not rows:
        raise HTTPException(status_code=500, detail="Insert returned no data; check the Supabase table schema")
    return rows[0]


def _require_can_modify(strategy_id: str, user: dict | None) -> dict:
    """Load a strategy for mutation, or raise 404 / 401 / 403."""
    existing = _load(strategy_id, columns="id,user_id")
    if existing is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    if existing.get("user_id"):
        if user is None:
            raise HTTPException(status_code=401, detail=SIGN_IN_DETAIL)
        if existing["user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail=FORBIDDEN_DETAIL)
    return existing


@router.put("/{strategy_id}", response_model=StrategyResponse)
def update_strategy(strategy_id: str, strategy: StrategyCreate, user: OptionalUserDep):
    strategy_id = _valid_id(strategy_id)
    _require_can_modify(strategy_id, user)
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
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return rows[0]


@router.delete("/{strategy_id}")
def delete_strategy(strategy_id: str, user: OptionalUserDep):
    strategy_id = _valid_id(strategy_id)
    existing = _load(strategy_id, columns="id,user_id")
    # Deleting an id that is already gone stays a success, as it always has been. Only an existing
    # row that belongs to someone else is refused.
    if existing is not None and existing.get("user_id"):
        if user is None:
            raise HTTPException(status_code=401, detail=SIGN_IN_DETAIL)
        if existing["user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail=FORBIDDEN_DETAIL)
    db = _db()
    try:
        # Results first: works whether or not the foreign key cascades.
        db.table("backtest_results").delete().eq("strategy_id", strategy_id).execute()
        db.table("strategies").delete().eq("id", strategy_id).execute()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to delete strategy: {exc}") from exc
    return {"detail": "Strategy deleted"}
