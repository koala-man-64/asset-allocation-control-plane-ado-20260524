from __future__ import annotations

import json

import pytest

from api.endpoints import universes as universe_endpoints
from api.service import universe_config_draft_generator as generator_service
from api.service.app import create_app
from api.service.auth import AuthContext
from api.service.openai_responses_gateway import AiRelayGatewayError
from core.configuration_presets import UNIVERSE_PRESETS
from core.universe_repository import UniverseRepository
from tests.api._auth import install_auth_stub
from tests.api._client import get_test_client


def _sample_universe_payload() -> dict:
    return {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "market.close",
                    "operator": "gt",
                    "value": 10,
                }
            ],
        },
    }


@pytest.mark.asyncio
async def test_list_universe_configs_returns_repo_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        UniverseRepository,
        "list_universe_configs",
        lambda self: [{"name": "large-cap-quality", "description": "desc", "version": 1, "updated_at": "2026-03-08T00:00:00Z"}],
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/universes/")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "large-cap-quality"


@pytest.mark.asyncio
async def test_universe_catalog_endpoint_returns_gold_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        universe_endpoints,
        "list_gold_universe_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "fields": [
                {
                    "id": "market.close",
                    "label": "Market Close",
                    "valueKind": "number",
                    "operators": ["eq", "gt"],
                }
            ],
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/universes/catalog")

    assert response.status_code == 200
    assert response.json()["fields"][0]["id"] == "market.close"


@pytest.mark.asyncio
async def test_preview_universe_accepts_draft_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        universe_endpoints,
        "preview_gold_universe",
        lambda _dsn, _universe, *, sample_limit=25: {
            "source": "postgres_gold",
            "symbolCount": 2,
            "sampleSymbols": ["AAPL", "MSFT"],
            "fieldsUsed": ["market.close"],
            "warnings": [],
            "rows": [
                {
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "sector": "Technology",
                    "industry": "Consumer Electronics",
                    "country": "US",
                    "close": 182.31,
                    "volume": 1300000,
                },
                {
                    "symbol": "MSFT",
                    "name": "Microsoft Corp.",
                    "sector": "Technology",
                    "industry": "Software",
                    "country": "US",
                    "close": 421.03,
                    "volume": 990000,
                },
            ],
            "rowCount": 2,
            "previewLimit": sample_limit,
            "truncated": False,
            "asOf": "2026-05-16",
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/universes/preview", json={"universe": _sample_universe_payload()})

    assert response.status_code == 200
    assert response.json()["symbolCount"] == 2
    assert response.json()["fieldsUsed"] == ["market.close"]
    assert response.json()["rows"][0]["symbol"] == "AAPL"
    assert response.json()["previewLimit"] == 25


@pytest.mark.asyncio
async def test_get_universe_config_detail_returns_public_field_preset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preset = next(item for item in UNIVERSE_PRESETS if item.name == "u01_us_liquid_core")
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {
            "name": name,
            "description": preset.description,
            "version": 1,
            "updated_at": "2026-05-15T17:37:08Z",
            "config": preset.config,
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/universes/u01_us_liquid_core/detail")

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "u01_us_liquid_core"
    first_clause = body["config"]["root"]["clauses"][0]
    assert first_clause["kind"] == "condition"
    assert first_clause["field"] == "security.is_active"
    assert first_clause["operator"] == "eq"
    assert first_clause["value"] is True
    assert all("field" in clause for clause in body["config"]["root"]["clauses"])
    assert all("table" not in clause and "column" not in clause for clause in body["config"]["root"]["clauses"])


@pytest.mark.asyncio
async def test_generate_universe_config_draft_returns_validated_unsaved_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    class _FakeGateway:
        async def generate_text_response(self, **kwargs):  # type: ignore[no-untyped-def]
            captured.update(kwargs)
            return json.dumps(
                {
                    "draft": {
                        "identity": {
                            "name": "generated-us-liquid",
                            "version": 1,
                            "status": "draft",
                            "description": "Generated liquid US equities.",
                            "intendedUse": "research",
                        },
                        "config": _sample_universe_payload(),
                    },
                    "explanation": "Mapped the request to governed price and liquidity fields.",
                    "assumptions": ["Dollar volume uses market.dollar_volume_20d."],
                    "warnings": ["Review thresholds before saving."],
                    "fieldsUsed": ["market.close"],
                    "preview": None,
                }
            )

    monkeypatch.setattr(
        generator_service,
        "list_gold_universe_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "fields": [
                {"id": "market.close", "label": "Market Close", "valueKind": "number", "operators": ["gt"]}
            ],
        },
    )
    monkeypatch.setattr(generator_service, "validate_universe_definition_support", lambda _dsn, universe: universe)
    monkeypatch.setattr(
        generator_service,
        "preview_gold_universe",
        lambda _dsn, _universe, *, sample_limit=25: {
            "source": "postgres_gold",
            "symbolCount": 2,
            "sampleSymbols": ["AAPL", "MSFT"],
            "fieldsUsed": ["market.close"],
            "warnings": [],
            "rows": [
                {
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "sector": "Technology",
                    "industry": "Consumer Electronics",
                    "country": "US",
                    "close": 182.31,
                    "volume": 1300000,
                },
                {
                    "symbol": "MSFT",
                    "name": "Microsoft Corp.",
                    "sector": "Technology",
                    "industry": "Software",
                    "country": "US",
                    "close": 421.03,
                    "volume": 990000,
                },
            ],
            "rowCount": 2,
            "previewLimit": sample_limit,
            "truncated": False,
            "asOf": "2026-05-16",
        },
    )

    def _fail_save(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("Generation endpoint must not save universe configs.")

    monkeypatch.setattr(UniverseRepository, "save_universe_config", _fail_save)

    app = create_app()
    app.state.ai_relay_gateway = _FakeGateway()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/universes/generate-draft",
            json={"plaintext": "US equities above $10 with strong liquidity"},
        )

    body = response.json()
    assert response.status_code == 200
    assert body["draft"]["identity"]["status"] == "draft"
    assert body["draft"]["identity"]["version"] == 1
    assert body["preview"]["symbolCount"] == 2
    assert body["preview"]["rows"][0]["symbol"] == "AAPL"
    assert body["fieldsUsed"] == ["market.close"]
    assert captured["model_override"] == "gpt-5.4-mini"
    assert captured["max_output_tokens_override"] == 4000
    assert captured["json_schema_format"]["type"] == "json_schema"  # type: ignore[index]
    assert "US equities above $10" in captured["chat_request"].prompt  # type: ignore[attr-defined,index]


