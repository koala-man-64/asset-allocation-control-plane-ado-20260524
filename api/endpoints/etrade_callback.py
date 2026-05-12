from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from api.endpoints.oauth_callback_pages import broker_oauth_callback_page
from api.service.etrade_gateway import ETradeGateway

logger = logging.getLogger("asset-allocation.api.etrade_callback")
router = APIRouter()


def _get_gateway(request: Request) -> ETradeGateway:
    gateway = getattr(request.app.state, "etrade_gateway", None)
    if isinstance(gateway, ETradeGateway):
        return gateway
    raise HTTPException(status_code=500, detail="E*TRADE gateway is not initialized.")


@router.get("/connect/callback")
def etrade_connect_callback(
    request: Request,
    oauth_token: str | None = Query(default=None, min_length=1, max_length=2048),
    oauth_verifier: str | None = Query(default=None, min_length=1, max_length=1024),
) -> HTMLResponse:
    if not oauth_token or not oauth_verifier:
        logger.warning(
            "etrade_oauth_callback_failed: error_type=MissingOAuthParameters has_oauth_token=%s",
            bool(oauth_token),
        )
        return broker_oauth_callback_page(
            title="E*TRADE Connection Failed",
            message="The E*TRADE authorization could not be completed. Start a new connection request from the control plane.",
            status_code=400,
        )
    try:
        result: Any = _get_gateway(request).complete_connect_from_callback(
            request_token=oauth_token,
            verifier=oauth_verifier,
        )
    except Exception as exc:
        logger.warning(
            "etrade_oauth_callback_failed: error_type=%s has_oauth_token=%s",
            type(exc).__name__,
            bool(oauth_token),
            exc_info=True,
        )
        return broker_oauth_callback_page(
            title="E*TRADE Connection Failed",
            message="The E*TRADE authorization could not be completed. Start a new connection request from the control plane.",
            status_code=400,
        )

    logger.info(
        "etrade_oauth_callback_completed: connected=%s",
        bool(isinstance(result, dict) and result.get("connected")),
    )
    return broker_oauth_callback_page(
        title="E*TRADE Connected",
        message="The E*TRADE connection is complete. You can close this browser tab.",
        status_code=200,
    )


__all__ = ["router"]
