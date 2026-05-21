from __future__ import annotations

import logging
from typing import List

from asset_allocation_contracts.strategy import (
    StrategyRiskProfileConfig,
    StrategyRiskProfileDetail,
    StrategyRiskProfileSummary,
)
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from api.service.dependencies import validate_auth
from core.strategy_risk_profile_repository import StrategyRiskProfileRepository

logger = logging.getLogger(__name__)

router = APIRouter()


class StrategyRiskProfileUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = ""
    config: StrategyRiskProfileConfig


def _require_postgres_dsn(request: Request) -> str:
    settings = request.app.state.settings
    dsn = str(settings.postgres_dsn or "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="Postgres is required for strategy risk profile features.")
    return dsn


def _build_detail_response(profile: dict[str, object]) -> StrategyRiskProfileDetail:
    config = profile.get("config") or {}
    position_policy = config.get("positionPolicy") if isinstance(config, dict) else None
    regime_gate = position_policy.get("regimeGate") if isinstance(position_policy, dict) else None
    return StrategyRiskProfileDetail.model_validate(
        {
            "name": profile.get("name"),
            "description": profile.get("description") or "",
            "presetClass": profile.get("presetClass"),
            "version": int(profile.get("version") or 1),
            "isSystem": bool(profile.get("isSystem")),
            "usageCount": int(profile.get("usageCount") or 0),
            "updatedAt": profile.get("updatedAt"),
            "regimeGate": regime_gate,
            "config": config,
        }
    )


@router.get("/", response_model=List[StrategyRiskProfileSummary])
async def list_strategy_risk_profiles(request: Request) -> List[dict[str, object]]:
    validate_auth(request)
    repo = StrategyRiskProfileRepository(_require_postgres_dsn(request))
    return repo.list_strategy_risk_profiles()


@router.get("/{name}/detail", response_model=StrategyRiskProfileDetail)
async def get_strategy_risk_profile_detail(name: str, request: Request) -> StrategyRiskProfileDetail:
    validate_auth(request)
    repo = StrategyRiskProfileRepository(_require_postgres_dsn(request))
    profile = repo.get_strategy_risk_profile(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Strategy risk profile '{name}' not found")
    return _build_detail_response(profile)


@router.post("/")
async def save_strategy_risk_profile(payload: StrategyRiskProfileUpsertRequest, request: Request) -> dict[str, object]:
    validate_auth(request)
    repo = StrategyRiskProfileRepository(_require_postgres_dsn(request))
    try:
        saved = repo.save_strategy_risk_profile(
            name=payload.name,
            description=payload.description,
            config=payload.config.model_dump(exclude_none=True),
        )
        return {
            "status": "success",
            "message": f"Strategy risk profile '{payload.name}' saved successfully",
            "version": int(saved["version"]),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to save strategy risk profile '%s'.", payload.name)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/{name}")
async def delete_strategy_risk_profile(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    repo = StrategyRiskProfileRepository(_require_postgres_dsn(request))
    try:
        profile = repo.get_strategy_risk_profile(name)
        if not profile:
            raise HTTPException(status_code=404, detail=f"Strategy risk profile '{name}' not found")
        if bool(profile.get("isSystem")):
            raise HTTPException(
                status_code=409,
                detail=f"Strategy risk profile '{name}' is a system preset and cannot be deleted.",
            )
        references = repo.get_strategy_risk_profile_references(name)
        if references["strategies"]:
            strategy_refs = ", ".join(references["strategies"])
            raise HTTPException(
                status_code=409,
                detail=f"Strategy risk profile '{name}' is still referenced by strategies [{strategy_refs}].",
            )
        deleted = repo.delete_strategy_risk_profile(name)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Strategy risk profile '{name}' not found")
        return {"status": "success", "message": f"Strategy risk profile '{name}' deleted successfully"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to delete strategy risk profile '%s'.", name)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
