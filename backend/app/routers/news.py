"""Live crypto news pulse & sentiment scoring endpoint (``GET /news/``)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.coins import SUPPORTED_COINS
from app.services.news_fetcher import get_live_news

router = APIRouter()


@router.get("/")
def list_live_news(
    coin: str | None = Query(default=None, description="Optional coin filter (BTC, ETH, SOL, DOGE, HYPE, XMR)"),
    limit: int = Query(default=25, ge=1, le=100),
):
    """Return live 24h crypto news sentiment summary and scored breaking headlines."""
    normalized: str | None = None
    if coin is not None and coin.strip() and coin.strip().upper() != "ALL":
        sym = coin.strip().upper()
        if sym not in SUPPORTED_COINS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported coin '{coin}'. Choose one of: {', '.join(SUPPORTED_COINS)} or ALL",
            )
        normalized = sym
    return get_live_news(coin=normalized, limit=limit)
