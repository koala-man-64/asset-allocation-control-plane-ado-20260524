from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

import pandas as pd
import pytest
from asset_allocation_contracts.stock_screener import StockScreenerResponse

from api.service.app import create_app
from tests.api._client import get_test_client


@dataclass
class _FakeConn:
    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        return None


@pytest.mark.asyncio
async def test_symbols_endpoint_requires_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    monkeypatch.delenv("POSTGRES_DSN", raising=False)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get("/api/data/symbols")
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_screener_endpoint_requires_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    monkeypatch.delenv("POSTGRES_DSN", raising=False)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get("/api/data/screener")
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_screener_endpoint_returns_joined_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setenv("AZURE_CONTAINER_SILVER", "test-container")
    monkeypatch.setenv("AZURE_CONTAINER_GOLD", "test-container")

    symbols_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True},
            {"symbol": "MSFT", "name": "Microsoft", "sector": "Tech", "industry": "Software", "country": "US", "is_optionable": True},
            {"symbol": "ZZZZ", "name": "No Data Co", "sector": "Other", "industry": "Other", "country": "US", "is_optionable": False},
        ]
    )

    as_of = datetime(2025, 1, 2)
    ym = "2025-01"

    gold_df = pd.DataFrame(
        [
            {"year_month": ym, "date": as_of, "symbol": "AAPL", "return_1d": 0.02, "return_5d": 0.04, "vol_20d": 0.25, "drawdown_1y": -0.1, "atr_14d": 3.2, "gap_atr": 0.5, "sma_50d": 180.0, "sma_200d": 150.0, "trend_50_200": 0.2, "above_sma_50": 1, "bb_width_20d": 0.08, "compression_score": 0.3, "volume_z_20d": 1.1, "volume_pct_rank_252d": 0.9},
            {"year_month": ym, "date": as_of, "symbol": "MSFT", "return_1d": -0.01, "return_5d": 0.01, "vol_20d": 0.18, "drawdown_1y": -0.05, "atr_14d": 2.1, "gap_atr": 0.2, "sma_50d": 330.0, "sma_200d": 310.0, "trend_50_200": 0.06, "above_sma_50": 0, "bb_width_20d": 0.05, "compression_score": 0.7, "volume_z_20d": -0.2, "volume_pct_rank_252d": 0.2},
        ]
    )

    silver_df = pd.DataFrame(
        [
            {"year_month": ym, "Date": as_of, "Symbol": "AAPL", "Open": 187.0, "High": 190.0, "Low": 185.0, "Close": 189.0, "Volume": 55_000_000},
            {"year_month": ym, "Date": as_of, "Symbol": "MSFT", "Open": 330.0, "High": 334.0, "Low": 328.0, "Close": 331.0, "Volume": 24_000_000},
        ]
    )

    def fake_connect(_dsn: str) -> _FakeConn:
        return _FakeConn()

    def fake_query_symbols(_conn: Any, *, q: Optional[str] = None) -> pd.DataFrame:
        if not q:
            return symbols_df.copy()
        needle = str(q).strip().upper()
        mask = symbols_df["symbol"].astype(str).str.upper().str.contains(needle, na=False) | symbols_df["name"].astype(str).str.upper().str.contains(needle, na=False)
        return symbols_df[mask].copy()

    def fake_load_delta(_container: str, path: str, version: int = None, columns=None, filters=None):  # type: ignore[no-untyped-def]
        if path == "market/buckets/A":
            return gold_df.loc[gold_df["symbol"] == "AAPL"].copy()
        if path == "market/buckets/M":
            return gold_df.loc[gold_df["symbol"] == "MSFT"].copy()
        if path.startswith("market/buckets/"):
            return pd.DataFrame()
        if path == "market-data/buckets/A":
            return silver_df.loc[silver_df["Symbol"] == "AAPL"].copy()
        if path == "market-data/buckets/M":
            return silver_df.loc[silver_df["Symbol"] == "MSFT"].copy()
        if path.startswith("market-data/buckets/"):
            return pd.DataFrame()
        raise AssertionError(f"Unexpected delta path: {path}")

    monkeypatch.setattr("api.endpoints.data.connect", fake_connect)
    monkeypatch.setattr("api.endpoints.data._query_symbols", fake_query_symbols)
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: pd.DataFrame())
    monkeypatch.setattr("api.endpoints.data.load_delta", fake_load_delta)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={"as_of": "2025-01-02", "limit": 3, "offset": 0, "sort": "return_1d"},
        )
    assert resp.status_code == 200
    payload: Dict[str, Any] = resp.json()
    StockScreenerResponse.model_validate(payload)

    assert payload["asOf"] == "2025-01-02"
    assert payload["total"] == 3
    assert payload["limit"] == 3
    assert payload["offset"] == 0
    assert len(payload["rows"]) == 3

    row0 = payload["rows"][0]
    assert row0["symbol"] == "AAPL"
    assert row0["close"] == 189.0
    assert row0["return1d"] == 0.02
    assert row0["hasSilver"] == 1
    assert row0["hasGold"] == 1

    # Missing data stays represented (left-join from symbols universe).
    missing = next((r for r in payload["rows"] if r["symbol"] == "ZZZZ"), None)
    assert missing is not None
    assert missing["hasSilver"] == 0
    assert missing["hasGold"] == 0
    assert payload["summary"]["universeCount"] == 3
    assert payload["summary"]["totalResultCount"] == 3
    assert payload["summary"]["returnedCount"] == 3
    assert payload["summary"]["coverage"]["total"] == 3
    assert payload["summary"]["coverage"]["withSilver"] == 2
    assert payload["summary"]["coverage"]["withGold"] == 2
    assert payload["summary"]["coverage"]["missingSilver"] == 1
    assert payload["summary"]["coverage"]["missingGold"] == 1
    assert {"value": "Tech", "count": 2} in payload["facets"]["sectors"]
    assert "coverage" not in payload["facets"]
    assert payload["filters"]["as_of"] == "2025-01-02"
    assert payload["filters"]["sort"] == "return_1d"


