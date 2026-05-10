from __future__ import annotations

import os
from typing import Any, Literal

from asset_allocation_contracts.options import (
    OptionChainSnapshot,
    OptionDataQualityGateSet,
    OptionLegGroup,
    OptionLifecycleGateSet,
    OptionRiskEvaluation,
    OptionRiskLimitSet,
    OptionStrategyLadderResponse,
    OptionStrategyTemplate,
    canonical_option_strategy_ladder,
    canonical_option_strategy_templates,
)
from asset_allocation_runtime_common.backtesting.options import (
    UnsupportedOptionStrategyError,
    build_option_payoff_profile,
    evaluate_option_research_risk,
    normalize_option_leg_group,
)
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError, model_validator

from api.service.dependencies import validate_auth
from core.config_library_repository import ConfigLibraryRepository
from core.option_strategy_approval_repository import OptionStrategyApprovalRepository

router = APIRouter()


class OptionStrategyConfigModel(BaseModel):
    legGroup: OptionLegGroup
    stockBasis: float | None = Field(default=None, ge=0)
    payoffGridPrices: list[float] = Field(default_factory=list)
    riskLimits: OptionRiskLimitSet = Field(default_factory=OptionRiskLimitSet)
    dataQualityGates: OptionDataQualityGateSet = Field(
        default_factory=lambda: OptionDataQualityGateSet(maxQuoteAgeSeconds=900)
    )
    lifecycleGates: OptionLifecycleGateSet = Field(default_factory=OptionLifecycleGateSet)
    chainSnapshot: OptionChainSnapshot | None = None

    @model_validator(mode="after")
    def validate_grid_prices(self) -> "OptionStrategyConfigModel":
        if any(price < 0 for price in self.payoffGridPrices):
            raise ValueError("payoffGridPrices must be non-negative.")
        return self


class OptionStrategyValidationRequest(BaseModel):
    config: OptionStrategyConfigModel
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"


class OptionStrategyValidationResponse(BaseModel):
    strategy: OptionStrategyTemplate
    riskEvaluation: OptionRiskEvaluation | None = None
    blocked: bool
    blockReasons: list[str] = Field(default_factory=list)
    researchOnly: bool = True
    brokerPreviewSupported: bool = False
    liveSubmitSupported: bool = False


class OptionStrategyUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=2048)
    status: Literal["draft", "active", "deprecated"] = "active"
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"
    thesis: str = Field(default="", max_length=4096)
    whatToMonitor: list[str] = Field(default_factory=list)
    config: OptionStrategyConfigModel


_TEMPLATES_BY_ID = {template.strategyId: template for template in canonical_option_strategy_templates()}


