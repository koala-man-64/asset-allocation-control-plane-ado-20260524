from __future__ import annotations

import hashlib
import json
import logging
import secrets
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator, Literal, Protocol
from urllib.parse import urlparse

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobLeaseClient

from api.service.alpaca_gateway import AlpacaGateway
from api.service.etrade_gateway import ETradeGateway
from api.service.kalshi_gateway import KalshiGateway
from api.service.notification_delivery import NotificationDeliveryClient
from api.service.schwab_gateway import SchwabGateway, SchwabGatewaySessionExpiredError
from api.service.settings import ServiceSettings
from core.blob_storage import BlobStorageClient
from core.trade_desk_repository import TradeAccountRecord, TradeDeskRepository
from etrade_provider.errors import ETradeSessionExpiredError
from schwab.errors import SchwabError

logger = logging.getLogger("asset-allocation.broker_connection_maintainer")

ProviderSlug = Literal["alpaca", "etrade", "kalshi", "schwab"]
ConnectionStatus = Literal[
    "connected",
    "refreshed",
    "auth_required",
    "auth_email_sent",
    "auth_email_suppressed",
    "blocked",
    "unconfigured",
    "unsupported_provider",
    "failed",
]

DEFAULT_MAINTENANCE_CONTAINER = "broker-connection-maintainer"
DEFAULT_MAINTENANCE_BLOB_NAME = "state.json"
DEFAULT_MAINTAINER_INTERVAL_SECONDS = 86_400
DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS = 86_400
MAINTENANCE_SCHEMA_VERSION = 1


def utc_now() -> datetime:
    return datetime.now(UTC)


def _coerce_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _format_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _coerce_utc(value).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return _coerce_utc(parsed)


def _refresh_due_within_window(
    token_expires_at: datetime | None,
    *,
    now: datetime,
    refresh_window_seconds: int,
) -> bool:
    if token_expires_at is None:
        return False
    window_seconds = max(0, int(refresh_window_seconds))
    return _coerce_utc(token_expires_at) <= _coerce_utc(now) + timedelta(seconds=window_seconds)


def _hash_auth_request_id(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _scope_key(provider: str, environment: str) -> str:
    return f"{provider.strip().lower()}:{environment.strip().lower()}"


def _origin_from_url(value: str) -> str:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError("Broker auth link base URL must be absolute.")
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def _provider_display_name(provider: str) -> str:
    return {
        "alpaca": "Alpaca",
        "etrade": "E*TRADE",
        "kalshi": "Kalshi",
        "schwab": "Schwab",
    }.get(str(provider or "").strip().lower(), str(provider or "").strip() or "Broker")


@dataclass(frozen=True)
class BrokerConnectionMaintainerSettings:
    interval_seconds: int = DEFAULT_MAINTAINER_INTERVAL_SECONDS
    refresh_window_seconds: int = DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS
    auth_email_throttle_seconds: int = 900
    batch_size: int = 500
    notify_to: str | None = None
    auth_link_base_url: str | None = None
    state_container: str = DEFAULT_MAINTENANCE_CONTAINER
    state_blob_name: str = DEFAULT_MAINTENANCE_BLOB_NAME


@dataclass(frozen=True)
class ConnectionScope:
    provider: str
    environment: str
    account_ids: tuple[str, ...] = field(default_factory=tuple)

    @property
    def key(self) -> str:
        return _scope_key(self.provider, self.environment)

    @property
    def display_name(self) -> str:
        return f"{_provider_display_name(self.provider)} {self.environment}".strip()


@dataclass(frozen=True)
class ConnectionInspection:
    scope: ConnectionScope
    configured: bool
    connected: bool
    auth_required: bool = False
    refresh_due: bool = False
    pending_connect: bool = False
    callback_confirmed: bool | None = None
    token_expires_at: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True)
class AuthRequest:
    scope: ConnectionScope
    callback_url: str | None
    expires_at: datetime


@dataclass(frozen=True)
class MaintenanceOutcome:
    scope: ConnectionScope
    status: ConnectionStatus
    message: str
    auth_request_id_hash: str | None = None
    email_sent: bool = False
    error_type: str | None = None


@dataclass(frozen=True)
class LandingResolution:
    scope: ConnectionScope
    provider_display_name: str
    callback_url: str | None
    expires_at: datetime


class BrokerConnectionAdapter(Protocol):
    provider_slug: str
    supports_background_refresh: bool
    requires_human_authorization: bool

    def list_connection_scopes(self, accounts: Iterable[TradeAccountRecord]) -> list[ConnectionScope]:
        ...

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        ...

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        ...

    def start_auth(self, scope: ConnectionScope, *, callback_url: str | None, landing_url: str) -> AuthRequest:
        ...

    def authorize_url_for_scope(self, scope: ConnectionScope) -> str:
        ...

    def complete_callback(self, callback_params: Mapping[str, Any]) -> Mapping[str, Any]:
        ...

    def redacted_status(self, scope: ConnectionScope) -> Mapping[str, Any]:
        ...


