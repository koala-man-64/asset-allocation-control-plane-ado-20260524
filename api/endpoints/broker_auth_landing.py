from __future__ import annotations

import html
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from api.service.broker_connection_maintainer import BrokerAuthLandingService, LandingResolution

logger = logging.getLogger("asset-allocation.api.broker_auth_landing")
router = APIRouter()
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
}


def _get_landing_service(request: Request) -> BrokerAuthLandingService:
    service = getattr(request.app.state, "broker_auth_landing_service", None)
    if isinstance(service, BrokerAuthLandingService):
        return service
    raise HTTPException(status_code=500, detail="Broker auth landing service is not initialized.")


def _page(*, title: str, body: str, status_code: int) -> HTMLResponse:
    page = (
        "<!doctype html>"
        '<html lang="en">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;margin:0;"
        "min-height:100vh;display:grid;place-items:center;background:#f8fafc;color:#111827;}"
        "main{max-width:36rem;padding:2rem;line-height:1.5;}"
        "h1{font-size:1.35rem;margin:0 0 .75rem;}p{margin:.35rem 0;color:#374151;}"
        "dl{display:grid;grid-template-columns:max-content 1fr;gap:.35rem .85rem;margin:1rem 0;}"
        "dt{font-weight:650;color:#111827;}dd{margin:0;color:#374151;word-break:break-word;}"
        "button{appearance:none;border:0;border-radius:.375rem;background:#111827;color:#fff;"
        "font:inherit;font-weight:650;padding:.75rem 1rem;cursor:pointer;}"
        "button:focus{outline:3px solid #93c5fd;outline-offset:2px;}"
        "</style>"
        "</head>"
        "<body>"
        f"<main>{body}</main>"
        "</body></html>"
    )
    return HTMLResponse(
        page,
        status_code=status_code,
        headers=_SECURITY_HEADERS,
    )


def _landing_body(resolution: LandingResolution, *, continue_path: str) -> str:
    callback_html = ""
    if resolution.callback_url:
        callback_html = (
            "<dt>Callback</dt>"
            f"<dd>{html.escape(resolution.callback_url)}</dd>"
        )
    return (
        f"<h1>{html.escape(resolution.provider_display_name)} Authorization</h1>"
        "<p>Continue to the broker to authorize account access for the control plane.</p>"
        "<dl>"
        "<dt>Environment</dt>"
        f"<dd>{html.escape(resolution.scope.environment)}</dd>"
        "<dt>Expires</dt>"
        f"<dd>{html.escape(resolution.expires_at.isoformat().replace('+00:00', 'Z'))}</dd>"
        f"{callback_html}"
        "</dl>"
        f'<form method="post" action="{html.escape(continue_path, quote=True)}">'
        '<button type="submit">Continue</button>'
        "</form>"
    )


def _error_page() -> HTMLResponse:
    return _page(
        title="Broker Authorization Link Expired",
        body=(
            "<h1>Broker Authorization Link Expired</h1>"
            "<p>This authorization request is missing, expired, or no longer valid. "
            "Start a new broker connection request from the control plane.</p>"
        ),
        status_code=404,
    )


@router.get("/{provider}/connect/authorize/{auth_request_id}")
def broker_authorize_landing(request: Request, provider: str, auth_request_id: str) -> HTMLResponse:
    try:
        resolution = _get_landing_service(request).resolve(provider=provider, auth_request_id=auth_request_id)
    except Exception as exc:
        logger.warning(
            "broker_auth_landing_failed: provider=%s error_type=%s",
            provider,
            type(exc).__name__,
            exc_info=True,
        )
        return _error_page()
    return _page(
        title=f"{resolution.provider_display_name} Authorization",
        body=_landing_body(
            resolution,
            continue_path=f"{request.url.path.rstrip('/')}/continue",
        ),
        status_code=200,
    )


@router.post("/{provider}/connect/authorize/{auth_request_id}/continue")
def broker_authorize_continue(request: Request, provider: str, auth_request_id: str) -> Response:
    try:
        authorize_url = _get_landing_service(request).continue_to_provider(
            provider=provider,
            auth_request_id=auth_request_id,
        )
    except Exception as exc:
        logger.warning(
            "broker_auth_continue_failed: provider=%s error_type=%s",
            provider,
            type(exc).__name__,
            exc_info=True,
        )
        return _error_page()
    return RedirectResponse(
        authorize_url,
        status_code=303,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
    )


__all__ = ["router"]