@pytest.mark.asyncio
async def test_screener_endpoint_returns_schema_rankings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.delenv("AZURE_CONTAINER_SILVER", raising=False)
    monkeypatch.delenv("AZURE_CONTAINER_GOLD", raising=False)

    symbols_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True},
            {"symbol": "MSFT", "name": "Microsoft", "sector": "Tech", "industry": "Software", "country": "US", "is_optionable": True},
            {"symbol": "ZZZZ", "name": "No Rank Co", "sector": "Other", "industry": "Other", "country": "US", "is_optionable": False},
        ]
    )
    market_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "date": datetime(2025, 1, 2), "open": 187.0, "high": 190.0, "low": 185.0, "close": 189.0, "volume": 55_000_000, "return_1d": 0.02, "return_5d": 0.04, "vol_20d": 0.25, "drawdown_1y": -0.1, "atr_14d": 3.2, "gap_atr": 0.5, "sma_50d": 180.0, "sma_200d": 150.0, "trend_50_200": 0.2, "above_sma_50": 1, "bb_width_20d": 0.08, "compression_score": 0.3, "volume_z_20d": 1.1, "volume_pct_rank_252d": 0.9},
            {"symbol": "MSFT", "date": datetime(2025, 1, 2), "open": 330.0, "high": 334.0, "low": 328.0, "close": 331.0, "volume": 24_000_000, "return_1d": -0.01, "return_5d": 0.01, "vol_20d": 0.18, "drawdown_1y": -0.05, "atr_14d": 2.1, "gap_atr": 0.2, "sma_50d": 330.0, "sma_200d": 310.0, "trend_50_200": 0.06, "above_sma_50": 0, "bb_width_20d": 0.05, "compression_score": 0.7, "volume_z_20d": -0.2, "volume_pct_rank_252d": 0.2},
        ]
    )

    ranking_config = {
        "groups": [
            {
                "name": "Momentum",
                "weight": 1,
                "factors": [
                    {
                        "name": "return_5d",
                        "table": "market_data",
                        "column": "return_5d",
                        "weight": 1,
                        "direction": "desc",
                        "missingValuePolicy": "zero",
                        "transforms": [],
                    }
                ],
                "transforms": [],
            },
            {
                "name": "Liquidity",
                "weight": 1,
                "factors": [
                    {
                        "name": "volume_pct_rank_252d",
                        "table": "market_data",
                        "column": "volume_pct_rank_252d",
                        "weight": 1,
                        "direction": "desc",
                        "missingValuePolicy": "zero",
                        "transforms": [],
                    }
                ],
                "transforms": [],
            },
        ],
        "overallTransforms": [],
    }

    class FakeRankingRepository:
        def __init__(self, _dsn: str) -> None:
            pass

        def get_ranking_schema_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
            if name == "quality_momentum" and version == 2:
                return {"name": name, "version": 2, "description": "", "config": ranking_config}
            return None

        def get_ranking_schema(self, name: str) -> Optional[dict[str, Any]]:
            if name == "quality_momentum":
                return {"name": name, "version": 2, "description": "", "config": ranking_config}
            return None

    class FakeUniverseRepository:
        def __init__(self, _dsn: str) -> None:
            pass

        def get_universe_config_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
            if name == "core-us-equities" and version == 3:
                return {
                    "name": name,
                    "version": 3,
                    "description": "",
                    "config": {
                        "source": "postgres_gold",
                        "root": {
                            "kind": "group",
                            "operator": "and",
                            "clauses": [
                                {
                                    "kind": "condition",
                                    "field": "market.close",
                                    "operator": "gt",
                                    "value": 0,
                                }
                            ],
                        },
                    },
                }
            return None

    def fake_compute_rankings(_dsn: str, *, ranking_schema: Any, universe: Any, as_of_date: Any) -> pd.DataFrame:
        assert as_of_date.isoformat() == "2025-01-02"
        assert [group.name for group in ranking_schema.groups] == ["Momentum", "Liquidity"]
        assert universe.root.clauses[0].field == "market.close"
        return pd.DataFrame(
            [
                {"symbol": "MSFT", "rank": 1, "score": 0.91, "ranking_component__0": 0.88, "ranking_component__1": 0.94},
                {"symbol": "AAPL", "rank": 2, "score": 0.73, "ranking_component__0": 0.81, "ranking_component__1": 0.65},
            ]
        )

    monkeypatch.setattr("api.endpoints.data.connect", lambda _dsn: _FakeConn())
    monkeypatch.setattr("api.endpoints.data._query_symbols", lambda _conn, *, q=None: symbols_df.copy())
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: market_df.copy())
    monkeypatch.setattr("api.endpoints.data.RankingRepository", FakeRankingRepository)
    monkeypatch.setattr("api.endpoints.data.UniverseRepository", FakeUniverseRepository)
    monkeypatch.setattr("api.endpoints.data.compute_schema_rankings_for_screener", fake_compute_rankings)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={
                "as_of": "2025-01-02",
                "ranking_schema_name": "quality_momentum",
                "ranking_schema_version": 2,
                "universe_name": "core-us-equities",
                "universe_version": 3,
                "sort": "ranking_score",
                "direction": "desc",
                "limit": 10,
            },
        )
    assert resp.status_code == 200
    payload: Dict[str, Any] = resp.json()
    StockScreenerResponse.model_validate(payload)

    assert payload["total"] == 2
    assert payload["ranking"] == {
        "schemaName": "quality_momentum",
        "schemaVersion": 2,
        "componentNames": ["Momentum", "Liquidity"],
    }
    assert payload["rows"][0]["symbol"] == "MSFT"
    assert payload["rows"][0]["rankingRank"] == 1
    assert payload["rows"][0]["rankingOverallScore"] == 0.91
    assert payload["rows"][0]["rankingComponents"] == [
        {"name": "Momentum", "score": 0.88},
        {"name": "Liquidity", "score": 0.94},
    ]
    assert all(row["symbol"] != "ZZZZ" for row in payload["rows"])
    assert payload["filters"]["ranking_schema_name"] == "quality_momentum"
    assert payload["filters"]["ranking_schema_version"] == 2
    assert payload["filters"]["universe_name"] == "core-us-equities"
    assert payload["filters"]["universe_version"] == 3
    assert payload["filters"]["sort"] == "ranking_score"


