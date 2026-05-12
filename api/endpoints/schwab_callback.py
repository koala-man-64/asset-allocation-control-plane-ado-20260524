from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from api.endpoints.oauth_callback_pages import broker_oauth_callback_page
from api.service.schwab_gateway import SchwabGateway

logger = logging.getLogger("asset-allocation.api.schwab_callback")
router = APIRouter()


def _get_gateway(request: Request) -> SchwabGateway:
    gateway = getattr(request.app.state, "schwab_gateway", None)
    if isinstance(gateway, SchwabGateway):
        return gateway
    raise HTTPException(status_code=500, detail="Schwab gateway is not initialized.")


@router.get("/connect/callback")
def schwab_connect_callback(
    request: Request,
    code: str | None = Query(default=None, min_length=1, max_length=4096),
    state: str | None = Query(default=None, min_length=1),
    session: str | None = Query(default=None),
) -> HTMLResponse:
    del session
    if not code:
        logger.warning("schwab_oauth_callback_failed: error_type=MissingCode has_state=%s", bool(state))
        return broker_oauth_callback_page(
            title="Schwab Connection Failed",
            message="The Schwab authorization could not be completed. Return to Account Operations and start a new connection.",
            status_code=400,
        )
    try:
        result: Any = _get_gateway(request).complete_connect_from_callback(code=code, state=state)
    except Exception as exc:
        logger.warning(
            "schwab_oauth_callback_failed: error_type=%s has_state=%s",
            type(exc).__name__,
            bool(state),
            exc_info=True,
        )
        return broker_oauth_callback_page(
            title="Schwab Connection Failed",
            message="The Schwab authorization could not be completed. Return to Account Operations and start a new connection.",
            status_code=400,
        )

    logger.info(
        "schwab_oauth_callback_completed: has_state=%s connected=%s",
        bool(state),
        bool(isinstance(result, dict) and result.get("connected")),
    )
    return broker_oauth_callback_page(
        title="Schwab Connected",
        message="The Schwab connection is complete. You can close this browser tab and return to Account Operations.",
        status_code=200,
    )


__all__ = ["router"]
