from __future__ import annotations

import html
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from api.service.schwab_gateway import SchwabGateway

logger = logging.getLogger("asset-allocation.api.schwab_callback")
router = APIRouter()


def _get_gateway(request: Request) -> SchwabGateway:
    gateway = getattr(request.app.state, "schwab_gateway", None)
    if isinstance(gateway, SchwabGateway):
        return gateway
    raise HTTPException(status_code=500, detail="Schwab gateway is not initialized.")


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
def schwab_connect_callback(
    request: Request,
    code: str = Query(..., min_length=1),
    state: str | None = Query(default=None, min_length=1),
    session: str | None = Query(default=None),
) -> HTMLResponse:
    del session
    try:
        result: Any = _get_gateway(request).complete_connect_from_callback(code=code, state=state)
    except Exception as exc:
        logger.warning(
            "schwab_oauth_callback_failed: error_type=%s has_state=%s",
            type(exc).__name__,
            bool(state),
            exc_info=True,
        )
        return _page(
            title="Schwab Connection Failed",
            message="The Schwab authorization could not be completed. Return to Account Operations and start a new connection.",
            status_code=400,
        )

    logger.info(
        "schwab_oauth_callback_completed: has_state=%s connected=%s",
        bool(state),
        bool(isinstance(result, dict) and result.get("connected")),
    )
    return _page(
        title="Schwab Connected",
        message="The Schwab connection is complete. You can close this browser tab and return to Account Operations.",
        status_code=200,
    )


__all__ = ["router"]