@pytest.mark.asyncio
async def test_screener_endpoint_rejects_missing_ranking_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    symbols_df = pd.DataFrame(
        [{"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True}]
    )
    market_df = pd.DataFrame(
        [{"symbol": "AAPL", "date": datetime(2025, 1, 2), "open": 187.0, "high": 190.0, "low": 185.0, "close": 189.0, "volume": 55_000_000, "return_1d": 0.02}]
    )

    class EmptyRankingRepository:
        def __init__(self, _dsn: str) -> None:
            pass

        def get_ranking_schema_revision(self, name: str, version: int | None = None) -> None:
            return None

        def get_ranking_schema(self, name: str) -> None:
            return None

    class EmptyUniverseRepository:
        def __init__(self, _dsn: str) -> None:
            pass

        def get_universe_config_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
            return {"name": name, "version": version or 1, "config": {"source": "postgres_gold", "root": {"kind": "group", "operator": "and", "clauses": []}}}

    monkeypatch.setattr("api.endpoints.data.connect", lambda _dsn: _FakeConn())
    monkeypatch.setattr("api.endpoints.data._query_symbols", lambda _conn, *, q=None: symbols_df.copy())
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: market_df.copy())
    monkeypatch.setattr("api.endpoints.data.RankingRepository", EmptyRankingRepository)
    monkeypatch.setattr("api.endpoints.data.UniverseRepository", EmptyUniverseRepository)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={
                "as_of": "2025-01-02",
                "ranking_schema_name": "missing",
                "ranking_schema_version": 7,
                "universe_name": "core-us-equities",
                "universe_version": 3,
            },
        )

    assert resp.status_code == 404
    assert "Ranking schema 'missing' version 7 not found" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_screener_endpoint_filters_before_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setenv("AZURE_CONTAINER_SILVER", "test-container")
    monkeypatch.setenv("AZURE_CONTAINER_GOLD", "test-container")

    symbols_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True},
            {"symbol": "MSFT", "name": "Microsoft", "sector": "Tech", "industry": "Software", "country": "US", "is_optionable": True},
            {"symbol": "ZZZZ", "name": "No Data Co", "sector": "Other", "industry": "Other", "country": "US", "is_optionable": False},
        ]
    )
    as_of = datetime(2025, 1, 2)

    gold_df = pd.DataFrame(
        [
            {"date": as_of, "symbol": "AAPL", "return_1d": 0.02, "return_5d": 0.04, "vol_20d": 0.25, "drawdown_1y": -0.1, "atr_14d": 3.2, "gap_atr": 0.5, "sma_50d": 180.0, "sma_200d": 150.0, "trend_50_200": 0.2, "above_sma_50": 1, "bb_width_20d": 0.08, "compression_score": 0.3, "volume_z_20d": 1.1, "volume_pct_rank_252d": 0.9},
            {"date": as_of, "symbol": "MSFT", "return_1d": -0.01, "return_5d": 0.01, "vol_20d": 0.18, "drawdown_1y": -0.05, "atr_14d": 2.1, "gap_atr": 0.2, "sma_50d": 330.0, "sma_200d": 310.0, "trend_50_200": 0.06, "above_sma_50": 0, "bb_width_20d": 0.05, "compression_score": 0.7, "volume_z_20d": -0.2, "volume_pct_rank_252d": 0.2},
        ]
    )
    silver_df = pd.DataFrame(
        [
            {"Date": as_of, "Symbol": "AAPL", "Open": 187.0, "High": 190.0, "Low": 185.0, "Close": 189.0, "Volume": 55_000_000},
            {"Date": as_of, "Symbol": "MSFT", "Open": 330.0, "High": 334.0, "Low": 328.0, "Close": 331.0, "Volume": 24_000_000},
        ]
    )

    def fake_connect(_dsn: str) -> _FakeConn:
        return _FakeConn()

    def fake_load_delta(_container: str, path: str, version: int = None, columns=None, filters=None):  # type: ignore[no-untyped-def]
        if path == "market/buckets/A":
            return gold_df.loc[gold_df["symbol"] == "AAPL"].copy()
        if path == "market/buckets/M":
            return gold_df.loc[gold_df["symbol"] == "MSFT"].copy()
        if path.startswith("market/buckets/"):
            return pd.DataFrame()
        if path == "market-data/buckets/A":
            return silver_df.loc[silver_df["Symbol"] == "AAPL"].copy()
        if path == "market-data/buckets/M":
            return silver_df.loc[silver_df["Symbol"] == "MSFT"].copy()
        if path.startswith("market-data/buckets/"):
            return pd.DataFrame()
        raise AssertionError(f"Unexpected delta path: {path}")

    monkeypatch.setattr("api.endpoints.data.connect", fake_connect)
    monkeypatch.setattr("api.endpoints.data._query_symbols", lambda _conn, *, q=None: symbols_df.copy())
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: pd.DataFrame())
    monkeypatch.setattr("api.endpoints.data.load_delta", fake_load_delta)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={
                "as_of": "2025-01-02",
                "limit": 1,
                "offset": 0,
                "sectors": "Tech",
                "has_gold": "true",
                "min_return_5d": 0.02,
                "max_compression_score": 0.5,
                "sort": "volume_pct_rank_252d",
                "direction": "desc",
            },
        )
    assert resp.status_code == 200
    payload: Dict[str, Any] = resp.json()
    StockScreenerResponse.model_validate(payload)

    assert payload["total"] == 1
    assert payload["rows"][0]["symbol"] == "AAPL"
    assert payload["summary"]["coverage"]["withGold"] == 1
    assert payload["filters"]["sectors"] == ["Tech"]
    assert payload["filters"]["has_gold"] is True
    assert payload["filters"]["min_return_5d"] == 0.02
    assert payload["filters"]["max_compression_score"] == 0.5


