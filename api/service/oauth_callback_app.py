from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from api.endpoints import etrade_callback, schwab_callback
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


def _build_schwab_gateway() -> SchwabGateway:
    dsn = str(os.environ.get("POSTGRES_DSN") or "").strip()
    pending_authorizations = PostgresSchwabPendingAuthorizationRepository(dsn) if dsn else None
    return SchwabGateway(
        SchwabSettings.from_env(api_root_prefix=_root_prefix(), api_public_base_url=None),
        pending_authorizations=pending_authorizations,
        pending_auth_ttl_seconds=pending_auth_ttl_seconds_from_env(),
    )


def _build_etrade_gateway() -> ETradeGateway:
    return ETradeGateway(ETradeSettings.from_env(api_root_prefix=_root_prefix(), api_public_base_url=None))


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.postgres_dsn = str(os.environ.get("POSTGRES_DSN") or "").strip() or None
        app.state.schwab_gateway = _build_schwab_gateway()
        app.state.etrade_gateway = _build_etrade_gateway()
        logger.info(
            "OAuth callback app started: schwab_configured=%s etrade_configured=%s postgres=%s",
            bool(os.environ.get("SCHWAB_CLIENT_ID") and os.environ.get("SCHWAB_CLIENT_SECRET")),
            bool(
                os.environ.get("ETRADE_SANDBOX_CONSUMER_KEY")
                and os.environ.get("ETRADE_SANDBOX_CONSUMER_SECRET")
                or os.environ.get("ETRADE_LIVE_CONSUMER_KEY")
                and os.environ.get("ETRADE_LIVE_CONSUMER_SECRET")
            ),
            bool(app.state.postgres_dsn),
        )
        yield
        try:
            app.state.schwab_gateway.close()
        except Exception:
            pass
        try:
            app.state.etrade_gateway.close()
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
    app.state.schwab_gateway = _build_schwab_gateway()
    app.state.etrade_gateway = _build_etrade_gateway()
    app.include_router(
        schwab_callback.router,
        prefix=f"{_root_prefix()}/api/providers/schwab",
        tags=["Schwab OAuth Callback"],
    )
    app.include_router(
        etrade_callback.router,
        prefix=f"{_root_prefix()}/api/providers/etrade",
        tags=["E*TRADE OAuth Callback"],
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
