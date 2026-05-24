from __future__ import annotations

import json

import pytest

from api.endpoints import rankings as ranking_endpoints
from api.service.app import create_app
from api.service.auth import AuthContext
from api.service.openai_responses_gateway import AiRelayGatewayError
from core.ranking_repository import RankingRepository
from core.universe_repository import UniverseRepository
from tests.api._auth import install_auth_stub
from tests.api._client import get_test_client


def _configure_ai_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_RELAY_API_KEY", "test-key")
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")


def _ranking_catalog() -> dict:
    return {
        "source": "postgres_gold",
        "tables": [
            {
                "name": "market_data",
                "asOfColumn": "date",
                "columns": [
                    {"name": "return_126d", "dataType": "double precision", "valueKind": "number"},
                    {"name": "volatility_20d", "dataType": "double precision", "valueKind": "number"},
                ],
            }
        ],
    }


def _generated_ranking_response(*, column: str = "return_126d") -> str:
    config = {
        "groups": [
            {
                "name": "momentum",
                "weight": 1,
                "factors": [
                    {
                        "name": column,
                        "table": "market_data",
                        "column": column,
                        "weight": 1,
                        "direction": "desc",
                        "missingValuePolicy": "zero",
                        "transforms": [{"type": "percentile_rank", "params": {}}],
                    }
                ],
                "transforms": [],
            }
        ],
        "overallTransforms": [],
    }
    return json.dumps(
        {
            "draft": {
                "identity": {
                    "name": "generated-quality-momentum",
                    "version": 1,
                    "status": "draft",
                    "description": "Generated ranking draft.",
                    "intendedUse": "research",
                    "thesis": "Rank liquid equities by medium-term momentum.",
                    "whatToMonitor": ["Factor coverage"],
                },
                "config": config,
            },
            "explanation": "Mapped the request to governed momentum factors.",
            "assumptions": ["Using return_126d for medium-term momentum."],
            "warnings": ["Review factor coverage before saving."],
            "fieldsUsed": [
                {
                    "table": "market_data",
                    "column": column,
                    "label": "126 Day Return",
                    "valueKind": "number",
                }
            ],
            "unmappedSignals": ["quality"],
            "preview": None,
        }
    )


def _valid_ranking_config() -> dict:
    return {
        "groups": [
            {
                "name": "quality",
                "weight": 1,
                "factors": [
                    {
                        "name": "f1",
                        "table": "market_data",
                        "column": "return_20d",
                        "weight": 1,
                        "direction": "desc",
                        "missingValuePolicy": "exclude",
                        "transforms": [],
                    }
                ],
                "transforms": [],
            }
        ],
        "overallTransforms": [],
        "regimeGate": {"blockedRegimes": ["high_volatility"]},
    }


class _FakeRankingDraftGateway:
    def __init__(self, output: str = "", ready_error: AiRelayGatewayError | None = None):
        self.output = output
        self.ready_error = ready_error
        self.calls: list[dict] = []

    def assert_ready(self) -> None:
        if self.ready_error is not None:
            raise self.ready_error

    async def generate_text_response(self, **kwargs) -> str:
        self.calls.append(kwargs)
        return self.output


def _install_ai_auth(monkeypatch: pytest.MonkeyPatch, app) -> None:
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-1",
            claims={"roles": ["AssetAllocation.Access", "AssetAllocation.AiRelay.Use"]},
        ),
    )


def _patch_generation_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(ranking_endpoints, "list_gold_ranking_catalog", lambda _dsn: _ranking_catalog())
    monkeypatch.setattr(
        UniverseRepository,
        "list_universe_configs",
        lambda self: [{"name": "us-large-liquid", "description": "Liquid US equities.", "version": 1}],
    )


@pytest.mark.asyncio
async def test_list_ranking_schemas_returns_repo_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        RankingRepository,
        "list_ranking_schemas",
        lambda self: [
            {
                "name": "quality",
                "description": "desc",
                "version": 1,
                "archived": False,
                "usageCount": 2,
                "status": "active",
                "intendedUse": "validation",
                "thesis": "Composite quality factor basket.",
                "whatToMonitor": ["coverage"],
                "updatedAt": "2026-03-08T00:00:00Z",
                "config": _valid_ranking_config(),
            }
        ],
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/rankings/")

    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "quality",
            "description": "desc",
            "version": 1,
            "archived": False,
            "usageCount": 2,
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Composite quality factor basket.",
            "whatToMonitor": ["coverage"],
            "updatedAt": "2026-03-08T00:00:00Z",
            "legacyRegimeGate": {"blockedRegimes": ["high_volatility"]},
            "schemaProfile": {
                "groupCount": 1,
                "factorCount": 1,
                "groupNames": ["quality"],
                "sourceTables": ["market_data"],
                "factorColumns": ["market_data.return_20d"],
                "transformTypes": [],
                "directionCounts": {"desc": 1},
                "missingPolicyCounts": {"exclude": 1},
            },
        }
    ]