@pytest.mark.asyncio
async def test_screener_endpoint_prefers_postgres_market_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.delenv("AZURE_CONTAINER_SILVER", raising=False)
    monkeypatch.delenv("AZURE_CONTAINER_GOLD", raising=False)

    symbols_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True},
            {"symbol": "MSFT", "name": "Microsoft", "sector": "Tech", "industry": "Software", "country": "US", "is_optionable": True},
        ]
    )
    market_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "date": datetime(2025, 1, 2), "open": 187.0, "high": 190.0, "low": 185.0, "close": 189.0, "volume": 55_000_000, "return_1d": 0.02, "return_5d": 0.04, "vol_20d": 0.25, "drawdown_1y": -0.1, "atr_14d": 3.2, "gap_atr": 0.5, "sma_50d": 180.0, "sma_200d": 150.0, "trend_50_200": 0.2, "above_sma_50": 1, "bb_width_20d": 0.08, "compression_score": 0.3, "volume_z_20d": 1.1, "volume_pct_rank_252d": 0.9},
        ]
    )

    def fail_load_delta(*_args: Any, **_kwargs: Any) -> pd.DataFrame:
        raise AssertionError("Delta should not be queried when Postgres snapshot has rows.")

    monkeypatch.setattr("api.endpoints.data.connect", lambda _dsn: _FakeConn())
    monkeypatch.setattr("api.endpoints.data._query_symbols", lambda _conn, *, q=None: symbols_df.copy())
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: market_df.copy())
    monkeypatch.setattr("api.endpoints.data.load_delta", fail_load_delta)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={"as_of": "2025-01-02", "limit": 10, "offset": 0, "sort": "symbol", "direction": "asc"},
        )
    assert resp.status_code == 200
    payload: Dict[str, Any] = resp.json()

    assert payload["total"] == 2
    assert payload["rows"][0]["symbol"] == "AAPL"
    assert payload["rows"][0]["hasSilver"] == 1
    assert payload["rows"][0]["hasGold"] == 1
    missing = next((row for row in payload["rows"] if row["symbol"] == "MSFT"), None)
    assert missing is not None
    assert missing["hasSilver"] == 0
    assert missing["hasGold"] == 0