@dataclass(frozen=True)
class MaintenanceAuthRequestRecord:
    provider: str
    environment: str
    callback_url: str | None
    created_at: datetime
    expires_at: datetime
    last_continued_at: datetime | None = None

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "MaintenanceAuthRequestRecord":
        created_at = _parse_datetime(payload.get("created_at"))
        expires_at = _parse_datetime(payload.get("expires_at"))
        if created_at is None or expires_at is None:
            raise ValueError("Broker maintenance auth request timestamps are required.")
        return MaintenanceAuthRequestRecord(
            provider=str(payload.get("provider") or "").strip().lower(),
            environment=str(payload.get("environment") or "").strip().lower(),
            callback_url=str(payload.get("callback_url") or "").strip() or None,
            created_at=created_at,
            expires_at=expires_at,
            last_continued_at=_parse_datetime(payload.get("last_continued_at")),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "environment": self.environment,
            "callback_url": self.callback_url,
            "created_at": _format_datetime(self.created_at),
            "expires_at": _format_datetime(self.expires_at),
            "last_continued_at": _format_datetime(self.last_continued_at),
        }


@dataclass(frozen=True)
class MaintenanceScopeRecord:
    last_status: str | None = None
    last_failure_code: str | None = None
    last_checked_at: datetime | None = None
    last_email_sent_at: datetime | None = None
    last_auth_request_id_hash: str | None = None

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "MaintenanceScopeRecord":
        return MaintenanceScopeRecord(
            last_status=str(payload.get("last_status") or "").strip() or None,
            last_failure_code=str(payload.get("last_failure_code") or "").strip() or None,
            last_checked_at=_parse_datetime(payload.get("last_checked_at")),
            last_email_sent_at=_parse_datetime(payload.get("last_email_sent_at")),
            last_auth_request_id_hash=str(payload.get("last_auth_request_id_hash") or "").strip() or None,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "last_status": self.last_status,
            "last_failure_code": self.last_failure_code,
            "last_checked_at": _format_datetime(self.last_checked_at),
            "last_email_sent_at": _format_datetime(self.last_email_sent_at),
            "last_auth_request_id_hash": self.last_auth_request_id_hash,
        }


@dataclass(frozen=True)
class MaintenanceState:
    scopes: dict[str, MaintenanceScopeRecord] = field(default_factory=dict)
    auth_requests: dict[str, MaintenanceAuthRequestRecord] = field(default_factory=dict)
    schema_version: int = MAINTENANCE_SCHEMA_VERSION

    @staticmethod
    def empty() -> "MaintenanceState":
        return MaintenanceState()

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "MaintenanceState":
        schema_version = int(payload.get("schema_version") or 0)
        if schema_version != MAINTENANCE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported broker maintenance state schema_version={schema_version!r}.")
        scopes_payload = payload.get("scopes") or {}
        auth_payload = payload.get("auth_requests") or {}
        if not isinstance(scopes_payload, Mapping) or not isinstance(auth_payload, Mapping):
            raise ValueError("Broker maintenance state scopes and auth_requests must be JSON objects.")
        return MaintenanceState(
            scopes={
                str(key): MaintenanceScopeRecord.from_json(value)
                for key, value in scopes_payload.items()
                if isinstance(value, Mapping)
            },
            auth_requests={
                str(key): MaintenanceAuthRequestRecord.from_json(value)
                for key, value in auth_payload.items()
                if isinstance(value, Mapping)
            },
            schema_version=schema_version,
        )

    def without_expired(self, now: datetime) -> "MaintenanceState":
        current = _coerce_utc(now)
        active = {
            key: value
            for key, value in self.auth_requests.items()
            if value.expires_at > current
        }
        if active == self.auth_requests:
            return self
        return MaintenanceState(scopes=dict(self.scopes), auth_requests=active, schema_version=self.schema_version)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "scopes": {key: value.to_json() for key, value in sorted(self.scopes.items())},
            "auth_requests": {key: value.to_json() for key, value in sorted(self.auth_requests.items())},
        }


class BrokerConnectionMaintenanceStateLease:
    def __init__(self, store: "BrokerConnectionMaintenanceStateStore", lease: BlobLeaseClient) -> None:
        self._store = store
        self._lease = lease

    def load(self) -> MaintenanceState:
        return self._store._load_unlocked()

    def save(self, state: MaintenanceState) -> None:
        self._store._write_unlocked(state, lease=self._lease)