@pytest.mark.asyncio
async def test_get_ranking_schema_detail_returns_library_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        RankingRepository,
        "get_ranking_schema",
        lambda self, name: {
            "name": name,
            "description": "Composite quality factor basket.",
            "version": 3,
            "archived": False,
            "usageCount": 4,
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Favor persistent quality and trend.",
            "whatToMonitor": ["coverage"],
            "updatedAt": "2026-03-08T00:00:00Z",
            "config": _valid_ranking_config(),
        },
    )
    monkeypatch.setattr(
        RankingRepository,
        "get_ranking_schema_revision",
        lambda self, name, version=None: {
            "name": name,
            "version": 3,
            "description": "Composite quality factor basket.",
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Favor persistent quality and trend.",
            "whatToMonitor": ["coverage"],
            "configHash": "abc123",
            "createdAt": "2026-03-08T00:00:00Z",
            "config": _valid_ranking_config(),
        },
    )
    monkeypatch.setattr(
        RankingRepository,
        "list_ranking_schema_revisions",
        lambda self, name: [
            {
                "name": name,
                "version": 3,
                "description": "Composite quality factor basket.",
                "status": "active",
                "intendedUse": "validation",
                "thesis": "Favor persistent quality and trend.",
                "whatToMonitor": ["coverage"],
                "configHash": "abc123",
                "createdAt": "2026-03-08T00:00:00Z",
                "config": _valid_ranking_config(),
            }
        ],
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/rankings/quality/detail")

    assert response.status_code == 200
    body = response.json()
    assert body["rankingSchema"]["usageCount"] == 4
    assert body["rankingSchema"]["legacyRegimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert body["rankingSchema"]["schemaProfile"] == {
        "groupCount": 1,
        "factorCount": 1,
        "groupNames": ["quality"],
        "sourceTables": ["market_data"],
        "factorColumns": ["market_data.return_20d"],
        "transformTypes": [],
        "directionCounts": {"desc": 1},
        "missingPolicyCounts": {"exclude": 1},
    }
    assert "regimeGate" not in body["activeRevision"]["config"]
    assert body["revisions"][0]["configHash"] == "abc123"


@pytest.mark.asyncio
async def test_get_ranking_schema_detail_skips_invalid_historical_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        RankingRepository,
        "get_ranking_schema",
        lambda self, name: {
            "name": name,
            "description": "Composite quality factor basket.",
            "version": 3,
            "archived": False,
            "usageCount": 4,
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Favor persistent quality and trend.",
            "whatToMonitor": ["coverage"],
            "updatedAt": "2026-03-08T00:00:00Z",
            "config": _valid_ranking_config(),
        },
    )
    monkeypatch.setattr(
        RankingRepository,
        "get_ranking_schema_revision",
        lambda self, name, version=None: {
            "name": name,
            "version": 3,
            "description": "Composite quality factor basket.",
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Favor persistent quality and trend.",
            "whatToMonitor": ["coverage"],
            "configHash": "abc123",
            "createdAt": "2026-03-08T00:00:00Z",
            "config": _valid_ranking_config(),
        },
    )
    monkeypatch.setattr(
        RankingRepository,
        "list_ranking_schema_revisions",
        lambda self, name: [
            {
                "name": name,
                "version": 3,
                "description": "Composite quality factor basket.",
                "status": "active",
                "intendedUse": "validation",
                "thesis": "Favor persistent quality and trend.",
                "whatToMonitor": ["coverage"],
                "configHash": "abc123",
                "createdAt": "2026-03-08T00:00:00Z",
                "config": _valid_ranking_config(),
            },
            {
                "name": name,
                "version": 2,
                "description": "Broken legacy revision.",
                "status": "active",
                "intendedUse": "validation",
                "configHash": "broken",
                "createdAt": "2026-03-07T00:00:00Z",
                "config": {"groups": [], "overallTransforms": []},
            },
        ],
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/rankings/quality/detail")

    assert response.status_code == 200
    body = response.json()
    assert body["activeRevision"]["configHash"] == "abc123"
    assert [revision["configHash"] for revision in body["revisions"]] == ["abc123"]


@pytest.mark.asyncio
async def test_ranking_catalog_endpoint_returns_gold_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        ranking_endpoints,
        "list_gold_ranking_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "tables": [
                {
                    "name": "market_data",
                    "asOfColumn": "date",
                    "columns": [
                        {"name": "return_20d", "dataType": "double precision", "valueKind": "number"},
                        {"name": "liquidity_stress_score", "dataType": "double precision", "valueKind": "number"},
                        {"name": "swept_sr_resistance_1", "dataType": "integer", "valueKind": "boolean"},
                    ],
                }
            ],
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/rankings/catalog")

    assert response.status_code == 200
    columns = {column["name"]: column for column in response.json()["tables"][0]["columns"]}
    assert columns["return_20d"]["valueKind"] == "number"
    assert columns["liquidity_stress_score"]["valueKind"] == "number"
    assert columns["swept_sr_resistance_1"]["valueKind"] == "boolean"