@pytest.mark.asyncio
async def test_screener_endpoint_reads_alpha26_market_buckets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setenv("AZURE_CONTAINER_SILVER", "test-container")
    monkeypatch.setenv("AZURE_CONTAINER_GOLD", "test-container")
    monkeypatch.setenv("SILVER_LAYOUT_MODE", "alpha26")
    monkeypatch.setenv("GOLD_LAYOUT_MODE", "alpha26")

    symbols_df = pd.DataFrame(
        [
            {"symbol": "AAPL", "name": "Apple", "sector": "Tech", "industry": "Hardware", "country": "US", "is_optionable": True},
            {"symbol": "MSFT", "name": "Microsoft", "sector": "Tech", "industry": "Software", "country": "US", "is_optionable": True},
        ]
    )
    as_of = datetime(2025, 1, 2)

    def fake_connect(_dsn: str) -> _FakeConn:
        return _FakeConn()

    def fake_query_symbols(_conn: Any, *, q: Optional[str] = None) -> pd.DataFrame:
        return symbols_df.copy()

    unexpected_symbol_paths: list[str] = []

    def fake_load_delta(_container: str, path: str, version: int = None, columns=None, filters=None):  # type: ignore[no-untyped-def]
        if path == "market/buckets/A":
            return pd.DataFrame(
                [{"date": as_of, "symbol": "AAPL", "return_1d": 0.02, "return_5d": 0.04, "vol_20d": 0.25, "drawdown_1y": -0.1, "atr_14d": 3.2, "gap_atr": 0.5, "sma_50d": 180.0, "sma_200d": 150.0, "trend_50_200": 0.2, "above_sma_50": 1, "bb_width_20d": 0.08, "compression_score": 0.3, "volume_z_20d": 1.1, "volume_pct_rank_252d": 0.9}]
            )
        if path == "market/buckets/M":
            return pd.DataFrame(
                [{"date": as_of, "symbol": "MSFT", "return_1d": -0.01, "return_5d": 0.01, "vol_20d": 0.18, "drawdown_1y": -0.05, "atr_14d": 2.1, "gap_atr": 0.2, "sma_50d": 330.0, "sma_200d": 310.0, "trend_50_200": 0.06, "above_sma_50": 0, "bb_width_20d": 0.05, "compression_score": 0.7, "volume_z_20d": -0.2, "volume_pct_rank_252d": 0.2}]
            )
        if path.startswith("market/buckets/"):
            return pd.DataFrame(columns=["date", "symbol"])

        if path == "market-data/buckets/A":
            return pd.DataFrame(
                [{"Date": as_of, "symbol": "AAPL", "Open": 187.0, "High": 190.0, "Low": 185.0, "Close": 189.0, "Volume": 55_000_000}]
            )
        if path == "market-data/buckets/M":
            return pd.DataFrame(
                [{"Date": as_of, "symbol": "MSFT", "Open": 330.0, "High": 334.0, "Low": 328.0, "Close": 331.0, "Volume": 24_000_000}]
            )
        if path.startswith("market-data/buckets/"):
            return pd.DataFrame(columns=["Date", "symbol"])

        if path in {"market/AAPL", "market/MSFT", "market-data/AAPL", "market-data/MSFT"}:
            unexpected_symbol_paths.append(path)
            return pd.DataFrame()

        raise AssertionError(f"Unexpected delta path: {path}")

    monkeypatch.setattr("api.endpoints.data.connect", fake_connect)
    monkeypatch.setattr("api.endpoints.data._query_symbols", fake_query_symbols)
    monkeypatch.setattr("api.endpoints.data._query_postgres_market_snapshot", lambda _conn, _date: pd.DataFrame())
    monkeypatch.setattr("api.endpoints.data.load_delta", fake_load_delta)

    app = create_app()
    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/data/screener",
            params={"as_of": "2025-01-02", "limit": 10, "offset": 0, "sort": "symbol", "direction": "asc"},
        )
    assert resp.status_code == 200
    payload: Dict[str, Any] = resp.json()

    assert payload["asOf"] == "2025-01-02"
    assert payload["total"] == 2
    assert len(payload["rows"]) == 2
    assert payload["rows"][0]["symbol"] == "AAPL"
    assert payload["rows"][1]["symbol"] == "MSFT"
    assert unexpected_symbol_paths == []