def _require_postgres_dsn(request: Request) -> str:
    dsn = str(request.app.state.settings.postgres_dsn or "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="Postgres is required for option strategy configuration.")
    return dsn


def _actor(request: Request) -> str | None:
    context = validate_auth(request)
    return str(context.subject or "").strip() or None


def _option_research_kill_switch_active() -> bool:
    return str(os.environ.get("OPTION_RESEARCH_KILL_SWITCH") or "").strip().lower() in {"1", "true", "yes", "on"}


def _template_for_group(group: OptionLegGroup) -> OptionStrategyTemplate:
    try:
        return _TEMPLATES_BY_ID[group.strategyId]
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown option strategyId '{group.strategyId}'.") from exc


def _shape_blocked_response(
    *,
    template: OptionStrategyTemplate,
    risk_evaluation: OptionRiskEvaluation | None = None,
    block_reasons: list[str] | None = None,
) -> OptionStrategyValidationResponse:
    support = template.support
    return OptionStrategyValidationResponse(
        strategy=template,
        riskEvaluation=risk_evaluation,
        blocked=bool(block_reasons),
        blockReasons=block_reasons or [],
        researchOnly=True,
        brokerPreviewSupported=support.brokerPreviewSupported,
        liveSubmitSupported=False,
    )


def _validate_option_strategy_config(
    payload: OptionStrategyValidationRequest,
    *,
    kill_switch_active: bool,
) -> OptionStrategyValidationResponse:
    try:
        group = normalize_option_leg_group(payload.config.legGroup)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    template = _template_for_group(group)
    block_reasons: list[str] = []
    if not template.support.researchBacktestSupported:
        block_reasons.append(template.support.blockedReason or "Strategy family is not research-backtest supported.")
        return _shape_blocked_response(template=template, block_reasons=block_reasons)

    try:
        payoff = build_option_payoff_profile(group, stock_basis=payload.config.stockBasis)
        risk_evaluation = evaluate_option_research_risk(
            group,
            payoff=payoff,
            risk_limits=payload.config.riskLimits,
            data_quality_gates=payload.config.dataQualityGates,
            lifecycle_gates=payload.config.lifecycleGates,
            chain_snapshot=payload.config.chainSnapshot,
        )
    except (UnsupportedOptionStrategyError, ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    for result in risk_evaluation.gateResults:
        if result.blocking and result.status == "fail":
            block_reasons.append(result.message or result.code)
    if payload.intendedUse != "research":
        block_reasons.append("Options v1 is research-only; validation and production-candidate approval are blocked.")
    if kill_switch_active:
        block_reasons.append("Option research kill switch is active.")

    return _shape_blocked_response(
        template=template,
        risk_evaluation=risk_evaluation,
        block_reasons=block_reasons,
    )


def _audit(
    *,
    dsn: str | None,
    strategy_name: str | None,
    actor: str | None,
    event_type: str,
    response: OptionStrategyValidationResponse,
) -> dict[str, Any] | None:
    if not dsn:
        return None
    return OptionStrategyApprovalRepository(dsn).save_event(
        strategy_name=strategy_name,
        actor=actor,
        event_type=event_type,
        severity="error" if response.blocked else "info",
        blocked=response.blocked,
        summary="Option strategy request blocked." if response.blocked else "Option strategy request validated.",
        details=response.model_dump(mode="json"),
    )


@router.get("/ladder", response_model=OptionStrategyLadderResponse)
async def get_option_strategy_ladder(request: Request) -> OptionStrategyLadderResponse:
    validate_auth(request)
    return canonical_option_strategy_ladder()


@router.post("/validation", response_model=OptionStrategyValidationResponse)
async def validate_option_strategy(
    payload: OptionStrategyValidationRequest,
    request: Request,
) -> OptionStrategyValidationResponse:
    actor = _actor(request)
    response = _validate_option_strategy_config(payload, kill_switch_active=_option_research_kill_switch_active())
    dsn = str(request.app.state.settings.postgres_dsn or "").strip()
    _audit(dsn=dsn or None, strategy_name=None, actor=actor, event_type="validation", response=response)
    return response


@router.get("/")
async def list_option_strategies(request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return {"strategies": repo.list_configs("optionStrategy")}


@router.get("/{name}/detail")
async def get_option_strategy_detail(name: str, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    record = repo.get_config("optionStrategy", name)
    if not record:
        raise HTTPException(status_code=404, detail=f"Option strategy '{name}' not found.")
    return {
        "strategy": record,
        "activeRevision": repo.get_revision("optionStrategy", name),
        "revisions": repo.list_revisions("optionStrategy", name),
    }


@router.post("/")
async def save_option_strategy(payload: OptionStrategyUpsertRequest, request: Request) -> dict[str, Any]:
    actor = _actor(request)
    if payload.intendedUse != "research":
        validation = _validate_option_strategy_config(
            OptionStrategyValidationRequest(config=payload.config, intendedUse=payload.intendedUse),
            kill_switch_active=_option_research_kill_switch_active(),
        )
        dsn = _require_postgres_dsn(request)
        _audit(dsn=dsn, strategy_name=payload.name.strip(), actor=actor, event_type="save_block", response=validation)
        raise HTTPException(status_code=400, detail="Option strategy configs are research-only in v1.")

    validation = _validate_option_strategy_config(
        OptionStrategyValidationRequest(config=payload.config, intendedUse=payload.intendedUse),
        kill_switch_active=_option_research_kill_switch_active(),
    )
    dsn = _require_postgres_dsn(request)
    audit_event = _audit(dsn=dsn, strategy_name=payload.name.strip(), actor=actor, event_type="save", response=validation)
    if validation.blocked:
        raise HTTPException(status_code=400, detail={"message": "Option strategy validation failed.", "validation": validation.model_dump(mode="json")})

    config = payload.config.model_dump(mode="json")
    config["validation"] = validation.model_dump(mode="json")
    saved = ConfigLibraryRepository(dsn).save_config(
        "optionStrategy",
        name=payload.name.strip(),
        description=payload.description.strip(),
        config=config,
        status=payload.status,
        intended_use=payload.intendedUse,
        thesis=payload.thesis.strip(),
        what_to_monitor=[str(item).strip() for item in payload.whatToMonitor if str(item).strip()],
    )
    return {
        "status": "success",
        "message": f"Option strategy '{payload.name}' saved successfully",
        "version": int(saved["version"]),
        "validation": validation,
        "auditEvent": audit_event,
    }


@router.delete("/{name}")
async def archive_option_strategy(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    archived = ConfigLibraryRepository(_require_postgres_dsn(request)).archive_config("optionStrategy", name)
    if not archived:
        raise HTTPException(status_code=404, detail=f"Option strategy '{name}' not found.")
    return {"status": "success", "message": f"Option strategy '{name}' archived successfully"}


@router.get("/approval-audit/events")
async def list_option_strategy_approval_events(
    request: Request,
    strategyName: str | None = Query(default=None, min_length=1, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    validate_auth(request)
    events = OptionStrategyApprovalRepository(_require_postgres_dsn(request)).list_events(
        strategy_name=strategyName,
        limit=limit,
    )
    return {"events": events}
