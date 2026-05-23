from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from asset_allocation_contracts.market_signals import SignalActivityScreenResponse
from api.service.dependencies import get_settings, validate_auth
from core.market_signals_repository import MarketSignalsRepository

router = APIRouter()


def _get_repo(request: Request) -> MarketSignalsRepository:
    dsn = str(get_settings(request).postgres_dsn or "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="Postgres is required for Market Signals.")
    return MarketSignalsRepository(dsn)


@router.get("/activity", response_model=SignalActivityScreenResponse)
def get_market_signal_activity(
    request: Request,
    sources: Optional[list[str]] = Query(default=None),
    from_date: Optional[date] = Query(default=None, alias="from"),
    to_date: Optional[date] = Query(default=None),
    symbol: Optional[str] = Query(default=None),
    query: Optional[str] = Query(default=None, min_length=1, max_length=128),
    activity_types: Optional[list[str]] = Query(default=None),
    mapping_statuses: Optional[list[str]] = Query(default=None),
    minimum_size: Optional[float] = Query(default=None, ge=0),
    minimum_count: Optional[int] = Query(default=None, ge=0),
    limit: int = Query(default=250, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> SignalActivityScreenResponse:
    validate_auth(request)
    repo = _get_repo(request)
    try:
        return repo.get_activity(
            sources=sources,
            from_date=from_date,
            to_date=to_date,
            symbol=symbol,
            query=query,
            activity_types=activity_types,
            mapping_statuses=mapping_statuses,
            minimum_size=minimum_size,
            minimum_count=minimum_count,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
