from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Mapping, Optional

from api.service.settings import SchwabSettings
from schwab import SchwabClient, SchwabConfig, SchwabHTTPResponse
from schwab.errors import (
    SchwabAuthError,
    SchwabError,
    SchwabNotConfiguredError,
    SchwabNotFoundError,
    SchwabRateLimitError,
    SchwabServerError,
)
from schwab.pending_auth import (
    DEFAULT_PENDING_AUTH_TTL_SECONDS,
    SchwabPendingAuthorization,
    SchwabPendingAuthorizationRepository,
)
from schwab.token_store import StoredTokens, TokenStore
from schwab.token_policy import ACCESS_REFRESH_BUFFER_SECONDS

logger = logging.getLogger("asset-allocation.api.schwab")


class SchwabGatewayValidationError(ValueError):
    """Raised when a control-plane Schwab request is malformed."""


class SchwabGatewaySessionExpiredError(RuntimeError):
    """Raised when Schwab tokens are absent, expired, or rejected."""

    def __init__(self, message: str, *, payload: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(message)
        self.payload = dict(payload or {})


class SchwabGatewayAmbiguousWriteError(RuntimeError):
    """Raised when a Schwab write may have reached the provider but no outcome is known."""


@dataclass
class _TokenState:
    access_token: str = ""
    refresh_token: str = ""
    expires_at: Optional[datetime] = None
    connected_at: Optional[datetime] = None
    refreshed_at: Optional[datetime] = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _isoformat_or_none(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _connect_payload(pending: SchwabPendingAuthorization) -> dict[str, Any]:
    response = {
        "authorize_url": pending.authorize_url,
        "state": pending.state,
        "state_expires_at": _isoformat_or_none(pending.expires_at),
    }
    if pending.callback_url:
        response["callback_url"] = pending.callback_url
    return response


def _strip_or_none(value: object) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def _nonblank(value: object, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise SchwabGatewayValidationError(f"{field_name} is required.")
    return text


class SchwabGateway:
    def __init__(
        self,
        settings: SchwabSettings,
        *,
        client: Optional[SchwabClient] = None,
        token_store: Optional[TokenStore] = None,
        token_store_factory: Optional[Callable[[], TokenStore]] = None,
        pending_authorizations: SchwabPendingAuthorizationRepository | None = None,
        pending_auth_ttl_seconds: int | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or SchwabClient(self._build_config(settings))
        self._token_store = token_store
        self._token_store_factory = token_store_factory or TokenStore
        self._pending_authorizations = pending_authorizations
        ttl_seconds = (
            pending_auth_ttl_seconds
            if pending_auth_ttl_seconds is not None
            else getattr(settings, "pending_auth_ttl_seconds", DEFAULT_PENDING_AUTH_TTL_SECONDS)
        )
        self._pending_auth_ttl = timedelta(seconds=max(60, int(ttl_seconds)))

    @staticmethod
    def _build_config(settings: SchwabSettings) -> SchwabConfig:
        return SchwabConfig(
            client_id=settings.client_id or "",
            client_secret=settings.client_secret or "",
            app_callback_url=settings.callback_url or "",
            timeout_seconds=settings.timeout_seconds,
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            logger.debug("Schwab client close failed during shutdown.", exc_info=True)

    def start_connect(self, *, subject: Optional[str], source: str = "api_connect_start") -> dict[str, Any]:
        now = _utc_now()
        pending_authorizations = self._require_pending_authorizations()
        active = pending_authorizations.get_active(now=now)
        if active is not None:
            return _connect_payload(active)

        state = secrets.token_urlsafe(24)
        try:
            authorize_url = self._client.build_authorization_url(state=state)
        except SchwabNotConfiguredError:
            raise
        except Exception as exc:
            raise SchwabError(f"Failed to build Schwab authorization URL: {exc}") from exc

        pending = pending_authorizations.create_or_return_active(
            state=state,
            subject=subject,
            source=source,
            callback_url=self._settings.callback_url,
            authorize_url=authorize_url,
            now=now,
            ttl=self._pending_auth_ttl,
        )
        return _connect_payload(pending)

    def get_pending_connect(self) -> dict[str, Any] | None:
        pending = self._require_pending_authorizations().get_active(now=_utc_now())
        return _connect_payload(pending) if pending is not None else None

    def complete_connect(self, *, code: str, state: str, subject: Optional[str]) -> dict[str, Any]:
        pending = self._pending_state(state=state)
        if pending.subject and subject and pending.subject != subject:
            raise SchwabGatewayValidationError("Schwab OAuth state belongs to a different authenticated subject.")
        return self._finish_connect(code=code, pending=pending)

    def complete_connect_from_callback(self, *, code: str, state: Optional[str] = None) -> dict[str, Any]:
        pending = self._pending_callback_state(state=state)
        return self._finish_connect(code=code, pending=pending)

    def get_session_state(self) -> dict[str, Any]:
        now = _utc_now()
        pending = self._pending_authorizations.get_active(now=now) if self._pending_authorizations else None
        stored = self._load_stored_tokens()
        token_state = self._token_state_from_stored(stored)
        connected = bool(token_state.access_token or token_state.refresh_token)
        return {
            "configured": bool(self._settings.client_id and self._settings.client_secret),
            "connected": connected,
            "pending_connect": pending is not None,
            "pending_connect_expires_at": _isoformat_or_none(pending.expires_at if pending else None),
            "has_access_token": bool(token_state.access_token),
            "has_refresh_token": bool(token_state.refresh_token),
            "token_expires_at": _isoformat_or_none(token_state.expires_at),
            "connected_at": _isoformat_or_none(token_state.connected_at),
            "refreshed_at": _isoformat_or_none(token_state.refreshed_at),
        }

    def disconnect(self) -> dict[str, Any]:
        if self._pending_authorizations is not None:
            self._pending_authorizations.cancel_all(now=_utc_now())
        self._get_token_store().clear()
        return {"disconnected": True}

    def get_account_numbers(self, *, subject: Optional[str]) -> Any:
        return self._execute_read(
            operation="account_numbers",
            subject=subject,
            call=lambda access_token: self._client.get_account_numbers(access_token=access_token),
        )

    def refresh_access_token_for_maintenance(
        self,
        *,
        refresh_window_seconds: int,
        subject: Optional[str],
    ) -> bool:
        now = _utc_now()
        if self._pending_authorizations is not None:
            self._pending_authorizations.expire(now=now)

        stored = self._load_stored_tokens()
        if stored is None or not stored.refresh_token:
            self._raise_reconnect_required("No active Schwab broker session exists. Connect first.", subject=subject)

        refresh_window = timedelta(seconds=max(0, int(refresh_window_seconds)))
        if stored.access_token and stored.access_expires_at > now + refresh_window:
            return False

        try:
            self._refresh_access_token()
        except SchwabAuthError:
            self._clear_access_token()
            self._raise_reconnect_required(
                "Schwab rejected the refreshed broker session. Reconnect required.",
                subject=subject,
            )
        return True

    def get_accounts(self, *, subject: Optional[str], fields: Optional[str] = None) -> Any:
        params = {"fields": fields} if fields else None
        return self._execute_read(
            operation="accounts",
            subject=subject,
            call=lambda access_token: self._client.get_accounts(access_token=access_token, params=params),
        )

    def get_account(self, *, account_number: str, subject: Optional[str], fields: Optional[str] = None) -> Any:
        account = _nonblank(account_number, "account_number")
        params = {"fields": fields} if fields else None
        return self._execute_read(
            operation="account",
            subject=subject,
            call=lambda access_token: self._client.get_account(account, access_token=access_token, params=params),
        )

    def get_balance(self, *, account_number: str, subject: Optional[str]) -> dict[str, Any]:
        payload = self.get_account(account_number=account_number, subject=subject)
        account_payload = payload.get("securitiesAccount") if isinstance(payload, Mapping) else None
        if not isinstance(account_payload, Mapping):
            return {"account_number": account_number, "response": payload}
        return {
            "account_number": account_number,
            "currentBalances": account_payload.get("currentBalances"),
            "initialBalances": account_payload.get("initialBalances"),
            "projectedBalances": account_payload.get("projectedBalances"),
            "securitiesAccount": dict(account_payload),
        }

    def get_positions(self, *, account_number: str, subject: Optional[str]) -> Any:
        return self.get_account(account_number=account_number, subject=subject, fields="positions")

    def list_orders(
        self,
        *,
        subject: Optional[str],
        account_number: Optional[str] = None,
        max_results: Optional[int] = None,
        from_entered_time: Optional[str] = None,
        to_entered_time: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Any:
        params: dict[str, Any] = {}
        if max_results is not None:
            params["maxResults"] = max_results
        if from_entered_time:
            params["fromEnteredTime"] = from_entered_time
        if to_entered_time:
            params["toEnteredTime"] = to_entered_time
        if status:
            params["status"] = status

        account = account_number.strip() if account_number else None
        return self._execute_read(
            operation="orders",
            subject=subject,
            call=lambda access_token: self._client.list_orders(
                access_token=access_token,
                account_number=account,
                params=params or None,
            ),
        )

    def get_order(self, *, account_number: str, order_id: str, subject: Optional[str]) -> Any:
        account = _nonblank(account_number, "account_number")
        order = _nonblank(order_id, "order_id")
        return self._execute_read(
            operation="order",
            subject=subject,
            call=lambda access_token: self._client.get_order(account, order, access_token=access_token),
        )

    def preview_order(self, *, account_number: str, order: Mapping[str, Any], subject: Optional[str]) -> Any:
        account = _nonblank(account_number, "account_number")
        normalized_order = self._require_order(order)
        return self._execute_write(
            action="preview",
            subject=subject,
            call=lambda access_token: self._client.preview_order(account, normalized_order, access_token=access_token),
        )

    def place_order(
        self,
        *,
        account_number: str,
        order: Mapping[str, Any],
        subject: Optional[str],
    ) -> dict[str, Any]:
        account = _nonblank(account_number, "account_number")
        normalized_order = self._require_order(order)
        response = self._execute_write(
            action="place",
            subject=subject,
            call=lambda access_token: self._client.place_order(account, normalized_order, access_token=access_token),
        )
        return self._response_summary(response)

    def replace_order(
        self,
        *,
        account_number: str,
        order_id: str,
        order: Mapping[str, Any],
        subject: Optional[str],
    ) -> dict[str, Any]:
        account = _nonblank(account_number, "account_number")
        order_identifier = _nonblank(order_id, "order_id")
        normalized_order = self._require_order(order)
        response = self._execute_write(
            action="replace",
            subject=subject,
            call=lambda access_token: self._client.replace_order(
                account,
                order_identifier,
                normalized_order,
                access_token=access_token,
            ),
        )
        return self._response_summary(response)

    def cancel_order(self, *, account_number: str, order_id: str, subject: Optional[str]) -> dict[str, Any]:
        account = _nonblank(account_number, "account_number")
        order_identifier = _nonblank(order_id, "order_id")
        response = self._execute_write(
            action="cancel",
            subject=subject,
            call=lambda access_token: self._client.cancel_order(account, order_identifier, access_token=access_token),
        )
        return self._response_summary(response)

    def list_transactions(
        self,
        *,
        account_number: str,
        subject: Optional[str],
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        types: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> Any:
        account = _nonblank(account_number, "account_number")
        params: dict[str, Any] = {}
        if start_date:
            params["startDate"] = start_date
        if end_date:
            params["endDate"] = end_date
        if types:
            params["types"] = types
        if symbol:
            params["symbol"] = symbol
        return self._execute_read(
            operation="transactions",
            subject=subject,
            call=lambda access_token: self._client.list_transactions(
                account,
                access_token=access_token,
                params=params or None,
            ),
        )

    def get_transaction(self, *, account_number: str, transaction_id: str, subject: Optional[str]) -> Any:
        account = _nonblank(account_number, "account_number")
        transaction = _nonblank(transaction_id, "transaction_id")
        return self._execute_read(
            operation="transaction",
            subject=subject,
            call=lambda access_token: self._client.get_transaction(account, transaction, access_token=access_token),
        )

    def get_user_preference(self, *, subject: Optional[str]) -> Any:
        return self._execute_read(
            operation="user_preference",
            subject=subject,
            call=lambda access_token: self._client.get_user_preference(access_token=access_token),
        )

    def mark_connect_email_sent(self, *, state: str, email_to: str | None) -> None:
        self._require_pending_authorizations().mark_email_sent(
            state=_nonblank(state, "state"),
            email_to=_strip_or_none(email_to),
            now=_utc_now(),
        )

    def _finish_connect(self, *, code: str, pending: SchwabPendingAuthorization) -> dict[str, Any]:
        authorization_code = _nonblank(code, "code")
        pending_authorizations = self._require_pending_authorizations()
        now = _utc_now()
        consumed = pending_authorizations.consume(state=pending.state, now=now)
        if consumed is None:
            raise SchwabGatewayValidationError("The callback did not match an active Schwab authorization request.")
        tokens = self._client.exchange_authorization_code(authorization_code)
        token_obtained_at = _utc_now()
        self._get_token_store().save(tokens, obtained_at=token_obtained_at, refresh_token_obtained_at=token_obtained_at)
        stored = self._load_stored_tokens()
        token_state = self._token_state_from_stored(stored)
        return {
            "connected": True,
            "token_expires_at": _isoformat_or_none(token_state.expires_at),
            "has_refresh_token": bool(token_state.refresh_token),
        }

    def _pending_state(self, *, state: str) -> SchwabPendingAuthorization:
        state_value = _nonblank(state, "state")
        now = _utc_now()
        pending = self._require_pending_authorizations().get_pending_by_state(state=state_value, now=now)
        if pending is None:
            raise SchwabGatewayValidationError("The callback did not match an active Schwab authorization request.")
        return pending

    def _pending_callback_state(self, *, state: Optional[str]) -> SchwabPendingAuthorization:
        state_value = _strip_or_none(state)
        if state_value:
            return self._pending_state(state=state_value)

        now = _utc_now()
        pending = self._require_pending_authorizations().get_active(now=now)
        if pending is None:
            raise SchwabGatewayValidationError("The callback did not match an active Schwab authorization request.")
        return pending

    def _execute_read(
        self,
        *,
        operation: str,
        subject: Optional[str],
        call: Callable[[str], Any],
    ) -> Any:
        del operation
        access_token = self._access_token_for_read(subject=subject)
        try:
            return call(access_token)
        except SchwabAuthError:
            if not self._has_refresh_token():
                self._clear_access_token()
                self._raise_reconnect_required("Schwab rejected the broker session. Reconnect required.", subject=subject)
            try:
                return call(self._refresh_access_token())
            except SchwabAuthError:
                self._clear_access_token()
                self._raise_reconnect_required(
                    "Schwab rejected the refreshed broker session. Reconnect required.",
                    subject=subject,
                )

    def _execute_write(
        self,
        *,
        action: str,
        subject: Optional[str],
        call: Callable[[str], Any],
    ) -> Any:
        access_token = self._access_token_for_write(subject=subject)
        try:
            return call(access_token)
        except SchwabAuthError:
            self._clear_access_token()
            self._raise_reconnect_required(
                "Schwab rejected the broker session. Reconnect before previewing or trading.",
                subject=subject,
            )
        except SchwabError as exc:
            if exc.status_code is None:
                raise SchwabGatewayAmbiguousWriteError(
                    f"Schwab {action} outcome is unknown. Reconcile through order history before retrying."
                ) from exc
            raise

    def _access_token_for_read(self, *, subject: Optional[str]) -> str:
        now = _utc_now()
        if self._pending_authorizations is not None:
            self._pending_authorizations.expire(now=now)

        stored = self._load_stored_tokens()
        if (
            stored
            and stored.access_token
            and stored.access_expires_at - timedelta(seconds=ACCESS_REFRESH_BUFFER_SECONDS) > now
        ):
            return stored.access_token
        if stored and stored.refresh_token:
            return self._refresh_access_token()
        self._raise_reconnect_required("No active Schwab broker session exists. Connect first.", subject=subject)

    def _access_token_for_write(self, *, subject: Optional[str]) -> str:
        return self._access_token_for_read(subject=subject)

    def _refresh_access_token(self) -> str:
        now = _utc_now()
        with self._get_token_store().locked() as locked:
            stored = locked.load()
            if stored is None or not stored.refresh_token:
                raise SchwabGatewaySessionExpiredError("No Schwab refresh token is available. Reconnect required.")
            tokens = self._client.refresh_access_token(refresh_token=stored.refresh_token)
            updated = stored.with_oauth_tokens(tokens, obtained_at=now)
            locked.save_stored(updated)
            return updated.access_token

    def _has_refresh_token(self) -> bool:
        stored = self._load_stored_tokens()
        return bool(stored and stored.refresh_token)

    def _clear_access_token(self) -> None:
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        with self._get_token_store().locked() as locked:
            stored = locked.load()
            if stored is not None:
                locked.save_stored(replace(stored, obtained_at=epoch, expires_in=0))

    def _raise_reconnect_required(self, message: str, *, subject: Optional[str]) -> None:
        connect_payload = self.start_connect(subject=subject, source="gateway_reconnect")
        payload = {
            "connect_required": True,
            "authorize_url": connect_payload["authorize_url"],
            "state": connect_payload["state"],
            "state_expires_at": connect_payload["state_expires_at"],
        }
        if "callback_url" in connect_payload:
            payload["callback_url"] = connect_payload["callback_url"]
        raise SchwabGatewaySessionExpiredError(message, payload=payload)

    def _get_token_store(self) -> TokenStore:
        if self._token_store is None:
            self._token_store = self._token_store_factory()
        return self._token_store

    def _require_pending_authorizations(self) -> SchwabPendingAuthorizationRepository:
        if self._pending_authorizations is None:
            raise SchwabGatewayValidationError("Schwab pending OAuth store is not configured. Set POSTGRES_DSN.")
        return self._pending_authorizations

    def _load_stored_tokens(self) -> StoredTokens | None:
        return self._get_token_store().load()

    @staticmethod
    def _token_state_from_stored(stored: StoredTokens | None) -> _TokenState:
        if stored is None:
            return _TokenState()
        expires_at = stored.access_expires_at if stored.expires_in > 0 else None
        return _TokenState(
            access_token=stored.access_token,
            refresh_token=stored.refresh_token,
            expires_at=expires_at,
            connected_at=stored.refresh_token_obtained_at,
            refreshed_at=stored.obtained_at if stored.obtained_at != stored.refresh_token_obtained_at else None,
        )

    @staticmethod
    def _require_order(order: Mapping[str, Any]) -> dict[str, Any]:
        if not order:
            raise SchwabGatewayValidationError("order is required.")
        return dict(order)

    @staticmethod
    def _response_summary(response: SchwabHTTPResponse) -> dict[str, Any]:
        return {
            "status_code": response.status_code,
            "location": response.headers.get("Location"),
            "response": response.payload,
        }


__all__ = [
    "SchwabGateway",
    "SchwabGatewayAmbiguousWriteError",
    "SchwabGatewaySessionExpiredError",
    "SchwabGatewayValidationError",
    "SchwabAuthError",
    "SchwabError",
    "SchwabNotConfiguredError",
    "SchwabNotFoundError",
    "SchwabRateLimitError",
    "SchwabServerError",
]
