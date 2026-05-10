from __future__ import annotations

import json
import uuid
from typing import Any

from asset_allocation_contracts.strategy import (
    RankingSchemaDraftGenerationRequest,
    RankingSchemaDraftGenerationResponse,
)
from pydantic import ValidationError

from api.service.ai_contracts_compat import AiChatRequest
from api.service.auth import AuthContext
from api.service.openai_responses_gateway import OpenAIResponsesGateway
from core.ranking_engine.contracts import RankingSchemaConfig


_GENERATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draft", "explanation", "assumptions", "warnings", "fieldsUsed", "unmappedSignals", "preview"],
    "properties": {
        "draft": {
            "type": "object",
            "additionalProperties": False,
            "required": ["identity", "config"],
            "properties": {
                "identity": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "name",
                        "version",
                        "status",
                        "description",
                        "intendedUse",
                        "thesis",
                        "whatToMonitor",
                    ],
                    "properties": {
                        "name": {"type": "string", "minLength": 1, "maxLength": 128},
                        "version": {"type": "integer", "enum": [1]},
                        "status": {"type": "string", "enum": ["draft"]},
                        "description": {"type": "string", "maxLength": 2048},
                        "intendedUse": {
                            "type": "string",
                            "enum": ["research", "validation", "production_candidate"],
                        },
                        "thesis": {"type": "string", "maxLength": 4096},
                        "whatToMonitor": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                },
                "config": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["universeConfigName", "groups", "overallTransforms"],
                    "properties": {
                        "universeConfigName": {
                            "anyOf": [{"type": "string", "minLength": 1, "maxLength": 128}, {"type": "null"}]
                        },
                        "groups": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"$ref": "#/$defs/rankingGroup"},
                        },
                        "overallTransforms": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/rankingTransform"},
                        },
                    },
                },
            },
        },
        "explanation": {"type": "string", "minLength": 1, "maxLength": 4096},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "fieldsUsed": {"type": "array", "items": {"$ref": "#/$defs/rankingFieldReference"}},
        "unmappedSignals": {"type": "array", "items": {"type": "string"}},
        "preview": {"anyOf": [{"$ref": "#/$defs/rankingPreview"}, {"type": "null"}]},
    },
    "$defs": {
        "rankingGroup": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "weight", "factors", "transforms"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 128},
                "weight": {"type": "number", "exclusiveMinimum": 0},
                "factors": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"$ref": "#/$defs/rankingFactor"},
                },
                "transforms": {"type": "array", "items": {"$ref": "#/$defs/rankingTransform"}},
            },
        },
        "rankingFactor": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "table", "column", "weight", "direction", "missingValuePolicy", "transforms"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 128},
                "table": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "maxLength": 128},
                "column": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "maxLength": 128},
                "weight": {"type": "number", "exclusiveMinimum": 0},
                "direction": {"type": "string", "enum": ["asc", "desc"]},
                "missingValuePolicy": {"type": "string", "enum": ["exclude", "zero"]},
                "transforms": {"type": "array", "items": {"$ref": "#/$defs/rankingTransform"}},
            },
        },
        "rankingTransform": {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "params"],
            "properties": {
                "type": {
                    "type": "string",
                    "enum": [
                        "percentile_rank",
                        "zscore",
                        "minmax",
                        "clip",
                        "winsorize",
                        "coalesce",
                        "log1p",
                        "negate",
                        "abs",
                    ],
                },
                "params": {
                    "type": "object",
                    "additionalProperties": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "number"},
                            {"type": "boolean"},
                            {"type": "null"},
                        ]
                    },
                },
            },
        },
        "rankingFieldReference": {
            "type": "object",
            "additionalProperties": False,
            "required": ["table", "column", "label", "valueKind"],
            "properties": {
                "table": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "maxLength": 128},
                "column": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "maxLength": 128},
                "label": {"anyOf": [{"type": "string", "minLength": 1, "maxLength": 128}, {"type": "null"}]},
                "valueKind": {"type": "string", "enum": ["number", "boolean"]},
            },
        },
        "rankingPreview": {
            "type": "object",
            "additionalProperties": False,
            "required": ["strategyName", "asOfDate", "rowCount", "rows", "warnings"],
            "properties": {
                "strategyName": {"type": "string", "minLength": 1, "maxLength": 128},
                "asOfDate": {"type": "string", "format": "date"},
                "rowCount": {"type": "integer", "minimum": 0},
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["symbol", "rank", "score"],
                        "properties": {
                            "symbol": {"type": "string"},
                            "rank": {"type": "integer"},
                            "score": {"type": "number"},
                        },
                    },
                },
                "warnings": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
}


class RankingDraftGenerationUpstreamError(ValueError):
    pass


class RankingDraftGenerationValidationError(ValueError):
    pass


def ranking_draft_text_format() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "name": "ranking_schema_draft_generation_response",
        "strict": True,
        "schema": _GENERATION_SCHEMA,
    }