class BrokerConnectionMaintenanceStateStore:
    def __init__(
        self,
        *,
        account_name: str | None = None,
        container: str = DEFAULT_MAINTENANCE_CONTAINER,
        blob_name: str = DEFAULT_MAINTENANCE_BLOB_NAME,
        connection_string: str | None = None,
        client: BlobStorageClient | None = None,
    ) -> None:
        self.container = container
        self.blob_name = blob_name
        self.connection_string = connection_string
        self.account_name = account_name
        if client is None and not (self.connection_string or self.account_name):
            raise ValueError(
                "AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_NAME is required for broker maintenance state."
            )
        self._client = client or BlobStorageClient(
            account_name=self.account_name,
            connection_string=self.connection_string,
            container_name=self.container,
            ensure_container_exists=False,
        )

    @contextmanager
    def locked(self, *, duration: int = 30) -> Iterator[BrokerConnectionMaintenanceStateLease]:
        blob_client = self._blob_client()
        self._ensure_blob_exists(blob_client)
        lease = BlobLeaseClient(blob_client)
        try:
            lease.acquire(lease_duration=duration)
        except AzureError as exc:
            raise RuntimeError("Could not acquire broker maintenance state lease.") from exc
        try:
            yield BrokerConnectionMaintenanceStateLease(self, lease)
        finally:
            try:
                lease.release()
            except AzureError:
                pass

    def load(self) -> MaintenanceState:
        return self._load_unlocked()

    def _blob_client(self) -> Any:
        return self._client.container_client.get_blob_client(self.blob_name)

    def _ensure_blob_exists(self, blob_client: Any) -> None:
        try:
            blob_client.upload_blob(b"", overwrite=False)
        except ResourceExistsError:
            return
        except AzureError as exc:
            raise RuntimeError("Could not initialize broker maintenance state blob.") from exc

    def _load_unlocked(self) -> MaintenanceState:
        blob_client = self._blob_client()
        try:
            payload = blob_client.download_blob().readall()
        except ResourceNotFoundError:
            return MaintenanceState.empty()
        except AzureError as exc:
            raise RuntimeError("Could not read broker maintenance state blob.") from exc
        if not payload:
            return MaintenanceState.empty()
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Broker maintenance state blob does not contain valid JSON.") from exc
        if not isinstance(decoded, Mapping):
            raise RuntimeError("Broker maintenance state blob must contain a JSON object.")
        return MaintenanceState.from_json(decoded)

    def _write_unlocked(self, state: MaintenanceState, *, lease: BlobLeaseClient) -> None:
        payload = json.dumps(state.to_json(), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        try:
            self._blob_client().upload_blob(payload, overwrite=True, lease=lease)
        except AzureError as exc:
            raise RuntimeError("Could not write broker maintenance state blob.") from exc


class BrokerConnectionAdapterRegistry:
    def __init__(self, adapters: Iterable[BrokerConnectionAdapter]) -> None:
        self._adapters = {adapter.provider_slug: adapter for adapter in adapters}

    def adapter_for(self, provider: str) -> BrokerConnectionAdapter | None:
        return self._adapters.get(str(provider or "").strip().lower())

    def adapters(self) -> list[BrokerConnectionAdapter]:
        return list(self._adapters.values())

    def connection_scopes(self, records: Iterable[TradeAccountRecord]) -> tuple[list[ConnectionScope], list[MaintenanceOutcome]]:
        records_by_provider: dict[str, list[TradeAccountRecord]] = {}
        unsupported: dict[str, list[str]] = {}
        for record in records:
            provider = str(record.account.provider or "").strip().lower()
            if provider not in self._adapters:
                unsupported.setdefault(provider or "unknown", []).append(record.account.accountId)
                continue
            records_by_provider.setdefault(provider, []).append(record)

        scopes: list[ConnectionScope] = []
        outcomes: list[MaintenanceOutcome] = []
        for provider, records_for_provider in sorted(records_by_provider.items()):
            scopes.extend(self._adapters[provider].list_connection_scopes(records_for_provider))
        for provider, account_ids in sorted(unsupported.items()):
            outcomes.append(
                MaintenanceOutcome(
                    scope=ConnectionScope(provider=provider, environment="unknown", account_ids=tuple(account_ids)),
                    status="unsupported_provider",
                    message=f"Unsupported broker provider '{provider}'.",
                )
            )
        return scopes, outcomes


class BrokerConnectionMaintainer:
    def __init__(
        self,
        *,
        repository: TradeDeskRepository,
        registry: BrokerConnectionAdapterRegistry,
        state_store: BrokerConnectionMaintenanceStateStore,
        notifier: NotificationDeliveryClient,
        settings: BrokerConnectionMaintainerSettings,
        now: Any = utc_now,
    ) -> None:
        self._repository = repository
        self._registry = registry
        self._state_store = state_store
        self._notifier = notifier
        self._settings = settings
        self._now = now

    def run_once(self) -> list[MaintenanceOutcome]:
        accounts = self._repository.list_account_records(limit=self._settings.batch_size)
        scopes, outcomes = self._registry.connection_scopes(accounts)
        for scope in scopes:
            adapter = self._registry.adapter_for(scope.provider)
            if adapter is None:
                outcomes.append(
                    MaintenanceOutcome(scope=scope, status="unsupported_provider", message="Unsupported broker provider.")
                )
                continue
            outcomes.append(self._maintain_scope(adapter, scope))
        return outcomes

    def _maintain_scope(self, adapter: BrokerConnectionAdapter, scope: ConnectionScope) -> MaintenanceOutcome:
        now = _coerce_utc(self._now())
        try:
            inspection = adapter.inspect_connection(scope)
            if not inspection.configured:
                return self._record_outcome(
                    MaintenanceOutcome(scope=scope, status="unconfigured", message=inspection.reason or "Broker is not configured."),
                    now=now,
                )
            if inspection.auth_required or not inspection.connected:
                outcome = self._start_auth_and_email(adapter, scope, now=now)
                return self._record_outcome(outcome, now=now)
            if not (
                inspection.refresh_due
                or _refresh_due_within_window(
                    inspection.token_expires_at,
                    now=now,
                    refresh_window_seconds=self._settings.refresh_window_seconds,
                )
            ):
                return self._record_outcome(
                    MaintenanceOutcome(scope=scope, status="connected", message="Broker session is connected; refresh is not due."),
                    now=now,
                )
            outcome = adapter.maintain_connection(scope)
            if outcome.status == "auth_required":
                outcome = self._start_auth_and_email(adapter, scope, now=now)
            return self._record_outcome(outcome, now=now)
        except Exception as exc:
            logger.warning(
                "Broker connection maintenance failed provider=%s environment=%s error_type=%s",
                scope.provider,
                scope.environment,
                type(exc).__name__,
                exc_info=True,
            )
            return self._record_outcome(
                MaintenanceOutcome(
                    scope=scope,
                    status="failed",
                    message="Broker connection maintenance failed.",
                    error_type=type(exc).__name__,
                ),
                now=now,
            )

    def _start_auth_and_email(
        self,
        adapter: BrokerConnectionAdapter,
        scope: ConnectionScope,
        *,
        now: datetime,
    ) -> MaintenanceOutcome:
        if not adapter.requires_human_authorization:
            return MaintenanceOutcome(scope=scope, status="blocked", message="Broker connection requires non-email recovery.")

        with self._state_store.locked() as locked:
            state = locked.load().without_expired(now)
            scope_record = state.scopes.get(scope.key, MaintenanceScopeRecord())
            if (
                scope_record.last_email_sent_at is not None
                and now - scope_record.last_email_sent_at < timedelta(seconds=self._settings.auth_email_throttle_seconds)
            ):
                locked.save(
                    MaintenanceState(
                        scopes={
                            **state.scopes,
                            scope.key: MaintenanceScopeRecord(
                                last_status="auth_email_suppressed",
                                last_failure_code=None,
                                last_checked_at=now,
                                last_email_sent_at=scope_record.last_email_sent_at,
                                last_auth_request_id_hash=scope_record.last_auth_request_id_hash,
                            ),
                        },
                        auth_requests=dict(state.auth_requests),
                    )
                )
                return MaintenanceOutcome(
                    scope=scope,
                    status="auth_email_suppressed",
                    message="Broker authorization email suppressed by throttle.",
                    auth_request_id_hash=scope_record.last_auth_request_id_hash,
                )

            auth_request_id = secrets.token_urlsafe(32)
            auth_request_id_hash = _hash_auth_request_id(auth_request_id)
            landing_url = self._landing_url(scope.provider, auth_request_id)
            auth_request = adapter.start_auth(scope, callback_url=None, landing_url=landing_url)
            auth_requests = dict(state.auth_requests)
            auth_requests[auth_request_id_hash] = MaintenanceAuthRequestRecord(
                provider=scope.provider,
                environment=scope.environment,
                callback_url=auth_request.callback_url,
                created_at=now,
                expires_at=auth_request.expires_at,
            )
            locked.save(
                MaintenanceState(
                    scopes={
                        **state.scopes,
                        scope.key: MaintenanceScopeRecord(
                            last_status="auth_required",
                            last_checked_at=now,
                            last_email_sent_at=scope_record.last_email_sent_at,
                            last_auth_request_id_hash=auth_request_id_hash,
                        ),
                    },
                    auth_requests=auth_requests,
                )
            )

        self._send_auth_email(scope=scope, landing_url=landing_url, auth_request=auth_request)
        with self._state_store.locked() as locked:
            state = locked.load().without_expired(now)
            locked.save(
                MaintenanceState(
                    scopes={
                        **state.scopes,
                        scope.key: MaintenanceScopeRecord(
                            last_status="auth_email_sent",
                            last_failure_code=None,
                            last_checked_at=now,
                            last_email_sent_at=now,
                            last_auth_request_id_hash=auth_request_id_hash,
                        ),
                    },
                    auth_requests=dict(state.auth_requests),
                )
            )
        return MaintenanceOutcome(
            scope=scope,
            status="auth_email_sent",
            message=f"{scope.display_name} authorization link was emailed to the operator.",
            auth_request_id_hash=auth_request_id_hash,
            email_sent=True,
        )

    def _record_outcome(self, outcome: MaintenanceOutcome, *, now: datetime) -> MaintenanceOutcome:
        with self._state_store.locked() as locked:
            state = locked.load().without_expired(now)
            existing = state.scopes.get(outcome.scope.key, MaintenanceScopeRecord())
            locked.save(
                MaintenanceState(
                    scopes={
                        **state.scopes,
                        outcome.scope.key: MaintenanceScopeRecord(
                            last_status=outcome.status,
                            last_failure_code=outcome.error_type,
                            last_checked_at=now,
                            last_email_sent_at=existing.last_email_sent_at,
                            last_auth_request_id_hash=outcome.auth_request_id_hash
                            or existing.last_auth_request_id_hash,
                        ),
                    },
                    auth_requests=dict(state.auth_requests),
                )
            )
        logger.info(
            "broker_connection_maintenance provider=%s environment=%s status=%s account_count=%s email_sent=%s",
            outcome.scope.provider,
            outcome.scope.environment,
            outcome.status,
            len(outcome.scope.account_ids),
            outcome.email_sent,
        )
        return outcome

    def _landing_url(self, provider: str, auth_request_id: str) -> str:
        base = str(self._settings.auth_link_base_url or "").rstrip("/")
        if not base:
            raise ValueError("BROKER_CONNECTION_AUTH_LINK_BASE_URL is required for auth emails.")
        return f"{base}/api/providers/{provider}/connect/authorize/{auth_request_id}"

    def _send_auth_email(self, *, scope: ConnectionScope, landing_url: str, auth_request: AuthRequest) -> None:
        recipient = str(self._settings.notify_to or "").strip()
        if not recipient:
            raise ValueError("BROKER_CONNECTION_NOTIFY_TO, ETRADE_AUTH_NOTIFY_TO, or SCHWAB_REAUTH_NOTIFY_TO is required.")
        expires_at = _format_datetime(auth_request.expires_at)
        callback_line = f"\nCallback endpoint: {auth_request.callback_url}" if auth_request.callback_url else ""
        self._notifier.send_email(
            to=recipient,
            subject=f"Broker authorization required: {scope.display_name}",
            body=(
                f"{scope.display_name} requires broker authorization.\n\n"
                f"Open this control-plane link:\n{landing_url}\n\n"
                f"Expires at: {expires_at}{callback_line}\n\n"
                "The link opens a control-plane page and then redirects to the broker. "
                "The worker never stores broker passwords, MFA codes, cookies, or raw auth request ids."
            ),
        )


class BrokerAuthLandingService:
    def __init__(
        self,
        *,
        registry: BrokerConnectionAdapterRegistry,
        state_store: BrokerConnectionMaintenanceStateStore,
        now: Any = utc_now,
    ) -> None:
        self._registry = registry
        self._state_store = state_store
        self._now = now

    def resolve(self, *, provider: str, auth_request_id: str) -> LandingResolution:
        now = _coerce_utc(self._now())
        auth_request_hash = _hash_auth_request_id(auth_request_id)
        with self._state_store.locked() as locked:
            state = locked.load().without_expired(now)
            record = state.auth_requests.get(auth_request_hash)
            if record is None or record.provider != str(provider or "").strip().lower():
                raise LookupError("Broker authorization request is missing, expired, or belongs to a different provider.")
            scope = ConnectionScope(provider=record.provider, environment=record.environment)
            if self._registry.adapter_for(record.provider) is None:
                raise LookupError("Broker authorization request uses an unsupported provider.")
        return LandingResolution(
            scope=scope,
            provider_display_name=_provider_display_name(record.provider),
            callback_url=record.callback_url,
            expires_at=record.expires_at,
        )

    def continue_to_provider(self, *, provider: str, auth_request_id: str) -> str:
        now = _coerce_utc(self._now())
        auth_request_hash = _hash_auth_request_id(auth_request_id)
        with self._state_store.locked() as locked:
            state = locked.load().without_expired(now)
            record = state.auth_requests.get(auth_request_hash)
            if record is None or record.provider != str(provider or "").strip().lower():
                raise LookupError("Broker authorization request is missing, expired, or belongs to a different provider.")
            adapter = self._registry.adapter_for(record.provider)
            if adapter is None:
                raise LookupError("Broker authorization request uses an unsupported provider.")
            scope = ConnectionScope(provider=record.provider, environment=record.environment)
            authorize_url = adapter.authorize_url_for_scope(scope)
            next_requests = dict(state.auth_requests)
            next_requests[auth_request_hash] = MaintenanceAuthRequestRecord(
                provider=record.provider,
                environment=record.environment,
                callback_url=record.callback_url,
                created_at=record.created_at,
                expires_at=record.expires_at,
                last_continued_at=now,
            )
            locked.save(MaintenanceState(scopes=dict(state.scopes), auth_requests=next_requests))
            return authorize_url


class ETradeConnectionAdapter:
    provider_slug = "etrade"
    supports_background_refresh = True
    requires_human_authorization = True

    def __init__(
        self,
        gateway: ETradeGateway,
        *,
        refresh_window_seconds: int = DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS,
    ) -> None:
        self._gateway = gateway
        self._refresh_window_seconds = refresh_window_seconds

    def list_connection_scopes(self, accounts: Iterable[TradeAccountRecord]) -> list[ConnectionScope]:
        by_env: dict[str, list[str]] = {}
        for record in accounts:
            by_env.setdefault(str(record.account.environment).strip().lower(), []).append(record.account.accountId)
        return [
            ConnectionScope(provider=self.provider_slug, environment=environment, account_ids=tuple(sorted(account_ids)))
            for environment, account_ids in sorted(by_env.items())
        ]

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        state = self._gateway.get_session_state(environment=scope.environment)
        time_to_expiry = state.get("time_to_expiry_seconds")
        refresh_due = bool(state.get("idle_renew_due")) or (
            isinstance(time_to_expiry, int) and time_to_expiry <= self._refresh_window_seconds
        )
        return ConnectionInspection(
            scope=scope,
            configured=bool(state.get("configured")),
            connected=bool(state.get("connected")),
            auth_required=not bool(state.get("connected")),
            refresh_due=refresh_due,
            pending_connect=bool(state.get("pending_connect")),
            token_expires_at=_parse_datetime(state.get("token_expires_at")),
            reason=None if state.get("configured") else f"E*TRADE {scope.environment} credentials are not configured.",
        )

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        inspection = self.inspect_connection(scope)
        if not inspection.connected:
            return MaintenanceOutcome(scope=scope, status="auth_required", message="E*TRADE authorization is required.")
        if inspection.refresh_due:
            try:
                renewed = self._gateway.renew_session_for_maintenance(
                    environment=scope.environment,
                    refresh_window_seconds=self._refresh_window_seconds,
                )
            except ETradeSessionExpiredError:
                return MaintenanceOutcome(scope=scope, status="auth_required", message="E*TRADE authorization is required.")
            if renewed:
                return MaintenanceOutcome(scope=scope, status="refreshed", message="E*TRADE session renewed.")
        return MaintenanceOutcome(scope=scope, status="connected", message="E*TRADE session is connected.")

    def start_auth(self, scope: ConnectionScope, *, callback_url: str | None, landing_url: str) -> AuthRequest:
        del callback_url, landing_url
        pending = self._gateway.start_connect(environment=scope.environment)
        if not pending.get("callback_confirmed"):
            raise RuntimeError(
                "E*TRADE did not confirm the callback URL. Verify the consumer key callback registration."
            )
        expires_at = _parse_datetime(pending.get("request_token_expires_at"))
        if expires_at is None:
            expires_at = utc_now() + timedelta(minutes=5)
        return AuthRequest(
            scope=scope,
            callback_url=str(pending.get("callback_url") or "").strip() or None,
            expires_at=expires_at,
        )

    def authorize_url_for_scope(self, scope: ConnectionScope) -> str:
        pending = self._gateway.get_pending_connect(environment=scope.environment)
        if pending is None:
            raise LookupError("No active E*TRADE authorization request exists.")
        if not pending.get("callback_confirmed"):
            raise RuntimeError("E*TRADE callback was not confirmed for the active authorization request.")
        return str(pending["authorize_url"])

    def complete_callback(self, callback_params: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._gateway.complete_connect_from_callback(
            request_token=str(callback_params.get("oauth_token") or ""),
            verifier=str(callback_params.get("oauth_verifier") or ""),
        )

    def redacted_status(self, scope: ConnectionScope) -> Mapping[str, Any]:
        state = self._gateway.get_session_state(environment=scope.environment)
        return {key: value for key, value in state.items() if "token" not in key.lower()}


class SchwabConnectionAdapter:
    provider_slug = "schwab"
    supports_background_refresh = True
    requires_human_authorization = True

    def __init__(
        self,
        gateway: SchwabGateway,
        *,
        refresh_window_seconds: int = DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS,
    ) -> None:
        self._gateway = gateway
        self._refresh_window_seconds = refresh_window_seconds

    def list_connection_scopes(self, accounts: Iterable[TradeAccountRecord]) -> list[ConnectionScope]:
        account_ids = sorted(record.account.accountId for record in accounts)
        return [ConnectionScope(provider=self.provider_slug, environment="live", account_ids=tuple(account_ids))]

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        state = self._gateway.get_session_state()
        token_expires_at = _parse_datetime(state.get("token_expires_at"))
        refresh_due = bool(state.get("connected")) and (
            not bool(state.get("has_access_token"))
            or _refresh_due_within_window(
                token_expires_at,
                now=utc_now(),
                refresh_window_seconds=self._refresh_window_seconds,
            )
        )
        return ConnectionInspection(
            scope=scope,
            configured=bool(state.get("configured")),
            connected=bool(state.get("connected")),
            auth_required=not bool(state.get("connected")),
            refresh_due=refresh_due,
            pending_connect=bool(state.get("pending_connect")),
            token_expires_at=token_expires_at,
            reason=None if state.get("configured") else "Schwab credentials are not configured.",
        )

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        inspection = self.inspect_connection(scope)
        if not inspection.connected:
            return MaintenanceOutcome(scope=scope, status="auth_required", message="Schwab authorization is required.")
        try:
            refreshed = self._gateway.refresh_access_token_for_maintenance(
                refresh_window_seconds=self._refresh_window_seconds,
                subject="broker-connection-maintainer",
            )
        except SchwabGatewaySessionExpiredError:
            return MaintenanceOutcome(scope=scope, status="auth_required", message="Schwab authorization is required.")
        except SchwabError as exc:
            raise RuntimeError("Schwab connection refresh failed.") from exc
        if refreshed:
            return MaintenanceOutcome(scope=scope, status="refreshed", message="Schwab access token refreshed.")
        return MaintenanceOutcome(scope=scope, status="connected", message="Schwab session is connected.")

    def start_auth(self, scope: ConnectionScope, *, callback_url: str | None, landing_url: str) -> AuthRequest:
        del callback_url, landing_url
        pending = self._gateway.start_connect(subject="broker-connection-maintainer", source="broker_connection_maintainer")
        expires_at = _parse_datetime(pending.get("state_expires_at"))
        if expires_at is None:
            expires_at = utc_now() + timedelta(minutes=10)
        return AuthRequest(
            scope=scope,
            callback_url=str(pending.get("callback_url") or "").strip() or None,
            expires_at=expires_at,
        )

    def authorize_url_for_scope(self, scope: ConnectionScope) -> str:
        del scope
        pending = self._gateway.get_pending_connect()
        if pending is None:
            raise LookupError("No active Schwab authorization request exists.")
        return str(pending["authorize_url"])

    def complete_callback(self, callback_params: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._gateway.complete_connect_from_callback(
            code=str(callback_params.get("code") or ""),
            state=str(callback_params.get("state") or "") or None,
        )

    def redacted_status(self, scope: ConnectionScope) -> Mapping[str, Any]:
        del scope
        state = self._gateway.get_session_state()
        return {key: value for key, value in state.items() if "token" not in key.lower()}


class StaticCredentialConnectionAdapter:
    supports_background_refresh = False
    requires_human_authorization = False

    def __init__(self, *, provider_slug: ProviderSlug, configured_by_environment: Mapping[str, bool]) -> None:
        self.provider_slug = provider_slug
        self._configured_by_environment = {
            str(environment).strip().lower(): bool(configured)
            for environment, configured in configured_by_environment.items()
        }

    def list_connection_scopes(self, accounts: Iterable[TradeAccountRecord]) -> list[ConnectionScope]:
        by_env: dict[str, list[str]] = {}
        for record in accounts:
            by_env.setdefault(str(record.account.environment).strip().lower(), []).append(record.account.accountId)
        return [
            ConnectionScope(provider=self.provider_slug, environment=environment, account_ids=tuple(sorted(account_ids)))
            for environment, account_ids in sorted(by_env.items())
        ]

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        configured = bool(self._configured_by_environment.get(scope.environment))
        return ConnectionInspection(
            scope=scope,
            configured=configured,
            connected=configured,
            auth_required=False,
            reason=None if configured else f"{_provider_display_name(scope.provider)} {scope.environment} credentials are not configured.",
        )

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        inspection = self.inspect_connection(scope)
        if not inspection.configured:
            return MaintenanceOutcome(scope=scope, status="unconfigured", message=inspection.reason or "Broker is not configured.")
        return MaintenanceOutcome(scope=scope, status="connected", message=f"{scope.display_name} static credentials are configured.")

    def start_auth(self, scope: ConnectionScope, *, callback_url: str | None, landing_url: str) -> AuthRequest:
        del callback_url, landing_url
        raise RuntimeError(f"{scope.display_name} does not support OAuth authorization emails.")

    def authorize_url_for_scope(self, scope: ConnectionScope) -> str:
        raise LookupError(f"{scope.display_name} does not have an authorization URL.")

    def complete_callback(self, callback_params: Mapping[str, Any]) -> Mapping[str, Any]:
        del callback_params
        raise RuntimeError(f"{_provider_display_name(self.provider_slug)} does not support OAuth callbacks.")

    def redacted_status(self, scope: ConnectionScope) -> Mapping[str, Any]:
        inspection = self.inspect_connection(scope)
        return {"configured": inspection.configured, "connected": inspection.connected}


def build_broker_connection_registry(
    *,
    settings: ServiceSettings,
    etrade_gateway: ETradeGateway,
    schwab_gateway: SchwabGateway,
    alpaca_gateway: AlpacaGateway | None = None,
    kalshi_gateway: KalshiGateway | None = None,
    refresh_window_seconds: int = DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS,
) -> BrokerConnectionAdapterRegistry:
    del alpaca_gateway, kalshi_gateway
    return BrokerConnectionAdapterRegistry(
        [
            ETradeConnectionAdapter(etrade_gateway, refresh_window_seconds=refresh_window_seconds),
            SchwabConnectionAdapter(schwab_gateway, refresh_window_seconds=refresh_window_seconds),
            StaticCredentialConnectionAdapter(
                provider_slug="alpaca",
                configured_by_environment={
                    "paper": settings.alpaca.paper_configured,
                    "live": settings.alpaca.live_configured,
                },
            ),
            StaticCredentialConnectionAdapter(
                provider_slug="kalshi",
                configured_by_environment={
                    "paper": settings.kalshi.demo_configured,
                    "demo": settings.kalshi.demo_configured,
                    "live": settings.kalshi.live_configured,
                },
            ),
        ]
    )


def build_maintenance_state_store(settings: BrokerConnectionMaintainerSettings) -> BrokerConnectionMaintenanceStateStore:
    import os

    return BrokerConnectionMaintenanceStateStore(
        account_name=os.environ.get("AZURE_STORAGE_ACCOUNT_NAME"),
        connection_string=os.environ.get("AZURE_STORAGE_CONNECTION_STRING"),
        container=settings.state_container,
        blob_name=settings.state_blob_name,
    )


def broker_connection_maintainer_settings_from_env(
    service_settings: ServiceSettings | None = None,
    *,
    api_public_base_url: str | None = None,
    notifications_app_base_url: str | None = None,
) -> BrokerConnectionMaintainerSettings:
    import os

    def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
        raw = str(os.environ.get(name) or "").strip()
        if not raw:
            return default
        value = int(raw)
        if not minimum <= value <= maximum:
            raise ValueError(f"{name} must be between {minimum} and {maximum}.")
        return value

    resolved_notifications_app_base_url = notifications_app_base_url
    if service_settings is not None:
        resolved_notifications_app_base_url = service_settings.notifications.app_base_url

    auth_base = (
        str(os.environ.get("BROKER_CONNECTION_AUTH_LINK_BASE_URL") or "").strip()
        or resolved_notifications_app_base_url
    )
    if auth_base:
        auth_base = _origin_from_url(auth_base)
    throttle_env_name = (
        "BROKER_CONNECTION_MAINTAINER_EMAIL_THROTTLE_SECONDS"
        if str(os.environ.get("BROKER_CONNECTION_MAINTAINER_EMAIL_THROTTLE_SECONDS") or "").strip()
        else "BROKER_CONNECTION_AUTH_EMAIL_THROTTLE_SECONDS"
    )
    return BrokerConnectionMaintainerSettings(
        interval_seconds=_int_env(
            "BROKER_CONNECTION_MAINTAINER_INTERVAL_SECONDS",
            DEFAULT_MAINTAINER_INTERVAL_SECONDS,
            15,
            86_400,
        ),
        refresh_window_seconds=_int_env(
            "BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS",
            DEFAULT_MAINTAINER_REFRESH_WINDOW_SECONDS,
            60,
            604_800,
        ),
        auth_email_throttle_seconds=_int_env(throttle_env_name, 900, 60, 86_400),
        batch_size=_int_env("BROKER_CONNECTION_MAINTAINER_BATCH_SIZE", 500, 1, 10_000),
        notify_to=(
            str(os.environ.get("BROKER_CONNECTION_NOTIFY_TO") or "").strip()
            or str(os.environ.get("ETRADE_AUTH_NOTIFY_TO") or "").strip()
            or str(os.environ.get("SCHWAB_REAUTH_NOTIFY_TO") or "").strip()
            or None
        ),
        auth_link_base_url=auth_base,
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
