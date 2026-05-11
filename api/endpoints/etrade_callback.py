from __future__ import annotations

import html
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from api.service.etrade_gateway import ETradeGateway

logger = logging.getLogger("asset-allocation.api.etrade_callback")
router = APIRouter()


def _get_gateway(request: Request) -> ETradeGateway:
    gateway = getattr(request.app.state, "etrade_gateway", None)
    if isinstance(gateway, ETradeGateway):
        return gateway
    raise HTTPException(status_code=500, detail="E*TRADE gateway is not initialized.")


def _page(*, title: str, message: str, status_code: int) -> HTMLResponse:
    body = (
        "<!doctype html>"
        '<html lang="en">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;margin:0;"
        "min-height:100vh;display:grid;place-items:center;background:#f8fafc;color:#111827;}"
        "main{max-width:34rem;padding:2rem;line-height:1.5;}"
        "h1{font-size:1.35rem;margin:0 0 .5rem;}p{margin:.25rem 0;color:#374151;}"
        "</style>"
        "</head>"
        "<body>"
        "<main>"
        f"<h1>{html.escape(title)}</h1>"
        f"<p>{html.escape(message)}</p>"
        "</main>"
        "</body></html>"
    )
    return HTMLResponse(
        body,
        status_code=status_code,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


@router.get("/connect/callback")
def etrade_connect_callback(
    request: Request,
    oauth_token: str = Query(..., min_length=1),
    oauth_verifier: str = Query(..., min_length=1),
) -> HTMLResponse:
    try:
        result: Any = _get_gateway(request).complete_connect_from_callback(
            request_token=oauth_token,
            verifier=oauth_verifier,
        )
    except Exception as exc:
        logger.warning(
            "etrade_oauth_callback_failed: error_type=%s has_request_token=%s has_verifier=%s",
            type(exc).__name__,
            bool(oauth_token),
            bool(oauth_verifier),
            exc_info=True,
        )
        return _page(
            title="E*TRADE Connection Failed",
            message=(
                "The E*TRADE authorization could not be completed. "
                "Return to Account Operations and start a new connection."
            ),
            status_code=400,
        )

    logger.info(
        "etrade_oauth_callback_completed: environment=%s connected=%s",
        str(result.get("environment") if isinstance(result, dict) else "") or "unknown",
        bool(isinstance(result, dict) and result.get("connected")),
    )
    return _page(
        title="E*TRADE Connected",
        message="The E*TRADE connection is complete. You can close this browser tab and return to Account Operations.",
        status_code=200,
    )


__all__ = ["router"]