async def generate_ranking_schema_draft(
    *,
    gateway: OpenAIResponsesGateway,
    auth_context: AuthContext,
    request_payload: RankingSchemaDraftGenerationRequest,
    catalog: dict[str, Any],
    universes: list[dict[str, Any]],
    preview: dict[str, Any] | None = None,
) -> RankingSchemaDraftGenerationResponse:
    prompt = _build_generation_prompt(request_payload, catalog, universes)
    output = await gateway.generate_text_response(
        request_id=f"ranking-draft-{uuid.uuid4().hex}",
        auth_context=auth_context,
        chat_request=AiChatRequest(prompt=prompt),
        attachments=[],
        text_format=ranking_draft_text_format(),
    )
    response = _parse_generation_response(output)
    response = response.model_copy(update={"preview": preview})
    _validate_ranking_draft_response(response, catalog, universes)
    return response


def _build_generation_prompt(
    request_payload: RankingSchemaDraftGenerationRequest,
    catalog: dict[str, Any],
    universes: list[dict[str, Any]],
) -> str:
    hints = {
        "nameHint": request_payload.nameHint,
        "descriptionHint": request_payload.descriptionHint,
        "universeConfigNameHint": request_payload.universeConfigNameHint,
        "intendedUse": request_payload.intendedUse,
        "previewStrategyName": request_payload.previewStrategyName,
        "previewAsOfDate": request_payload.previewAsOfDate.isoformat() if request_payload.previewAsOfDate else None,
    }
    prompt_payload = {
        "plaintext": request_payload.plaintext,
        "hints": hints,
        "availableRankingCatalog": _compact_catalog(catalog),
        "availableUniverseConfigs": [
            {
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
                "version": int(item.get("version") or 1),
            }
            for item in universes
            if str(item.get("name") or "").strip()
        ],
    }
    return (
        "Generate an unsaved ranking schema draft for the Asset Allocation ranking workbench.\n"
        "Return only JSON that matches the provided structured output schema.\n"
        "Rules:\n"
        "- draft.identity.status must be draft and draft.identity.version must be 1.\n"
        "- draft.config.universeConfigName must use universeConfigNameHint when provided; otherwise choose one of the available universe configs.\n"
        "- Use only factor table/column pairs from availableRankingCatalog.\n"
        "- Put requested signals that cannot be mapped to catalog fields in unmappedSignals; do not invent fields.\n"
        "- Use positive weights, unique group names, and unique factor names inside each group.\n"
        "- Keep preview null. The backend will run preview separately when requested.\n"
        f"Request payload:\n{json.dumps(prompt_payload, sort_keys=True, separators=(',', ':'))}"
    )


def _compact_catalog(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    compact: list[dict[str, Any]] = []
    for table in catalog.get("tables") or []:
        table_name = str(table.get("name") or "").strip()
        if not table_name:
            continue
        compact.append(
            {
                "name": table_name,
                "columns": [
                    {
                        "name": str(column.get("name") or "").strip(),
                        "valueKind": str(column.get("valueKind") or "").strip(),
                        "dataType": str(column.get("dataType") or "").strip(),
                    }
                    for column in table.get("columns") or []
                    if str(column.get("name") or "").strip()
                ],
            }
        )
    return compact


def _parse_generation_response(output: str) -> RankingSchemaDraftGenerationResponse:
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RankingDraftGenerationUpstreamError("AI relay returned invalid JSON for ranking draft generation.") from exc
    try:
        return RankingSchemaDraftGenerationResponse.model_validate(payload)
    except ValidationError as exc:
        raise RankingDraftGenerationUpstreamError(
            "AI relay returned an invalid ranking draft generation payload."
        ) from exc


def _validate_ranking_draft_response(
    response: RankingSchemaDraftGenerationResponse,
    catalog: dict[str, Any],
    universes: list[dict[str, Any]],
) -> None:
    config = RankingSchemaConfig.model_validate(response.draft.config)
    known_universes = {str(item.get("name") or "").strip() for item in universes}
    if not config.universeConfigName:
        raise RankingDraftGenerationValidationError(
            "Generated ranking schema config must reference universeConfigName."
        )
    if config.universeConfigName not in known_universes:
        raise RankingDraftGenerationValidationError(f"Universe config '{config.universeConfigName}' not found.")

    catalog_fields = _catalog_field_map(catalog)
    for group in config.groups:
        for factor in group.factors:
            if (factor.table, factor.column) not in catalog_fields:
                raise RankingDraftGenerationValidationError(
                    f"Ranking factor '{factor.name}' references unknown field '{factor.table}.{factor.column}'."
                )
    for field in response.fieldsUsed:
        if (field.table, field.column) not in catalog_fields:
            raise RankingDraftGenerationValidationError(
                f"fieldsUsed references unknown field '{field.table}.{field.column}'."
            )


def _catalog_field_map(catalog: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    fields: dict[tuple[str, str], dict[str, Any]] = {}
    for table in catalog.get("tables") or []:
        table_name = str(table.get("name") or "").strip().lower()
        for column in table.get("columns") or []:
            column_name = str(column.get("name") or "").strip().lower()
            if table_name and column_name:
                fields[(table_name, column_name)] = dict(column)
    return fields
