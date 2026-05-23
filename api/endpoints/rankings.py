from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, List, Literal

from asset_allocation_contracts.strategy import (
    RankingSchemaDraftGenerationRequest,
    RankingSchemaDraftGenerationResponse,
)
from asset_allocation_runtime_common.ranking_engine.service import (
    FullHistoryRankingClaimGuardError,
    materialize_strategy_rankings,
    preview_strategy_rankings,
)
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from api.service.dependencies import get_ai_relay_gateway, require_ai_relay_access, validate_auth
from api.service.openai_responses_gateway import AiRelayGatewayError
from api.service.ranking_draft_generation import (
    RankingDraftGenerationUpstreamError,
    RankingDraftGenerationValidationError,
    generate_ranking_schema_draft,
)
from core.results_freshness import acknowledge_manual_full_ranking_refresh
from core.ranking_engine.catalog import list_gold_ranking_catalog
from core.ranking_engine.compat import legacy_ranking_regime_gate_payload, normalize_ranking_schema_config_payload
from core.ranking_engine.contracts import RankingMaterializationSummary, RankingSchemaConfig
from core.ranking_repository import RankingRepository
from core.universe_repository import UniverseRepository

logger = logging.getLogger(__name__)

router = APIRouter()


class RankingCatalogColumnResponse(BaseModel):
    name: str
    dataType: str
    valueKind: str


class RankingCatalogTableResponse(BaseModel):
    name: str
    asOfColumn: str
    columns: list[RankingCatalogColumnResponse]


class RankingCatalogResponse(BaseModel):
    source: str
    tables: list[RankingCatalogTableResponse]


class RankingSchemaSummaryResponse(BaseModel):
    name: str
    description: str = ""
    version: int = 1
    archived: bool = False
    usageCount: int = 0
    status: Literal["draft", "active", "deprecated"] = "active"
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"
    thesis: str = ""
    whatToMonitor: list[str] = Field(default_factory=list)
    updatedAt: datetime | None = None
    legacyRegimeGate: dict[str, Any] | None = None


class RankingSchemaRevisionResponse(BaseModel):
    name: str
    version: int = 1
    description: str = ""
    config: RankingSchemaConfig
    status: Literal["draft", "active", "deprecated"] = "active"
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"
    thesis: str = ""
    whatToMonitor: list[str] = Field(default_factory=list)
    configHash: str | None = None
    createdAt: datetime | None = None


class RankingSchemaDetailResponse(BaseModel):
    rankingSchema: RankingSchemaSummaryResponse
    activeRevision: RankingSchemaRevisionResponse | None = None
    revisions: list[RankingSchemaRevisionResponse] = Field(default_factory=list)


class RankingSchemaUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = ""
    status: Literal["draft", "active", "deprecated"] = "active"
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"
    thesis: str = ""
    whatToMonitor: list[str] = Field(default_factory=list)
    config: RankingSchemaConfig


class RankingPreviewRequest(BaseModel):
    strategyName: str = Field(..., min_length=1, max_length=128)
    asOfDate: date
    limit: int = Field(default=25, ge=1, le=100)
    schemaName: str | None = Field(default=None, min_length=1, max_length=128)
    schemaPayload: RankingSchemaConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_schema_alias(cls, payload: Any) -> Any:
        if isinstance(payload, dict) and "schema" in payload and "schemaPayload" not in payload:
            normalized = dict(payload)
            normalized["schemaPayload"] = normalized.pop("schema")
            return normalized
        return payload

    @model_validator(mode="after")
    def validate_schema_source(self) -> "RankingPreviewRequest":
        if not self.schemaName and self.schemaPayload is None:
            raise ValueError("schemaName or schema is required.")
        return self


class RankingPreviewRowResponse(BaseModel):
    symbol: str
    rank: int
    score: float


class RankingPreviewResponse(BaseModel):
    strategyName: str
    asOfDate: date
    rowCount: int
    rows: list[RankingPreviewRowResponse]
    warnings: list[str] = Field(default_factory=list)


class RankingMaterializeRequest(BaseModel):
    strategyName: str = Field(..., min_length=1, max_length=128)
    startDate: date | None = None
    endDate: date | None = None
    allowFullReprocess: bool = False
    fullReprocessReason: str | None = Field(default=None, min_length=1, max_length=2048)

    @model_validator(mode="after")
    def validate_full_reprocess_controls(self) -> "RankingMaterializeRequest":
        if self.allowFullReprocess:
            if self.startDate is None or self.endDate is None:
                raise ValueError("allowFullReprocess requires explicit startDate and endDate.")
            if not str(self.fullReprocessReason or "").strip():
                raise ValueError("allowFullReprocess requires fullReprocessReason.")
        return self


