from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from api.endpoints import broker_auth_landing, etrade_callback, schwab_callback
from api.service.broker_connection_maintainer import (
    DEFAULT_MAINTENANCE_BLOB_NAME,
    DEFAULT_MAINTENANCE_CONTAINER,
    BrokerAuthLandingService,
    BrokerConnectionAdapterRegistry,
    BrokerConnectionMaintenanceStateStore,
    BrokerConnectionMaintainerSettings,
    ETradeConnectionAdapter,
    SchwabConnectionAdapter,
)
from api.service.etrade_gateway import ETradeGateway
from api.service.schwab_gateway import SchwabGateway
from api.service.settings import ETradeSettings, SchwabSettings
from asset_allocation_runtime_common.foundation.postgres import connect
from schwab.pending_auth import PostgresSchwabPendingAuthorizationRepository, pending_auth_ttl_seconds_from_env

logger = logging.getLogger("asset-allocation.oauth_callback")

_REQUIRED_POSTGRES_READY_TABLES = ("core.schwab_oauth_pending_authorizations",)


def _missing_required_postgres_tables(dsn: str) -> list[str]:
    values_sql = ", ".join("(%s)" for _ in _REQUIRED_POSTGRES_READY_TABLES)
    sql = f"""
        WITH required(object_name) AS (
          VALUES {values_sql}
        )
        SELECT object_name
        FROM required
        WHERE to_regclass(object_name) IS NULL
        ORDER BY object_name
    """
    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, _REQUIRED_POSTGRES_READY_TABLES)
            return [str(row[0]) for row in cur.fetchall()]


def _root_prefix() -> str:
    raw = str(os.environ.get("API_ROOT_PREFIX") or "").strip()
    if not raw or raw == "/":
        return ""
    return "/" + raw.strip("/")


def _public_base_url() -> str | None:
    value = str(
        os.environ.get("BROKER_CONNECTION_AUTH_LINK_BASE_URL")
        or os.environ.get("API_PUBLIC_BASE_URL")
        or ""
    ).strip()
    return value.rstrip("/") or None


def _build_etrade_gateway() -> ETradeGateway:
    return ETradeGateway(
        ETradeSettings.from_env(
            api_root_prefix=_root_prefix(),
            api_public_base_url=_public_base_url(),
        )
    )


def _build_schwab_gateway() -> SchwabGateway:
    dsn = str(os.environ.get("POSTGRES_DSN") or "").strip()
    pending_authorizations = PostgresSchwabPendingAuthorizationRepository(dsn) if dsn else None
    return SchwabGateway(
        SchwabSettings.from_env(api_root_prefix=_root_prefix(), api_public_base_url=_public_base_url()),
        pending_authorizations=pending_authorizations,
        pending_auth_ttl_seconds=pending_auth_ttl_seconds_from_env(),
    )


def _build_landing_service(
    *,
    etrade_gateway: ETradeGateway,
    schwab_gateway: SchwabGateway,
) -> BrokerAuthLandingService | None:
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    if not (
        str(os.environ.get("AZURE_STORAGE_CONNECTION_STRING") or "").strip()
        or str(os.environ.get("AZURE_STORAGE_ACCOUNT_NAME") or "").strip()
    ):
        logger.warning("Broker auth landing service disabled: Azure Storage configuration is missing.")
        return None

    maintainer_settings = BrokerConnectionMaintainerSettings(
        auth_link_base_url=_public_base_url(),
        state_container=str(
            os.environ.get("BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER")
            or os.environ.get("BROKER_CONNECTION_STATE_CONTAINER")
            or DEFAULT_MAINTENANCE_CONTAINER
        ).strip()
        or DEFAULT_MAINTENANCE_CONTAINER,
        state_blob_name=str(
            os.environ.get("BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME")
            or os.environ.get("BROKER_CONNECTION_STATE_BLOB_NAME")
            or DEFAULT_MAINTENANCE_BLOB_NAME
        ).strip()
        or DEFAULT_MAINTENANCE_BLOB_NAME,
    )
    state_store = BrokerConnectionMaintenanceStateStore(
        account_name=str(os.environ.get("AZURE_STORAGE_ACCOUNT_NAME") or "").strip() or None,
        connection_string=str(os.environ.get("AZURE_STORAGE_CONNECTION_STRING") or "").strip() or None,
        container=maintainer_settings.state_container,
        blob_name=maintainer_settings.state_blob_name,
    )
    registry = BrokerConnectionAdapterRegistry(
        [
            ETradeConnectionAdapter(etrade_gateway),
            SchwabConnectionAdapter(schwab_gateway),
        ]
    )
    return BrokerAuthLandingService(registry=registry, state_store=state_store)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.postgres_dsn = str(os.environ.get("POSTGRES_DSN") or "").strip() or None
        app.state.etrade_gateway = _build_etrade_gateway()
        app.state.schwab_gateway = _build_schwab_gateway()
        app.state.broker_auth_landing_service = _build_landing_service(
            etrade_gateway=app.state.etrade_gateway,
            schwab_gateway=app.state.schwab_gateway,
        )
        logger.info(
            "OAuth callback app started: etrade_configured=%s schwab_configured=%s postgres=%s landing=%s",
            bool(
                os.environ.get("ETRADE_SANDBOX_CONSUMER_KEY")
                or os.environ.get("ETRADE_LIVE_CONSUMER_KEY")
            ),
            bool(os.environ.get("SCHWAB_CLIENT_ID") and os.environ.get("SCHWAB_CLIENT_SECRET")),
            bool(app.state.postgres_dsn),
            bool(app.state.broker_auth_landing_service),
        )
        yield
        try:
            app.state.etrade_gateway.close()
        except Exception:
            pass
        try:
            app.state.schwab_gateway.close()
        except Exception:
            pass

    app = FastAPI(
        title="Asset Allocation OAuth Callback",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.postgres_dsn = str(os.environ.get("POSTGRES_DSN") or "").strip() or None
    app.state.etrade_gateway = _build_etrade_gateway()
    app.state.schwab_gateway = _build_schwab_gateway()
    app.state.broker_auth_landing_service = _build_landing_service(
        etrade_gateway=app.state.etrade_gateway,
        schwab_gateway=app.state.schwab_gateway,
    )
    app.include_router(
        broker_auth_landing.router,
        prefix=f"{_root_prefix()}/api/providers",
        tags=["Broker Auth Landing"],
    )
    app.include_router(
        etrade_callback.router,
        prefix=f"{_root_prefix()}/api/providers/etrade",
        tags=["E*TRADE OAuth Callback"],
    )
    app.include_router(
        schwab_callback.router,
        prefix=f"{_root_prefix()}/api/providers/schwab",
        tags=["Schwab OAuth Callback"],
    )

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @app.get("/readyz")
    def readyz(request: Request) -> JSONResponse:
        postgres_dsn = str(getattr(request.app.state, "postgres_dsn", "") or "").strip()
        if not postgres_dsn:
            return JSONResponse(
                {"status": "not_ready", "detail": "POSTGRES_DSN is required."},
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        try:
            missing_tables = _missing_required_postgres_tables(postgres_dsn)
        except Exception as exc:
            logger.warning("OAuth callback Postgres readiness check failed: %s", exc)
            return JSONResponse(
                {"status": "not_ready", "detail": "Postgres readiness check failed."},
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if missing_tables:
            return JSONResponse(
                {
                    "status": "not_ready",
                    "detail": "Required Postgres schema objects are missing.",
                    "missingTables": missing_tables,
                },
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return JSONResponse({"status": "ready"})

    return app


app = create_app()
