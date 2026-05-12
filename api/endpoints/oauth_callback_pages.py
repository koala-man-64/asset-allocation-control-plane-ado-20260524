from __future__ import annotations

import html

from fastapi.responses import HTMLResponse


_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


def broker_oauth_callback_page(*, title: str, message: str, status_code: int) -> HTMLResponse:
    body = (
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
    return HTMLResponse(body, status_code=status_code, headers=_SECURITY_HEADERS)


__all__ = ["broker_oauth_callback_page"]