def _require_postgres_dsn(request: Request) -> str:
    settings = request.app.state.settings
    dsn = str(settings.postgres_dsn or "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="Postgres is required for ranking features.")
    return dsn


def _build_detail_response(schema: dict[str, Any]) -> RankingSchemaDetailResponse:
    return RankingSchemaDetailResponse(
        rankingSchema=_build_summary_response(schema),
        activeRevision=None,
        revisions=[],
    )


def _build_summary_response(schema: dict[str, Any]) -> RankingSchemaSummaryResponse:
    config = schema.get("config") or {}
    return RankingSchemaSummaryResponse(
        name=str(schema.get("name") or ""),
        description=str(schema.get("description") or ""),
        version=int(schema.get("version") or 1),
        archived=bool(schema.get("archived") or False),
        usageCount=int(schema.get("usageCount") or 0),
        status=str(schema.get("status") or "active"),
        intendedUse=str(schema.get("intendedUse") or "research"),
        thesis=str(schema.get("thesis") or ""),
        whatToMonitor=[
            str(item).strip() for item in (schema.get("whatToMonitor") or []) if str(item).strip()
        ],
        updatedAt=schema.get("updatedAt") or schema.get("updated_at"),
        legacyRegimeGate=legacy_ranking_regime_gate_payload(config),
    )


def _build_revision_response(schema: dict[str, Any]) -> RankingSchemaRevisionResponse:
    return RankingSchemaRevisionResponse(
        name=str(schema.get("name") or ""),
        version=int(schema.get("version") or 1),
        description=str(schema.get("description") or ""),
        config=RankingSchemaConfig.model_validate(normalize_ranking_schema_config_payload(schema.get("config") or {})),
        status=str(schema.get("status") or "active"),
        intendedUse=str(schema.get("intendedUse") or "research"),
        thesis=str(schema.get("thesis") or ""),
        whatToMonitor=[
            str(item).strip() for item in (schema.get("whatToMonitor") or []) if str(item).strip()
        ],
        configHash=schema.get("configHash") or schema.get("config_hash"),
        createdAt=schema.get("publishedAt") or schema.get("published_at") or schema.get("createdAt") or schema.get("created_at"),
    )


def _build_library_detail_response(repo: RankingRepository, name: str) -> RankingSchemaDetailResponse:
    schema = repo.get_ranking_schema(name)
    if not schema:
        raise HTTPException(status_code=404, detail=f"Ranking schema '{name}' not found")
    active_revision = repo.get_ranking_schema_revision(name)
    revisions = repo.list_ranking_schema_revisions(name)
    return RankingSchemaDetailResponse(
        rankingSchema=_build_summary_response(schema),
        activeRevision=_build_revision_response(active_revision) if active_revision else None,
        revisions=[_build_revision_response(revision) for revision in revisions],
    )


@router.get("/", response_model=List[RankingSchemaSummaryResponse])
async def list_ranking_schemas(request: Request) -> List[RankingSchemaSummaryResponse]:
    validate_auth(request)
    repo = RankingRepository(_require_postgres_dsn(request))
    return [_build_summary_response(item) for item in repo.list_ranking_schemas()]


@router.get("/catalog", response_model=RankingCatalogResponse)
async def get_ranking_catalog(request: Request) -> RankingCatalogResponse:
    validate_auth(request)
    try:
        return RankingCatalogResponse.model_validate(list_gold_ranking_catalog(_require_postgres_dsn(request)))
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Ranking catalog load failed.")
        raise HTTPException(status_code=500, detail=f"Failed to load ranking catalog: {exc}") from exc


@router.post("/generate-draft", response_model=RankingSchemaDraftGenerationResponse)
async def generate_ranking_draft(
    payload: RankingSchemaDraftGenerationRequest,
    request: Request,
) -> RankingSchemaDraftGenerationResponse:
    auth_context = require_ai_relay_access(request)
    gateway = get_ai_relay_gateway(request)
    try:
        gateway.assert_ready()
        dsn = _require_postgres_dsn(request)
        catalog = list_gold_ranking_catalog(dsn)
        universe_repo = UniverseRepository(dsn)
        universes = universe_repo.list_universe_configs()
        if payload.universeConfigNameHint and not _universe_exists(universes, payload.universeConfigNameHint):
            raise HTTPException(
                status_code=400,
                detail=f"Universe config '{payload.universeConfigNameHint}' not found.",
            )
        response = await generate_ranking_schema_draft(
            gateway=gateway,
            auth_context=auth_context,
            request_payload=payload,
            catalog=catalog,
            universes=universes,
        )
        if payload.previewStrategyName and payload.previewAsOfDate:
            preview = preview_strategy_rankings(
                dsn,
                strategy_name=payload.previewStrategyName,
                schema=response.draft.config,
                as_of_date=payload.previewAsOfDate,
                limit=payload.previewSampleLimit,
            )
            response = RankingSchemaDraftGenerationResponse.model_validate(
                {**response.model_dump(mode="python"), "preview": preview}
            )
        return response
    except HTTPException:
        raise
    except AiRelayGatewayError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except RankingDraftGenerationUpstreamError as exc:
        logger.warning("Ranking draft generation returned invalid upstream output: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RankingDraftGenerationValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Ranking draft generation failed.")
        raise HTTPException(status_code=500, detail="Failed to generate ranking draft.") from exc


def _universe_exists(universes: list[dict[str, Any]], name: str) -> bool:
    normalized = str(name or "").strip()
    return any(str(item.get("name") or "").strip() == normalized for item in universes)


@router.get("/{name}/detail", response_model=RankingSchemaDetailResponse)
async def get_ranking_schema_detail(name: str, request: Request) -> RankingSchemaDetailResponse:
    validate_auth(request)
    repo = RankingRepository(_require_postgres_dsn(request))
    return _build_library_detail_response(repo, name)


@router.get("/{name}/revisions/{version}", response_model=RankingSchemaRevisionResponse)
async def get_ranking_schema_revision(name: str, version: int, request: Request) -> RankingSchemaRevisionResponse:
    validate_auth(request)
    repo = RankingRepository(_require_postgres_dsn(request))
    schema = repo.get_ranking_schema_revision(name, version=version)
    if not schema:
        raise HTTPException(status_code=404, detail=f"Ranking schema '{name}' version {version} not found")
    return _build_revision_response(schema)


@router.post("/")
async def save_ranking_schema(payload: RankingSchemaUpsertRequest, request: Request) -> dict[str, Any]:
    validate_auth(request)
    dsn = _require_postgres_dsn(request)
    repo = RankingRepository(dsn)
    try:
        saved = repo.save_ranking_schema(
            name=payload.name,
            description=payload.description,
            status=payload.status,
            intended_use=payload.intendedUse,
            thesis=payload.thesis,
            what_to_monitor=payload.whatToMonitor,
            config=payload.config.model_dump(exclude_none=True),
        )
        return {
            "status": "success",
            "message": f"Ranking schema '{payload.name}' saved successfully",
            "version": int(saved["version"]),
        }
    except Exception as exc:
        logger.exception("Failed to save ranking schema '%s'.", payload.name)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/{name}")
async def delete_ranking_schema(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    repo = RankingRepository(_require_postgres_dsn(request))
    try:
        archived = repo.archive_ranking_schema(name)
        if not archived:
            raise HTTPException(status_code=404, detail=f"Ranking schema '{name}' not found")
        return {"status": "success", "message": f"Ranking schema '{name}' archived successfully"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to delete ranking schema '%s'.", name)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/preview", response_model=RankingPreviewResponse)
async def preview_rankings(payload: RankingPreviewRequest, request: Request) -> RankingPreviewResponse:
    validate_auth(request)
    dsn = _require_postgres_dsn(request)
    repo = RankingRepository(dsn)
    try:
        ranking_schema = payload.schemaPayload
        if ranking_schema is None:
            schema_record = repo.get_ranking_schema(str(payload.schemaName))
            if not schema_record:
                raise HTTPException(status_code=404, detail=f"Ranking schema '{payload.schemaName}' not found")
            ranking_schema = RankingSchemaConfig.model_validate(
                normalize_ranking_schema_config_payload(schema_record.get("config") or {})
            )
        preview = preview_strategy_rankings(
            dsn,
            strategy_name=payload.strategyName,
            schema=ranking_schema,
            as_of_date=payload.asOfDate,
            limit=payload.limit,
        )
        return RankingPreviewResponse.model_validate(preview)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Ranking preview failed.")
        raise HTTPException(status_code=500, detail=f"Failed to preview rankings: {exc}") from exc


@router.post("/materialize", response_model=RankingMaterializationSummary)
async def materialize_rankings(payload: RankingMaterializeRequest, request: Request) -> RankingMaterializationSummary:
    validate_auth(request)
    dsn = _require_postgres_dsn(request)
    try:
        result = materialize_strategy_rankings(
            dsn,
            strategy_name=payload.strategyName,
            start_date=payload.startDate,
            end_date=payload.endDate,
            triggered_by="api",
            allow_full_reprocess=payload.allowFullReprocess,
            full_reprocess_reason=payload.fullReprocessReason,
        )
        if payload.allowFullReprocess:
            acknowledge_manual_full_ranking_refresh(
                dsn,
                strategy_name=payload.strategyName,
                run_id=str(result.get("runId") or "").strip() or None,
            )
        return RankingMaterializationSummary.model_validate(result)
    except FullHistoryRankingClaimGuardError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Ranking materialization failed.")
        raise HTTPException(status_code=500, detail=f"Failed to materialize rankings: {exc}") from exc