@pytest.mark.asyncio
async def test_generate_universe_config_draft_rejects_malformed_model_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        generator_service,
        "list_gold_universe_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "fields": [{"id": "market.close", "label": "Market Close", "valueKind": "number", "operators": ["gt"]}],
        },
    )

    class _FakeGateway:
        async def generate_text_response(self, **_kwargs):  # type: ignore[no-untyped-def]
            return "```json\n{}\n```"

    app = create_app()
    app.state.ai_relay_gateway = _FakeGateway()
    async with get_test_client(app) as client:
        response = await client.post("/api/universes/generate-draft", json={"plaintext": "anything valid"})

    assert response.status_code == 502
    assert "malformed JSON" in response.text


@pytest.mark.asyncio
async def test_generate_universe_config_draft_maps_ai_relay_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        generator_service,
        "list_gold_universe_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "fields": [{"id": "market.close", "label": "Market Close", "valueKind": "number", "operators": ["gt"]}],
        },
    )

    class _FakeGateway:
        async def generate_text_response(self, **_kwargs):  # type: ignore[no-untyped-def]
            raise AiRelayGatewayError(
                status_code=503,
                code="ai_relay_not_configured",
                message="AI relay is not configured.",
                retryable=False,
            )

    app = create_app()
    app.state.ai_relay_gateway = _FakeGateway()
    async with get_test_client(app) as client:
        response = await client.post("/api/universes/generate-draft", json={"plaintext": "anything valid"})

    assert response.status_code == 503
    assert "AI relay is not configured" in response.text


@pytest.mark.asyncio
async def test_generate_universe_config_draft_requires_universe_generation_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="operator@example.com",
            claims={"roles": ["AssetAllocation.AiRelay.Use"]},
        ),
    )
    async with get_test_client(app) as client:
        response = await client.post("/api/universes/generate-draft", json={"plaintext": "anything valid"})

    assert response.status_code == 403
    assert "AssetAllocation.Universe.Generate" in response.text


@pytest.mark.asyncio
async def test_delete_universe_rejects_referenced_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config_references",
        lambda self, name: {"strategies": ["mom-spy-res"], "rankingSchemas": ["quality-rank"]},
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.delete("/api/universes/large-cap-quality")

    assert response.status_code == 409
    assert "mom-spy-res" in response.text
    assert "quality-rank" in response.text
