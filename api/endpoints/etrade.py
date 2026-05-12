from __future__ import annotations

import logging
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from api.openapi_models import ProviderCallbackUrlResponse
from api.endpoints.oauth_callback_pages import broker_oauth_callback_page
from api.service.auth import AuthContext
from api.service.dependencies import get_settings, require_etrade_access, require_etrade_trade_access, validate_auth
from api.service.etrade_gateway import ETradeGateway
from api.service.notification_delivery import NotificationDeliveryClient
from etrade_provider import (
    ETradeApiError,
    ETradeBrokerAuthError,
    ETradeError,
    ETradeInactiveSessionError,
    ETradeNotConfiguredError,
    ETradeRateLimitError,
    ETradeSessionExpiredError,
    ETradeValidationError,
)

logger = logging.getLogger("asset-allocation.api.etrade")
router = APIRouter()

ETradeEnvironment = Literal["sandbox", "live"]
ETradeAssetType = Literal["equity", "option"]
ETradeOptionType = Literal["CALL", "PUT"]


class ETradeConnectStartRequest(BaseModel):
    environment: ETradeEnvironment


class ETradeConnectCompleteRequest(BaseModel):
    environment: ETradeEnvironment
    verifier: str = Field(min_length=1, max_length=128)


class ETradeConnectEmailLinkRequest(BaseModel):
    environment: ETradeEnvironment


class ETradeConnectEmailLinkResponse(BaseModel):
    environment: ETradeEnvironment
    email_sent: bool
    email_to: str
    authorization_link_expires_at: Optional[str] = None
    request_token_expires_at: Optional[str] = None
    callback_confirmed: bool
    delivery_provider: str
    provider_message_id: Optional[str] = None


class ETradeDisconnectRequest(BaseModel):
    environment: ETradeEnvironment


class ETradeOptionContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=32)
    call_put: ETradeOptionType
    expiry_year: int = Field(ge=2000, le=2100)
    expiry_month: int = Field(ge=1, le=12)
    expiry_day: int = Field(ge=1, le=31)
    strike_price: Decimal = Field(gt=0)

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return str(value).strip().upper()


class ETradeOrderPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: ETradeEnvironment
    account_key: str = Field(min_length=1, max_length=128)
    asset_type: ETradeAssetType
    symbol: Optional[str] = Field(default=None, min_length=1, max_length=32)
    side: str = Field(min_length=1, max_length=32)
    quantity: Decimal = Field(gt=0)
    price_type: str = Field(min_length=1, max_length=32)
    limit_price: Optional[Decimal] = Field(default=None, gt=0)
    stop_price: Optional[Decimal] = Field(default=None, gt=0)
    term: str = Field(min_length=1, max_length=32)
    session: str = Field(min_length=1, max_length=32)
    all_or_none: bool = False
    option: Optional[ETradeOptionContractRequest] = None

    @field_validator("account_key")
    @classmethod
    def _normalize_account_key(cls, value: str) -> str:
        return str(value).strip()

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = str(value).strip().upper()
        return normalized or None

    @field_validator("side", "price_type", "term", "session")
    @classmethod
    def _normalize_upper(cls, value: str) -> str:
        return str(value).strip().upper()

    @model_validator(mode="after")
    def _validate_shape(self) -> "ETradeOrderPreviewRequest":
        if self.asset_type == "equity":
            if not self.symbol:
                raise ValueError("symbol is required for equity orders.")
            if self.option is not None:
                raise ValueError("option details are not allowed for equity orders.")
        else:
            if self.option is None:
                raise ValueError("option details are required for option orders.")
            if self.symbol is not None:
                raise ValueError("symbol must not be set for option orders; use option.symbol.")
        return self


class ETradePlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: ETradeEnvironment
    preview_id: str = Field(min_length=1, max_length=64)


class ETradeCancelOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: ETradeEnvironment
    account_key: str = Field(min_length=1, max_length=128)
    order_id: int = Field(gt=0)


def _get_gateway(request: Request) -> ETradeGateway:
    gateway = getattr(request.app.state, "etrade_gateway", None)
    if isinstance(gateway, ETradeGateway):
        return gateway
    raise HTTPException(status_code=500, detail="E*TRADE gateway is not initialized.")


def _get_notification_delivery(request: Request) -> NotificationDeliveryClient:
    delivery = getattr(request.app.state, "notification_delivery_client", None)
    if isinstance(delivery, NotificationDeliveryClient):
        return delivery
    raise HTTPException(status_code=500, detail="Notification delivery client is not initialized.")