@pytest.mark.asyncio
async def test_generate_ranking_draft_returns_valid_unsaved_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    _patch_generation_dependencies(monkeypatch)
    monkeypatch.setattr(
        ranking_endpoints,
        "preview_strategy_rankings",
        lambda _dsn, *, strategy_name, schema, as_of_date, limit=25: {
            "strategyName": strategy_name,
            "asOfDate": as_of_date,
            "rowCount": 1,
            "rows": [{"symbol": "AAPL", "rank": 1, "score": 0.98}],
            "warnings": [],
        },
    )

    def _unexpected_save(*_args, **_kwargs):
        raise AssertionError("generate-draft must not save ranking schemas")

    monkeypatch.setattr(RankingRepository, "save_ranking_schema", _unexpected_save)

    app = create_app()
    _install_ai_auth(monkeypatch, app)
    fake_gateway = _FakeRankingDraftGateway(_generated_ranking_response())
    app.state.ai_relay_gateway = fake_gateway

    payload = {
        "plaintext": "Rank the liquid universe by medium-term momentum and quality.",
        "nameHint": "generated-quality-momentum",
        "descriptionHint": "Generated ranking draft.",
        "universeConfigNameHint": "us-large-liquid",
        "previewStrategyName": "long-only-core",
        "previewAsOfDate": "2026-05-08",
    }
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json=payload,
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["draft"]["identity"]["status"] == "draft"
    assert body["draft"]["identity"]["version"] == 1
    assert "universeConfigName" not in body["draft"]["config"]
    assert body["fieldsUsed"][0]["column"] == "return_126d"
    assert body["unmappedSignals"] == ["quality"]
    assert body["preview"]["rows"][0]["symbol"] == "AAPL"
    assert fake_gateway.calls[0]["text_format"]["type"] == "json_schema"
    assert fake_gateway.calls[0]["text_format"]["strict"] is True
    config_schema = fake_gateway.calls[0]["text_format"]["schema"]["properties"]["draft"]["properties"]["config"]
    assert "universeConfigName" not in config_schema["properties"]


@pytest.mark.asyncio
async def test_generate_ranking_draft_returns_503_when_ai_relay_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    app = create_app()
    _install_ai_auth(monkeypatch, app)
    app.state.ai_relay_gateway = _FakeRankingDraftGateway(
        ready_error=AiRelayGatewayError(
            status_code=503,
            code="ai_relay_disabled",
            message="AI relay is disabled.",
            retryable=False,
        )
    )

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum."},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "AI relay is disabled."


@pytest.mark.asyncio
async def test_generate_ranking_draft_returns_403_for_missing_ai_role(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(mode="oidc", subject="user-1", claims={"roles": ["AssetAllocation.Access"]}),
    )

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum."},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 403
    assert "Missing required roles" in response.text