def _handle_etrade_error(exc: Exception) -> None:
    if isinstance(exc, ETradeNotConfiguredError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, ETradeRateLimitError):
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if isinstance(exc, ETradeValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, ETradeInactiveSessionError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ETradeSessionExpiredError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ETradeBrokerAuthError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ETradeApiError):
        status_code = exc.status_code if exc.status_code in {400, 401, 403, 409, 429, 503} else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    if isinstance(exc, ETradeError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=f"Unexpected error: {type(exc).__name__}: {exc}") from exc


def _split_symbols(value: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for raw in str(value or "").split(","):
        symbol = str(raw).strip()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _require_provider_callback_url(request: Request) -> str:
    callback_url = get_settings(request).get_provider_callback_url("etrade")
    if callback_url:
        return callback_url
    raise HTTPException(
        status_code=503,
        detail="E*TRADE callback URL is not configured. Set ETRADE_CALLBACK_URL or API_PUBLIC_BASE_URL.",
    )


def _claim_email(auth_context: AuthContext) -> str | None:
    for key in ("email", "preferred_username", "upn"):
        value = auth_context.claims.get(key)
        if isinstance(value, str) and value.strip() and "@" in value:
            return value.strip()
    return None


def _email_to_hash(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:12]


def _email_authorization_base_url(request: Request) -> str:
    settings = get_settings(request)
    base_url = settings.etrade.auth_link_base_url or settings.notifications.app_base_url or settings.api_public_base_url
    if base_url:
        return base_url.rstrip("/")
    raise HTTPException(
        status_code=503,
        detail=(
            "E*TRADE authorization link base URL is not configured. "
            "Set ETRADE_AUTH_LINK_BASE_URL, NOTIFICATIONS_APP_BASE_URL, or API_PUBLIC_BASE_URL."
        ),
    )


def _email_authorization_url(request: Request, authorization_id: str) -> str:
    settings = get_settings(request)
    root_prefix = settings.api_root_prefix.rstrip("/")
    return f"{_email_authorization_base_url(request)}{root_prefix}/api/providers/etrade/connect/email-authorize/{authorization_id}"


def _email_body(*, environment: str, authorization_url: str, expires_at: str | None) -> str:
    expiry = f"\n\nThis one-time link expires at {expires_at}." if expires_at else ""
    return (
        f"E*TRADE {environment} authorization is required for Asset Allocation.\n\n"
        "Open this internal control-plane link and complete the E*TRADE login/authorization flow:\n\n"
        f"{authorization_url}"
        f"{expiry}\n\n"
        "This email does not contain broker credentials, OAuth verifiers, access tokens, account keys, or account numbers. "
        "If you did not request this, do not open the link and start a new authorization from the control plane."
    )


@router.post("/connect/start")
def etrade_connect_start(
    payload: ETradeConnectStartRequest,
    request: Request,
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    del request, auth_context
    try:
        response = gateway.start_connect(environment=payload.environment)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.post("/connect/email-link", response_model=ETradeConnectEmailLinkResponse)
def etrade_connect_email_link(
    payload: ETradeConnectEmailLinkRequest,
    request: Request,
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    settings = get_settings(request)
    email_to = settings.etrade.auth_notify_to or _claim_email(auth_context)
    if not email_to:
        raise HTTPException(
            status_code=503,
            detail="E*TRADE auth email recipient is not configured and the authenticated user has no email claim.",
        )

    try:
        pending = gateway.create_email_authorization_request(environment=payload.environment, email_to=email_to)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise

    authorization_url = _email_authorization_url(request, str(pending["authorization_id"]))
    subject = f"E*TRADE {pending['environment']} authorization required"
    try:
        delivery_result = _get_notification_delivery(request).send_email(
            to=email_to,
            subject=subject,
            body=_email_body(
                environment=str(pending["environment"]),
                authorization_url=authorization_url,
                expires_at=pending.get("authorization_link_expires_at"),
            ),
        )
    except Exception as exc:
        logger.warning(
            "etrade_oauth_email_delivery_failed: environment=%s email_hash=%s error_type=%s",
            pending["environment"],
            _email_to_hash(email_to),
            type(exc).__name__,
            exc_info=True,
        )
        raise HTTPException(status_code=502, detail="Failed to send E*TRADE authorization email.") from exc

    try:
        gateway.mark_email_authorization_sent(
            environment=str(pending["environment"]),
            authorization_id=str(pending["authorization_id"]),
            email_to=email_to,
        )
    except Exception:
        logger.warning(
            "etrade_oauth_email_sent_mark_failed: environment=%s email_hash=%s",
            pending["environment"],
            _email_to_hash(email_to),
            exc_info=True,
        )

    logger.info(
        "etrade_oauth_email_link_sent: environment=%s email_hash=%s delivery_provider=%s",
        pending["environment"],
        _email_to_hash(email_to),
        delivery_result.provider,
    )
    response = ETradeConnectEmailLinkResponse(
        environment=pending["environment"],
        email_sent=True,
        email_to=email_to,
        authorization_link_expires_at=pending.get("authorization_link_expires_at"),
        request_token_expires_at=pending.get("request_token_expires_at"),
        callback_confirmed=bool(pending["callback_confirmed"]),
        delivery_provider=delivery_result.provider,
        provider_message_id=delivery_result.providerMessageId,
    )
    return JSONResponse(response.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.get("/connect/email-authorize/{authorization_id}", include_in_schema=False)
def etrade_connect_authorize_from_email(
    authorization_id: str = Path(..., min_length=16, max_length=256),
    _auth_context: AuthContext = Depends(validate_auth),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> RedirectResponse:
    try:
        response = gateway.consume_email_authorization_request(authorization_id=authorization_id)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return RedirectResponse(
        url=str(response["authorize_url"]),
        status_code=302,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


@router.post("/connect/complete")
def etrade_connect_complete(
    payload: ETradeConnectCompleteRequest,
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    del auth_context
    try:
        response = gateway.complete_connect(environment=payload.environment, verifier=payload.verifier)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/connect/callback", response_class=HTMLResponse)
def etrade_connect_callback(
    oauth_token: str | None = Query(default=None, min_length=1, max_length=2048),
    oauth_verifier: str | None = Query(default=None, min_length=1, max_length=1024),
    gateway: ETradeGateway = Depends(_get_gateway),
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
        response = gateway.complete_connect_from_callback(request_token=oauth_token, verifier=oauth_verifier)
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
        bool(isinstance(response, dict) and response.get("connected")),
    )
    return broker_oauth_callback_page(
        title="E*TRADE Connected",
        message="The E*TRADE connection is complete. You can close this browser tab.",
        status_code=200,
    )


@router.get("/connect/callback-url", response_model=ProviderCallbackUrlResponse)
def etrade_connect_callback_url(
    request: Request,
    _auth_context: AuthContext = Depends(validate_auth),
) -> JSONResponse:
    payload = ProviderCallbackUrlResponse(callback_url=_require_provider_callback_url(request))
    return JSONResponse(payload.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.get("/session")
def etrade_session(
    environment: Optional[ETradeEnvironment] = Query(default=None),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    del auth_context
    try:
        response = gateway.get_session_state(environment=environment)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.post("/disconnect")
def etrade_disconnect(
    payload: ETradeDisconnectRequest,
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    del auth_context
    try:
        response = gateway.disconnect(environment=payload.environment)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/accounts", responses={204: {"description": "No Content"}})
def etrade_accounts(
    environment: ETradeEnvironment = Query(...),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> Response:
    try:
        response = gateway.list_accounts(environment=environment, subject=auth_context.subject)
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    if response is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/accounts/{account_key}/balance")
def etrade_balance(
    account_key: str,
    environment: ETradeEnvironment = Query(...),
    account_type: Optional[str] = Query(default=None),
    real_time_nav: bool = Query(default=False),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    try:
        response = gateway.get_balance(
            environment=environment,
            account_key=account_key,
            subject=auth_context.subject,
            account_type=account_type,
            real_time_nav=real_time_nav,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/accounts/{account_key}/portfolio", responses={204: {"description": "No Content"}})
def etrade_portfolio(
    account_key: str,
    environment: ETradeEnvironment = Query(...),
    count: Optional[int] = Query(default=None, ge=1, le=50),
    page_number: Optional[int] = Query(default=None, ge=1, alias="pageNumber"),
    sort_by: Optional[str] = Query(default=None, alias="sortBy"),
    sort_order: Optional[str] = Query(default=None, alias="sortOrder"),
    market_session: Optional[str] = Query(default=None, alias="marketSession"),
    totals_required: bool = Query(default=False, alias="totalsRequired"),
    lots_required: bool = Query(default=False, alias="lotsRequired"),
    view: Optional[str] = Query(default=None),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> Response:
    try:
        response = gateway.get_portfolio(
            environment=environment,
            account_key=account_key,
            subject=auth_context.subject,
            count=count,
            page_number=page_number,
            sort_by=sort_by,
            sort_order=sort_order,
            market_session=market_session,
            totals_required=totals_required,
            lots_required=lots_required,
            view=view,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    if response is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/accounts/{account_key}/transactions", responses={204: {"description": "No Content"}})
def etrade_transactions(
    account_key: str,
    environment: ETradeEnvironment = Query(...),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    sort_order: Optional[str] = Query(default=None, alias="sortOrder"),
    marker: Optional[str] = Query(default=None),
    count: Optional[int] = Query(default=None, ge=1, le=50),
    transaction_group: Optional[str] = Query(default=None, alias="transactionGroup"),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> Response:
    try:
        response = gateway.list_transactions(
            environment=environment,
            account_key=account_key,
            subject=auth_context.subject,
            start_date=start_date,
            end_date=end_date,
            sort_order=sort_order,
            marker=marker,
            count=count,
            transaction_group=transaction_group,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    if response is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/accounts/{account_key}/transactions/{transaction_id}", responses={204: {"description": "No Content"}})
def etrade_transaction_details(
    account_key: str,
    transaction_id: str,
    environment: ETradeEnvironment = Query(...),
    store_id: Optional[str] = Query(default=None, alias="storeId"),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> Response:
    try:
        response = gateway.get_transaction_details(
            environment=environment,
            account_key=account_key,
            transaction_id=transaction_id,
            subject=auth_context.subject,
            store_id=store_id,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    if response is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/quotes")
def etrade_quotes(
    environment: ETradeEnvironment = Query(...),
    symbols: str = Query(..., description="Comma-separated E*TRADE symbols or option symbols."),
    detail_flag: Optional[str] = Query(default=None, alias="detailFlag"),
    require_earnings_date: bool = Query(default=False, alias="requireEarningsDate"),
    override_symbol_count: bool = Query(default=False, alias="overrideSymbolCount"),
    skip_mini_options_check: bool = Query(default=False, alias="skipMiniOptionsCheck"),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    parsed_symbols = _split_symbols(symbols)
    if not parsed_symbols:
        raise HTTPException(status_code=400, detail="symbols is required.")
    try:
        response = gateway.get_quotes(
            environment=environment,
            symbols=parsed_symbols,
            subject=auth_context.subject,
            detail_flag=detail_flag,
            require_earnings_date=require_earnings_date,
            override_symbol_count=override_symbol_count,
            skip_mini_options_check=skip_mini_options_check,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.get("/orders", responses={204: {"description": "No Content"}})
def etrade_orders(
    environment: ETradeEnvironment = Query(...),
    account_key: str = Query(..., min_length=1, alias="account_key"),
    count: Optional[int] = Query(default=None, ge=1, le=100),
    marker: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    from_date: Optional[str] = Query(default=None, alias="fromDate"),
    to_date: Optional[str] = Query(default=None, alias="toDate"),
    symbol: Optional[str] = Query(default=None),
    security_type: Optional[str] = Query(default=None, alias="securityType"),
    transaction_type: Optional[str] = Query(default=None, alias="transactionType"),
    market_session: Optional[str] = Query(default=None, alias="marketSession"),
    auth_context: AuthContext = Depends(require_etrade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> Response:
    try:
        response = gateway.list_orders(
            environment=environment,
            account_key=account_key,
            subject=auth_context.subject,
            count=count,
            marker=marker,
            status=status,
            from_date=from_date,
            to_date=to_date,
            symbol=symbol,
            security_type=security_type,
            transaction_type=transaction_type,
            market_session=market_session,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    if response is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.post("/orders/preview")
def etrade_preview_order(
    payload: ETradeOrderPreviewRequest,
    auth_context: AuthContext = Depends(require_etrade_trade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    try:
        response = gateway.preview_order(
            environment=payload.environment,
            order=payload.model_dump(mode="python"),
            subject=auth_context.subject,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.post("/orders/place")
def etrade_place_order(
    payload: ETradePlaceOrderRequest,
    auth_context: AuthContext = Depends(require_etrade_trade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    try:
        response = gateway.place_order(
            environment=payload.environment,
            preview_id=payload.preview_id,
            subject=auth_context.subject,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


@router.post("/orders/cancel")
def etrade_cancel_order(
    payload: ETradeCancelOrderRequest,
    auth_context: AuthContext = Depends(require_etrade_trade_access),
    gateway: ETradeGateway = Depends(_get_gateway),
) -> JSONResponse:
    try:
        response = gateway.cancel_order(
            environment=payload.environment,
            account_key=payload.account_key,
            order_id=payload.order_id,
            subject=auth_context.subject,
        )
    except Exception as exc:
        _handle_etrade_error(exc)
        raise
    return JSONResponse(response, headers={"Cache-Control": "no-store"})