@pytest.mark.asyncio
async def test_generate_ranking_draft_rejects_invalid_model_json(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    _patch_generation_dependencies(monkeypatch)
    app = create_app()
    _install_ai_auth(monkeypatch, app)
    app.state.ai_relay_gateway = _FakeRankingDraftGateway("not-json")

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum."},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 502
    assert "invalid JSON" in response.text


@pytest.mark.asyncio
async def test_generate_ranking_draft_ignores_unknown_legacy_universe_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    _patch_generation_dependencies(monkeypatch)
    app = create_app()
    _install_ai_auth(monkeypatch, app)
    app.state.ai_relay_gateway = _FakeRankingDraftGateway(_generated_ranking_response())

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum.", "universeConfigNameHint": "missing-universe"},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 200
    assert "universeConfigName" not in response.json()["draft"]["config"]


@pytest.mark.asyncio
async def test_generate_ranking_draft_rejects_unknown_catalog_field(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    _patch_generation_dependencies(monkeypatch)
    app = create_app()
    _install_ai_auth(monkeypatch, app)
    app.state.ai_relay_gateway = _FakeRankingDraftGateway(_generated_ranking_response(column="made_up_factor"))

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum."},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 400
    assert "unknown field 'market_data.made_up_factor'" in response.text


@pytest.mark.asyncio
async def test_generate_ranking_draft_rejects_preview_half_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_ai_auth(monkeypatch)
    app = create_app()
    _install_ai_auth(monkeypatch, app)

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rankings/generate-draft",
            json={"plaintext": "Rank momentum.", "previewStrategyName": "long-only-core"},
            headers={"Authorization": "Bearer token"},
        )

    assert response.status_code == 422
    assert "previewStrategyName and previewAsOfDate" in response.text


@pytest.mark.asyncio
async def test_preview_rankings_accepts_draft_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        ranking_endpoints,
        "preview_strategy_rankings",
        lambda _dsn, *, strategy_name, schema, as_of_date, limit=25: {
            "strategyName": strategy_name,
            "asOfDate": as_of_date,
            "rowCount": 1,
            "rows": [{"symbol": "AAPL", "rank": 1, "score": 0.91}],
            "warnings": [],
        },
    )

    payload = {
        "strategyName": "mom-spy-res",
        "asOfDate": "2026-03-08",
        "schema": {
            "groups": [
                {
                    "name": "quality",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "f1",
                            "table": "market_data",
                            "column": "return_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [{"type": "zscore", "params": {}}],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/preview", json=payload)

    assert response.status_code == 200
    assert response.json()["rows"][0]["symbol"] == "AAPL"


@pytest.mark.asyncio
async def test_save_ranking_schema_accepts_missing_legacy_universe_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, **kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs)
        return {"name": kwargs["name"], "version": 2}

    monkeypatch.setattr(RankingRepository, "save_ranking_schema", fake_save)

    payload = {
        "name": "quality",
        "description": "Quality composite",
        "config": {
            "groups": [
                {
                    "name": "quality",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "f1",
                            "table": "market_data",
                            "column": "return_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/", json=payload)

    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert captured["config"]["groups"][0]["name"] == "quality"
    assert "universeConfigName" not in captured["config"]


@pytest.mark.asyncio
async def test_save_ranking_schema_persists_metadata_without_regime_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, **kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs)
        return {"name": kwargs["name"], "version": 2}

    monkeypatch.setattr(RankingRepository, "save_ranking_schema", fake_save)

    payload = {
        "name": "quality",
        "description": "Quality composite",
        "status": "draft",
        "intendedUse": "validation",
        "thesis": "Favor quality with controlled turnover.",
        "whatToMonitor": ["coverage", "turnover"],
        "config": {
            "groups": [
                {
                    "name": "quality",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "f1",
                            "table": "market_data",
                            "column": "return_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/", json=payload)

    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert captured["status"] == "draft"
    assert captured["intended_use"] == "validation"
    assert captured["thesis"] == "Favor quality with controlled turnover."
    assert captured["what_to_monitor"] == ["coverage", "turnover"]
    assert "regimeGate" not in captured["config"]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_universe_value", ["us-large-liquid", None])
async def test_save_ranking_schema_rejects_legacy_universe_reference(
    monkeypatch: pytest.MonkeyPatch, legacy_universe_value: str | None
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    payload = {
        "name": "quality",
        "description": "Quality composite",
        "config": {
            "universeConfigName": legacy_universe_value,
            "groups": [
                {
                    "name": "quality",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "f1",
                            "table": "market_data",
                            "column": "return_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/", json=payload)

    assert response.status_code == 422
    assert "universeConfigName" in response.text


@pytest.mark.asyncio
async def test_save_ranking_schema_rejects_regime_gate_authoring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    payload = {
        "name": "quality",
        "description": "Quality composite",
        "config": {
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
            "groups": [
                {
                    "name": "quality",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "f1",
                            "table": "market_data",
                            "column": "return_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/", json=payload)

    assert response.status_code == 422
    assert "regimeGate" in response.text


@pytest.mark.asyncio
async def test_materialize_rankings_returns_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        ranking_endpoints,
        "materialize_strategy_rankings",
        lambda _dsn, *, strategy_name, start_date=None, end_date=None, triggered_by="api": {
            "runId": "run-1",
            "strategyName": strategy_name,
            "rankingSchemaName": "quality",
            "rankingSchemaVersion": 2,
            "outputTableName": "mom_spy_res",
            "startDate": "2026-03-01",
            "endDate": "2026-03-08",
            "rowCount": 10,
            "dateCount": 5,
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/rankings/materialize", json={"strategyName": "mom-spy-res"})

    assert response.status_code == 200
    assert response.json()["outputTableName"] == "mom_spy_res"
